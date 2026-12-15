import asyncio
import os
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientError, ClientWebSocketResponse, web

from voicelink import Config, IPCClient, Player


class IpcConfigTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, Config, "_instance", Config._instance)
        self.enterContext(patch.dict(os.environ, {"VOCARD_GUILD_ID": "123456789012345678"}, clear=True))
        self.settings = {"client_id": 1, "ipc_client": {
            "host": "127.0.0.1", "port": 8000, "enable": True, "password": "local-test",
        }}

    def test_monolith_uses_settings_without_an_endpoint_override(self):
        config = Config(self.settings)
        self.assertEqual(config.ipc_client, self.settings["ipc_client"])

    def test_audio_uses_internal_service_and_preserves_authentication(self):
        with patch.dict(os.environ, {"VOCARD_IPC_HOST": "vocard-web", "VOCARD_IPC_PORT": "8002",
                                     "VOCARD_IPC": "split-test"}):
            config = Config(self.settings)
        self.assertEqual(config.ipc_client, {
            "host": "vocard-web", "port": 8002, "enable": True, "password": "split-test",
        })
        self.assertEqual(self.settings["ipc_client"]["host"], "127.0.0.1")

    def test_invalid_port_has_a_configuration_error(self):
        for value in ("0", "65536", "abc", "-1", "１２３"):
            with self.subTest(value=value), patch.dict(os.environ, {"VOCARD_IPC_PORT": value}):
                with self.assertRaisesRegex(ValueError, "BOT_CONFIG_INVALID_IPC_PORT"):
                    Config(self.settings)


class IpcReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_can_start_before_web_and_reconnect_to_its_new_address(self):
        self.addCleanup(setattr, Config, "_instance", Config._instance)
        with patch.dict(os.environ, {"VOCARD_GUILD_ID": "123456789012345678"}):
            Config({"client_id": 1})
        loop = asyncio.get_running_loop()
        getaddrinfo = loop.getaddrinfo
        target_address = None
        unavailable = asyncio.Event()
        connections = asyncio.Queue()
        messages = asyncio.Queue()

        async def resolve(host, port, *args, **kwargs):
            if host == "vocard-web":
                if target_address is None:
                    unavailable.set()
                    raise socket.gaierror(socket.EAI_NONAME, "service unavailable")
                host = target_address
            return await getaddrinfo(host, port, *args, **kwargs)

        async def serve_websocket(request):
            if request.headers.get("Authorization") != "local-test":
                raise web.HTTPForbidden()
            websocket = web.WebSocketResponse()
            await websocket.prepare(request)
            await connections.put(request.transport.get_extra_info("sockname")[0])
            async for message in websocket:
                await messages.put(message.json())
            return websocket

        async def start_web(address, port):
            app = web.Application()
            app.router.add_get("/ws_bot", serve_websocket)
            runner = web.AppRunner(app, shutdown_timeout=0.1)
            await runner.setup()
            listener = socket.create_server((address, port))
            self.addCleanup(listener.close)
            self.addAsyncCleanup(runner.cleanup)
            await web.SockSite(runner, listener).start()
            return runner, listener.getsockname()[1]

        async def wait_for_connection(client, connected):
            async with asyncio.timeout(2):
                while client.is_connected != connected:
                    await asyncio.sleep(0.01)

        async def wait_to_retry(_):
            await asyncio.sleep(0.05)

        self.enterContext(patch.object(loop, "getaddrinfo", side_effect=resolve))
        # Retry while a cached address would still be valid.
        retry_clock = SimpleNamespace(**(vars(asyncio) | {"sleep": wait_to_retry}))
        self.enterContext(patch("voicelink.ipc.client.asyncio", retry_clock))

        bot_ready = asyncio.Event()
        bot_ready.set()
        bot = SimpleNamespace(user=SimpleNamespace(id=1), wait_until_ready=bot_ready.wait)
        first_address = "127.0.0.1"
        first, port = await start_web(first_address, 0)
        client = IPCClient(bot, host="vocard-web", port=port, password="local-test")
        self.addAsyncCleanup(client.disconnect)

        await asyncio.wait_for(client.connect(), timeout=0.5)
        await asyncio.wait_for(unavailable.wait(), timeout=2)
        self.assertFalse(client.is_connected)

        target_address = first_address
        self.assertEqual(await asyncio.wait_for(connections.get(), timeout=2), first_address)
        await wait_for_connection(client, True)
        await client.send({"generation": "initial"})
        self.assertEqual(await asyncio.wait_for(messages.get(), timeout=2), {"generation": "initial"})

        await first.cleanup()
        await wait_for_connection(client, False)
        await asyncio.wait_for(client.send({"generation": "offline"}), timeout=0.5)

        target_address = "127.0.0.2"
        await start_web(target_address, port)
        try:
            replacement_address = await asyncio.wait_for(connections.get(), timeout=2)
        except TimeoutError:
            self.fail("IPC did not reconnect after the service address changed")
        self.assertEqual(replacement_address, target_address)
        await wait_for_connection(client, True)
        await client.send({"generation": "replacement"})
        self.assertEqual(await asyncio.wait_for(messages.get(), timeout=2), {"generation": "replacement"})

        await client.disconnect()
        self.assertFalse(client.is_connected)

class IpcWriteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.addCleanup(setattr, Config, "_instance", Config._instance)
        with patch.dict(os.environ, {"VOCARD_GUILD_ID": "123456789012345678"}):
            Config({"client_id": 1})
        self.connections = asyncio.Queue()
        self.messages = asyncio.Queue()
        self.first_websocket = None
        self.write_stalled = asyncio.Event()
        self.close_stalled = asyncio.Event()
        self.never = asyncio.Event()

        async def wait_to_retry(_):
            await asyncio.sleep(0.05)

        retry_clock = SimpleNamespace(**(vars(asyncio) | {"sleep": wait_to_retry}))
        self.enterContext(patch("voicelink.ipc.client.asyncio", retry_clock))
        app = web.Application()
        app.router.add_get("/ws_bot", self.serve_websocket)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, "127.0.0.1", 0).start()

        ready = asyncio.Event()
        ready.set()
        bot = SimpleNamespace(user=SimpleNamespace(id=1), wait_until_ready=ready.wait)
        self.client = IPCClient(bot, host="127.0.0.1", port=runner.addresses[0][1])
        self.addAsyncCleanup(self.client.disconnect)
        await self.client.connect()

    async def serve_websocket(self, request):
        websocket = web.WebSocketResponse()
        await websocket.prepare(request)
        await self.connections.put(websocket)
        async for message in websocket:
            await self.messages.put(message.json())
        return websocket

    async def next_connection(self):
        websocket = await asyncio.wait_for(self.connections.get(), timeout=2)
        async with asyncio.timeout(2):
            while not self.client.is_connected:
                await asyncio.sleep(0.01)
        return websocket

    async def stall_first_write(self, *, stall_close=False):
        first = await self.next_connection()
        self.first_websocket = self.client._websocket
        send_str = ClientWebSocketResponse.send_str
        close = ClientWebSocketResponse.close

        async def stall_write(websocket, *args, **kwargs):
            if websocket is self.first_websocket:
                self.write_stalled.set()
                await self.never.wait()
            await send_str(websocket, *args, **kwargs)

        async def stall_socket_close(websocket, *args, **kwargs):
            if websocket is self.first_websocket:
                self.close_stalled.set()
                try:
                    await self.never.wait()
                finally:
                    await close(websocket, *args, **kwargs)
            else:
                await close(websocket, *args, **kwargs)

        self.enterContext(patch.object(ClientWebSocketResponse, "send_str", stall_write))
        if stall_close:
            self.enterContext(patch.object(ClientWebSocketResponse, "close", stall_socket_close))
        return first

    async def assert_next_message(self, expected):
        self.assertEqual(await asyncio.wait_for(self.messages.get(), timeout=2), expected)

    async def test_stalled_write_and_close_do_not_hold_audio_or_replay_queued_updates(self):
        self.enterContext(patch("voicelink.ipc.client.IPC_WRITE_TIMEOUT", 0.3))
        self.enterContext(patch("voicelink.ipc.client.IPC_CLOSE_TIMEOUT", 0.1))
        await self.stall_first_write(stall_close=True)
        player = SimpleNamespace(guild=SimpleNamespace(id=123456789012345678), _ipc_client=self.client)
        next_lock = asyncio.Lock()

        async def publish_track_update():
            async with next_lock:
                await Player.send_ws(player, {"op": "trackUpdate", "track": "before outage"})

        publish = asyncio.create_task(publish_track_update())
        try:
            await asyncio.wait_for(self.write_stalled.wait(), timeout=1)
            self.assertFalse(next_lock.locked(), "IPC stalled while the audio operation held its queue lock")
        finally:
            publish.cancel()
            await asyncio.gather(publish, return_exceptions=True)

        await self.client.send({"op": "trackUpdate", "track": "obsolete"})
        await asyncio.wait_for(self.close_stalled.wait(), timeout=1)
        self.assertFalse(self.client.is_connected)
        await self.next_connection()

        update = {"op": "trackUpdate", "position": [25]}
        await self.client.send(update)
        update["position"][0] = 50
        await self.client.send({"op": "updatePause"})
        await self.assert_next_message({"op": "trackUpdate", "position": [25]})
        await self.assert_next_message({"op": "updatePause"})

    async def test_outbox_overflow_reconnects_without_waiting_for_the_inflight_write(self):
        self.enterContext(patch("voicelink.ipc.client.MAX_PENDING_WRITES", 2))
        self.enterContext(patch("voicelink.ipc.client.IPC_WRITE_TIMEOUT", 30))
        await self.stall_first_write()
        try:
            await asyncio.wait_for(self.client.send({"number": 0}), timeout=0.2)
        except TimeoutError:
            self.fail("Audio publication waited for the blocked WebSocket")
        await asyncio.wait_for(self.write_stalled.wait(), timeout=1)
        for number in range(1, 4):
            await self.client.send({"number": number})

        self.assertFalse(self.client.is_connected)
        await self.next_connection()
        await self.client.send({"number": 4})
        await self.assert_next_message({"number": 4})

    async def test_server_close_with_an_idle_writer_is_also_bounded(self):
        self.enterContext(patch("voicelink.ipc.client.IPC_CLOSE_TIMEOUT", 0.1))
        first = await self.stall_first_write(stall_close=True)
        closing = asyncio.create_task(first.close())
        try:
            await asyncio.wait_for(self.close_stalled.wait(), timeout=1)
            self.assertFalse(self.client.is_connected)
            await self.next_connection()
            await self.client.send({"op": "trackUpdate"})
            await self.assert_next_message({"op": "trackUpdate"})
        finally:
            closing.cancel()
            await asyncio.gather(closing, return_exceptions=True)

    async def test_writer_failure_lets_the_started_queue_change_finish_without_replaying_commands(self):
        self.enterContext(patch("voicelink.ipc.client.MAX_PENDING_WRITES", 1))
        self.enterContext(patch("voicelink.ipc.client.IPC_WRITE_TIMEOUT", 30))
        self.enterContext(patch("voicelink.ipc.client.IPC_CLOSE_TIMEOUT", 0.1))
        first = await self.stall_first_write(stall_close=True)
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()
        pending = ["song", "next"]
        played = []
        commands = []

        async def change_queue(ipc, _bot, payload):
            commands.append(payload["requestId"])
            track = pending.pop(0)
            started.set()
            await release.wait()
            played.append(track)
            await ipc.send({"op": "trackUpdate", "requestId": payload["requestId"], "track": track})
            finished.set()

        self.enterContext(patch("voicelink.ipc.client.process_methods", change_queue))
        try:
            await first.send_json({"op": "addTracks", "userId": "2", "requestId": 15})
            await asyncio.wait_for(started.wait(), timeout=1)
            await first.send_json({"op": "addTracks", "userId": "2", "requestId": 16})
            await self.client.send({"op": "playerUpdate", "position": 0})
            await asyncio.wait_for(self.write_stalled.wait(), timeout=1)
            await self.client.send({"op": "playerUpdate", "position": 1000})
            await self.client.send({"op": "playerUpdate", "position": 2000})

            await asyncio.wait_for(self.close_stalled.wait(), timeout=1)
            self.assertFalse(self.client.is_connected)
            release.set()
            try:
                await asyncio.wait_for(finished.wait(), timeout=1)
            except TimeoutError:
                self.fail("Writer failure canceled the queue change after selecting its track")
            await self.next_connection()
            await self.client.send({"op": "trackUpdate", "track": played[0]})
            await self.assert_next_message({"op": "trackUpdate", "track": "song"})
            self.assertEqual(pending, ["next"])
            self.assertEqual(played, ["song"])
            self.assertEqual(commands, [15])
        finally:
            release.set()

    async def test_bot_shutdown_still_cancels_the_active_listener(self):
        first = await self.next_connection()
        started = asyncio.Event()
        ended = asyncio.Event()

        async def change_queue(_ipc, _bot, _payload):
            started.set()
            try:
                await self.never.wait()
            finally:
                ended.set()

        self.enterContext(patch("voicelink.ipc.client.process_methods", change_queue))
        await first.send_json({"op": "addTracks", "userId": "2"})
        await asyncio.wait_for(started.wait(), timeout=1)
        await asyncio.wait_for(self.client.disconnect(), timeout=1)
        self.assertTrue(ended.is_set())
        self.assertFalse(self.client.is_connected)

    async def test_unexpected_handler_exception_restarts_ipc_without_logging_payload(self):
        async def fail_handler(_ipc, _bot, payload):
            raise RuntimeError(payload["detail"])

        self.enterContext(patch("voicelink.ipc.client.process_methods", fail_handler))
        first = await self.next_connection()
        try:
            with self.assertLogs("vocard.ipc_client", level="ERROR") as records:
                await first.send_json({"op": "addTracks", "detail": "marker-only-in-request"})
                try:
                    await self.next_connection()
                except TimeoutError:
                    self.fail("An unexpected handler error permanently stopped IPC")
            entry = "\n".join(records.output)
            self.assertIn("IPC_SESSION_FAILED", entry)
            self.assertIn("RuntimeError", entry)
            self.assertNotIn("marker-only-in-request", entry)
            await self.client.send({"op": "trackUpdate"})
            await self.assert_next_message({"op": "trackUpdate"})
        finally:
            task = self.client._task
            if task is not None and task.done():
                await asyncio.gather(task, return_exceptions=True)
                self.client._task = None

    async def test_close_transport_errors_preserve_reconnect_without_logging_cause_text(self):
        websocket = await self.next_connection()
        close = ClientWebSocketResponse.close
        for error_type in (OSError, ClientError):
            with self.subTest(error=error_type.__name__):
                failing_socket = self.client._websocket

                async def fail_close(connection, *args, **kwargs):
                    result = await close(connection, *args, **kwargs)
                    if connection is failing_socket:
                        raise error_type("marker-only-in-close-error")
                    return result

                with patch.object(ClientWebSocketResponse, "close", fail_close):
                    with self.assertLogs("vocard.ipc_client", level="WARNING") as records:
                        await websocket.close()
                        websocket = await self.next_connection()
                entry = "\n".join(records.output)
                self.assertIn("IPC_CLOSE_FAILED", entry)
                self.assertIn(error_type.__name__, entry)
                self.assertNotIn("marker-only-in-close-error", entry)

    async def test_background_spotify_operation_finishes_without_replying_on_replacement_socket(self):
        started = asyncio.Event()
        release = asyncio.Event()
        finished = asyncio.Event()

        async def process(ipc, _bot, payload):
            started.set()
            await release.wait()
            await ipc.send({"op": "updatePlaylist", "requestId": payload["requestId"]})
            finished.set()

        self.enterContext(patch("voicelink.ipc.client.process_methods", process))
        first = await self.next_connection()
        try:
            await first.send_json({"op": "updatePlaylist", "type": "importSpotify", "userId": "2", "requestId": 15})
            await asyncio.wait_for(started.wait(), timeout=2)
            await first.close()
            await self.next_connection()
            release.set()
            await asyncio.wait_for(finished.wait(), timeout=2)
            await self.client.send({"op": "trackUpdate"})
            await self.assert_next_message({"op": "trackUpdate"})
        finally:
            release.set()
