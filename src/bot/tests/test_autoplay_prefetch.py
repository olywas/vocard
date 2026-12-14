import asyncio
import logging
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from voicelink import NodePool, Player, Track
from voicelink.enums import RequestMethod


class AutoplayPrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.member = SimpleNamespace(id=1, bot=True)
        bot = SimpleNamespace(user=self.member, loop=asyncio.get_running_loop(), dispatch=lambda *_: None,
                              ipc_client=SimpleNamespace(_is_connected=False))
        guild = SimpleNamespace(id=2, name="Test", me=SimpleNamespace(voice=True))
        channel = SimpleNamespace(guild=guild, members=[self.member])
        self.node = SimpleNamespace(bot=bot, _session_id="test", _logger=logging.getLogger("test.autoplay"),
                                    _available=True, yt_ratelimit=None, send=AsyncMock(return_value={}),
                                    get_tracks=AsyncMock())
        with patch.object(NodePool, "get_node", return_value=self.node):
            self.player = Player(bot, channel, SimpleNamespace(author=self.member),
                                 {"autoplay": True, "controller": False, "stage_announce_template": ""})
        self.addCleanup(self.player._cancel_inactive_cleanup_timer)
        self.next_track = self.track("next")
        self.node.get_tracks.return_value = [self.next_track]

    def track(self, identifier, *, live=False):
        return Track(track_id=f"encoded-{identifier}", requester=self.member, info={
            "length": 60_000, "sourceName": "youtube", "isStream": live, "identifier": identifier,
            "uri": f"https://youtu.be/{identifier}", "title": identifier,
        })

    async def start(self, *, live=False):
        track = self.track("seed", live=live)
        await self.player.add_track(track)
        await self.player.do_next()
        return track

    async def state(self, position):
        await self.player._update_state({"state": {"position": position, "connected": True, "ping": 1}})
        await asyncio.sleep(0)

    async def end(self, reason="finished", *, final_update=False):
        payload = {"userData": {"playbackId": self.player._playback_id}}
        await self.player._dispatch_event({"type": "TrackEndEvent", "reason": reason, "track": payload})
        if final_update:
            await self.state(0)
        await self.player.do_next()

    async def test_next_audio_is_prepared_once_without_moving_the_queue(self):
        current = await self.start()
        await self.player.add_track(self.next_track)
        self.node.send.reset_mock()
        await self.state(47_000)
        self.node.send.assert_not_awaited()
        await self.state(49_000)
        await self.state(56_000)
        self.node.send.assert_awaited_once_with(
            method=RequestMethod.POST, query="vocard/sessions/test/players/2/prepare",
            data={"encodedTrack": "encoded-next", "volume": self.player.volume})
        self.assertIs(self.player.current, current)
        self.assertEqual(self.player.queue.tracks(), [self.next_track])
        await self.end()
        self.assertIs(self.player.current, self.next_track)
        self.assertEqual(self.node.send.await_args.kwargs["data"]["track"]["encoded"], "encoded-next")

    def start_radio(self):
        # Station admission and its asynchronous metadata worker are covered by the radio tests.
        radio = self.track("radio", live=True)
        radio.source = "http"
        self.player._is_connected = True
        self.player._current = radio
        self.player._playback_id = "0123456789abcdef0123456789abcdef"
        self.player._dj_transition.enabled = True
        self.node._crossfade_enabled = True
        return radio

    async def test_radio_prepares_one_song_even_with_auto_mix_and_preserves_it_for_skip(self):
        radio = self.start_radio()
        playback = self.player._playback_id
        await self.player.add_track(self.next_track)
        await asyncio.sleep(0)
        await self.player.add_track(self.track("later"))
        await self.state(2_000)
        await self.state(25_000)
        self.node.send.assert_awaited_once_with(
            method=RequestMethod.POST, query="vocard/sessions/test/players/2/prepare",
            data={"encodedTrack": "encoded-next", "volume": self.player.volume})
        self.assertIs(self.player.current, radio)
        self.assertIs(self.player.queue.tracks()[0], self.next_track)
        await self.player.stop(action="skip")
        self.assertEqual(self.node.send.await_args.kwargs["query"],
                         f"sessions/test/players/2?vocardPrefetchSkip={playback}")
        self.assertEqual(self.node.send.await_args.kwargs["data"], {"encodedTrack": None})
        await self.end(reason="stopped")
        self.assertIs(self.player.current, self.next_track)

    async def test_radio_does_not_restart_expired_or_replaced_prefetch(self):
        radio = self.start_radio()
        await self.player.add_track(self.next_track)
        await asyncio.sleep(0)
        await self.player.remove_track(1)
        # A long radio broadcast keeps playing after the one server-side request has expired.
        await self.state(30_000)
        replacement = self.track("replacement")
        await self.player.add_track(replacement)
        await self.state(35_000)
        self.assertIs(self.player.current, radio)
        self.assertIs(self.player.queue.tracks()[0], replacement)
        self.assertEqual(self.node.send.await_count, 1)

    async def test_radio_stop_and_skip_to_different_song_use_ordinary_stop(self):
        for action, index in (("stop", None), ("skip", 2)):
            with self.subTest(action=action, index=index):
                self.start_radio()
                self.player.queue._queue.clear()
                self.player.queue._position = 0
                self.player._prefetch_key = None
                self.player._playback_id += str(index)
                await self.player.add_track(self.next_track)
                await asyncio.sleep(0)
                alternate = self.track("other")
                await self.player.add_track(alternate)
                self.assertEqual(self.node.send.await_args.kwargs["method"], RequestMethod.POST)
                await self.player.stop(action=action, index=index)
                self.assertEqual(self.node.send.await_args.kwargs["query"], "sessions/test/players/2")
                await self.end(reason="stopped")
                self.assertIs(self.player.current, alternate if index else self.next_track)

    async def test_radio_skip_does_not_wait_for_pending_prefetch(self):
        self.start_radio()
        began, complete = asyncio.Event(), asyncio.Event()

        async def node(method, query, data):
            if method == RequestMethod.POST:
                began.set()
                await complete.wait()
            return {}

        self.node.send.side_effect = node
        await self.player.add_track(self.next_track)
        async with asyncio.timeout(0.1):
            await began.wait()
            try:
                await self.player.stop(action="skip")
                self.assertIsNone(self.player.current)
            finally:
                complete.set()
                await self.player._prefetch_job

    async def test_prepared_audio_does_not_override_a_queue_change(self):
        await self.start()
        await self.player.add_track(self.next_track)
        self.node.send.reset_mock()
        await self.state(50_000)
        other = self.track("priority")
        await self.player.add_track(other, at_front=True)
        await self.state(55_000)
        self.assertEqual([x.kwargs["method"] for x in self.node.send.await_args_list],
                         [RequestMethod.POST, RequestMethod.DELETE, RequestMethod.POST])
        await self.end()
        self.assertIs(self.player.current, other)

    async def test_audio_preparation_failure_leaves_normal_playback_intact(self):
        await self.start()
        await self.player.add_track(self.next_track)
        self.node.send.reset_mock()
        self.node.send.side_effect = TimeoutError("private-url")
        with self.assertLogs("test.autoplay", level="WARNING") as messages:
            await self.state(50_000)
            await self.state(55_000)
        self.assertNotIn("private-url", str(messages.output))
        self.node.send.assert_awaited_once()
        self.node.send.side_effect = None
        await self.end()
        self.assertIs(self.player.current, self.next_track)

    async def test_audio_preparation_ignores_live_offsets_effects_and_pause(self):
        await self.start()
        await self.player.add_track(self.next_track)
        self.node.send.reset_mock()
        for attr, value in (("is_stream", True), ("position", 20), ("end_time", 1500),
                            ("is_seekable", False), ("source", "http")):
            original = getattr(self.next_track, attr)
            setattr(self.next_track, attr, value)
            await self.state(52_000)
            setattr(self.next_track, attr, original)
        self.player._paused = True
        await self.state(53_000)
        self.player._paused = False
        with patch.object(self.player.filters, "get_all_payloads", return_value={"rotation": {}}):
            await self.state(54_000)
        self.node.send.assert_not_awaited()
        await self.state(55_000)
        await self.state(15_000)
        self.assertEqual([x.kwargs["method"] for x in self.node.send.await_args_list],
                         [RequestMethod.POST, RequestMethod.DELETE])

    async def test_prepares_first_distinct_autoplay_candidate_only(self):
        seed = await self.start()
        self.node.get_tracks.return_value = [seed, self.next_track]
        self.node.send.reset_mock()
        await self.state(42_000)
        await self.state(50_000)
        self.node.send.assert_awaited_once_with(
            method=RequestMethod.POST, query="vocard/sessions/test/players/2/prepare",
            data={"encodedTrack": "encoded-next", "volume": self.player.volume})
        self.assertTrue(self.player.queue.is_empty)
        await self.end()
        self.assertIs(self.player.current, self.next_track)

    async def test_prepared_recommendation_removes_provider_wait_at_the_transition(self):
        async def delayed_provider(**_):
            await asyncio.sleep(0.08)
            return [self.next_track]

        self.node.get_tracks.side_effect = delayed_provider
        current = await self.start()
        await self.state(36_000)
        self.assertEqual(self.node.get_tracks.await_count, 0)
        await self.state(42_000)
        await asyncio.sleep(0.10)
        self.assertEqual(self.node.get_tracks.await_count, 1)
        self.assertIs(self.player.current, current)
        self.assertTrue(self.player.queue.is_empty)
        await self.state(59_000)
        started = time.monotonic()
        await self.end(final_update=True)
        prepared_duration = time.monotonic() - started
        self.assertIs(self.player.current, self.next_track)
        self.assertEqual(self.node.get_tracks.await_count, 1)
        started = time.monotonic()
        self.next_track = self.track("ordinary")
        await self.end()
        ordinary_duration = time.monotonic() - started
        self.assertGreater(ordinary_duration - prepared_duration, 0.05)

    async def test_manual_track_invalidates_pending_recommendations(self):
        cancelled = asyncio.Event()

        async def waiting_provider(**_):
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.node.get_tracks.side_effect = waiting_provider
        await self.start()
        await self.state(43_000)
        self.assertEqual(self.node.get_tracks.await_count, 1)
        manual = self.track("manual")
        await self.player.add_track(manual)
        await self.end()
        self.assertIs(self.player.current, manual)
        await asyncio.wait_for(cancelled.wait(), 1)
        self.assertTrue(self.player.queue.is_empty)

    async def test_manual_track_also_wins_while_normal_fallback_is_running(self):
        started = asyncio.Event()
        finish = asyncio.Event()

        async def waiting_provider(**_):
            started.set()
            await finish.wait()
            return [self.next_track]

        await self.start()
        self.node.get_tracks.side_effect = waiting_provider
        advance = asyncio.create_task(self.end())
        await asyncio.wait_for(started.wait(), 1)
        manual = self.track("manual")
        await self.player.add_track(manual)
        finish.set()
        await asyncio.wait_for(advance, 1)
        self.assertIs(self.player.current, manual)
        self.assertTrue(self.player.queue.is_empty)

    async def test_prefetch_skips_live_playback_and_autoplay_off(self):
        await self.start(live=True)
        await self.state(58_000)
        self.assertEqual(self.node.get_tracks.await_count, 0)
        self.player.settings["autoplay"] = False
        await self.player.play(self.track("ordinary"))
        await self.state(58_000)
        self.assertEqual(self.node.get_tracks.await_count, 0)

    async def test_seek_discards_prepared_recommendations_without_preparing_again(self):
        await self.start()
        await self.state(44_000)
        await self.player.seek(2000)
        await self.state(45_000)
        self.node.get_tracks.return_value = [self.track("ordinary")]
        self.assertEqual(self.node.get_tracks.await_count, 1)
        await self.end()
        self.assertEqual(self.player.current.identifier, "ordinary")
        self.assertEqual(self.node.get_tracks.await_count, 2)

    async def test_timeout_and_duplicates_allow_only_one_normal_fallback(self):
        current = await self.start()

        async def waiting_provider(**_):
            await asyncio.Future()

        self.node.get_tracks.side_effect = waiting_provider
        with patch("voicelink.player.AUTOPLAY_PREPARE_TIMEOUT", 0.01, create=True):
            with self.assertLogs("test.autoplay", level="WARNING") as logs:
                await self.state(44_000)
                await asyncio.sleep(0.04)
            self.assertIn("AUDIO_AUTOPLAY_FETCH_FAILED", logs.output[0])
        await self.state(55_000)
        self.assertEqual(self.node.get_tracks.await_count, 1)
        self.node.get_tracks.side_effect = None
        self.node.get_tracks.return_value = [current, current]
        await asyncio.wait_for(self.end(), 0.15)
        self.assertEqual(self.node.get_tracks.await_count, 2)
        self.assertIsNone(self.player.current)

    async def test_provider_failure_during_preparation_falls_back_without_private_logs(self):
        await self.start()
        self.node.get_tracks.side_effect = [OSError("https://private.example.test/secret"), [self.next_track]]
        with self.assertLogs("test.autoplay", level="WARNING") as logs:
            await self.state(43_000)
        self.assertNotIn("private.example", "\n".join(logs.output))
        await self.end()
        self.assertIs(self.player.current, self.next_track)
        self.assertEqual(self.node.get_tracks.await_count, 2)
