"""Temporary player-volume ramps for transitions between queued tracks."""

import asyncio
import os
from time import monotonic
from uuid import uuid4

from .enums import LoopType, RequestMethod

RELEASE = os.getenv("VOCARD_RELEASE", "dev")
# Lavaplayer rebuilds encoded frames when player volume changes. Limit repeat
# work on the source buffer during a ramp while retaining a midpoint for short fades.
VOLUME_INTERVAL = 0.6
HANDOFF_TIMEOUT = 8
TRANSITION_FAILED = (
    "DJ_TRANSITION_FAILED ({0}): the audio transition could not finish. Check the player and try again."
)


class DjTransition:
    def __init__(self, player):
        self.player = player
        self.enabled = False
        self.duration = 4
        self.phase = None
        self.target = None
        self.factor = 1.0
        self.needs_restore = False
        self.applied_volume = None
        self.attempted_playback = None
        self.task = None
        self.wake = asyncio.Event()
        self.half_duration = 0
        self.out_duration = 0
        self.phase_started = 0.0

    @property
    def state(self):
        state = {"enabled": self.enabled, "duration": self.duration, "active": self.phase is not None}
        if self.phase:
            duration = self.out_duration if self.phase == "out" else self.half_duration
            elapsed = max(0, min(duration, monotonic() - self.phase_started))
            state.update(phase=self.phase, elapsedMs=round(elapsed * 1000),
                         phaseDurationMs=round(duration * 1000), outDurationMs=round(self.out_duration * 1000),
                         playbackId=self.player._playback_id)
        return state

    def _candidate(self):
        player = self.player
        if (not player._playback_id or not player.is_playing or not player.channel or player.is_paused
                or player._track_failed or not player.node._available or player.queue.is_empty
                or player.queue._repeat.mode == LoopType.TRACK):
            return None
        current = player.current
        next_track = player.queue._queue[player.queue._position]
        if (current.is_stream or next_track.is_stream or current.length <= 0
                or next_track.length <= next_track.position):
            return None
        return next_track

    def _remaining(self):
        player = self.player
        end = min(player._playback_end_ms or player.current.length, player.current.length)
        tempo = player._tempo
        if tempo <= 0:
            return float("inf")
        return (end - player.position) / (1000 * tempo)

    def schedule(self):
        """Wake a waiting transition after a change to the player or queue."""
        self.wake.set()
        if self.task is None and self.player.node._available and (
            self.needs_restore or (
                self.enabled and self.attempted_playback != self.player._playback_id and self._candidate()
            )
        ):
            self.task = asyncio.create_task(self._run("wait"))

    def _cancel_task(self):
        task, self.task = self.task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def cancel(self, *, restore=True, notify=True):
        """Call inside the player's playback lock."""
        self._cancel_task()
        was_active = self.phase is not None
        self.target = None
        self.phase = None
        self.factor = 1.0
        if restore and self.needs_restore and self.player.node._available:
            try:
                await self._set_volume(1.0)
            except Exception as error:
                await self._report("restore", error)
        if was_active and notify:
            await self.player.send_filter_state("transitionNow")

    async def configure(self, enabled, duration, requester, reply):
        async with self.player._play_lock:
            if self.enabled == enabled and self.duration == duration:
                await self.player.send_filter_state("transition", requester, reply=reply)
                return
            await self.cancel(notify=False)
            self.enabled, self.duration = enabled, duration
            self.attempted_playback = None
            self.schedule()
            await self.player.send_filter_state("transition", requester, reply=reply)

    async def start(self, requester, reply, *, playback_id):
        """Return a failure reason or broadcast the accepted request."""
        async with self.player._play_lock:
            current_id = self.player._playback_id
            if not current_id or not isinstance(playback_id, str) or playback_id != current_id:
                return "unavailable"
            if self.phase:
                return "active"
            target = self._candidate()
            if target is None:
                return "unavailable"
            self._cancel_task()
            self._begin(target)
            self.task = asyncio.create_task(self._run("out", manual=True))
        await self.player.send_filter_state("transitionNow", requester, reply=reply)
        return None

    def _begin(self, target, *, remaining=None):
        self.target = target
        self.phase = "out"
        self.phase_started = monotonic()
        self.half_duration = self.duration / 2
        self.out_duration = self.half_duration if remaining is None else max(0.01, min(self.half_duration, remaining))
        self.attempted_playback = self.player._playback_id

    async def ended(self, reason):
        if self.phase == "out" and reason == "finished" and not self.player._track_failed:
            if self._candidate() is self.target:
                self.phase = "handoff"
                self._cancel_task()
                self.task = asyncio.create_task(self._run("handoff"))
                return
        # A natural end can arrive while a manual stop holds the playback lock.
        if self.phase == "handoff" and reason in ("finished", "stopped") and not self.player._track_failed:
            return
        await self.cancel()

    async def volume_for_play(self, track, *, restore_state=False):
        if not restore_state and self.phase == "handoff" and track is self.target:
            return 0
        if self.task or self.phase or self.needs_restore:
            await self.cancel(restore=False)
        return self.player.volume

    def played(self, volume):
        self.applied_volume = volume
        if self.phase == "handoff":
            self.phase = "starting"
            self.factor = 0.0
            self.needs_restore = True
        else:
            self.needs_restore = False
            self.schedule()

    def started(self):
        if self.phase == "starting":
            self.phase = "in"
            self.phase_started = monotonic()
            self._cancel_task()
            self.task = asyncio.create_task(self._run("in"))

    def effective_volume(self, base_volume):
        return round(base_volume * self.factor)

    async def _set_volume(self, fraction):
        self.factor = fraction
        volume = self.effective_volume(self.player.volume)
        if volume != self.applied_volume or (fraction == 1 and self.needs_restore):
            self.needs_restore = True
            try:
                async with asyncio.timeout(2):
                    await self.player.send(RequestMethod.PATCH, data={"volume": volume}, log_volume=False)
            except Exception:
                self.applied_volume = None
                raise
            self.applied_volume = volume
        self.needs_restore = volume != self.player.volume

    async def _wait_until_due(self):
        player = self.player
        while True:
            async with player._play_lock:
                self.wake.clear()
                if self.needs_restore:
                    await self._set_volume(1.0)
                target = self._candidate()
                if not self.enabled or not target or self.attempted_playback == player._playback_id:
                    return False
                remaining = self._remaining()
                delay = remaining - self.duration / 2
                if delay <= 0:
                    self._begin(target, remaining=remaining)
                    return True
            try:
                async with asyncio.timeout(min(delay, 30)):
                    await self.wake.wait()
            except TimeoutError:
                pass

    async def _ramp(self, duration, *, fade_in):
        clock = asyncio.get_running_loop().time
        start = clock()
        interval = min(VOLUME_INTERVAL, duration / 2)
        while True:
            async with self.player._play_lock:
                if fade_in:
                    if not self.player.node._available or not self.player.is_playing or self.player.current is not self.target:
                        return False
                elif self._candidate() is not self.target:
                    return False
                progress = min(1.0, (clock() - start) / duration)
                await self._set_volume(progress if fade_in else 1.0 - progress)
                if progress == 1:
                    return True
            await asyncio.sleep(min(interval, max(0, duration - (clock() - start))))

    async def _announced_ramp(self, duration, *, fade_in):
        # Share the audio clock with the graph without holding the playback lock for IPC.
        notice = asyncio.create_task(self.player.send_filter_state("transitionNow"))
        try:
            return await self._ramp(duration, fade_in=fade_in)
        finally:
            if not notice.done():
                notice.cancel()
            await asyncio.gather(notice, return_exceptions=True)

    async def _run(self, phase, *, manual=False):
        player = self.player
        try:
            if phase == "wait":
                if not await self._wait_until_due():
                    return
                phase = "out"
            if phase == "out":
                ramp = self._ramp if manual else self._announced_ramp
                if not await ramp(self.out_duration, fade_in=False):
                    return
                if manual:
                    async with player._play_lock:
                        if self._candidate() is not self.target:
                            return
                        self.phase = "handoff"
                        async with asyncio.timeout(2):
                            await player._stop_locked("transition", origin="user")
            if phase == "in":
                await self._announced_ramp(self.half_duration, fade_in=True)
            else:
                await asyncio.sleep(HANDOFF_TIMEOUT)
                raise TimeoutError
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self._report(phase, error)
        finally:
            async with player._play_lock:
                if self.task is asyncio.current_task():
                    await self.cancel()

    async def _report(self, phase, error):
        reference = uuid4().hex
        player = self.player
        player._logger.warning(
            "DJ_TRANSITION_FAILED id=%s version=%s component=player stage=%s playback=%s error=%s",
            reference, RELEASE, phase, player._playback_id, type(error).__name__,
        )
        if player.is_ipc_connected:
            await player.send_ws({"op": "errorMsg", "level": "error", "msg": TRANSITION_FAILED.format(reference),
                                  "msgId": TRANSITION_FAILED, "msgArgs": [reference]})
