import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault("VOCARD_GUILD_ID", "123456789012345678")
os.environ.setdefault("CLIENT_ID", "123456789012345679")

from voicelink import NodePool, Track
from voicelink.exceptions import TrackLoadError
from voicelink.ipc.home_recommendations import CACHE_TTL_SECONDS, HomeRecommendations, MAX_CACHED_RESULT_BYTES
from voicelink.ipc.methods import getRecommendation
from voicelink.transformer import encode


def track(identifier):
    info = {
        "title": "Music", "author": "Artist", "length": 30_000,
        "identifier": identifier, "uri": f"https://www.youtube.com/watch?v={identifier}",
        "sourceName": "youtube", "isStream": False, "position": 0,
        "artworkUrl": None, "isrc": None,
    }
    return Track(track_id=encode(info), info=info, requester=None)


class PanelRecommendationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.seed = track("nHwZf2NBE10")
        self.result = track("4NRXx6U8ABQ")
        self.bot = SimpleNamespace(user=SimpleNamespace(id=1))
        self.node = SimpleNamespace(_available=True, bot=self.bot, get_tracks=AsyncMock(return_value=[self.result]))
        self.get_node = self.enterContext(patch.object(NodePool, "get_node", return_value=self.node))
        self.enterContext(patch("voicelink.ipc.methods._home_recommendations", HomeRecommendations()))

    async def lookup(self, request_id=1, *, seed=None, callback="main-page"):
        return await getRecommendation(self.bot, {
            "op": "getRecommendation", "trackId": (seed or self.seed).track_id,
            "requestId": request_id, "userId": "123456789012345678", "callback": callback,
        })

    async def test_home_shares_a_pending_lookup_and_preserves_each_reply(self):
        replies = await asyncio.gather(self.lookup(7), self.lookup(8))

        self.node.get_tracks.assert_awaited_once()
        self.assertEqual([reply["requestId"] for reply in replies], [7, 8])
        self.assertEqual([reply["tracks"] for reply in replies], [[self.result.track_id]] * 2)

    async def test_home_reuses_fresh_results_but_track_page_stays_independent(self):
        await self.lookup()
        reply = await self.lookup(2)
        self.node.get_tracks.assert_awaited_once()
        self.assertEqual(reply["tracks"], [self.result.track_id])

        await self.lookup(3, callback="track-page-3")
        self.assertEqual(self.node.get_tracks.await_count, 2)

    async def test_home_keeps_different_seeds_and_nodes_independent(self):
        await self.lookup(seed=track("JZjAg6fK-BQ"))
        await self.lookup()
        self.assertEqual(self.node.get_tracks.await_count, 2)

        other_node = SimpleNamespace(
            _available=True, bot=self.bot, get_tracks=AsyncMock(return_value=[self.result]),
        )
        self.get_node.return_value = other_node
        await self.lookup()
        other_node.get_tracks.assert_awaited_once()

    async def test_home_refreshes_a_result_when_its_ttl_ends(self):
        with patch("voicelink.ipc.home_recommendations.monotonic", return_value=10) as clock:
            await self.lookup()
            clock.return_value += CACHE_TTL_SECONDS - 1
            await self.lookup()
            self.node.get_tracks.assert_awaited_once()
            clock.return_value += 1
            await self.lookup()
        self.assertEqual(self.node.get_tracks.await_count, 2)

    async def test_home_evicts_the_least_recently_used_seed_when_full(self):
        other_seed = track("JZjAg6fK-BQ")
        with patch("voicelink.ipc.home_recommendations.MAX_CACHE_ENTRIES", 2):
            await self.lookup()
            await self.lookup(seed=other_seed)
            await self.lookup()
            await self.lookup(seed=track("qFLhGq0060w"))
            await self.lookup()
            self.assertEqual(self.node.get_tracks.await_count, 3)
            await self.lookup(seed=other_seed)
        self.assertEqual(self.node.get_tracks.await_count, 4)

    async def test_home_does_not_cache_results_above_its_size_limit(self):
        large_id = "A" * MAX_CACHED_RESULT_BYTES
        self.node.get_tracks.return_value = [SimpleNamespace(track_id=large_id)]

        self.assertEqual((await self.lookup())["tracks"], [large_id])
        self.assertEqual((await self.lookup())["tracks"], [large_id])
        self.assertEqual(self.node.get_tracks.await_count, 2)

    async def test_home_retries_errors_and_empty_results(self):
        self.node.get_tracks.side_effect = [TrackLoadError("temporary"), [], [self.result]]
        with self.assertRaises(TrackLoadError):
            await self.lookup()
        self.assertEqual((await self.lookup())["tracks"], [])
        self.assertEqual((await self.lookup())["tracks"], [self.result.track_id])
        self.assertEqual(self.node.get_tracks.await_count, 3)

    async def test_cancelled_waiter_does_not_cancel_another_home_request(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def load(**_):
            started.set()
            await release.wait()
            return [self.result]

        self.node.get_tracks.side_effect = load
        first = asyncio.create_task(self.lookup(1))
        second = asyncio.create_task(self.lookup(2))
        await started.wait()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()

        self.assertEqual((await second)["tracks"], [self.result.track_id])
        self.node.get_tracks.assert_awaited_once()

    async def test_last_cancellation_stops_the_lookup_so_the_next_request_can_retry(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def load(**_):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        self.node.get_tracks.side_effect = load
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(0.1):
                await self.lookup()
        self.assertTrue(started.is_set())
        self.assertTrue(stopped.is_set())

        self.node.get_tracks.side_effect = None
        self.assertEqual((await self.lookup())["tracks"], [self.result.track_id])
        self.assertEqual(self.node.get_tracks.await_count, 2)

    async def test_shared_home_lookup_keeps_the_backend_deadline(self):
        async def load(**_):
            await asyncio.Future()

        self.node.get_tracks.side_effect = load
        with patch("voicelink.ipc.methods.HOME_OPERATION_TIMEOUT", 0.1):
            async with asyncio.timeout(1):
                replies = await asyncio.gather(self.lookup(7), self.lookup(8), return_exceptions=True)

        self.assertTrue(all(isinstance(reply, TimeoutError) for reply in replies))
        self.node.get_tracks.assert_awaited_once()
