"""Linux sender measurements are optional, local to the audio process and numeric."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio_live
import audio_sampler as sampler


class SenderTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(sampler, "PROC", self.base))
        self.enterContext(patch.dict("os.environ", {"VOCARD_LAVALINK_PID": "900"}))
        self.sender = self.thread("901", "QueueManagerPoo")
        self.other = self.thread("902", "unrelated")
        self.schedule = sampler._SenderSchedule()

    def thread(self, tid, name):
        task = self.base / "900" / "task" / tid
        task.mkdir(parents=True)
        (task / "comm").write_text(name + "\n")
        stat = task / "schedstat"
        stat.write_text("100 200 3\n")
        return stat

    def sample(self, t, playing=True):
        return self.schedule.sample(t * sampler.SECOND, playing)

    def test_pool_deltas_and_report_without_java_snapshot(self):
        second = self.thread("903", "QueueManagerPoo")
        self.assertEqual(self.sample(1), {})
        self.other.write_text("500000000 1000000000 90")
        self.sender.write_text("1500100 172000200 53")
        second.write_text("500100 1000200 4")
        values = self.sample(2)
        self.assertEqual(values, dict(sender_wait_ms=173, sender_run_ms=2, sender_slices=51,
                                      sender_interval_ms=1000))
        report = self.base / "audio"
        audio_live.write_sample(values, path=report, jvm=self.base)
        row, = audio_live.read_samples(report)
        self.assertEqual({key: row[key] for key in values}, values)
        self.assertLess(audio_live.SLOTS * audio_live.RECORD.size, 1024**2)

    def test_do_not_bridge_idle_invalid_or_stale_samples(self):
        self.assertFalse(self.sample(1))
        self.assertFalse(self.sample(2, False))
        self.assertFalse(self.sample(3))
        self.assertFalse(self.sample(9))
        self.sender.write_text("10 10 1")
        self.assertFalse(self.sample(10))
        self.sender.write_text("5 9 -3")
        self.assertFalse(self.sample(11))
        self.sender.write_text("invalid")
        self.assertFalse(self.sample(12))
        self.sender.write_text("12 10 3")
        self.assertFalse(self.sample(13))
        self.sender.write_text("13 12 4")
        self.assertEqual(self.sample(14)["sender_slices"], 1)
        self.sender.with_name("comm").write_text("reused")
        self.assertFalse(self.sample(15))

    def test_unavailable_or_invalid_process_and_late_thread(self):
        for pid in ("", "90/0", "999", "0", "9" * 400):
            with patch.dict("os.environ", {"VOCARD_LAVALINK_PID": pid}):
                self.assertFalse(sampler._SenderSchedule().sample(sampler.SECOND, True))
        self.sender.with_name("comm").write_text("other")
        self.assertFalse(self.sample(1))
        self.sender.with_name("comm").write_text("QueueManagerPoo")
        self.assertFalse(self.sample(7))
        self.sender.write_text("101 201 5")
        self.assertEqual(self.sample(8)["sender_slices"], 2)
