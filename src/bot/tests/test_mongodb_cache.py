import asyncio
import copy
import unittest
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import patch

from voicelink import MongoDBHandler


class Collection:
    def __init__(self, documents):
        self.documents = documents
        self.update_started = asyncio.Event()
        self.allow_update = asyncio.Event()

    async def find_one(self, filter_):
        return copy.deepcopy(self.documents.get(filter_["_id"]))

    async def update_one(self, filter_, operations, **_kwargs):
        self.update_started.set()
        await self.allow_update.wait()
        self.documents[filter_["_id"]].update(copy.deepcopy(operations["$set"]))
        return SimpleNamespace(modified_count=1)


class MongoDBCacheTests(unittest.IsolatedAsyncioTestCase):
    def test_default_cleanup_checks_for_expired_profiles_at_least_once_a_minute(self):
        from cogs.task import Task
        self.assertGreater(Task.cache_cleaner.seconds, 0)
        self.assertLessEqual(Task.cache_cleaner.seconds, 60)

    async def asyncSetUp(self):
        self.now = 0
        self.users = Collection({1: {"_id": 1, "history": ["original"]}, 2: {"_id": 2}, 3: {"_id": 3}})
        self.settings = Collection({1: {"_id": 1, "lang": "pl"}})
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now)
        self.enterContext(patch("voicelink.mongodb.time", clock))
        self.enterContext(patch.multiple(
            MongoDBHandler, _users_db=self.users, _settings_db=self.settings,
            _users_buffer=OrderedDict(), _settings_buffer=OrderedDict(),
            _lock=asyncio.Lock(), _MAX_USER_CACHE_SIZE=2,
        ))

    async def test_cleanup_reloads_idle_users_and_retains_recent_reads(self):
        await MongoDBHandler.get_user(1)
        await MongoDBHandler.get_user(2)
        self.now = 250
        await MongoDBHandler.get_user(2)
        self.users.documents[1]["history"] = ["persisted"]
        self.users.documents[2]["history"] = ["uncached"]

        self.now = 301
        await MongoDBHandler.cleanup_cache()

        self.assertNotIn(1, MongoDBHandler._users_buffer)
        self.assertEqual(await MongoDBHandler.get_user(1, d_type="history"), ["persisted"])
        self.assertEqual(await MongoDBHandler.get_user(2, d_type="history"), [])

    async def test_user_access_does_not_extend_settings_with_the_same_id(self):
        await MongoDBHandler.get_settings(1)
        self.now = 250
        await MongoDBHandler.get_user(1)
        self.now = 301

        await MongoDBHandler.cleanup_cache()

        self.assertEqual(MongoDBHandler.get_cached_settings(1), {})
        self.assertEqual(await MongoDBHandler.get_user(1, d_type="history"), ["original"])

    async def test_user_cache_is_bounded_between_periodic_cleanups(self):
        await MongoDBHandler.get_user(1)
        await MongoDBHandler.get_user(2)
        await MongoDBHandler.get_user(1)
        await MongoDBHandler.get_user(3)
        self.users.documents[2]["history"] = ["newly loaded"]

        self.assertEqual(await MongoDBHandler.get_user(2, d_type="history"), ["newly loaded"])

    async def test_cleanup_waits_for_an_in_flight_write(self):
        await MongoDBHandler.get_user(1)
        write = asyncio.create_task(MongoDBHandler.update_user(1, {"$set": {"history": ["saved"]}}))
        await asyncio.wait_for(self.users.update_started.wait(), timeout=1)
        self.now = 301
        cleanup = asyncio.create_task(MongoDBHandler.cleanup_cache())
        await asyncio.sleep(0)
        try:
            self.assertFalse(cleanup.done())
        finally:
            self.users.allow_update.set()
            changed, _ = await asyncio.gather(write, cleanup)

        self.assertTrue(changed)
        self.assertEqual(self.users.documents[1]["history"], ["saved"])
        self.assertEqual(await MongoDBHandler.get_user(1, d_type="history"), ["saved"])

    async def test_write_reloads_the_document_if_parallel_reads_evict_it(self):
        await MongoDBHandler.get_user(1)
        self.users.documents[1]["history"] = ["persisted"]

        async with MongoDBHandler._lock:
            write = asyncio.create_task(MongoDBHandler.update_user(1, {"$set": {"inbox": ["saved"]}}))
            other_reads = [asyncio.create_task(MongoDBHandler.get_user(user_id)) for user_id in (2, 3)]
            await asyncio.sleep(0)
        self.users.allow_update.set()
        await asyncio.gather(write, *other_reads)

        expected = {"_id": 1, "history": ["persisted"], "inbox": ["saved"]}
        self.assertEqual(self.users.documents[1], expected)
        self.assertEqual(await MongoDBHandler.get_user(1), expected)

    async def test_cancelled_write_discards_uncommitted_cache_changes(self):
        write = asyncio.create_task(MongoDBHandler.update_user(1, {"$set": {"history": ["unsaved"]}}))
        await asyncio.wait_for(self.users.update_started.wait(), timeout=1)
        write.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await write

        self.assertEqual(await MongoDBHandler.get_user(1, d_type="history"), ["original"])
