import asyncio
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

from voicelink import Player, Track
from voicelink.ipc.methods import removeTrack
from voicelink.queue import Queue


class QueueRemovalTests(unittest.IsolatedAsyncioTestCase):
    def make_queue(self):
        queue = Queue(30, True, lambda name: name)
        first = Track(track_id="repeat", info={"title": "Repeat"}, requester=SimpleNamespace(id=1))
        second = Track(track_id="repeat", info={"title": "Repeat"}, requester=SimpleNamespace(id=2))
        middle = Track(track_id="middle", info={"title": "Middle"}, requester=SimpleNamespace(id=3))
        for track in (first, middle, second):
            queue.put(track)
        queue.get()
        return queue, first, middle, second

    async def test_removal_preserves_earlier_equal_occurrence_and_uses_absolute_index_in_reply(self):
        queue, first, middle, second = self.make_queue()
        player = self.make_player(queue)
        result = await removeTrack(player, SimpleNamespace(id=1), {"op": "removeTrack", "index": 2, "trackId": "repeat", "userId": "1"})
        self.assertIsNone(result)
        self.assertIs(queue._queue[0], first)
        self.assertIs(queue._queue[1], middle)
        self.assertEqual(len(queue._queue), 2)
        player.send_ws.assert_awaited_once()
        self.assertEqual(player.send_ws.await_args.args[0]["indexes"], [2])

    async def test_reordered_or_invalid_position_refuses_removal_and_reports_refreshable_error(self):
        for index, expected in ((1, "repeat"), (99, "repeat"), (-1, "repeat"), (True, "middle"), (1, None)):
            with self.subTest(index=index, expected=expected):
                queue, first, middle, second = self.make_queue()
                player = self.make_player(queue)
                error = await removeTrack(player, SimpleNamespace(id=1), {
                    "op": "removeTrack", "index": index, "trackId": expected, "userId": "1",
                })
                self.assertEqual(error["op"], "errorMsg")
                self.assertEqual(error["code"], "IPC_QUEUE_REMOVE_CHANGED")
                self.assertRegex(error["reference"], r"^[0-9a-f]{32}$")
                self.assertEqual([id(track) for track in queue._queue], [id(first), id(middle), id(second)])
                player.send_ws.assert_not_awaited()

    async def test_request_without_track_id_keeps_legacy_range_and_member_filter(self):
        queue, first, middle, second = self.make_queue()
        player = self.make_player(queue)
        result = await removeTrack(player, SimpleNamespace(id=1), {"op": "removeTrack", "index": 1, "index2": 1, "userId": "1"})
        self.assertIsNone(result)
        self.assertEqual([id(track) for track in queue._queue], [id(first), id(second)])
        queue.remove(0, 1, second.requester)
        self.assertEqual([id(track) for track in queue._queue], [id(first)])

    async def test_listener_cannot_use_either_removal_trigger(self):
        queue, first, middle, second = self.make_queue()
        player = self.make_player(queue)
        player.is_privileged.return_value = False
        result = await removeTrack(player, SimpleNamespace(id=1), {
            "op": "removeTrack", "index": 2, "trackId": "repeat", "userId": "1",
        })
        self.assertEqual(result["op"], "errorMsg")
        self.assertIn("DJ", result["msg"])
        self.assertEqual([id(track) for track in queue._queue], [id(first), id(middle), id(second)])
        player.send_ws.assert_not_awaited()

    def test_move_after_playback_uses_selected_equal_occurrence(self):
        queue, first, middle, second = self.make_queue()
        moved = queue.move(2, 1)
        self.assertIs(moved, second)
        self.assertEqual([id(track) for track in queue._queue], [id(first), id(second), id(middle)])

    @staticmethod
    def make_player(queue):
        player = SimpleNamespace(
            queue=queue, is_privileged=Mock(return_value=True), _play_lock=asyncio.Lock(),
            _invalidate_recommendations=Mock(), is_ipc_connected=True, send_ws=AsyncMock(),
        )
        player.remove_track = MethodType(Player.remove_track, player)
        player._wake_transition = MethodType(Player._wake_transition, player)
        return player
