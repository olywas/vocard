import asyncio
from importlib import import_module
import logging
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


class LiveCadenceTests(unittest.TestCase):
    def setUp(self):
        import audio_cadence
        self.assertTrue(hasattr(audio_cadence, "_LiveWindow"), "UDP live measurements are missing")
        self.module = audio_cadence

    def test_in_progress_gap_keeps_its_duration_across_the_window_boundary(self):
        sample = self.module._Sample
        ms = self.module.MS
        window = self.module._LiveWindow(sample(0, 3 * ms, 100, 5))
        window.observe(sample(100 * ms, 110 * ms, 101, 5))
        window.observe(sample(996 * ms, 998 * ms, 101, 6))
        window.observe(sample(1097 * ms, 1100 * ms, 101, 7))
        window.observe(sample(1196 * ms, 1198 * ms, 101, 7))
        metrics = window.metrics(1200 * ms)
        self.assertEqual(metrics["quiet_max_ms"], 1086)
        self.assertEqual(metrics["sample_max_ms"], 888)
        self.assertEqual(metrics["udp_pps"], 0)
        self.assertEqual(metrics["sndbuf_errors"], 1)

    def test_ongoing_probe_delay_does_not_inflate_confirmed_udp_silence(self):
        sample = self.module._Sample
        ms = self.module.MS
        window = self.module._LiveWindow(sample(0, 2 * ms, 22, None))
        window.observe(sample(20 * ms, 23 * ms, 22, None))
        metrics = window.metrics(200 * ms)
        self.assertEqual(metrics["quiet_max_ms"], 18)
        self.assertEqual(metrics["sample_max_ms"], 177)
        self.assertNotIn("sndbuf_errors", metrics)
        self.assertNotIn("udp_pps", window.metrics(2000 * ms))

    def test_datagram_rate_uses_measured_time(self):
        sample = self.module._Sample
        ms = self.module.MS
        window = self.module._LiveWindow(sample(0, 0, 22, 3))
        window.observe(sample(200 * ms, 200 * ms, 32, 3))
        self.assertEqual(window.metrics(201 * ms)["udp_pps"], 50)


class SystemMetricsTests(unittest.TestCase):
    def setUp(self):
        audio_sampler = load_sampler(self)
        root = Path(self.enterContext(TemporaryDirectory()))
        self.network = root / "dev"
        self.cgroup = root / "cgroup"
        self.cgroup.mkdir()
        self.sampler = audio_sampler._SystemSampler(self.network, self.cgroup)

    def write_network(self, *interfaces):
        rows = ["Inter-| Receive | Transmit", "face |bytes packets | bytes packets"]
        rows.extend(f" {name}: {received} 0 0 0 0 0 0 0 {sent} 0 0 0 0 0 0 0"
                    for name, received, sent in interfaces)
        self.network.write_text("\n".join(rows), encoding="ascii")

    def write_cgroup(self, usage, memory):
        (self.cgroup / "cpu.stat").write_text(f"usage_usec {usage}\nnr_throttled 12\n", encoding="ascii")
        (self.cgroup / "memory.current").write_text(f"{memory}\n", encoding="ascii")

    def test_uses_actual_interval_and_excludes_loopback(self):
        self.write_network(("lo", 0, 0), ("eth0", 10_000, 20_000), ("eth1", 100, 200))
        self.write_cgroup(120_000, 65536)
        self.assertEqual(self.sampler.sample(1_000_000_000), {"memory_bytes": 65536})
        self.write_network(("lo", 5_000_000, 4_000_000), ("eth0", 12_500, 20_500), ("eth1", 1600, 2700))
        self.write_cgroup(3_120_000, 65336)
        self.assertEqual(self.sampler.sample(3_000_000_000), {
            "memory_bytes": 65336, "rx_bps": 2000, "tx_bps": 1500, "cpu_pct": 150,
        })

    def test_omits_missing_or_reset_counters_until_a_new_baseline_exists(self):
        self.write_network(("eth0", 900, 2000))
        self.write_cgroup(420_000, 32768)
        self.sampler.sample(1_000_000_000)
        self.network.write_text("bad counter data", encoding="ascii")
        self.write_cgroup(12_000, "unknown")
        self.assertEqual(self.sampler.sample(2_000_000_000), {})
        self.write_network(("eth0", 1200, 2500))
        self.assertEqual(self.sampler.sample(3_000_000_000), {"cpu_pct": 0.0})
        self.write_network(("eth0", 100, 2700))
        self.assertEqual(self.sampler.sample(4_000_000_000), {"cpu_pct": 0.0, "tx_bps": 200.0})


class BotMetricsTests(unittest.TestCase):
    def setUp(self):
        self.module = load_sampler(self)
        self.now = 1_000_000
        self.bot = SimpleNamespace(latency=0.048, ws=SimpleNamespace(open=True))
        self.node = SimpleNamespace(bot=self.bot, is_connected=True, players={})

    def test_last_voice_ping_is_reported_in_milliseconds_with_growing_age(self):
        self.node.players[40] = SimpleNamespace(is_playing=True, is_paused=True, is_connected=True,
                                                _last_ping_update=999_555, _ping=37, ping=0.04)
        metrics = self.module._bot_metrics(self.node, self.now, 30_000)
        self.assertEqual(metrics, {"playing": False, "bot_ping_ms": 48, "discord_ping_ms": 37,
                                   "voice_age_ms": 445})
        metrics = self.module._bot_metrics(self.node, self.now + 1000, 30_000)
        self.assertEqual(metrics["voice_age_ms"], 1445)
        self.assertEqual(metrics["discord_ping_ms"], 37)

    def test_omits_invalid_gateway_and_stale_or_disconnected_voice(self):
        self.bot.ws.open = False
        self.node.players[40] = SimpleNamespace(is_playing=True, is_paused=False, is_connected=True,
                                                _last_ping_update=950_000, _ping=67)
        self.node.players[41] = SimpleNamespace(is_playing=False, is_paused=False, is_connected=False,
                                                _last_ping_update=999_000, _ping=13)
        self.node.players[42] = SimpleNamespace(is_playing=False, is_paused=False, is_connected=True,
                                                _last_ping_update=999_500, _ping=-1)
        self.assertEqual(self.module._bot_metrics(self.node, self.now, 30_000), {"playing": True})


class SamplerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def test_idle_memory_breakdown_is_rate_limited_private_and_optional(self):
        import audio_report
        import json
        module = load_sampler(self)
        tmp = Path(self.enterContext(TemporaryDirectory()))
        group = tmp / 'group'
        group.mkdir()
        (group / 'memory.current').write_text('16384\n')
        (group / 'memory.stat').write_text('shmem 256\nfile 4096\nother 123\nanon 8192\n')
        (group / 'memory.events').write_text('oom_kill 2\noom 3\nhigh 7\n')
        for pid in ('self', '40', '41'):
            (tmp / pid).mkdir()
            (tmp / pid / 'status').write_text('Name:\tprivate\nRssAnon:\t  4 kB\n')
        (tmp / '41' / 'status').write_text('RssAnon: bad kB\n')
        with patch.object(module, 'PROC', tmp), patch.dict(os.environ, {
            'VOCARD_LAVALINK_PID': '40', 'VOCARD_DASHBOARD_PID': '41',
            'VOCARD_MONGO_PID': '42', 'VOCARD_CIPHER_PID': '../self',
        }), patch('audio_live.write_sample') as writer, patch.object(module, 'monotonic_ns',
            side_effect=[0, 29_000_000_000, 30_000_000_000]):
            sampler = module._Sampler(None)
            sampler.system = module._SystemSampler(tmp / 'dev', group)
            with self.assertLogs('vocard', level='INFO') as logs:
                sampler.write({'playing': False}, None)
                sampler.write({'playing': False}, None)
                (group / 'memory.stat').unlink()
                sampler.write({'playing': False}, None)
            self.assertEqual(writer.call_count, 3)
        records = [audio_report._event_line(r) for r in logs.records]
        self.assertEqual(len(records), 2)
        first, second = map(json.loads, records)
        self.assertEqual(first['event'], 'AUDIO_MEMORY')
        self.assertEqual(first['memory_bytes'], 16384)
        self.assertFalse(first['playing'])
        self.assertEqual(first['anon_bytes'], 8192)
        self.assertEqual(first['file_bytes'], 4096)
        self.assertEqual(first['shmem_bytes'], 256)
        self.assertEqual(first['oom_kill_count'], 2)
        self.assertEqual(first['oom_count'], 3)
        self.assertEqual(first['high_count'], 7)
        self.assertEqual(first['bot_anon_bytes'], 4096)
        self.assertEqual(first['lavalink_anon_bytes'], 4096)
        for key in ('mongo_anon_bytes', 'cipher_anon_bytes', 'dashboard_anon_bytes', 'other'):
            self.assertNotIn(key, first)
        self.assertNotIn('private', str(logs.output))
        self.assertNotIn('anon_bytes', second)
        self.assertEqual(second['memory_bytes'], 16384)

    def test_deadlines_avoid_utc_slot_collisions_from_small_timer_jitter(self):
        sampler = load_sampler(self)
        for start in [0.001, 12.499, 31.500, 300.999]:
            first = start + sampler._first_delay(start)
            self.assertAlmostEqual(first % 1, 0.5)
            ticks = [int(first + k + error) for k, error in enumerate([-0.001, 0.001, -0.001, 0.001])]
            self.assertEqual(len(set(ticks)), 4)

    async def test_real_node_samples_while_idle_and_stops_on_disconnect(self):
        from voicelink import Node
        audio_sampler = load_sampler(self)

        loop = asyncio.get_running_loop()
        got_two = asyncio.Event()
        rows = []

        def write(metrics):
            rows.append((get_ident(), metrics))
            if len(rows) == 2:
                loop.call_soon_threadsafe(got_two.set)

        bot = SimpleNamespace(user=SimpleNamespace(id=1), ws=SimpleNamespace(open=True), latency=0.052,
                              loop=loop, add_listener=Mock())
        with patch.dict(os.environ, {"VOCARD_RELEASE": "test-version"}):
            node = Node(pool=None, bot=bot, host="127.0.0.1", port=2333, password="local-test",
                        identifier="test", session=Mock(), logger=logging.getLogger(__name__))
        self.addAsyncCleanup(node.disconnect)
        node._open_websocket = AsyncMock(return_value=(False, []))
        keep_listening = asyncio.Event()

        async def hold_connection(_):
            await keep_listening.wait()

        node._listen = hold_connection
        writer_module = SimpleNamespace(write_sample=write)
        with patch.dict(sys.modules, {"audio_live": writer_module}), patch.object(audio_sampler, "SAMPLE_SECONDS", 0.05):
            await node.connect()
            await node.connect()
            await asyncio.wait_for(got_two.wait(), 2)
            await node.disconnect()
            row_count = len(rows)
            await asyncio.sleep(0.12)
        self.assertEqual(row_count, 2)
        self.assertEqual(len(rows), row_count)
        for thread_id, metrics in rows:
            self.assertNotEqual(thread_id, get_ident())
            self.assertIs(metrics["playing"], False)
            self.assertEqual(metrics["bot_ping_ms"], 52)
            self.assertGreaterEqual(metrics["loop_lag_ms"], 0.0)
            self.assertNotIn("discord_ping_ms", metrics)
            self.assertNotIn("quiet_max_ms", metrics)

def load_sampler(test):
    try:
        return import_module("audio_sampler")
    except ModuleNotFoundError as error:
        test.fail(f"Audio sampler is missing: {error.name}")


if __name__ == "__main__":
    unittest.main()
