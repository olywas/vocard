import asyncio
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from collections import OrderedDict
from unittest.mock import patch

from motor.motor_asyncio import AsyncIOMotorClient

from voicelink import MongoDBHandler


@unittest.skipUnless(shutil.which("mongod"), "requires the MongoDB binary included in the bot image")
class HistoryStorageTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        server = subprocess.Popen(
            ["mongod", "--bind_ip", "127.0.0.1", "--port", str(cls.port), "--dbpath", temporary.name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        def stop_server():
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()

        cls.addClassCleanup(stop_server)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and server.poll() is None:
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=0.1):
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("The isolated MongoDB did not start")

    async def asyncSetUp(self):
        client = AsyncIOMotorClient(f"mongodb://127.0.0.1:{self.port}", serverSelectionTimeoutMS=2000)
        self.addCleanup(client.close)
        self.users = client.history_tests[self._testMethodName]
        patcher = patch.multiple(MongoDBHandler, _users_db=self.users, _users_buffer=OrderedDict(), _lock=asyncio.Lock())
        patcher.start()
        self.addCleanup(patcher.stop)

    async def append(self, song):
        return await MongoDBHandler.update_user(1, {"$push": {"history": {"$each": [song], "$slice": -25}}})

    async def test_preserves_corrupt_history_on_write_and_recovers_the_cache(self):
        original = {"legacy": ["old", 7]}
        await self.users.insert_one({"_id": 1, "history": original, "playlist": {"200": "keep"}, "inbox": ["keep"]})
        self.assertEqual((await MongoDBHandler.get_user(1))["history"], original)
        self.assertTrue(await self.append("new"))
        self.assertEqual(await self.users.find_one({"_id": 1}), {
            "_id": 1, "history": ["new"], "playlist": {"200": "keep"}, "inbox": ["keep"], "_history_backup": [original],
        })
        self.assertEqual((await MongoDBHandler.get_user(1))["history"], ["new"])

    async def test_repair_uses_the_persisted_value_even_with_a_healthy_cache(self):
        await self.users.insert_one({"_id": 1, "history": ["stale"], "_history_backup": ["previous"]})
        await MongoDBHandler.get_user(1)
        await self.users.update_one({"_id": 1}, {"$set": {"history": None}})
        await asyncio.gather(self.append("first"), self.append("second"))
        self.assertEqual(await self.users.find_one({"_id": 1}), {
            "_id": 1, "history": ["first", "second"], "_history_backup": ["previous", None],
        })

    async def test_valid_history_is_trimmed_without_changing_other_fields(self):
        history = [f"song-{number}" for number in range(25)]
        await self.users.insert_one({"_id": 1, "history": history, "_history_backup": ["previous"]})
        self.assertTrue(await self.append("$literal-title"))
        self.assertEqual(await self.users.find_one({"_id": 1}), {
            "_id": 1, "history": history[1:] + ["$literal-title"], "_history_backup": ["previous"],
        })

    async def test_missing_history_starts_without_an_archive_field(self):
        await self.users.insert_one({"_id": 1, "playlist": {}})
        self.assertTrue(await self.append("new"))
        self.assertEqual(await self.users.find_one({"_id": 1}), {"_id": 1, "playlist": {}, "history": ["new"]})
