import asyncio
import logging
import shutil
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import WSMsgType

import test_history_storage
from voicelink import Config, IPCClient, MongoDBHandler, Player, Track
from voicelink.ipc.methods import RATELIMIT_COUNTER, process_methods
from voicelink.queue import FairQueue, Queue
from voicelink.spotify_playlist import SpotifyImportError, SpotifyPlaylist
from voicelink.transformer import encode


USER_ID = 123456789012345680
QUERY = "https://open.spotify.com/playlist/" + "a" * 22
REQUEST = {
    "op": "updatePlaylist", "type": "importSpotify", "userId": str(USER_ID),
    "playlistId": "new", "requestId": 15,
}
PREVIEW = {**REQUEST, "type": "previewSpotify", "query": QUERY, "requestId": 14}
QUEUE_REQUEST = {**REQUEST, "op": "addTracks", "playlistId": "queue"}
PLAYLIST = {"name": "Favourite", "type": "playlist", "perms": {"read": [], "write": [], "remove": []}}


def encoded(index):
    identifier = str(index) * 22
    return encode({
        "title": f"Track {index}", "author": "Artist", "length": 30_000, "identifier": identifier,
        "uri": f"https://open.spotify.com/track/{identifier}", "sourceName": "spotify",
        "isStream": False, "position": 0, "artworkUrl": None, "isrc": None,
    })


TRACK_A, TRACK_B = encoded(1), encoded(2)


class SpotifyImportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        original_config = Config._instance
        Config({"playlist_settings": {"max_playlists": 3, "max_tracks_per_playlist": 3}, "default_max_queue": 3})
        self.addCleanup(setattr, Config, "_instance", original_config)
        self.enterContext(patch.dict(RATELIMIT_COUNTER, clear=True))
        self.member = SimpleNamespace(id=USER_ID, bot=False, voice=None)
        self.guild = SimpleNamespace(
            id=Config().guild_id, voice_client=None, me=object(), get_member=Mock(return_value=self.member),
        )
        self.bot = SimpleNamespace(user=SimpleNamespace(id=1), get_guild=Mock(return_value=self.guild))
        self.ipc = SimpleNamespace(send=AsyncMock(), _logger=logging.getLogger("test.spotify"))

    def set_player(self, queue_type=Queue, *, capacity=3, allow_duplicate=True):
        permissions = SimpleNamespace(view_channel=True, connect=True, speak=True)
        channel = SimpleNamespace(guild=self.guild, members=[self.member], permissions_for=Mock(return_value=permissions))
        self.member.voice = SimpleNamespace(channel=channel)
        player = SimpleNamespace(
            queue=queue_type(capacity, allow_duplicate, lambda key: key), channel=channel,
            guild=SimpleNamespace(name="Test", id=self.guild.id), is_playing=True, is_ipc_connected=True,
            send_ws=AsyncMock(), do_next=AsyncMock(), get_msg=lambda key: key,
            _play_lock=asyncio.Lock(),
            _logger=logging.getLogger("test.spotify"),
            _invalidate_recommendations=lambda: None, _cancel_inactive_cleanup_timer=lambda: None,
        )
        player.add_track = MethodType(Player.add_track, player)
        player._validate_time = MethodType(Player._validate_time, player)
        self.guild.voice_client = player
        return player

    async def preview(self, load=None):
        if load is None:
            load = AsyncMock(return_value=SpotifyPlaylist("Road trip", [TRACK_A, TRACK_B], 2))
        with patch("voicelink.ipc.methods.load_spotify_playlist", load, create=True):
            await process_methods(self.ipc, self.bot, PREVIEW)
        self.assertIsNotNone(self.ipc.send.await_args, "the bot should return a preview")
        result = self.ipc.send.await_args.args[0]
        self.assertEqual(result["status"], "spotifyPreview")
        self.assertRegex(result["previewId"], r"^[0-9a-f]{32}$")
        return result

    async def dispatch(self, data, load=None):
        preview = await self.preview(load)
        self.ipc.send.reset_mock()
        await process_methods(self.ipc, self.bot, {**data, "previewId": preview["previewId"]})
        self.assertIsNotNone(self.ipc.send.await_args, "the bot should acknowledge the action")
        return self.ipc.send.await_args.args[0]

    async def test_queue_appends_in_order_and_reports_unavailable_tracks(self):
        player = self.set_player()
        result = await self.dispatch(QUEUE_REQUEST)
        self.assertEqual(result, {
            "op": "updatePlaylist", "userId": str(USER_ID), "requestId": 15, "playlistId": "queue",
            "status": "spotifyImported", "count": 2, "skipped": 2,
        })
        self.assertEqual([track.track_id for track in player.queue.tracks()], [TRACK_A, TRACK_B])

    async def test_queue_capacity_rejects_the_whole_batch_even_for_fair_queue_history(self):
        player = self.set_player(FairQueue, capacity=2)
        player.queue._queue.append(Track(track_id=TRACK_A, info=Track.decode(TRACK_A), requester=self.member))
        player.queue._position = 1
        self.assertEqual(player.queue.count, 0)
        result = await self.dispatch(QUEUE_REQUEST)
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_TOO_LARGE")
        self.assertEqual(player.queue.tracks(), [])

    async def test_confirmation_does_not_add_to_queue_without_voice_permission(self):
        player = self.set_player()
        self.member.voice = None
        result = await self.dispatch(QUEUE_REQUEST)
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_DESTINATION")
        self.assertEqual(result["requestId"], 15)
        self.assertEqual(player.queue.tracks(), [])

    async def test_selection_uses_preview_tracks_and_original_order(self):
        player = self.set_player()
        result = await self.dispatch({**QUEUE_REQUEST, "indices": [1, 0], "tracks": ["from the browser"]})
        self.assertEqual((result["status"], result["count"]), ("spotifyImported", 2))
        self.assertEqual([track.track_id for track in player.queue.tracks()], [TRACK_A, TRACK_B])

    async def test_invalid_selection_never_adds_tracks(self):
        player = self.set_player()
        result = await self.dispatch({**QUEUE_REQUEST, "indices": [0, 0]})
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_INVALID")
        self.assertEqual(player.queue.tracks(), [])

    async def test_queue_applies_player_duplicate_rule_before_capacity_check(self):
        player = self.set_player(capacity=1)
        result = await self.dispatch(
            QUEUE_REQUEST, AsyncMock(return_value=SpotifyPlaylist("Repeated tracks", [TRACK_A, TRACK_A], 0)),
        )
        self.assertEqual((result["status"], result["count"], result["skipped"]), ("spotifyImported", 1, 1))
        self.assertEqual([track.track_id for track in player.queue.tracks()], [TRACK_A])

    async def test_invalid_confirmation_does_not_add_tracks(self):
        player = self.set_player()
        result = await self.dispatch({**QUEUE_REQUEST, "requestId": True})
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_INVALID")
        self.assertNotIn("requestId", result)
        self.assertEqual(player.queue.tracks(), [])

    async def test_consumed_preview_cannot_add_again_with_a_different_request_id(self):
        player = self.set_player()
        preview = await self.preview()
        for request_id in (15, 16):
            await process_methods(
                self.ipc, self.bot, {**QUEUE_REQUEST, "previewId": preview["previewId"], "requestId": request_id},
            )
        self.assertEqual(self.ipc.send.await_args.args[0]["code"], "SPOTIFY_IMPORT_EXPIRED")
        self.assertEqual([track.track_id for track in player.queue.tracks()], [TRACK_A, TRACK_B])

    async def test_preview_is_private_and_expires(self):
        player = self.set_player()
        with patch("voicelink.ipc.methods.monotonic", return_value=100, create=True) as monotonic:
            preview = await self.preview()
            request = {**QUEUE_REQUEST, "previewId": preview["previewId"]}
            await process_methods(self.ipc, self.bot, {**request, "userId": str(USER_ID + 1)})
            self.assertEqual(self.ipc.send.await_args.args[0]["code"], "SPOTIFY_IMPORT_EXPIRED")
            monotonic.return_value = 700
            await process_methods(self.ipc, self.bot, request)
            self.assertEqual(self.ipc.send.await_args.args[0]["code"], "SPOTIFY_IMPORT_EXPIRED")
        self.assertEqual(player.queue.tracks(), [])

    async def test_ipc_spotify_preview_does_not_block_mutual_guilds(self):
        self.guild.name = "Server"
        self.guild.icon = None
        self.guild.banner = None
        self.guild.member_count = 1
        client = IPCClient(self.bot)
        inbox, outbox = asyncio.Queue(), asyncio.Queue()
        client._websocket = SimpleNamespace(receive=inbox.get)
        client.send = outbox.put
        started = asyncio.Event()
        release = asyncio.Event()

        def enqueue(data):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: data))

        async def load(query, *, limit):
            started.set()
            await release.wait()
            return SpotifyPlaylist("Road trip", [TRACK_A, TRACK_B], 0)

        with patch("voicelink.ipc.methods.load_spotify_playlist", load, create=True):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(PREVIEW)
                await asyncio.wait_for(started.wait(), 1)
                enqueue(PREVIEW)
                enqueue({**PREVIEW, "requestId": 16})
                enqueue({"op": "getMutualGuilds", "userId": str(USER_ID)})
                busy = await asyncio.wait_for(outbox.get(), 1)
                self.assertEqual((busy["requestId"], busy["code"]), (16, "SPOTIFY_IMPORT_BUSY"))
                self.assertEqual((await asyncio.wait_for(outbox.get(), 1))["op"], "getMutualGuilds")
                release.set()
                result = await asyncio.wait_for(outbox.get(), 1)
                self.assertEqual((result["status"], result["tracks"]), ("spotifyPreview", [TRACK_A, TRACK_B]))
                enqueue(PREVIEW)
                enqueue({"op": "getMutualGuilds", "userId": str(USER_ID)})
                self.assertEqual((await asyncio.wait_for(outbox.get(), 1))["op"], "getMutualGuilds")
            finally:
                release.set()
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)


@unittest.skipUnless(shutil.which("mongod"), "requires the MongoDB binary included in the bot image")
class SpotifyPlaylistStorageTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(test_history_storage.HistoryStorageTests.setUpClass.__func__)
    asyncSetUp = test_history_storage.HistoryStorageTests.asyncSetUp
    setUp = SpotifyImportTests.setUp
    preview = SpotifyImportTests.preview
    dispatch = SpotifyImportTests.dispatch
    set_player = SpotifyImportTests.set_player

    async def test_daily_run_upgrades_old_spotify_links_and_ignores_other_sources(self):
        from voicelink import spotify_sync
        external = {'type': 'link', 'uri': 'https://example.org/music', 'name': 'Music'}
        await self.users.insert_one({'_id': USER_ID, 'playlist': {
            '201': {'type': 'link', 'name': 'Keep', 'uri': QUERY + '?si=test'},
            '202': external,
        }})
        bot = SimpleNamespace(ipc_client=self.ipc)
        with patch.object(spotify_sync, 'load_spotify_playlist', return_value=SpotifyPlaylist('Remote', [TRACK_A], 0)) as load:
            await spotify_sync.sync_due_playlists(bot)
            await spotify_sync.sync_due_playlists(bot)
        load.assert_awaited_once()
        stored = (await self.users.find_one({'_id': USER_ID}))['playlist']
        self.assertEqual(stored['201']['tracks'], [TRACK_A])
        self.assertEqual(stored['201']['name'], 'Keep')
        self.assertEqual(stored['201']['uri'], QUERY)
        self.assertEqual(stored['202'], external)

    async def test_playlist_fetch_errors_reach_panel_when_member_disappears(self):
        with patch('voicelink.ipc.methods.get_ipc_member', return_value=None):
            await process_methods(self.ipc, self.bot, {
                'op': 'getPlaylist', 'playlistId': '201', 'userId': str(USER_ID),
            })
        reply = self.ipc.send.await_args.args[0]
        self.assertEqual((reply['status'], reply['playlistId']), ('spotifyError', '201'))

    async def test_import_uses_verified_member_and_preview_owner_only(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {}})
        self.member.display_name = "Ola na Discordzie"
        remote = SpotifyPlaylist("Mix", [TRACK_B], 0, "Inne studio", "https://open.spotify.com/user/studio")
        result = await self.dispatch({**REQUEST, "importedByName": "spoof", "spotifyOwnerName": "spoof"},
                                     AsyncMock(return_value=remote))
        data = result["data"]
        self.assertEqual(data["importedByName"], self.member.display_name)
        self.assertEqual(data["spotifyOwnerName"], "Inne studio")
        self.assertEqual(data["spotifyOwnerUrl"], remote.owner_url)

    async def test_new_playlist_saves_order_and_updates_cache(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {"200": {**PLAYLIST, "tracks": []}}, "history": ["keep"]})
        result = await self.dispatch(REQUEST, AsyncMock(return_value=SpotifyPlaylist("  Summer\n& \u202esounds<>", [TRACK_B, TRACK_A], 2)))
        self.assertEqual((result["status"], result["playlistId"], result["count"], result["skipped"]), ("spotifyImported", "201", 2, 2))
        self.assertEqual(result["data"], {
            "name": "Summer & sounds", "tracks": [TRACK_B, TRACK_A], "type": "link", "perms": {"read": []},
            "spotifyId": "a" * 22, "uri": QUERY, "syncedAt": result["data"]["syncedAt"],
        })
        self.assertGreater(result["data"]["syncedAt"], 0)
        cached = await MongoDBHandler.get_user(USER_ID)
        self.assertEqual(cached["playlist"]["201"], result["data"])
        self.assertEqual(cached["history"], ["keep"])
        self.assertEqual(cached, await self.users.find_one({"_id": USER_ID}))

    async def test_compare_and_set_refreshes_cache_without_overwriting_concurrent_edits(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {"200": {**PLAYLIST, "tracks": []}}})
        initial = await MongoDBHandler.get_user(USER_ID)
        await self.users.update_one({"_id": USER_ID}, {"$push": {"playlist.200.tracks": TRACK_B}})
        saved = await MongoDBHandler.compare_and_set_playlist(
            USER_ID, initial["playlist"], "201", {**PLAYLIST, "tracks": [TRACK_A]},
        )
        self.assertFalse(saved)
        self.assertEqual((await MongoDBHandler.get_user(USER_ID))["playlist"]["200"]["tracks"], [TRACK_B])
        self.assertEqual(list((await self.users.find_one({"_id": USER_ID}))["playlist"]), ["200"])

    async def test_save_uses_count_limit_and_never_partially_creates(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {"200": {**PLAYLIST, "tracks": []}}})
        load = AsyncMock(return_value=SpotifyPlaylist("Road trip", [TRACK_A, TRACK_B, TRACK_A, TRACK_B], 0))
        result = await self.dispatch(REQUEST, load)
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_TOO_LARGE")
        self.assertEqual(list((await self.users.find_one({"_id": USER_ID}))["playlist"]), ["200"])

    async def test_new_playlist_obeys_playlist_count_limit(self):
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {str(num): {**PLAYLIST, "tracks": []} for num in range(200, 203)},
        })
        result = await self.dispatch(REQUEST)
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_MAX_PLAYLISTS")

    async def test_existing_playlist_cannot_be_an_import_destination(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {"200": {**PLAYLIST, "tracks": []}}})
        result = await self.dispatch({**REQUEST, "playlistId": "200"})
        self.assertEqual(result["code"], "SPOTIFY_IMPORT_DESTINATION")
        self.assertEqual((await self.users.find_one({"_id": USER_ID}))["playlist"]["200"]["tracks"], [])

    async def test_linked_spotify_playlist_remains_read_only_and_loads_on_demand(self):
        result = await self.dispatch(REQUEST)
        stored_id = result["playlistId"]
        details = {"userId": str(USER_ID), "playlistId": stored_id}
        for change in (
            {"type": "addTrack", "trackId": TRACK_A},
            {"type": "removeTrack", "trackId": TRACK_A, "trackPosition": 0},
        ):
            await process_methods(self.ipc, self.bot, {**details, "op": "updatePlaylist", **change})
            self.assertEqual(self.ipc.send.await_args.args[0]["op"], "errorMsg")
        await process_methods(self.ipc, self.bot, {**details, "op": "initUser"})
        catalogue = self.ipc.send.await_args.args[0]["data"]["playlist"]
        self.assertNotIn("tracks", catalogue[stored_id])
        self.assertEqual(catalogue[stored_id]["spotifyId"], "a" * 22)
        await process_methods(self.ipc, self.bot, {**details, "op": "getPlaylist"})
        self.assertEqual(self.ipc.send.await_args.args[0]["tracks"], [TRACK_A, TRACK_B])
        await process_methods(self.ipc, self.bot, {**details, "op": "updatePlaylist", "type": "removePlaylist"})
        self.assertNotIn(stored_id, (await self.users.find_one({"_id": USER_ID}))["playlist"])

    async def test_manual_online_create_uses_spotify_and_preserves_a_custom_name(self):
        manual = {
            "op": "updatePlaylist", "type": "createPlaylist", "userId": str(USER_ID),
            "playlistName": "My favourites", "playlistUrl": QUERY,
        }
        with patch("voicelink.ipc.methods.load_spotify_playlist", new=AsyncMock(return_value=SpotifyPlaylist("Spotify title", [TRACK_A], 0))):
            await process_methods(self.ipc, self.bot, manual)
        result = self.ipc.send.await_args.args[0]
        self.assertEqual((result["status"], result["data"]["name"]), ("created", "My favourites"))
        self.assertEqual(result["data"]["tracks"], [TRACK_A])
        self.assertEqual(result["data"]["spotifyId"], "a" * 22)

    async def test_link_does_not_take_the_favourites_slot_when_it_was_removed(self):
        await self.users.insert_one({"_id": USER_ID, "playlist": {}})
        result = await self.dispatch(REQUEST)
        self.assertEqual(result["playlistId"], "201")

    async def test_legacy_online_link_reads_spotify_and_returns_a_safe_error(self):
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {"200": {"type": "link", "name": "Online", "uri": QUERY}},
        })
        request = {"op": "getPlaylist", "userId": str(USER_ID), "playlistId": "200"}
        loader = AsyncMock(side_effect=(SpotifyPlaylist("Spotify title", [TRACK_B], 0, "DJ"), SpotifyImportError("RATE_LIMIT")))
        with patch("voicelink.ipc.methods.load_spotify_playlist", loader):
            await process_methods(self.ipc, self.bot, request)
            self.assertEqual(self.ipc.send.await_args.args[0]["tracks"], [TRACK_B])
            self.assertEqual(self.ipc.send.await_args.args[0]["spotifyOwnerName"], "DJ")
            await process_methods(self.ipc, self.bot, request)
            result = self.ipc.send.await_args.args[0]
        self.assertEqual((result["status"], result["code"]), ("spotifyError", "SPOTIFY_IMPORT_RATE_LIMIT"))
        self.assertRegex(result["reference"], r"^[0-9a-f]{32}$")

    async def test_legacy_online_link_rejects_selection_from_a_changed_remote_order(self):
        player = self.set_player()
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {"200": {"type": "link", "name": "Online", "uri": QUERY}},
        })
        loader = AsyncMock(side_effect=(SpotifyPlaylist("Spotify title", [TRACK_B, TRACK_A], 0),
                                         SpotifyPlaylist("Spotify title", [TRACK_A, TRACK_B], 0)))
        with patch("voicelink.ipc.methods.load_spotify_playlist", loader):
            await process_methods(self.ipc, self.bot, {"op": "getPlaylist", "userId": str(USER_ID), "playlistId": "200"})
            version = self.ipc.send.await_args.args[0].get("tracksVersion")
            self.assertIsNotNone(version)
            await process_methods(self.ipc, self.bot, {
                **QUEUE_REQUEST, "type": "queuePlaylist", "playlistId": "200", "indices": [1], "tracksVersion": version,
            })
        self.assertEqual(self.ipc.send.await_args.args[0]["code"], "SPOTIFY_IMPORT_CHANGED")
        self.assertEqual(player.queue.tracks(), [])

    async def test_queue_playlist_rejects_stale_track_selection(self):
        player = self.set_player()
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {"200": {
                "type": "link", "name": "Online", "uri": QUERY,
                "tracks": [TRACK_A, TRACK_B], "syncedAt": 100,
            }},
        })
        request = {
            **QUEUE_REQUEST, "type": "queuePlaylist", "playlistId": "200", "indices": [1], "syncedAt": 99,
        }
        await process_methods(self.ipc, self.bot, request)
        self.assertEqual(self.ipc.send.await_args.args[0]["code"], "SPOTIFY_IMPORT_CHANGED")
        self.assertEqual(player.queue.tracks(), [])
        await process_methods(self.ipc, self.bot, {**request, "syncedAt": 100, "requestId": 16})
        self.assertEqual(self.ipc.send.await_args.args[0]["status"], "spotifyImported")
        self.assertEqual([track.track_id for track in player.queue.tracks()], [TRACK_B])

    async def test_manual_refresh_returns_the_new_snapshot_without_changing_user_name(self):
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {"200": {"type": "link", "name": "Custom", "uri": QUERY}},
        })
        request = {**REQUEST, "type": "syncSpotify", "playlistId": "200"}
        with patch("voicelink.spotify_sync.load_spotify_playlist", new=AsyncMock(return_value=SpotifyPlaylist("Spotify title", [TRACK_A], 2))):
            await process_methods(self.ipc, self.bot, request)
        result = self.ipc.send.await_args.args[0]
        self.assertEqual((result["status"], result["data"]["name"], result["skipped"]), ("spotifyImported", "Custom", 2))
        self.assertEqual((await MongoDBHandler.get_user(USER_ID))["playlist"]["200"], result["data"])
