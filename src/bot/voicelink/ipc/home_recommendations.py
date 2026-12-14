"""Share home-page lookups without retaining users, nodes, or track objects."""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from sys import getsizeof
from time import monotonic


CACHE_TTL_SECONDS = 120
MAX_CACHE_ENTRIES = 64
MAX_CACHED_RESULT_BYTES = 32 * 1024


@dataclass(slots=True)
class _PendingLookup:
    task: asyncio.Task
    waiters: int = 0


class HomeRecommendations:
    def __init__(self):
        self._cache = OrderedDict()
        self._pending = {}

    async def load(self, node, seed, fetch, *, timeout):
        token = getattr(node, "_home_recommendation_token", None)
        if token is None:
            token = node._home_recommendation_token = object()
        key = (token, sha256(seed.encode()).digest())

        if (cached := self._cache.get(key)) is not None:
            deadline, tracks = cached
            if monotonic() < deadline:
                self._cache.move_to_end(key)
                return tracks
            del self._cache[key]

        pending = self._pending.get(key)
        if pending is None:
            task = asyncio.create_task(self._fetch(fetch, timeout))
            pending = self._pending[key] = _PendingLookup(task)
        pending.waiters += 1
        try:
            tracks = await asyncio.shield(pending.task)
            if key not in self._cache:
                self._remember(key, tracks)
            return tracks
        finally:
            pending.waiters -= 1
            if pending.waiters == 0:
                del self._pending[key]
                if not pending.task.done():
                    pending.task.cancel()
                    await asyncio.gather(pending.task, return_exceptions=True)

    @staticmethod
    async def _fetch(fetch, timeout):
        async with asyncio.timeout(timeout):
            return await fetch()

    def _remember(self, key, tracks):
        if not tracks or not all(isinstance(track_id, str) and track_id for track_id in tracks):
            return
        if getsizeof(tracks) + sum(map(getsizeof, tracks)) > MAX_CACHED_RESULT_BYTES:
            return
        self._cache[key] = (monotonic() + CACHE_TTL_SECONDS, tracks)
        if len(self._cache) > MAX_CACHE_ENTRIES:
            self._cache.popitem(last=False)
