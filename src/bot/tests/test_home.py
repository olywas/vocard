import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

from aiohttp import WSMessage, WSMsgType
from bson.int64 import Int64
from discord import NotFound

from voicelink import Config, IPCClient, MongoDBHandler, NodePool, Track
from voicelink.exceptions import TrackLoadError
from voicelink.ipc.methods import (
    IPC_CAPACITY, RATELIMIT_COUNTER, RECOMMENDATION_RATELIMIT_COUNTER, _panel_retry_after_ms, process_methods,
)
from voicelink.transformer import encode


USER = "123456789012345680"
TRACK_ID = encode({
    "title": "Music", "author": "Artist", "length": 30000,
    "identifier": "nHwZf2NBE10", "uri": "https://www.youtube.com/watch?v=nHwZf2NBE10",
    "sourceName": "youtube", "isStream": False, "position": 0,
    "artworkUrl": None, "isrc": None,
})
RECOMMENDATION = {
    "op": "getRecommendation", "userId": USER, "callback": "main-page",
    "requestId": 7, "trackId": TRACK_ID,
}
CHART = {"op": "getTracks", "callback": "poland-top-tracks", "userId": USER, "requestId": 8}
PROFILE = {"op": "initUser", "userId": USER, "requestId": 9}


class HomeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.member = SimpleNamespace(id=int(USER), bot=False, voice=None)
        self.guild = SimpleNamespace(
            id=Config().guild_id, voice_client=None, get_member=Mock(return_value=self.member), fetch_member=AsyncMock(),
        )
        self.bot = SimpleNamespace(
            user=SimpleNamespace(id=1, display_name="Bot", display_avatar=SimpleNamespace(url="avatar")),
            get_guild=Mock(return_value=self.guild), fetch_guild=AsyncMock(), get_user=Mock(return_value=None),
            fetch_user=AsyncMock(),
        )
        self.ipc = SimpleNamespace(send=AsyncMock(), _logger=Mock())
        self.enterContext(patch.dict(RATELIMIT_COUNTER, clear=True))
        self.enterContext(patch.dict(RECOMMENDATION_RATELIMIT_COUNTER, clear=True))

    async def dispatch(self, data):
        self.ipc.send.reset_mock()
        await process_methods(self.ipc, self.bot, data)
        self.ipc.send.assert_awaited_once()
        return self.ipc.send.await_args.args[0]

    def assert_response_error(self, response, data, code):
        self.assertEqual(response["op"], data["op"])
        self.assertEqual(response["userId"], USER)
        self.assertEqual(response.get("requestId"), data.get("requestId"))
        if "callback" in data:
            self.assertEqual(response["callback"], data["callback"])
            self.assertEqual(response["tracks"], [])
        self.assertNotIn("data", response)
        self.assertIn("error", response)
        self.assertEqual(response["error"]["code"], code)
        return response["error"]["reference"]

    async def test_unavailable_audio_node_replies_to_the_requested_region(self):
        with patch.dict(NodePool._nodes, clear=True):
            response = await self.dispatch(RECOMMENDATION)
        incident = self.assert_response_error(response, RECOMMENDATION, "IPC_RECOMMENDATION_NODE_UNAVAILABLE")
        self.assertEqual(UUID(hex=incident).version, 4)
        self.assertIn(incident, str(self.ipc._logger.mock_calls))

    async def test_route_responds_without_echoing_a_source_exception(self):
        get_tracks = AsyncMock(side_effect=TrackLoadError("raw service details"))
        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=get_tracks)
        with patch.object(NodePool, "get_node", return_value=node):
            response = await self.dispatch(RECOMMENDATION)
        self.assert_response_error(response, RECOMMENDATION, "IPC_RECOMMENDATION_FAILED")
        self.assertNotIn("raw service details", str(response))
        self.assertNotIn("raw service details", str(self.ipc._logger.mock_calls))

    async def test_route_keeps_track_page_and_main_page_correlations(self):
        get_tracks = AsyncMock(return_value=[Track(track_id=TRACK_ID, info=Track.decode(TRACK_ID), requester=self.member)])
        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=get_tracks)
        with patch.object(NodePool, "get_node", return_value=node):
            result = await self.dispatch(RECOMMENDATION)
            self.assertEqual(result, {
                "op": "getRecommendation", "userId": USER, "callback": "main-page",
                "requestId": 7, "tracks": [TRACK_ID],
            })
            get_tracks.return_value = None
            old_page = {key: value for key, value in RECOMMENDATION.items() if key != "requestId"}
            old_page["callback"] = "track-page-3"
            self.assertEqual(await self.dispatch(old_page), {
                "op": "getRecommendation", "userId": USER, "callback": "track-page-3", "tracks": [],
            })

    async def test_youtube_music_alias_uses_the_youtube_mix(self):
        track = encode({**Track.decode(TRACK_ID), "sourceName": "youtube_music"})
        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=AsyncMock(return_value=[]))
        with patch.object(NodePool, "get_node", return_value=node):
            response = await self.dispatch({**RECOMMENDATION, "trackId": track})
        self.assertNotIn("error", response)
        node.get_tracks.assert_awaited_once_with(
            query="https://www.youtube.com/watch?v=nHwZf2NBE10&list=RDnHwZf2NBE10", requester=self.bot.user,
        )

    async def test_invalid_track_does_not_reach_the_audio_service(self):
        payload = {**RECOMMENDATION, "trackId": "not a track"}
        with patch.object(NodePool, "get_node") as get_node:
            response = await self.dispatch(payload)
        self.assert_response_error(response, payload, "IPC_RECOMMENDATION_TRACK_INVALID")
        get_node.assert_not_called()

    async def test_callback_for_another_operation_is_rejected_without_echoing_it(self):
        payload = {**RECOMMENDATION, "callback": "poland-top-tracks"}
        with patch.object(NodePool, "get_node") as get_node:
            response = await self.dispatch(payload)
        self.assertNotIn("callback", response)
        self.assertEqual(response["requestId"], 7)
        self.assertEqual(response["error"]["code"], "IPC_REQUEST_INVALID")
        get_node.assert_not_called()

    async def test_unavailable_member_cannot_read_history_or_recommendations(self):
        self.guild.get_member.return_value = None
        self.guild.fetch_member.return_value = None
        with patch.object(MongoDBHandler, "get_user", new_callable=AsyncMock) as get_user, patch.object(NodePool, "get_node") as get_node:
            for payload in (PROFILE, RECOMMENDATION, CHART):
                with self.subTest(op=payload["op"]):
                    result = await self.dispatch(payload)
                    self.assert_response_error(result, payload, "IPC_MEMBER_UNAVAILABLE")
        get_user.assert_not_awaited()
        get_node.assert_not_called()

    async def test_limits_keep_the_waiting_region_and_request_id(self):
        for payload in (PROFILE, CHART):
            with self.subTest(op=payload["op"]):
                with patch.dict(RATELIMIT_COUNTER, {int(USER): (asyncio.get_running_loop().time(), 0)}):
                    result = await self.dispatch(payload)
                self.assert_response_error(result, payload, "IPC_REQUEST_RATE_LIMITED")

    async def test_recommendations_load_when_the_general_panel_credits_are_exhausted(self):
        track = Track(track_id=TRACK_ID, info=Track.decode(TRACK_ID), requester=self.member)
        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=AsyncMock(return_value=[track]))
        with (
            patch("voicelink.ipc.methods.monotonic", return_value=2.0),
            patch.dict(RATELIMIT_COUNTER, {int(USER): (2.0, 0)}),
            patch.object(NodePool, "get_node", return_value=node),
        ):
            result = await self.dispatch(RECOMMENDATION)
        self.assertEqual(result["tracks"], [TRACK_ID])
        self.assertNotIn("error", result)

    async def test_recommendation_limit_protects_the_player_and_recovers_for_each_listener(self):
        channel = object()
        self.member.voice = SimpleNamespace(channel=channel)
        player = SimpleNamespace(channel=channel, is_privileged=lambda member: True, set_pause=AsyncMock())
        self.guild.voice_client = player
        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=AsyncMock(return_value=[]))
        next_page = {**RECOMMENDATION, "callback": "track-page-1", "requestId": 101}
        with (
            patch("voicelink.ipc.methods.monotonic", return_value=2.0) as clock,
            patch.object(NodePool, "get_node", return_value=node),
        ):
            # Preserve the full burst that a listener could spend on mixes in 1.1.10.
            for attempt in range(1, 101):
                result = await self.dispatch({**RECOMMENDATION, "requestId": attempt})
                self.assertNotIn("error", result)
            limited = await self.dispatch(next_page)
            self.assert_response_error(limited, next_page, "IPC_REQUEST_RATE_LIMITED")
            self.assertEqual(limited["error"].get("retryAfterMs"), 1000)

            self.ipc.send.reset_mock()
            await process_methods(self.ipc, self.bot, {"op": "updatePause", "userId": USER})
            self.ipc.send.assert_not_awaited()
            player.set_pause.assert_awaited_once_with(True, self.member)

            other = int(USER) + 1
            self.guild.get_member.return_value = SimpleNamespace(id=other, bot=False, voice=None)
            result = await self.dispatch({**RECOMMENDATION, "userId": str(other)})
            self.assertEqual(result["userId"], str(other))
            self.assertNotIn("error", result)
            self.guild.get_member.return_value = self.member

            clock.return_value = 2.75
            limited = await self.dispatch(next_page)
            self.assert_response_error(limited, next_page, "IPC_REQUEST_RATE_LIMITED")
            self.assertEqual(limited["error"].get("retryAfterMs"), 250)
            clock.return_value = 3.0
            self.assertNotIn("error", await self.dispatch(next_page))

    async def test_profile_rate_limit_returns_the_time_until_the_next_request(self):
        with (
            patch("voicelink.ipc.methods.monotonic", return_value=2.25) as clock,
            patch.dict(RATELIMIT_COUNTER, {int(USER): (2.0, 0)}),
            patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value={})),
        ):
            limited = await self.dispatch(PROFILE)
            self.assert_response_error(limited, PROFILE, "IPC_REQUEST_RATE_LIMITED")
            self.assertEqual(limited["error"].get("retryAfterMs"), 150)
            clock.return_value = 2.5
            self.assertIn("data", await self.dispatch(PROFILE))

    def test_limit_is_individual_and_recovers_while_busy(self):
        user = int(USER)
        self.assertEqual(IPC_CAPACITY, 500)
        for _ in range(100):
            self.assertEqual(_panel_retry_after_ms(user, 5, now=2.0), 0)
        self.assertEqual(_panel_retry_after_ms(user, 5, now=2.0), 1000)
        self.assertEqual(_panel_retry_after_ms(user + 1, 5, now=2.0), 0)
        self.assertEqual(_panel_retry_after_ms(user, 0, now=2.0), 0)
        self.assertEqual(_panel_retry_after_ms(user, 5, now=2.75), 250)
        self.assertEqual(_panel_retry_after_ms(user, 5, now=3.0), 0)
        self.assertEqual(_panel_retry_after_ms(user, 1, now=3.0), 200)
        self.assertEqual(_panel_retry_after_ms(user, 1, now=3.25), 0)
        self.assertEqual(_panel_retry_after_ms(user, 5, now=303), 0)
        self.assertNotIn(user + 1, RATELIMIT_COUNTER)

    async def test_rate_limit_reports_the_panel_source_not_spotify(self):
        base = {'userId': USER, 'requestId': 89}
        with patch.dict(RATELIMIT_COUNTER, {int(USER): (asyncio.get_running_loop().time(), 0)}):
            search = await self.dispatch({**base, 'op': 'getTracks', 'callback': 'search-result-tracks', 'source': 'all'})
            self.assertEqual(search['errors'], {'query': 'IPC_REQUEST_RATE_LIMITED'})
            self.assertEqual(search['callback'], 'search-result-tracks')
            self.assertEqual(search['requestId'], 89)
            self.assertEqual(UUID(hex=search['errorIds']['query']).version, 4)
            preview = await self.dispatch({**base, 'op': 'updatePlaylist', 'type': 'previewSpotify'})
            self.assertEqual(preview['code'], 'IPC_REQUEST_RATE_LIMITED')
            control = await self.dispatch({**base, 'op': 'updateVolume'})
            self.assertEqual(control['op'], 'rateLimited')
            self.assertEqual(control['code'], 'IPC_REQUEST_RATE_LIMITED')
            self.assertEqual(UUID(hex=control['reference']).version, 4)

    async def test_profile_delivers_history_if_an_inbox_sender_no_longer_exists(self):
        record = {
            "history": [TRACK_ID, "not a track", None], "playlist": {"200": {"name": "Favourite"}},
            "inbox": [{"sender": 123456789012345681, "type": "invite"}],
        }
        self.bot.fetch_user.side_effect = NotFound(SimpleNamespace(status=404, reason="not found"), "unknown sender")
        with patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value=record)):
            result = await self.dispatch(PROFILE)
        self.assertEqual(result["requestId"], 9)
        self.assertEqual(result["data"]["history"], [TRACK_ID])
        self.assertEqual(result["data"]["playlist"], record["playlist"])
        self.assertEqual(result["data"]["inbox"], [])
        self.assertEqual(len(record["history"]), 3)
        self.assertEqual(len(record["inbox"]), 1)

    async def test_legacy_profile_without_history_delivers_an_empty_list(self):
        with patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value={"playlist": {}})):
            result = await self.dispatch(PROFILE)
        self.assertEqual(result["data"], {"history": [], "playlist": {}, "inbox": []})

    async def test_slow_lookup_does_not_restore_removed_invitations_or_outdated_playlists(self):
        sender_id = 123456789012345681
        old = {"inbox": [{"sender": sender_id}], "playlist": {"old": {}}}
        new = {"inbox": [], "playlist": {"new": {}}, "history": [TRACK_ID]}
        self.bot.fetch_user.return_value = SimpleNamespace(
            id=sender_id, display_name="Sender", display_avatar=SimpleNamespace(url="avatar"),
        )
        with patch.object(MongoDBHandler, "get_user", new=AsyncMock(side_effect=[old, new])):
            result = await self.dispatch(PROFILE)
        self.assertEqual(result["data"], new)

    async def test_profile_keeps_invitations_with_a_bson_sender_id(self):
        sender_id = Int64(123456789012345681)
        record = {"history": [TRACK_ID], "inbox": [{"sender": sender_id, "type": "invite"}]}
        self.bot.fetch_user.return_value = SimpleNamespace(
            id=int(sender_id), display_name="Sender", display_avatar=SimpleNamespace(url="avatar"),
        )
        with patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value=record)):
            result = await self.dispatch(PROFILE)
        self.assertEqual(result["data"]["inbox"], [{
            "sender": {"id": "123456789012345681", "name": "Sender", "avatarUrl": "avatar"}, "type": "invite",
        }])

    async def test_slow_profile_or_recommendation_is_cancelled_with_matching_error(self):
        stopped = asyncio.Event()

        async def hold(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=hold)
        for payload in (PROFILE, RECOMMENDATION):
            with self.subTest(op=payload["op"]):
                stopped.clear()
                with (
                    patch("voicelink.ipc.methods.HOME_OPERATION_TIMEOUT", 0.02, create=True),
                    patch.object(MongoDBHandler, "get_user", new=hold),
                    patch.object(NodePool, "get_node", return_value=node),
                ):
                    result = await asyncio.wait_for(self.dispatch(payload), 0.7)
                self.assert_response_error(result, payload, "IPC_REQUEST_TIMEOUT")
                self.assertTrue(stopped.is_set())

    async def test_reconnect_replaces_unfinished_profile_for_the_same_listener(self):
        started = asyncio.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        client = IPCClient(self.bot)
        client.send = outgoing.put
        client._websocket = SimpleNamespace(receive=incoming.get)

        async def profile(*args):
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return {"history": [], "legacy_private": "hidden"}

        with patch.object(MongoDBHandler, "get_user", new=profile):
            listener = asyncio.create_task(client._listen())
            try:
                for marker in ("a", "b"):
                    msg = {**PROFILE, "requestId": "boot_" + marker * 32}
                    incoming.put_nowait(WSMessage(WSMsgType.TEXT, json.dumps(msg), None))
                    await asyncio.wait_for(started.wait(), 0.7)
                result = await asyncio.wait_for(outgoing.get(), 0.7)
                self.assertEqual(result["requestId"], msg["requestId"])
                self.assertEqual(result["data"], {"history": [], "playlist": {}, "inbox": []})
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    async def test_new_tab_cancels_the_previous_tabs_pending_recommendations(self):
        started = asyncio.Event()
        stopped = asyncio.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        client = IPCClient(self.bot)
        client.send = outgoing.put
        client._websocket = SimpleNamespace(receive=incoming.get)

        async def slow_lookup(**kwargs):
            if started.is_set():
                return []
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        def enqueue(payload):
            incoming.put_nowait(WSMessage(WSMsgType.TEXT, json.dumps(payload), None))

        with (
            patch.object(NodePool, "get_node", return_value=SimpleNamespace(_available=True, bot=self.bot, get_tracks=slow_lookup)),
            patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value={})),
        ):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(RECOMMENDATION)
                await asyncio.wait_for(started.wait(), 0.7)
                enqueue({**PROFILE, "requestId": "boot_" + "a" * 32})
                self.assertIn("data", await asyncio.wait_for(outgoing.get(), 0.7))
                enqueue(RECOMMENDATION)
                response = await asyncio.wait_for(outgoing.get(), 0.7)
                self.assertNotIn("error", response)
                self.assertTrue(stopped.is_set())
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    async def test_slow_read_gives_control_its_own_turn_and_reports_a_busy_request(self):
        started = asyncio.Event()
        stopped = asyncio.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()
        client = IPCClient(self.bot)
        client.send = outgoing.put
        client._websocket = SimpleNamespace(receive=incoming.get)

        async def slow_lookup(**kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        def enqueue(payload):
            incoming.put_nowait(WSMessage(WSMsgType.TEXT, json.dumps(payload), None))

        with patch.object(NodePool, "get_node", return_value=SimpleNamespace(_available=True, bot=self.bot, get_tracks=slow_lookup)):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(RECOMMENDATION)
                await asyncio.wait_for(started.wait(), 0.7)
                enqueue({"op": "initBot", "userId": USER})
                first = await asyncio.wait_for(outgoing.get(), 0.7)
                self.assertEqual(first["op"], "initBot")
                retry = {**RECOMMENDATION, "requestId": 10}
                enqueue(retry)
                result = await asyncio.wait_for(outgoing.get(), 0.7)
                self.assert_response_error(result, retry, "IPC_REQUEST_BUSY")
                started.clear()
                enqueue({**RECOMMENDATION, "callback": "track-page-1", "requestId": 11})
                await asyncio.wait_for(started.wait(), 0.7)
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
        self.assertTrue(stopped.is_set())
