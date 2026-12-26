import asyncio
import json
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import audio_report
from voicelink import Config, NodePool, Player, Track
from voicelink.audio_sources import remember_radio_track, validate_track_source
from voicelink.ipc.methods import initPlayer
from voicelink.radio import STATIONS, station_track


class RadioDisplayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.member = SimpleNamespace(id=1, name="DJ", bot=True, display_avatar=SimpleNamespace(url=""),
                                      guild_permissions=SimpleNamespace(manage_guild=True))
        self.guild = SimpleNamespace(id=2, name="Test", me=SimpleNamespace(voice=True), change_voice_state=AsyncMock())
        channel = SimpleNamespace(guild=self.guild, name="Studio", members=[self.member])
        self.ipc = SimpleNamespace(_is_connected=True, send=AsyncMock())
        bot = SimpleNamespace(user=SimpleNamespace(id=3), ipc_client=self.ipc, dispatch=lambda *_: None)
        node = SimpleNamespace(_session_id="fake", _logger=logging.getLogger("vocard.test"),
                               _available=True, yt_ratelimit=None, send=AsyncMock(return_value={}))
        with patch.object(NodePool, "get_node", return_value=node):
            self.player = Player(bot, channel, SimpleNamespace(author=self.member), {"controller": False})
        self.player._is_connected = self.player._ipc_connection = True
        self.player.cleanup = lambda: None
        self.enterContext(patch.object(Config(), "radio_urls", {row["url"] for row in STATIONS.values()}))
        self.addAsyncCleanup(self.player.disconnect)

    def start(self, key="rmf-fm", playback="stream1"):
        station = STATIONS[key]
        encoded = station_track(station)
        track = Track(track_id=encoded, requester=self.member, info={
            "sourceName": "http", "isStream": True, "identifier": station["url"],
            "uri": station["url"], "title": station["name"], "length": (1 << 63) - 1
        })
        self.player._set_playback(track, playback, 0, 0)
        return track

    async def next_event(self):
        async with asyncio.timeout(1):
            while not self.ipc.send.await_count:
                await asyncio.sleep(.0001)
        payload = self.ipc.send.await_args.args[0]
        self.ipc.send.reset_mock()
        return payload

    async def test_one_worker_per_broadcast_and_reconnect_snapshot(self):
        before = await initPlayer(self.player, self.member, {"userId": "1"})
        self.assertIsNone(before["radioNow"])
        self.assertEqual(before["radioRecent"], [])
        song = {"artist": "Mela", "title": "Głos"}
        with patch("voicelink.radio_display.now_playing", AsyncMock(return_value=song)) as lookup:
            track = self.start()
            event = await self.next_event()
            self.assertEqual((event["op"], event["guildId"], event["playbackId"]), ("radioMetadata", "2", "stream1"))
            expected = dict(song, stationId="rmf-fm", station="RMF FM")
            self.assertEqual(event["radioNow"], expected)
            self.assertEqual(event["radioRecent"], [expected])
            self.assertNotIn("https:", str(event))
            await self.player._send_track_update()
            self.assertEqual((await self.next_event())["radioNow"], expected)
            for user in ("1", "2"):
                state = await initPlayer(self.player, self.member, {"userId": user})
                self.assertEqual(state["radioNow"], expected)
            self.assertEqual(lookup.await_count, 1)
            self.assertEqual(track.title, "RMF FM")
            self.assertEqual(track.track_id, station_track(STATIONS["rmf-fm"]))

    async def test_station_change_disregards_late_response_and_close(self):
        active = asyncio.Event()
        cancelled = asyncio.Event()
        async def late(session, station):
            if station["id"] == "rmf-fm":
                active.set()
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    cancelled.set()
                    return {"artist": "Old", "title": "Old"}
            return {"artist": "New", "title": "New"}

        with patch("voicelink.radio_display.now_playing", late):
            self.start()
            await asyncio.wait_for(active.wait(), 1)
            self.start("radio-zet", "stream2")
            await asyncio.wait_for(cancelled.wait(), 1)
            event = await self.next_event()
            self.assertEqual(event["radioNow"]["artist"], "New")
            self.assertEqual(event["playbackId"], "stream2")
            self.assertNotIn("Old", str(event))
            await self.player._stop_locked("skip")
            stopped = await self.next_event()
            self.assertEqual(stopped["op"], "radioMetadata")
            self.assertEqual(stopped["playbackId"], "stream2")
            self.assertIsNone(stopped["radioNow"])
            self.assertEqual(stopped["radioRecent"], event["radioRecent"])
            self.assertIsNone(self.player._radio_display.task)

    async def test_redirected_station_uses_approved_url_and_keeps_queue_id(self):
        target = "https://redirect.example/temporary"
        track = Track(track_id="different-encoded-id", requester=self.member, info={
            "sourceName": "http", "isStream": True, "identifier": target, "uri": target,
            "title": "Stream", "length": (1 << 63) - 1
        })
        station = STATIONS["rmf-fm"]
        remember_radio_track(station["url"], track.info, track.track_id)
        track._radio_approval = validate_track_source(track.info, track.track_id)
        with patch("voicelink.radio_display.now_playing", AsyncMock(return_value={"artist": "X", "title": "Y"})) as lookup:
            self.player._set_playback(track, "replay", 0, 0)
            await self.player._send_track_update()
            snapshot = await self.next_event()
            self.assertEqual(snapshot["radioStationId"], station["id"])
            self.assertEqual(snapshot["trackId"], track.track_id)
            event = await self.next_event()
            self.assertEqual(event["radioNow"]["stationId"], station["id"])
            self.assertNotIn(target, str(event))
            self.assertIs(lookup.await_args.args[1], station)

    async def test_station_without_current_song_publishes_end_and_keeps_history(self):
        song = {"artist": "Mela", "title": "Głos"}
        with patch("voicelink.radio_display.now_playing", AsyncMock(side_effect=[song, None])):
            self.start()
            previous = await self.next_event()
            self.start("radio-zet", "stream2")
            active = await self.next_event()
            self.assertEqual(active["radioStationId"], "radio-zet")
            self.assertIsNone(active["radioNow"])
            self.assertIsNone(active["radioError"])
            self.assertEqual(active["radioRecent"], previous["radioRecent"])

            await self.player._stop_locked("skip")

            self.ipc.send.assert_awaited_once_with({
                "op": "radioMetadata", "guildId": "2", "playbackId": "stream2", "radioStationId": None,
                "radioNow": None, "radioRecent": previous["radioRecent"], "radioError": None,
            })
            self.assertIsNone(self.player._radio_display.task)

    async def test_repeat_moves_entry_to_front_without_duplicates(self):
        with patch("voicelink.radio_display.now_playing", AsyncMock()) as lookup:
            for index, title in enumerate(("A", "B", "A")):
                lookup.return_value = {"artist": "X", "title": title}
                self.start(playback=str(index))
                event = await self.next_event()
            self.assertEqual([x["title"] for x in event["radioRecent"]], ["A", "B"])

    async def test_paused_channel_move_keeps_only_the_current_song(self):
        with patch("voicelink.radio_display.now_playing", AsyncMock()) as lookup:
            for title in ("Old", "Current"):
                lookup.return_value = {"artist": "X", "title": title}
                self.start(playback=title)
                await self.next_event()
            await self.player.set_pause(True)
            self.player._voice_state["channelId"] = "10"
            self.guild.get_channel = lambda _: SimpleNamespace(guild=self.guild, name="New", members=[self.member])
            await self.player.on_voice_state_update({"channel_id": "11", "session_id": "session"})
            state = await initPlayer(self.player, self.member, {"userId": "1"})
            self.assertEqual(state["radioNow"]["title"], "Current")
            self.assertEqual(state["radioRecent"], [state["radioNow"]])
            self.assertIsNone(self.player._radio_display.task)

    async def test_custom_stream_is_identified_without_fetching_metadata(self):
        from voicelink.radio import station_for_url

        url = "https://audio.broadcaster.org/live"
        with patch.object(Config(), "radio_urls", {url}):
            station = station_for_url(url)
            encoded = station_track(station)
            track = Track(track_id=encoded, info=Track.decode(encoded), requester=self.member)
            self.player._set_playback(track, "custom", 0, 0)
            await self.player._send_track_update()
            event = await self.next_event()
            self.assertEqual(event["radioStationId"], station["id"])
            self.assertEqual(event["trackId"], encoded)
            self.assertIsNone(self.player._radio_display.task)

    async def test_unapproved_or_non_radio_tracks_never_probe(self):
        with patch.object(Config(), "radio_urls", set()):
            self.start()
        self.assertIsNone(self.player._radio_display.task)
        track = Track(track_id="example", requester=self.member, info={
            "sourceName": "youtube", "identifier": "example", "title": "Music", "length": 9_000
        })
        self.player._set_playback(track, "song", 0, 0)
        self.assertIsNone(self.player._radio_display.task)

    async def test_poll_clears_stale_song_recovers_and_limits_history(self):
        samples = asyncio.Queue()
        async def poll(*args):
            value = await samples.get()
            if isinstance(value, Exception):
                raise value
            return value

        song = {"artist": "Mela", "title": "Głos"}
        with patch("voicelink.radio_display.now_playing", poll), patch("voicelink.radio_display.INTERVAL", .015):
            self.start()
            samples.put_nowait(song)
            self.assertEqual((await self.next_event())["radioNow"], song | {"station": "RMF FM", "stationId": "rmf-fm"})
            samples.put_nowait(song)
            samples.put_nowait(None)
            empty = await self.next_event()
            self.assertIsNone(empty["radioNow"])
            self.assertEqual(len(empty["radioRecent"]), 1)
            with self.assertLogs("vocard", "WARNING") as logs:
                samples.put_nowait(TimeoutError("do not log this"))
                failure = await self.next_event()
            row = json.loads(audio_report._event_line(logs.records[0]))
            self.assertEqual(row["event"], "AUDIO_RADIO_METADATA_FAILED")
            self.assertEqual(row["id"], failure["radioError"])
            self.assertNotIn("do not log this", str(logs.output))
            for n in range(13):
                samples.put_nowait({"artist": "X", "title": str(n)})
                latest = await self.next_event()
            self.assertIsNone(latest["radioError"])
            self.assertEqual([x["title"] for x in latest["radioRecent"]], list(map(str, range(12, 0, -1))))

    async def test_paused_radio_stops_requests_and_resume_refreshes(self):
        with patch("voicelink.radio_display.now_playing", AsyncMock(return_value={"artist": "X", "title": "One"})) as lookup:
            self.start()
            before = await self.next_event()
            await self.player.set_pause(True)
            state = await initPlayer(self.player, self.member, {"userId": "1"})
            self.assertEqual(state["radioNow"], before["radioNow"])
            self.assertEqual(state["radioStationId"], "rmf-fm")
            self.assertIsNone(self.player._radio_display.task)
            self.ipc.send.reset_mock()
            lookup.return_value = {"artist": "Y", "title": "Two"}
            await self.player.set_pause(False)
            async with asyncio.timeout(1):
                while lookup.await_count != 2:
                    await asyncio.sleep(.005)
            self.assertEqual((await self.next_event())["radioNow"]["title"], "Two")
