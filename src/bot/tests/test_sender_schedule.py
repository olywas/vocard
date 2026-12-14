"""Linux sender measurements are optional, local to the audio process and numeric."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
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

    def test_selects_one_scheduled_worker_and_discards_ambiguous_or_idle_windows(self):
        second = self.thread("903", "QueueManagerPoo")
        self.sample(1)
        self.assertIsNone(self.schedule.active_worker)

        self.sender.write_text("1000 200 53")
        self.sample(2)
        self.assertEqual(self.schedule.active_worker, self.sender.parent)

        self.sender.write_text("1200 200 61")
        second.write_text("500 200 8")
        self.sample(3)
        self.assertIsNone(self.schedule.active_worker)

        second.write_text("600 200 9")
        self.sample(4)
        self.assertIsNone(self.schedule.active_worker)
        second.write_text("700 200 12")
        self.sample(5)
        self.assertEqual(self.schedule.active_worker, second.parent)
        self.sample(6, False)
        self.assertIsNone(self.schedule.active_worker)
    def test_sampler_publishes_worker_and_clears_ambiguous_choice_without_exporting_path(self):
        second = self.thread("903", "QueueManagerPoo")
        cadence = SimpleNamespace(choices=[], live_metrics=lambda: {})
        cadence.set_sender_worker = lambda task, now: cadence.choices.append((task, now))
        live = sampler._Sampler(cadence)
        live.next_memory = 10 * sampler.SECOND
        live.system = SimpleNamespace(sample=lambda _: {})
        with (patch.object(sampler, "monotonic_ns", side_effect=[sampler.SECOND * n for n in (1, 2, 3)]),
              patch.object(audio_live, "write_sample") as output):
            live.write({"playing": True}, None)
            self.sender.write_text("200 200 53")
            live.write({"playing": True}, None)
            self.sender.write_text("300 200 100")
            second.write_text("200 200 4")
            live.write({"playing": True}, None)

        self.assertEqual(cadence.choices, [
            (None, sampler.SECOND), (self.sender.parent, 2 * sampler.SECOND), (None, 3 * sampler.SECOND),
        ])
        self.assertEqual(output.call_count, 3)
        self.assertNotIn(str(self.sender.parent), repr(output.call_args_list))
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
