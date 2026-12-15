import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web

from voicelink import Node, NodeConnectionFailure


class LavalinkRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connections = []
        self.session_updates = []
        self.resumed = True
        self.fail_first_reconnect = False
        self.ready_payload = {"op": "ready", "sessionId": "first", "resumed": False}
        app = web.Application()
        app.router.add_get("/v4/websocket", self.websocket)
        self.plugins = []
        self.scratch_status = 200
        self.crossfade_supported = False
        self.live_dsp_capability = {}
        app.router.add_get("/v4/info", self.info)
        app.router.add_get("/v4/vocard/capabilities", self.capabilities)
        app.router.add_patch("/v4/sessions/{session_id}", self.update_session)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        session = aiohttp.ClientSession()
        self.addAsyncCleanup(session.close)
        bot = SimpleNamespace(user=SimpleNamespace(id=1), loop=asyncio.get_running_loop(), add_listener=Mock())
        self.node = Node(pool=None, bot=bot, host="127.0.0.1", port=runner.addresses[0][1],
                         password="local-test", identifier="test", session=session,
                         logger=logging.getLogger(__name__))
        self.addAsyncCleanup(self.node.disconnect)
        backoff = patch("voicelink.pool.ExponentialBackoff.delay", return_value=0)
        backoff.start()
        self.addCleanup(backoff.stop)
        self.replay_seen = asyncio.Event()

    async def websocket(self, request):
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        self.connections.append((request.headers.get("Session-Id"), websocket))
        if len(self.connections) == 1:
            await websocket.send_json(self.ready_payload)
        elif len(self.connections) == 2 and self.fail_first_reconnect:
            await websocket.send_json({"op": "ready", "resumed": False})
        else:
            if self.resumed:
                # Lavalink replays queued events before it sends the ready packet.
                await websocket.send_json({"op": "event", "guildId": "42", "type": "TrackEndEvent"})
            await websocket.send_json({"op": "ready", "sessionId": "first" if self.resumed else "new",
                                       "resumed": self.resumed})
        async for _ in websocket:
            pass
        return websocket

    async def update_session(self, request):
        self.session_updates.append((request.match_info["session_id"], await request.json()))
        return web.json_response({"resuming": True, "timeout": 60})

    async def info(self, _):
        return web.json_response({"version": {"semver": "4.3.0"}, "sourceManagers": [], "filters": [], "plugins": self.plugins})

    async def capabilities(self, request):
        return web.json_response({"scratch": True, "crossfade": self.crossfade_supported, **self.live_dsp_capability},
                                 status=self.scratch_status)

    async def test_vinyl_capabilities_detected_on_handshake(self):
        self.plugins = [{"name": "vocard-prefetch", "version": "0.1.0"}]
        await self.node.connect()
        self.assertTrue(self.node._scratch_enabled)
        self.assertFalse(self.node._crossfade_enabled)

    async def test_native_crossfade_capability_is_detected_on_handshake(self):
        self.plugins = [{"name": "vocard-prefetch", "version": "0.1.0"}]
        self.crossfade_supported = True
        await self.node.connect()
        self.assertTrue(self.node._crossfade_enabled)

    async def test_live_dsp_requires_true_and_is_detected_again_on_reconnect(self):
        self.plugins = [{"name": "vocard-prefetch", "version": "0.1.0"}]
        self.live_dsp_capability = {"liveDsp": True}
        await self.node.connect()
        self.assertIs(getattr(self.node, "_live_dsp_enabled", None), True)

        self.live_dsp_capability = {"liveDsp": 1}
        await self.connections[-1][1].close()
        await self.wait_until(lambda: len(self.connections) == 2 and self.node.is_connected)
        self.assertIs(self.node._live_dsp_enabled, False)

        self.live_dsp_capability = {"liveDsp": True}
        await self.connections[-1][1].close()
        await self.wait_until(lambda: len(self.connections) == 3 and self.node.is_connected)
        self.assertIs(self.node._live_dsp_enabled, True)

        await self.node.disconnect()
        self.assertIs(self.node._live_dsp_enabled, False)

    async def test_old_prefetch_plugin_does_not_break_playback(self):
        self.plugins = [{"name": "vocard-prefetch", "version": "0.1.0"}]
        self.scratch_status = 404
        await self.node.connect()
        self.assertTrue(self.node.is_connected)
        self.assertFalse(self.node._scratch_enabled)
        self.assertFalse(self.node._crossfade_enabled)

    async def wait_until(self, predicate):
        async with asyncio.timeout(1):
            while not predicate():
                await asyncio.sleep(0.005)

    def player(self, *, current=None, position=0, pending_next=False):
        async def event(_):
            self.replay_seen.set()

        return SimpleNamespace(current=current, _last_position=position, _pending_next=pending_next,
                               _next_lock=asyncio.Lock(), _voice_state={"sessionId": "voice-session"},
                               _dispatch_event=event, _dispatch_voice_update=AsyncMock(), play=AsyncMock(),
                               do_next=AsyncMock(), teardown=AsyncMock())

    async def test_v4_replay_keeps_the_existing_player_and_advances_pending_queue(self):
        await self.node.connect()
        self.assertEqual(self.node._session_id, "first")
        self.assertTrue(any(session == "first" and payload["resuming"] for session, payload in self.session_updates))
        playing = self.player(current=SimpleNamespace(length=40_000, is_stream=False, end_time=None))
        waiting = self.player(pending_next=True)
        self.node.players.update({42: playing, 43: waiting})
        await self.connections[0][1].close()

        await self.wait_until(lambda: waiting.do_next.await_count > 0)
        self.assertEqual(self.connections[1][0], "first")
        self.assertTrue(self.replay_seen.is_set())
        playing.play.assert_not_awaited()
        playing._dispatch_voice_update.assert_not_awaited()
        waiting.do_next.assert_awaited_once()

    async def test_fresh_session_recovers_settings_at_last_confirmed_position(self):
        self.resumed = False
        await self.node.connect()
        playing = self.player(current=SimpleNamespace(length=40_000, is_stream=False, end_time=20_000), position=20_000)
        live = self.player(current=SimpleNamespace(length=0, is_stream=True, end_time=None), position=9000)
        idle = self.player()
        self.node.players.update({42: playing, 43: live, 44: idle})
        await self.connections[0][1].close()

        await self.wait_until(lambda: live.play.await_count > 0)
        self.assertEqual(self.node._session_id, "new")
        self.assertTrue(any(session == "new" for session, _ in self.session_updates))
        playing._dispatch_voice_update.assert_awaited_once_with(force=True)
        playing.play.assert_awaited_once_with(track=playing.current, start=19_999, restore_state=True)
        live.play.assert_awaited_once_with(track=live.current, start=0, restore_state=True)
        idle.do_next.assert_not_awaited()

    async def test_missing_session_id_never_exposes_unready_node(self):
        self.ready_payload = {"op": "ready", "resumed": False}
        with self.assertRaises(NodeConnectionFailure):
            await self.node.connect()
        self.assertFalse(self.node.is_connected)

    async def test_failed_handshake_retries_with_the_previous_session(self):
        self.fail_first_reconnect = True
        await self.node.connect()
        playing = self.player(current=SimpleNamespace(length=40_000, is_stream=False, end_time=None))
        self.node.players[42] = playing
        with self.assertLogs(__name__, level="INFO") as logs:
            await self.connections[0][1].close()
            await self.wait_until(self.replay_seen.is_set)

        self.assertEqual([header for header, _ in self.connections], [None, "first", "first"])
        self.assertTrue(any("AUDIO_NODE_RETRY_FAILED" in message and "attempt=1" in message for message in logs.output))
        self.assertTrue(any("AUDIO_NODE_RECOVERED" in message and "attempt=2 resumed=True" in message for message in logs.output))
        playing.play.assert_not_awaited()

    async def test_socket_reader_keeps_receiving_while_an_event_waits_for_play(self):
        await self.node.connect()
        event_started = asyncio.Event()
        release_event = asyncio.Event()

        async def hold_event(_):
            event_started.set()
            await release_event.wait()

        self.node.players[42] = self.player()
        self.node.players[42]._dispatch_event = hold_event
        websocket = self.connections[0][1]
        await websocket.send_json({"op": "event", "guildId": "42", "type": "TrackStartEvent"})
        try:
            await self.wait_until(event_started.is_set)
            close = asyncio.create_task(websocket.close())
            self.addAsyncCleanup(asyncio.gather, close, return_exceptions=True)
            await self.wait_until(lambda: not self.node._available)
        finally:
            release_event.set()

    async def test_websocket_error_reconnects_and_explicit_close_stops_retries(self):
        await self.node.connect()
        websocket = self.node._websocket
        self.node._task.cancel()
        await asyncio.gather(self.node._task, return_exceptions=True)
        with patch.object(websocket, "receive", new=AsyncMock(return_value=aiohttp.WSMessage(aiohttp.WSMsgType.ERROR, None, None))):
            self.node._task = asyncio.create_task(self.node._listen())
            await self.wait_until(lambda: len(self.connections) == 2 and self.node.is_connected)
        await self.node.disconnect()
        await asyncio.sleep(0.02)
        self.assertFalse(self.node.is_connected)
        self.assertEqual(len(self.connections), 2)
