"""Transitions between queued tracks, with volume ramps on older nodes."""

import asyncio
import os
from time import monotonic
from uuid import uuid4

from .audio_sources import validate_track_source
from .enums import LoopType, RequestMethod
from .mongodb import MongoDBHandler
from .radio import playback_id

RELEASE = os.getenv("VOCARD_RELEASE", "dev")
# Lavaplayer rebuilds encoded frames when player volume changes. Limit repeat
# work on the source buffer during a ramp while retaining a midpoint for short fades.
VOLUME_INTERVAL = 0.6
HANDOFF_TIMEOUT = 8
CROSSFADE_POLL_INTERVAL = 0.1
CROSSFADE_CLOCK_INTERVAL = 0.25
CROSSFADE_CLOCK_WINDOW_MS = 450
CROSSFADE_PREPARATION_LEAD = 1.0
TRANSITION_FAILED = (
    "DJ_TRANSITION_FAILED ({0}): the audio transition could not finish. Check the player and try again."
)


class TransitionSaveError(Exception):
    """The guild's automatic transition preference could not be confirmed."""


def valid_transition(enabled, duration):
    return (type(enabled) is bool and type(duration) in (float, int)
            and 1 <= duration <= 12 and round(duration, 2) == duration)


class DjTransition:
    def __init__(self, player):
        self.player = player
        self.enabled = False
        self.duration = 4
        preference = (getattr(player, "settings", None) or {}).get("dj_transition")
        if isinstance(preference, dict) and valid_transition(preference.get("enabled"), preference.get("duration")):
            self.enabled, self.duration = preference["enabled"], preference["duration"]
        self._settings_lock = asyncio.Lock()
        self.phase = None
        self.target = None
        self.factor = 1.0
        self.needs_restore = False
        self.applied_volume = None
        self.attempted_playback = None
        self.auto_targets = []
        self.task = None
        self.wake = asyncio.Event()
        self.half_duration = 0
        self.out_duration = 0
        self.phase_started = 0.0
        self.mix_duration_ms = 0
        self.mix_elapsed_ms = 0
        self.mix_stalled = False
        self.remote = None
        self.remote_requested = False
        self.deferred_end = None

    @property
    def crossfade(self):
        return getattr(getattr(self.player, "node", None), "_crossfade_enabled", False) is True

    @property
    def state(self):
        state = {"enabled": self.enabled, "duration": self.duration,
                 "active": self.phase is not None, "crossfade": self.crossfade}
        if self.phase in ("preparing", "mix"):
            state.update(phase=self.phase, elapsedMs=self.mix_elapsed_ms, stalled=self.mix_stalled,
                         clockWindowMs=CROSSFADE_CLOCK_WINDOW_MS,
                         phaseDurationMs=self.mix_duration_ms, playbackId=self.remote[2],
                         targetTrackId=self.target.track_id, targetQueuePosition=self.player.queue._position + 1)
            return state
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
        if self.crossfade:
            if (not player.node._session_id or not current.is_seekable or not next_track.is_seekable
                    or player._playback_end_ms or current.end_time or next_track.end_time or next_track.position
                    or next_track.length <= self.duration * 1000 * max(1, player._tempo) + 20):
                return None
        return next_track

    def _remaining(self):
        player = self.player
        end = min(player._playback_end_ms or player.current.length, player.current.length)
        tempo = player._tempo
        if tempo <= 0:
            return float("inf")
        return (end - player.position) / (1000 * tempo)

    def _auto_candidate(self):
        if not self.enabled or self.attempted_playback == self.player._playback_id:
            return None
        target = self._candidate()
        if self.crossfade and any(target is attempted for attempted in self.auto_targets):
            return None
        return target

    def schedule(self):
        """Wake a waiting transition after a change to the player or queue."""
        self.wake.set()
        if self.task is None and self.player.node._available and (self.needs_restore or self._auto_candidate()):
            self.task = asyncio.create_task(self._run("wait"))

    def _cancel_task(self):
        task, self.task = self.task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def cancel(self, *, restore=True, notify=True):
        """Call inside the player's playback lock."""
        self._cancel_task()
        was_active = self.phase is not None
        remote, self.remote = self.remote, None
        requested, self.remote_requested = self.remote_requested, False
        deferred_end, self.deferred_end = self.deferred_end, None
        self.target = None
        self.phase = None
        self.factor = 1.0
        if requested and self._same_session(remote):
            try:
                await self._request_mix(remote, RequestMethod.DELETE)
            except Exception as error:
                await self._report("cancel", error)
        if deferred_end and self.player._playback_id == remote[2]:
            await self.player._handle_event("TrackEndEvent", deferred_end)
        if restore and self.needs_restore and self.player.node._available:
            try:
                await self._set_volume(1.0)
            except Exception as error:
                await self._report("restore", error)
        if was_active and notify:
            await self.player.send_filter_state("transitionNow")

    async def configure(self, enabled, duration, requester, reply):
        # Serialize DJ edits without holding up playback or a TrackEnd during database I/O.
        async with self._settings_lock:
            if self.enabled != enabled or self.duration != duration:
                preference = {"enabled": enabled, "duration": duration}
                guild_id = self.player.guild.id
                try:
                    async with asyncio.timeout(3):
                        changed = await MongoDBHandler.update_settings(guild_id, {"$set": {"dj_transition": preference}})
                        if not changed:
                            # modified_count is also zero for a duplicate write.
                            saved = await MongoDBHandler.get_settings(guild_id, force_refresh=True)
                            if saved.get("dj_transition") != preference:
                                raise TransitionSaveError()
                except (ConnectionError, TimeoutError) as error:
                    raise TransitionSaveError() from error
                async with self.player._play_lock:
                    await self.cancel(notify=False)
                    self.player.settings["dj_transition"] = preference
                    self.enabled, self.duration = enabled, duration
                    self.attempted_playback = None
                    self.auto_targets.clear()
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
            self.task = asyncio.create_task(self._run(self.phase, manual=True))
        await self.player.send_filter_state("transitionNow", requester, reply=reply)
        return None

    def _begin(self, target, *, remaining=None):
        self.target = target
        self.attempted_playback = self.player._playback_id
        if self.crossfade:
            node = self.player.node
            self.remote = (node, node._session_id, self.attempted_playback)
            self.phase = "preparing"
            self.mix_duration_ms = round(self.duration * 1000)
            self.mix_elapsed_ms, self.mix_stalled = 0, False
            return
        self.phase = "out"
        self.phase_started = monotonic()
        self.half_duration = self.duration / 2
        self.out_duration = self.half_duration if remaining is None else max(0.01, min(self.half_duration, remaining))

    def defer_finished(self, data):
        if self.phase != "mix" or self.player._track_failed:
            return False
        self.deferred_end = data
        return True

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
            self.auto_targets.clear()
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
                target = self._auto_candidate()
                if target is None:
                    return False
                remaining = self._remaining()
                lead = self.duration + CROSSFADE_PREPARATION_LEAD if self.crossfade else self.duration / 2
                delay = remaining - lead
                if delay <= 0:
                    self._begin(target, remaining=remaining)
                    if self.crossfade:
                        self.auto_targets.append(target)
                    return True
            await self._wait_for_wake(min(delay, 30))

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
                self.wake.clear()
                progress = min(1.0, (clock() - start) / duration)
                await self._set_volume(progress if fade_in else 1.0 - progress)
                if progress == 1:
                    return True
            delay = min(interval, max(0, duration - (clock() - start)))
            if fade_in:
                await asyncio.sleep(delay)
            else:
                await self._wait_for_wake(delay)

    async def _wait_for_wake(self, delay):
        try:
            async with asyncio.timeout(delay):
                await self.wake.wait()
        except TimeoutError:
            pass

    async def _wait_for_legacy_end(self):
        # A fade can reach zero before Lavalink reports its natural end. A
        # queue edit during that window still has to restore the current track.
        async with asyncio.timeout(HANDOFF_TIMEOUT):
            while True:
                async with self.player._play_lock:
                    if self._candidate() is not self.target:
                        return
                    self.wake.clear()
                await self.wake.wait()

    async def _announced_ramp(self, duration, *, fade_in):
        # Share the audio clock with the graph without holding the playback lock for IPC.
        notice = asyncio.create_task(self.player.send_filter_state("transitionNow"))
        try:
            return await self._ramp(duration, fade_in=fade_in)
        finally:
            if not notice.done():
                notice.cancel()
            await asyncio.gather(notice, return_exceptions=True)

    def _same_session(self, remote):
        node, session, _ = remote
        return node is self.player.node and node._available and node._session_id == session

    async def _request_mix(self, remote, method, data=None):
        node, session, playback = remote
        route = f"vocard/sessions/{session}/players/{self.player.guild.id}/crossfade"
        async with asyncio.timeout(1.5):
            if method == RequestMethod.POST:
                return await node.send(method, route, data)
            return await node.send(method, f"{route}?playbackId={playback}")

    async def _run_crossfade(self, *, manual):
        player, remote, target = self.player, self.remote, self.target
        next_clock = 0.0
        notice = None if manual else asyncio.create_task(player.send_filter_state("transitionNow"))
        try:
            deadline = monotonic() + HANDOFF_TIMEOUT
            async with asyncio.timeout(HANDOFF_TIMEOUT):
                validate_track_source(target.info, target.track_id, target._radio_approval)
                encoded = await playback_id(remote[0], target)
            while True:
                async with player._play_lock:
                    self.wake.clear()
                    if not self._same_session(remote) or player._playback_id != remote[2]:
                        return
                    if self._candidate() is not target:
                        if not manual and self.phase == "preparing":
                            await self.cancel()
                            self.attempted_playback = None
                            self.schedule()
                        return
                    if monotonic() >= deadline:
                        raise TimeoutError
                    preparing = self.phase == "preparing"
                    if preparing and self.remote_requested and not manual and self._remaining() > self.duration:
                        # The first POST starts buffering. A second POST can start
                        # the mix, so let A reach the intended transition point.
                        response = {"phase": "preparing"}
                    elif preparing:
                        if not self.remote_requested:
                            await player._yield_preparation_to_crossfade(encoded)
                            if not self._same_session(remote):
                                return
                            self.remote_requested = True
                        response = await self._request_mix(remote, RequestMethod.POST, {
                            "playbackId": remote[2], "encodedTrack": encoded, "volume": player.volume,
                            "durationMs": self.mix_duration_ms, "tempo": player._tempo,
                        })
                    else:
                        response = await self._request_mix(remote, RequestMethod.GET)
                    if not self._same_session(remote):
                        return
                    phase = response.get("phase") if isinstance(response, dict) else None
                    if phase == "complete":
                        position = response.get("positionMs")
                        await player._adopt_crossfade_locked(target, encoded, position, remote)
                        self.remote = self.deferred_end = None
                        self.remote_requested = False
                        self.phase = self.target = self.task = None
                        self.auto_targets.clear()
                        self.schedule()
                        break
                    if phase == "mix":
                        elapsed, duration = response.get("elapsedMs"), response.get("phaseDurationMs")
                        if (type(elapsed) is not int or type(duration) is not int
                                or not 1 <= duration <= 12_000 or not 0 <= elapsed <= duration):
                            raise ValueError("Invalid Lavalink crossfade clock")
                        now = monotonic()
                        self.phase_started = now - elapsed / 1000
                        self.mix_duration_ms = duration
                        stalled = self.phase == "mix" and elapsed == self.mix_elapsed_ms
                        clock_changed = stalled != self.mix_stalled
                        self.mix_elapsed_ms, self.mix_stalled = elapsed, stalled
                        if self.phase != "mix":
                            self.phase = "mix"
                            deadline = self.phase_started + duration / 1000 + HANDOFF_TIMEOUT
                            if notice and not notice.done():
                                notice.cancel()
                            notice = asyncio.create_task(player.send_filter_state("transitionNow"))
                            next_clock = now + CROSSFADE_CLOCK_INTERVAL
                        elif (player.is_ipc_connected and notice.done() and
                              (clock_changed or now >= next_clock)):
                            # Reconcile the playhead without resending the queue, effects or track IDs.
                            await asyncio.gather(notice, return_exceptions=True)
                            notice = asyncio.create_task(player.send_ws({
                                "op": "updateFilter", "type": "transitionClock", "playbackId": remote[2],
                                "elapsedMs": elapsed, "stalled": stalled,
                            }))
                            next_clock = now + CROSSFADE_CLOCK_INTERVAL
                    elif phase != "preparing" or self.phase != "preparing":
                        raise ValueError("Invalid Lavalink crossfade phase")
                await self._wait_for_wake(CROSSFADE_POLL_INTERVAL)
            await player._publish_track_update(target, transition_completed=True)
        finally:
            if notice:
                if not notice.done():
                    notice.cancel()
                await asyncio.gather(notice, return_exceptions=True)

    async def _run(self, phase, *, manual=False):
        player = self.player
        try:
            if phase == "wait":
                if not await self._wait_until_due():
                    return
                phase = self.phase
            if phase == "preparing":
                await self._run_crossfade(manual=manual)
                return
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
                else:
                    await self._wait_for_legacy_end()
                    return
            if phase == "in":
                await self._announced_ramp(self.half_duration, fade_in=True)
            else:
                await asyncio.sleep(HANDOFF_TIMEOUT)
                raise TimeoutError
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if phase == "preparing":
                phase = self.phase or phase
                async with player._play_lock:
                    if self.task is asyncio.current_task():
                        await self.cancel()
            await self._report(phase, error)
        finally:
            async with player._play_lock:
                if self.task is asyncio.current_task():
                    await self.cancel()

    async def _report(self, phase, error):
        from audio_report import CROSSFADE_CODES, INCIDENT

        reference = getattr(error, "reference", None)
        if not isinstance(reference, str) or not INCIDENT.fullmatch(reference):
            reference = uuid4().hex
        player = self.player
        message = "DJ_TRANSITION_FAILED id=%s version=%s component=player stage=%s playback=%s error=%s status=%s"
        fields = (reference, RELEASE, phase, player._playback_id, type(error).__name__, getattr(error, "status", None))
        engine_code = getattr(error, "engine_code", None)
        if isinstance(engine_code, str) and engine_code in CROSSFADE_CODES:
            message += " engine_code=%s"
            fields += (engine_code,)
        player._logger.warning(message, *fields)
        if player.is_ipc_connected:
            await player.send_ws({"op": "errorMsg", "level": "error", "msg": TRANSITION_FAILED.format(reference),
                                  "msgId": TRANSITION_FAILED, "msgArgs": [reference]})
