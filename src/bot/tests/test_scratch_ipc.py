import asyncio
import unittest
from contextlib import asynccontextmanager
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import WSMsgType

from voicelink import IPCClient


class ScratchIpcTests(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def listen(self, process):
        inbox = asyncio.Queue()
        client = IPCClient(SimpleNamespace(user=SimpleNamespace(id=1)))
        client._websocket = SimpleNamespace(receive=inbox.get)

        def enqueue(payload):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: payload))

        with patch("voicelink.ipc.client.process_methods", side_effect=process):
            listener = asyncio.create_task(client._listen())
            try:
                yield enqueue, inbox, listener
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    @staticmethod
    def scratch(rate, *, user="123", release=False):
        return {"op": "updateScratch", "userId": user, "playbackId": "song", "rate": rate, "release": release}

    async def test_slow_scratch_requests_do_not_delay_pause_or_replay_stale_motion(self):
        sent = {}
        observed = []
        paused, released = asyncio.Event(), asyncio.Event()
        pause_delay = []

        async def process(client, bot, data):
            if data["op"] == "updatePause":
                pause_delay.append(monotonic() - sent["pause"])
                paused.set()
            elif data["release"]:
                released.set()
            else:
                observed.append((data["rate"], monotonic() - sent[data["rate"]]))
                await asyncio.sleep(.105)

        async with self.listen(process) as (enqueue, _, _):
            for step in range(10):
                rate = step / 10
                sent[rate] = monotonic()
                enqueue(self.scratch(rate))
                await asyncio.sleep(.04)
            sent["pause"] = monotonic()
            enqueue({"op": "updatePause", "userId": "123"})
            enqueue(self.scratch(0, release=True))

            await asyncio.wait_for(paused.wait(), .2)
            await asyncio.wait_for(released.wait(), .3)
            self.assertLess(pause_delay[0], .2)
            self.assertGreater(len(observed), 1)
            self.assertLess(len(observed), 10)
            self.assertLess(max(age for _, age in observed), .2)

    async def test_release_takes_priority_and_discards_same_users_older_motion(self):
        calls = asyncio.Queue()
        unblock = asyncio.Event()
        received = asyncio.Event()

        async def process(client, bot, data):
            if data["op"] == "updatePause":
                received.set()
                return
            calls.put_nowait((data["userId"], data["rate"], data["release"]))
            if data["rate"] == 1:
                await unblock.wait()

        async with self.listen(process) as (enqueue, _, _):
            enqueue(self.scratch(1))
            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("123", 1, False))
            enqueue(self.scratch(2, user="124"))
            enqueue(self.scratch(2))
            enqueue(self.scratch(0, release=True))
            enqueue(self.scratch(3))
            enqueue({"op": "updatePause", "userId": "123"})
            await asyncio.wait_for(received.wait(), .3)
            unblock.set()

            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("123", 0, True))
            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("124", 2, False))
            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("123", 3, False))

    async def test_disconnect_cancels_active_request_and_drops_pending_motion(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        calls = []

        async def process(client, bot, data):
            calls.append(data["rate"])
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async with self.listen(process) as (enqueue, inbox, listener):
            enqueue(self.scratch(1))
            await asyncio.wait_for(started.wait(), .3)
            enqueue(self.scratch(2))
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.CLOSE))

            await asyncio.wait_for(asyncio.shield(listener), .3)
            self.assertTrue(cancelled.is_set())
            self.assertEqual(calls, [1])

    async def test_browser_close_cancels_only_its_active_and_pending_requests(self):
        calls = asyncio.Queue()
        cancelled = asyncio.Event()

        async def process(client, bot, data):
            if data["op"] != "updateScratch":
                return
            calls.put_nowait((data["userId"], data["rate"]))
            if data["rate"] == 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()

        async with self.listen(process) as (enqueue, _, _):
            enqueue(self.scratch(1))
            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("123", 1))
            enqueue(self.scratch(2))
            enqueue(self.scratch(3, user="124"))
            enqueue({"op": "closeConnection", "userId": "123"})

            await asyncio.wait_for(cancelled.wait(), .3)
            self.assertEqual(await asyncio.wait_for(calls.get(), .3), ("124", 3))
            self.assertTrue(calls.empty())

    async def test_expired_motion_is_dropped_and_pending_tables_are_bounded(self):
        started = asyncio.Event()
        unblock = asyncio.Event()
        received = asyncio.Event()
        drained = asyncio.Event()
        calls = []

        async def process(client, bot, data):
            if data["op"] == "updatePause":
                received.set()
                return
            calls.append((data["userId"], data["rate"]))
            if data["rate"] == 1:
                started.set()
                await unblock.wait()
            if data["rate"] == 3:
                drained.set()

        with patch("voicelink.ipc.client.MAX_PENDING_SCRATCH", 2):
            async with self.listen(process) as (enqueue, _, _):
                enqueue(self.scratch(1))
                await asyncio.wait_for(started.wait(), .3)
                enqueue(self.scratch(2, user="124"))
                enqueue(self.scratch(2, user="125"))
                enqueue({"op": "updatePause", "userId": "123"})
                await asyncio.wait_for(received.wait(), .3)
                await asyncio.sleep(.14)
                enqueue(self.scratch(3, user="126"))
                enqueue(self.scratch(3, user="124"))
                unblock.set()

                await asyncio.wait_for(drained.wait(), .3)
                self.assertEqual(calls, [("123", 1), ("124", 3)])
