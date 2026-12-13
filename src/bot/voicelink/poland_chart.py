"""Short-lived cache of the public chart. Never cache user data or IPC envelopes."""
import asyncio
from time import monotonic


CHART_URL = "https://www.youtube.com/playlist?list=PL4fGSI1pDJn68fmsRw9f6g-NzU5UA45v1"


class PolandChart:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._expires = 0
        self._tracks = ()

    async def load(self, load_tracks):
        async with asyncio.timeout(7), self._lock:
            if monotonic() >= self._expires:
                tracks = await load_tracks(CHART_URL)
                if not tracks:
                    return []
                self._tracks = tuple(tracks[:50])
                self._expires = monotonic() + 3600
            return list(self._tracks)
