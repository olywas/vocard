import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from voicelink.ipc import methods


class PolandChartTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.payload = {"op": "getTracks", "callback": "poland-top-tracks", "requestId": 15,
                        "userId": "123", "query": "https://example.invalid/ignore"}
        self.loader = AsyncMock(return_value=[str(index) for index in range(99)])
        self.enterContext(patch.object(methods, "_load_encoded_tracks", self.loader))
        self.enterContext(patch.object(methods, "poland_chart", methods.PolandChart()))

    async def test_fixed_playlist_order_limit_and_shared_cache(self):
        first, second = await asyncio.gather(
            methods.getTracks(None, self.payload),
            methods.getTracks(None, {**self.payload, "userId": "456", "requestId": 16}),
        )
        self.loader.assert_awaited_once_with("https://www.youtube.com/playlist?list=PL4fGSI1pDJn68fmsRw9f6g-NzU5UA45v1")
        self.assertEqual(first["tracks"], [str(index) for index in range(50)])
        self.assertEqual(second["tracks"], first["tracks"])
        self.assertEqual((second["userId"], second["requestId"]), ("456", 16))
        self.assertEqual(first["callback"], self.payload["callback"])
        self.assertNotIn("query", first)

    async def test_empty_and_failure_resolve_request_and_allow_retry(self):
        self.loader.side_effect = [None, RuntimeError("private-url"), TimeoutError(), ["good"]]
        for reason in ("EMPTY", "UNAVAILABLE", "TIMEOUT"):
            result = await methods.getTracks(None, self.payload)
            self.assertEqual(result["tracks"], [])
            self.assertEqual(result["error"]["code"], "CHART_LOAD_" + reason)
            self.assertTrue(result["error"]["reference"])
            self.assertNotIn("private-url", str(result))
        self.assertEqual((await methods.getTracks(None, self.payload))["tracks"], ["good"])

    async def test_cache_expires(self):
        with patch("voicelink.poland_chart.monotonic", return_value=100) as clock:
            await methods.getTracks(None, self.payload)
            clock.return_value += 3601
            await methods.getTracks(None, self.payload)
            self.assertEqual(self.loader.await_count, 2)
