import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from voicelink.dj_transition import DjTransition


class TransitionClockTests(unittest.IsolatedAsyncioTestCase):
    async def test_graph_reports_elapsed_time_and_tracks_handoff(self):
        target = object()
        player = SimpleNamespace(_playback_id="abc", send_filter_state=AsyncMock(),
                                 _play_lock=asyncio.Lock(), node=SimpleNamespace(_available=True),
                                 current=target, is_playing=True, volume=80, send=AsyncMock())
        transition = DjTransition(player)
        self.assertNotIn("phase", transition.state)
        with patch("voicelink.dj_transition.monotonic", return_value=15) as clock:
            transition._begin(target)
            clock.return_value += .75
            self.assertEqual(transition.state["phase"], "out")
            self.assertEqual(transition.state["elapsedMs"], 750)
            transition.phase = "handoff"
            transition.played(0)
            transition.started()
            clock.return_value += .3
            self.assertEqual(transition.state["phase"], "in")
            self.assertEqual(transition.state["elapsedMs"], 300)
            async with asyncio.timeout(1):
                while not player.send_filter_state.await_count:
                    await asyncio.sleep(0)
            await transition.cancel(restore=False)
            self.assertNotIn("phase", transition.state)


    async def test_short_auto_fade_uses_remaining_time_without_shortening_incoming(self):
        target = object()
        player = SimpleNamespace(_playback_id="old", send_filter_state=AsyncMock(), _play_lock=asyncio.Lock())
        transition = DjTransition(player)
        transition.duration = 8
        transition.enabled = True
        with patch.object(transition, "_candidate", return_value=target), patch.object(
                transition, "_remaining", return_value=1.0):
            self.assertTrue(await transition._wait_until_due())
        self.assertEqual(transition.state["phaseDurationMs"], 1000)
        self.assertEqual(transition.state["playbackId"], "old")
        transition.phase = "handoff"
        player._playback_id = "new"
        transition.played(0)
        transition.started()
        self.assertEqual(transition.state["phaseDurationMs"], 4000)
        self.assertEqual(transition.state["playbackId"], "new")
        await transition.cancel(restore=False)

    async def test_auto_fade_clock_does_not_wait_for_a_slow_panel(self):
        target = object()
        notifying, ramping = asyncio.Event(), asyncio.Event()

        async def send_state(*_):
            notifying.set()
            await asyncio.Event().wait()

        player = SimpleNamespace(_playback_id="old", send_filter_state=send_state, _play_lock=asyncio.Lock(),
                                 node=SimpleNamespace(_available=True))
        transition = DjTransition(player)
        transition.duration = 8
        transition.enabled = True

        async def ramp(duration, *, fade_in):
            self.assertFalse(fade_in)
            self.assertEqual(round(duration * 1000), transition.state["phaseDurationMs"])
            ramping.set()
            await asyncio.Event().wait()

        with patch.object(transition, "_candidate", return_value=target), patch.object(
                transition, "_remaining", return_value=1.0), patch.object(transition, "_ramp", side_effect=ramp):
            task = asyncio.create_task(transition._run("wait"))
            try:
                async with asyncio.timeout(0.5):
                    await notifying.wait()
                    await ramping.wait()
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
