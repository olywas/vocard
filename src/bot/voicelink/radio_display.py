"""Short-lived radio labels for one voice player. Never change encoded queue tracks."""
import asyncio
from collections import deque
import logging
import os
from uuid import uuid4

import aiohttp

from .config import Config
from .radio import STATIONS
from .radio_metadata import now_playing


INTERVAL = 15
HISTORY_SIZE = 12
RELEASE = os.getenv("VOCARD_RELEASE", "dev")
LOG = logging.getLogger("vocard.radio")
_BY_URL = {row["url"]: row for row in STATIONS.values()}


def radio_state(player):
    display = getattr(player, "_radio_display", None)
    if display is None:
        return {"radioStationId": None, "radioNow": None, "radioRecent": [], "radioError": None}
    return display.snapshot()


class RadioDisplay:
    """One bounded lookup loop per playing station, shared by all dashboard sessions."""

    def __init__(self):
        self.task = None
        self.station_id = None
        self.current = None
        self.recent = deque(maxlen=HISTORY_SIZE)
        self.error = None

    def snapshot(self):
        return {"radioStationId": self.station_id, "radioNow": self.current,
                "radioRecent": list(self.recent), "radioError": self.error}

    def reset_channel_history(self):
        self.recent.clear()
        if self.current:
            self.recent.appendleft(self.current)

    def suspend(self):
        if self.task:
            self.task.cancel()
            self.task = None

    def stop(self):
        self.suspend()
        self.current = self.error = self.station_id = None

    async def ended(self, player):
        # The next track may take several seconds to resolve. Clear the old
        # title and actions as soon as the engine confirms the stop.
        visible = self.current or self.error
        self.stop()
        if visible and player.is_ipc_connected:
            await self._publish(player, player._playback_id)

    def follow(self, player, *, resume=False):
        if resume:
            self.suspend()
        else:
            self.stop()
        track = player.current
        if not track or track.source != "http" or not track.is_stream:
            return
        approval = getattr(track, "_radio_approval", None)
        station = _BY_URL.get(approval.station_url if approval else track.identifier)
        if station and station["url"] in Config().radio_urls:
            self.station_id = station["id"]
            if not player._paused:
                self.task = asyncio.create_task(self._run(player, station, player._playback_id))

    async def _publish(self, player, playback):
        try:
            async with asyncio.timeout(.3):
                await player.send_ws({"op": "radioMetadata", "playbackId": playback, **self.snapshot()})
        except (aiohttp.ClientError, OSError, RuntimeError) as exc:
            self._incident("write", exc)
            return False
        return True

    @staticmethod
    def _incident(stage, error):
        reference = uuid4().hex
        LOG.warning("AUDIO_RADIO_METADATA_FAILED id=%s version=%s component=player stage=%s error=%s",
                    reference, RELEASE, stage, type(error).__name__)
        return reference

    async def _run(self, player, station, playback):
        # A separate cookie-free session keeps bot credentials away from all broadcasters.
        # Neither the audio thread nor playback controls wait for an HTTP response.
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
            retry = 0
            announced = None
            while self.task is asyncio.current_task() and playback == player._playback_id:
                try:
                    song = await now_playing(session, station)
                except Exception as exc:
                    # An optional provider failure must not stop subsequent updates.
                    if self.task is not asyncio.current_task() or playback != player._playback_id:
                        return
                    self.error = self.error or self._incident("radio", exc)
                    retry = min(retry + 1, 3)
                    song = None
                else:
                    if self.task is not asyncio.current_task() or playback != player._playback_id:
                        return
                    self.error = None
                    retry = 0

                self.current = dict(song, stationId=station["id"], station=station["name"]) if song else None
                if self.current and (not self.recent or self.recent[0] != self.current):
                    if self.current in self.recent:
                        self.recent.remove(self.current)
                    self.recent.appendleft(self.current)
                state = (self.current, self.error)
                if state != announced and player.is_ipc_connected:
                    if await self._publish(player, playback):
                        announced = state
                await asyncio.sleep(INTERVAL * 2 ** max(0, retry - 1))
