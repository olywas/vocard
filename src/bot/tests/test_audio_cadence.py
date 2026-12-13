import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch
from uuid import UUID


class AudioCadenceTests(unittest.TestCase):
    def setUp(self):
        try:
            import audio_cadence
        except ModuleNotFoundError as error:
            self.fail(str(error))
        self.module = audio_cadence

    def test_reads_ipv4_and_optional_ipv6_counters(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        (tmp / 'snmp').write_text(
            'Ip: DefaultTTL\nIp: 64\nUdp: InDatagrams SndbufErrors OutDatagrams\nUdp: 99 5 137\n',
            encoding='ascii',
        )
        with self.module._udp_reader(tmp) as read:
            self.assertEqual(read(), (137, 5))
        (tmp / 'snmp6').write_text('Udp6SndbufErrors 7\nUdp6OutDatagrams 20\n', encoding='ascii')
        with self.module._udp_reader(tmp) as read:
            self.assertEqual(read(), (157, 12))
            (tmp / 'snmp6').write_text('Udp6OutDatagrams 25\n', encoding='ascii')
            self.assertEqual(read(), (162, None))

    def test_gap_requires_traffic_on_both_sides_and_excludes_read_boundaries(self):
        sample = self.module._Sample
        ms = 1_000_000
        window = self.module._Window(sample(0, 3 * ms, 100, 5))
        self.assertIsNone(window.observe(sample(99 * ms, 100 * ms, 100, 5)))
        self.assertIsNone(window.observe(sample(106 * ms, 110 * ms, 101, 5)))
        self.assertIsNone(window.observe(sample(169 * ms, 177 * ms, 101, 6)))
        self.assertIsNone(window.observe(sample(180 * ms, 181 * ms, 102, 6)))
        self.assertIsNone(window.observe(sample(241 * ms, 246 * ms, 102, 6)))
        self.assertEqual(window.observe(sample(250 * ms, 255 * ms, 103, 7)), 60)
        self.assertEqual(window.gaps, 1)
        self.assertEqual(window.sample_max // ms, 97)
        self.assertEqual(window.quiet_max // ms, 60)

    def test_short_groups_are_distinct_from_a_delayed_counter_read(self):
        sample = self.module._Sample
        ms = 1_000_000
        window = self.module._Window(sample(0, ms, 0, 0))
        window.observe(sample(9 * ms, 11 * ms, 1, 0))
        window.observe(sample(89 * ms, 91 * ms, 5, 0))
        self.assertEqual((window.sample_delays, window.bursts, window.burst_max), (1, 0, 0))
        window.observe(sample(99 * ms, 101 * ms, 8, 0))
        window.observe(sample(110 * ms, 111 * ms, 13, 0))
        self.assertEqual((window.bursts, window.burst_max), (2, 5))
        window.roll()
        self.assertEqual((window.sample_delays, window.bursts, window.burst_max), (0, 0, 0))
        # A long read overlaps this interval. We cannot place the group inside 20 ms.
        window.observe(sample(115 * ms, 133 * ms, 16, 0))
        window.observe(sample(138 * ms, 140 * ms, 19, 0))
        self.assertEqual(window.bursts, 0)

    def test_window_roll_preserves_gap_without_recounting_sent_packets(self):
        sample = self.module._Sample
        ms = 1_000_000
        window = self.module._Window(sample(0, 3 * ms, 0, 5))
        window.observe(sample(18 * ms, 20 * ms, 1, 5))
        window.observe(sample(70 * ms, 71 * ms, 1, 5))
        window.roll()
        self.assertEqual(window.start.out, 1)
        self.assertIsNone(window.observe(sample(85 * ms, 86 * ms, 1, 5)))
        self.assertEqual(window.observe(sample(94 * ms, 96 * ms, 2, 5)), 65)
        self.assertEqual(window.gaps, 1)

    def test_cgroup_snapshot_preserves_only_available_container_counters(self):
        tmp = Path(self.enterContext(TemporaryDirectory()))
        (tmp / 'cpu.stat').write_text('nr_throttled 12\nthrottled_usec 21000\n', encoding='ascii')
        (tmp / 'cpu.pressure').write_text('some avg10=0.01 total=3000\nfull avg10=0.00 total=500\n', encoding='ascii')
        (tmp / 'memory.current').write_text('65536\n', encoding='ascii')
        self.assertEqual(self.module._read_resources(tmp), (12, 21000, 3000, None, 65536))

    def test_pause_flushes_window_and_inactive_sampler_stops_reading(self):
        read_during_window = Event()
        summary = Event()
        reads = []

        def read(*_):
            reads.append(len(reads) + 1)
            if len(reads) >= 3:
                read_during_window.set()
            return reads[-1], 0

        class Capture(logging.Handler):
            def emit(self, record):
                if record.msg.startswith('AUDIO_UDP_WINDOW '):
                    summary.set()

        sampler = self.module.AudioCadence('1.1.2')
        self.addCleanup(sampler.close)
        logger = logging.getLogger('vocard')
        level = logger.level
        capture = Capture()
        logger.setLevel(logging.INFO)
        logger.addHandler(capture)
        self.addCleanup(logger.setLevel, level)
        self.addCleanup(logger.removeHandler, capture)
        with patch.object(self.module, '_read_udp', side_effect=read):
            sampler.set_active(True)
            self.assertTrue(read_during_window.wait(2))
            sampler.set_active(False)
            self.assertTrue(summary.wait(2))
            read_count = len(reads)
            self.assertFalse(Event().wait(0.05))
            self.assertEqual(len(reads), read_count)

    def test_unavailable_error_is_bounded_and_includes_an_incident_id(self):
        failed = Event()
        sampler = self.module.AudioCadence('1.1.2')
        self.addCleanup(sampler.close)
        with patch.object(self.module, '_read_udp', side_effect=PermissionError('private')) as read:
            with self.assertLogs('vocard', level='WARNING') as logs:
                def on_log(record):
                    original_emit(record)
                    failed.set()

                capture = logging.getLogger('vocard').handlers[0]
                original_emit = capture.emit
                with patch.object(capture, 'emit', side_effect=on_log):
                    sampler.set_active(True)
                    self.assertTrue(failed.wait(2))
                    sampler.set_active(False)
            self.assertEqual(read.call_count, 1)
        record, = logs.records
        self.assertTrue(record.msg.startswith('AUDIO_UDP_UNAVAILABLE '))
        self.assertEqual(UUID(record.args[1]).version, 4)
        self.assertEqual(record.args[2], 'PermissionError')
        self.assertNotIn('private', record.getMessage())


if __name__ == '__main__':
    unittest.main()
