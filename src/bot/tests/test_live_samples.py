"""Retention, privacy and measurements shared by both processes."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import audio_live


class LiveSamples(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.jvm = self.base / "jvm"
        self.jvm.mkdir(mode=0o700)
        self.audio = self.base / "audio"
        self.start = 1_800_000_000_000

    def write(self, milliseconds, **data):
        audio_live.write_sample(data, path=self.audio, jvm=self.jvm, now_ms=milliseconds)

    def test_sliding_hour_without_open_browser_and_sparse_read(self):
        for i in range(3617):
            self.write(self.start + i * 1000, memory_bytes=i, playing=False)
        now = self.start + 3616 * 1000
        all_rows = audio_live.read_samples(self.audio, now_ms=now)
        self.assertEqual(len(all_rows), 3600)
        self.assertEqual([r["memory_bytes"] for r in all_rows], list(range(17, 3617)))
        self.assertLess(sum(p.stat().st_size for p in self.audio.iterdir()), 1024 * 1024)
        self.assertEqual(audio_live.read_samples(self.audio, now_ms=now, seconds=15), all_rows[-15:])
        self.assertEqual(audio_live.read_samples(self.audio, now_ms=now + 3600001), [])

    def test_no_interpolation_or_exposure_of_strings(self):
        self.write(self.start, playing=True, quiet_max_ms=0, bot_ping_ms=float("nan"),
                   discord_ping_ms=-1, url="private", opus_fps=99, cpu_pct="private")
        self.write(self.start + 9000, playing=False)
        rows = audio_live.read_samples(self.audio, now_ms=self.start + 9000)
        self.assertEqual(len(rows), 2)
        self.assertNotIn("private", json.dumps(rows))
        self.assertTrue(rows[0]["playing"])
        self.assertEqual(rows[0]["quiet_max_ms"], 0)
        self.assertFalse({"discord_ping_ms", "cpu_pct", "bot_ping_ms", "opus_fps"}.intersection(rows[0]))
        self.assertNotIn("quiet_max_ms", rows[1])

    def test_jvm_rates_expiry_no_duplicate_measurement(self):
        packet = {"schema": 1, "sampled_at_ms": self.start, "interval_ms": 1250,
                  "opus_frames": 60, "opus_bytes": 10000, "opus_encode_calls": 0,
                  "opus_passthrough_packets": 60, "source_bytes": 12000,
                  "peak_opus_encode_ms": 0, "max_gap_ms": 31, "buffer_ms": 6300,
                  "secret": "private"}
        (self.jvm/"live.json").write_text(json.dumps(packet))
        self.write(self.start + 50, playing=True)
        self.write(self.start + 1050, playing=True)
        self.write(self.start + 9050, playing=True)
        rows = audio_live.read_samples(self.audio, now_ms=self.start + 9050)
        expected = dict(opus_fps=48, opus_bps=8000, encode_fps=0, passthrough_fps=48,
                        source_bps=9600, max_gap_ms=31, buffer_ms=6300)
        for k, v in expected.items():
            self.assertEqual(rows[0][k], v)
        self.assertNotIn("secret", rows[0])
        self.assertNotIn("opus_fps", rows[1])
        self.assertNotIn("opus_fps", rows[2])

    def test_unavailable_java_does_not_hide_bot_or_follow_symlinks(self):
        (self.jvm / "live.json").write_text('{"schema": 1,')
        self.write(self.start, bot_ping_ms=14)
        self.assertEqual(audio_live.read_samples(self.audio, now_ms=self.start)[0]["bot_ping_ms"], 14)
        link = self.base/"link"
        link.symlink_to(self.audio)
        with self.assertRaises(OSError):
            audio_live.read_samples(link, now_ms=self.start)

    def test_sender_timings_share_the_frame_window_and_are_not_repeated(self):
        metrics = {
            "koe_queue_remaining_min": 0, "koe_queue_remaining_max": 15,
            "koe_poll_ticks": 45, "koe_queue_full_ticks": 3, "koe_transport_blocked_ticks": 0,
            "koe_dave_blocked_ticks": 1, "koe_udp_packets_queued": 42, "koe_udp_queue_rejected": 0,
            "koe_poll_gap_ms": 180.255, "koe_poll_to_provide_ms": 0.1, "koe_provide_ms": 0.02,
            "koe_write_ms": 0.004, "koe_ready_to_queue_ms": 3.987, "koe_ready_to_next_poll_ms": 175.235,
        }
        packet = {"schema": 1, "sampled_at_ms": self.start, "interval_ms": 1000, **metrics}
        (self.jvm / "live.json").write_text(json.dumps(packet))
        self.write(self.start)
        self.write(self.start + 1000)
        first, second = audio_live.read_samples(self.audio, now_ms=self.start + 1000)
        self.assertEqual({name: first.get(name) for name in metrics}, metrics)
        self.assertFalse(metrics.keys() & second.keys())
