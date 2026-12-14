import json
import logging
import sys
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from voicelink import Node


LOGGER = "vocard.audio_stats.test"


def native_stats(**overrides):
    return {
        "op": "stats", "players": 1, "playingPlayers": 1, "uptime": 60_000,
        "memory": {"used": 1, "free": 2, "reservable": 3, "allocated": 4},
        "cpu": {"cores": 4, "systemLoad": 0.250, "lavalinkLoad": 0.125},
        "frameStats": {"sent": 3_000, "nulled": 0, "deficit": 0},
        **overrides,
    }


class AudioStatsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.node = Node(
            pool=None, bot=SimpleNamespace(user=SimpleNamespace(id=1), add_listener=Mock()),
            host="private.example", port=2333, password="private-auth", identifier="private-node",
            session=Mock(), logger=logging.getLogger(LOGGER),
        )
        self.player = SimpleNamespace(is_playing=True, is_paused=False, _ping=42, _last_ping_update=time.time() * 1_000)
        self.node.players[456789012345678901] = self.player

    async def test_updates_run_monitor_only_for_active_players(self):
        watcher = self.node._cadence = Mock()
        self.player._update_state = AsyncMock()
        update = dict(op="playerUpdate", guildId="456789012345678901")
        await self.node._handle_payload(update)
        self.player.is_paused = True
        await self.node._handle_payload(update)
        self.node.players[1] = SimpleNamespace(is_playing=True, is_paused=False)
        await self.node._handle_payload(update)
        self.node.players[1].is_playing = False
        await self.node._handle_payload(update)
        self.assertEqual(watcher.set_active.call_args_list, [call(True), call(False), call(True), call(False)])

    async def test_native_health_sample_keeps_zeros_and_safe_fields(self):
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats(ignored="private-source-url"))
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].levelno, logging.INFO)
        message = logs.records[0].getMessage()
        for expected in ("AUDIO_PLAYBACK_STATS", "version=", "sent=3000", "nulled=0", "deficit=0",
                         "jvm_load=0.125", "system_load=0.250", "discord_ping_ms=42"):
            self.assertIn(expected, message)
        self.assertNotIn("private", message)
        self.assertNotIn("456789012345678901", message)
        self.assertEqual(self.node.stats.players_active, 1)

    @unittest.skipUnless(sys.platform == "linux", "The report writer uses Linux file locks")
    async def test_exported_frame_stats_identify_lavalink_and_keep_ping_separate(self):
        from audio_report import _event_line

        self.player._ping = 15
        with self.assertLogs(LOGGER, "INFO") as logs, patch("voicelink.pool.monotonic", side_effect=[1000, 1060]):
            await self.node._handle_payload(native_stats())
            await self.node._handle_payload(native_stats(frameStats={"sent": 2974, "nulled": 3, "deficit": 23}))

        normal, alert = [json.loads(_event_line(record)) for record in logs.records]
        self.assertEqual(normal["event"], "AUDIO_PLAYBACK_STATS")
        self.assertEqual(alert["event"], "AUDIO_FRAME_GAP")
        self.assertRegex(alert["id"], r"^[a-f0-9]{32}$")
        self.assertEqual(alert["deficit"], 23)
        for row in (normal, alert):
            self.assertEqual(row["component"], "lavalink")
            self.assertEqual(row["stage"], "audio")
            self.assertEqual(row["discord_ping_ms"], 15)
            self.assertNotIn("gap_ms", row)

    async def test_positive_nulled_warns_even_when_deficit_is_negative(self):
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats(frameStats={"sent": 3_001, "nulled": 1, "deficit": -2}))
        self.assertEqual(logs.records[0].levelno, logging.WARNING)
        self.assertRegex(logs.records[0].getMessage(), r"^AUDIO_FRAME_GAP id=[a-f0-9]{32} .+nulled=1 deficit=-2\b")

    async def test_deficit_at_threshold_warns_and_smaller_deficit_is_reported_at_info(self):
        with self.assertLogs(LOGGER, "INFO") as logs, patch("voicelink.pool.monotonic", side_effect=[1000, 1060], create=True):
            await self.node._handle_payload(native_stats(frameStats={"sent": 2_996, "nulled": 0, "deficit": 4}))
            await self.node._handle_payload(native_stats(frameStats={"sent": 2_995, "nulled": 0, "deficit": 5}))
        self.assertEqual([record.levelno for record in logs.records], [logging.INFO, logging.WARNING])
        self.assertIn("deficit=4", logs.records[0].getMessage())
        self.assertIn("deficit=5", logs.records[1].getMessage())

    async def test_sample_reports_peak_ping_and_resets_it_for_the_next_window(self):
        self.player._peak_ping = 260
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats())
        self.assertIn("ping_max_ms=260", logs.records[0].getMessage())
        self.assertIsNone(self.player._peak_ping)

    async def test_recent_seek_does_not_make_an_old_ping_fresh(self):
        self.player._last_ping_update = time.time() * 1_000 - 40_000
        self.player._last_update = time.time() * 1_000
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats())
        self.assertIn("discord_ping_ms=unknown", logs.records[0].getMessage())

    async def test_malformed_and_missing_values_are_unknown_and_never_quoted(self):
        self.player._ping = -1
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats(
                memory=None, cpu="private-secret", frameStats={"sent": True, "deficit": "private-value"},
            ))
        message = logs.records[0].getMessage()
        self.assertEqual(logs.records[0].levelno, logging.INFO)
        for key in ("sent", "nulled", "deficit", "jvm_load", "system_load", "discord_ping_ms"):
            self.assertIn(key + "=unknown", message)
        self.assertNotIn("private", message)

    async def test_ping_uses_only_recent_active_players_and_preserves_a_measured_zero(self):
        self.player._ping = 0
        for index, overrides in enumerate((
            {"is_paused": True}, {"is_playing": False}, {"_last_ping_update": 0}, {"_last_ping_update": time.time() * 1_000 - 40_000},
        )):
            self.node.players[index] = SimpleNamespace(**{
                "is_playing": True, "is_paused": False, "_last_ping_update": time.time() * 1_000, "_ping": 999, **overrides,
            })
        with self.assertLogs(LOGGER, "INFO") as logs:
            await self.node._handle_payload(native_stats(cpu={"systemLoad": float("nan"), "lavalinkLoad": 0}))
        self.assertIn("discord_ping_ms=0", logs.records[0].getMessage())
        self.assertIn("jvm_load=0.000 system_load=unknown", logs.records[0].getMessage())

    async def test_only_active_playback_reports_and_bursts_are_throttled(self):
        with self.assertNoLogs(LOGGER, "INFO"):
            await self.node._handle_payload(native_stats(playingPlayers=0))
            await self.node._handle_payload(native_stats(playingPlayers=True))
            await self.node._handle_payload({"op": "stats", "playingPlayers": None, "cpu": []})
        with self.assertLogs(LOGGER, "INFO") as logs, patch("voicelink.pool.monotonic", return_value=1000, create=True):
            for _ in range(10):
                await self.node._handle_payload(native_stats(frameStats=None))
        self.assertEqual(len(logs.records), 1)
        self.assertIn("sent=unknown nulled=unknown deficit=unknown", logs.records[0].getMessage())

    async def test_native_playback_in_another_session_does_not_log_for_a_paused_player(self):
        self.player.is_paused = True
        with self.assertNoLogs(LOGGER, "INFO"):
            await self.node._handle_payload(native_stats())

    async def test_non_object_event_is_ignored(self):
        with self.assertNoLogs(LOGGER, "INFO"):
            await self.node._handle_payload([native_stats()])
