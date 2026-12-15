"""Retention, privacy and measurements shared by both processes."""
from pathlib import Path
from struct import Struct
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

    def test_pacer_window_counters_are_optional_bounded_and_not_repeated(self):
        metrics = {"pacer_sent": 51, "pacer_send_errors": 2, "pacer_fallbacks": 1, "pacer_active": 1}
        packet = {"schema": 1, "sampled_at_ms": self.start, "interval_ms": 1250, **metrics}
        live = self.jvm / "live.json"
        live.write_text(json.dumps(packet))
        self.write(self.start)
        self.write(self.start + 1000)
        packet.update(sampled_at_ms=self.start + 2000, pacer_sent=65535, pacer_send_errors=1.5,
                      pacer_fallbacks=0, pacer_active=0)
        live.write_text(json.dumps(packet))
        self.write(self.start + 2000)
        packet.update(sampled_at_ms=self.start + 3000, pacer_active=2, pacer_fallbacks=True)
        live.write_text(json.dumps(packet))
        self.write(self.start + 3000)
        first, repeated, idle, invalid = audio_live.read_samples(self.audio, now_ms=self.start + 3000)
        self.assertEqual({name: first.get(name) for name in metrics}, metrics)
        self.assertFalse(metrics.keys() & repeated.keys())
        self.assertEqual({name: idle[name] for name in metrics if name in idle},
                         {"pacer_active": 0, "pacer_fallbacks": 0})
        self.assertFalse(metrics.keys() & invalid.keys())

    def test_koe_misses_deferred_and_silence_packets_are_separate_from_v4_counts(self):
        self.audio.mkdir(mode=0o700)
        old = Struct("<QQ16s19d25fHHHB")
        previous = self.audio / "samples-v4.bin"
        previous.touch(mode=0o600)
        with previous.open("r+b") as f:
            f.seek(old.size * (self.start // 1000 % 3600))
            f.write(old.pack(self.start, self.start, b"1.4.2", *([-1] * 44), 50, 0, 0, 1))
        metrics = {"koe_deferred_misses": 2, "koe_silence_frames": 5, "pacer_sent": 50}
        (self.jvm / "live.json").write_text(json.dumps({
            "schema": 1, "sampled_at_ms": self.start + 1000, "interval_ms": 1000, **metrics}))
        self.write(self.start + 1000, playing=True)
        self.write(self.start + 2000, playing=False)
        before, current, repeated = audio_live.read_samples(self.audio, now_ms=self.start + 2000)
        self.assertEqual(before["pacer_sent"], 50)
        self.assertNotIn("koe_silence_frames", before)
        self.assertEqual({key: current.get(key) for key in metrics}, metrics)
        self.assertIs(current["playing"], True)
        self.assertIs(repeated["playing"], False)
        self.assertFalse(metrics.keys() & repeated.keys())

    def test_new_ring_preserves_old_samples_and_replaces_overlapping_seconds(self):
        self.audio.mkdir(mode=0o700)
        old = Struct("<QQ16s19d25f")
        old_ring = self.audio / "samples-v3.bin"
        old_ring.touch(mode=0o600)
        with old_ring.open("r+b") as f:
            for i, ping in enumerate((7, 8)):
                stamp = self.start + i * 1000
                f.seek(old.size * (stamp // 1000 % 3600))
                f.write(old.pack(stamp, 0, b"1.1.2", ping, *([-1] * 43)))
        self.write(self.start + 1100, bot_ping_ms=14)
        self.assertEqual(old_ring.stat().st_size, 568)
        rows = audio_live.read_samples(self.audio, now_ms=self.start + 1100)
        self.assertEqual([row.get("bot_ping_ms") for row in rows], [7, 14])
        self.assertFalse(any("pacer_sent" in row for row in rows))
