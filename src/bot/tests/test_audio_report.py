import json
import logging
import os
import stat
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import audio_live
import audio_report


class AudioReportTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory())
        self.directory = Path(scratch) / 'diagnostics'

    def record(self, message, *args, name='vocard.audio'):
        return logging.LogRecord(name, logging.INFO, '', 0, message, args, None)

    def handler(self):
        handler = audio_report.AudioReportHandler(self.directory)
        self.addCleanup(handler.close)
        return handler

    def read(self):
        return [json.loads(line) for line in audio_report.read_report(self.directory)]

    def test_source_recovery_records_outcome_and_position_without_url(self):
        handler = self.handler()
        for outcome in ("resumed", "failed"):
            handler.handle(self.record(
                'AUDIO_SOURCE_RECOVERY component=player source=youtube position_ms=%s expected_end_ms=%s outcome=%s error=%s',
                166884, 178166, outcome, 'https://private.test',
            ))
        handler.close()
        events = self.read()
        self.assertEqual([e["outcome"] for e in events], ["resumed", "failed"])
        for event in events:
            self.assertEqual(event["position_ms"], 166884)
            self.assertNotIn("error", event)

    def compact_paths(self):
        self.directory.mkdir(mode=0o700)
        jvm = self.directory.with_name('jvm')
        jvm.mkdir(mode=0o700)
        return patch.multiple(audio_report, EXCHANGE_DIR=self.directory.parent, REPORT_DIR=self.directory, JVM_DIR=jvm)

    def inherited_file_opener(self):
        open_file, chmod = os.open, os.fchmod

        def open_with_inheritance(path, flags, mode=0o777, *, dir_fd=None):
            fd = open_file(path, flags, mode, dir_fd=dir_fd)
            if flags & os.O_CREAT:
                chmod(fd, 0o770)
            return fd

        return open_with_inheritance

    def test_compact_events_and_samples_use_private_mode_after_inheritance(self):
        chmod = os.fchmod
        jvm = self.directory.with_name('jvm')
        timestamp = 1_800_000_000_000
        line = b'{"event":"AUDIO_VOICE_PING","time":"2026-12-13T21:15:00.000+00:00","discord_ping_ms":47}\n'
        with (self.compact_paths(),
              patch.object(os, 'open', self.inherited_file_opener()),
              patch.object(os, 'fchmod', lambda fd, _: chmod(fd, 0o700))):
            audio_report._write_event(self.directory, line)
            audio_report._write_event(self.directory, line)
            audio_live.write_sample({'bot_ping_ms': 14}, path=self.directory, jvm=jvm, now_ms=timestamp)
            self.assertEqual([row['discord_ping_ms'] for row in self.read()], [47, 47])
            [sample] = audio_live.read_samples(self.directory, now_ms=timestamp)
            self.assertEqual(sample['bot_ping_ms'], 14)
            for name in ('events.jsonl', audio_live.RING):
                self.assertEqual(stat.S_IMODE((self.directory / name).stat().st_mode), 0o700)

    def test_compact_failed_permission_change_leaves_no_new_report(self):
        path = self.directory / 'events.jsonl'
        with self.compact_paths():
            for failure in (PermissionError('chmod rejected'), None):
                with (self.subTest(failure=failure),
                      patch.object(os, 'open', self.inherited_file_opener()),
                      patch.object(os, 'fchmod', side_effect=failure)):
                    with self.assertRaises(PermissionError):
                        audio_report._write_event(self.directory, b'private data\n')
                    self.assertFalse(path.exists())

    def test_compact_never_changes_existing_writable_report(self):
        path = self.directory / 'events.jsonl'
        with self.compact_paths():
            path.write_bytes(b'old data')
            path.chmod(0o770)
            with self.assertRaises(PermissionError):
                audio_report._write_event(self.directory, b'new data\n')
            with self.assertRaises(PermissionError):
                self.read()
            self.assertEqual(path.read_bytes(), b'old data')
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o770)

    def test_only_compact_reads_jvm_pause_files_with_owner_execute(self):
        jvm = self.directory.with_name('jvm')
        pause = jvm / 'pauses.log'
        with self.compact_paths():
            pause.write_text('[2026-12-13T18:20:56.839+0000][gc] GC(1) Pause Full 16.321ms\n')
            pause.chmod(0o700)
            [line] = list(audio_report.read_pauses(jvm))
            self.assertEqual(json.loads(line)['pause_ms'], 16.321)
            pause.chmod(0o770)
            with self.assertRaises(PermissionError):
                list(audio_report.read_pauses(jvm))
            pause.chmod(0o700)
        with self.assertRaises(PermissionError):
            list(audio_report.read_pauses(jvm))

    def test_empty_channel_is_reported_without_member_details(self):
        handler = self.handler()
        for why in ("empty_channel", "other_private_value"):
            handler.handle(self.record(
                "AUDIO_CONTROL component=player action=disconnect origin=automatic outcome=requested reason=%s channel=%s",
                why, "private"))
        handler.close()
        first, second = self.read()
        self.assertEqual(first.get("reason"), "empty_channel")
        self.assertNotIn("channel", first)
        self.assertNotIn("reason", second)

    def test_failed_filter_refresh_is_reported_without_track_data(self):
        handler = self.handler()
        handler.handle(self.record(
            'AUDIO_FILTER_REFRESH_FAILED id=%s version=%s component=player error=%s track=%s',
            '34754afe53bb4227b667e79f07c27fd3', '1.1.5', 'TimeoutError', 'private',
        ))
        handler.close()
        [event] = self.read()
        self.assertEqual(event["error"], "TimeoutError")
        self.assertNotIn("track", event)

    def test_only_crossfade_diagnostics_keep_known_engine_error_codes(self):
        handler = self.handler()
        handler.handle(self.record('DJ_TRANSITION_FAILED stage=mix engine_code=%s', 'CROSSFADE_SOURCE_ENDED'))
        handler.handle(self.record('DJ_TRANSITION_FAILED stage=mix engine_code=%s', 'CROSSFADE_PRIVATE_VALUE'))
        handler.handle(self.record('AUDIO_CONTROL stage=mix engine_code=%s', 'CROSSFADE_SOURCE_ENDED'))
        handler.close()
        valid, unknown_code, unrelated_event = self.read()
        self.assertEqual(valid.get('engine_code'), 'CROSSFADE_SOURCE_ENDED')
        self.assertNotIn('engine_code', unknown_code)
        self.assertNotIn('engine_code', unrelated_event)
        self.assertNotIn('stage', unrelated_event)

    def test_only_safe_fields_from_known_audio_events_are_preserved(self):
        handler = self.handler()
        incident = '34754afe53bb4227b667e79f07c27fd3'
        handler.handle(self.record(
            'AUDIO_FRAME_GAP id=%s version=%s component=lavalink sent=%s nulled=%s deficit=%s '
            'jvm_load=%s system_load=%s discord_ping_ms=%s ping_max_ms=%s',
            incident, '1.1.1', 3000, 3, -2, '0.125', 'unknown', 42, 63,
        ))
        handler.handle(self.record(
            'AUDIO_NODE_RETRY_FAILED id=%s version=%s component=lavalink attempt=%s error=%s status=%s',
            incident, '1.1.1', 2, 'ClientConnectorError', 503,
        ))
        handler.handle(self.record(
            'AUDIO_CONTROL action=%s volume=%s paused=%s filters=%s source=%s stage=%s',
            'volume', 100, False, 2, 'youtubemusic', 'player',
        ))
        handler.handle(self.record(
            'AUDIO_TRACK_EVENT reason=%s code=%s source=%s version=%s id=%s title=%s',
            'https://secret.test', 123456789012345678, 'private_token', '192.168.10.3',
            '423456789012345678', 'Client name',
        ))
        handler.handle(self.record('AUDIO_CONTROL action=%s', 'stop', name='foreign.vocard'))
        handler.handle(self.record('AUDIO_SECRET source=%s', 'other'))
        handler.handle(self.record('Other message AUDIO_CONTROL action=stop'))
        handler.close()

        frames, retry, control, track = self.read()
        self.assertRegex(frames.pop('time'), r'^\d{4}-\d\d-\d\dT')
        self.assertEqual(frames, {
            'event': 'AUDIO_FRAME_GAP', 'id': incident, 'version': '1.1.1', 'component': 'lavalink',
            'sent': 3000, 'nulled': 3, 'deficit': -2, 'jvm_load': 0.125, 'system_load': 'unknown',
            'discord_ping_ms': 42, 'ping_max_ms': 63,
        })
        self.assertEqual(retry['error'], 'ClientConnectorError')
        self.assertEqual(retry['status'], 503)
        self.assertEqual(retry['attempt'], 2)
        self.assertIs(control['paused'], False)
        self.assertEqual(control['filters'], 2)
        self.assertEqual(control['source'], 'youtubemusic')
        self.assertEqual(set(track), {'event', 'time'})

    def test_report_preserves_release_versions_within_the_live_field_limit(self):
        versions = [
            ('dev', 'dev'),
            ('1234.1234.1234', '1234.1234.1234'),
            ('1.1.9-beta.1', '1.1.9-beta.1'),
            ('1234.1.1-beta.12', '1234.1.1-beta.12'),
            ('1234.1.1-beta.123', None),
            ('1.1.9-beta.private', None),
            ('1.1.9-beta.1\n', None),
            ('1.1.9-beta.１', None),
            ('dev-beta.1', None),
        ]
        handler = self.handler()
        for release, _ in versions:
            handler.handle(self.record('AUDIO_VOICE_PING version=%s discord_ping_ms=32', release))
        handler.close()
        self.assertEqual([row.get('version') for row in self.read()], [expected for _, expected in versions])

    def test_udp_report_preserves_bounds_and_unknowns(self):
        handler = self.handler()
        handler.handle(self.record(
            'AUDIO_UDP_WINDOW component=audio stage=udp version=%s sent=%s duration_ms=%s gaps=%s '
            'quiet_max_ms=%s sample_max_ms=%s throttled_count=%s throttled_ms=%s cpu_pressure_ms=%s '
            'memory_pressure_ms=%s memory_bytes=%s sndbuf_errors=%s host=%s bursts=%s burst_max=%s sample_delays=%s',
            '1.1.4', 1498, 30005, 2, 91, 13, 0, 0, 24, 'unknown', 804211712, 0, 'private', 5, 7, 1,
        ))
        handler.handle(self.record('AUDIO_UDP_GAP stage=udp gap_ms=%s sample_max_ms=%s', 86, -5))
        handler.handle(self.record('AUDIO_UDP_UNAVAILABLE stage=udp error=%s', 'PermissionError'))
        handler.close()
        window, gap, unavailable = self.read()
        self.assertEqual(window['memory_pressure_ms'], 'unknown')
        self.assertEqual(window['memory_bytes'], 804211712)
        self.assertNotIn('host', window)
        self.assertEqual(window['gaps'], 2)
        self.assertEqual((window['bursts'], window['burst_max'], window['sample_delays']), (5, 7, 1))
        self.assertEqual(window['sndbuf_errors'], 0)
        self.assertEqual(gap['gap_ms'], 86)
        self.assertNotIn('sample_max_ms', gap)
        self.assertEqual(unavailable['error'], 'PermissionError')

    def test_udp_gap_accepts_bounded_sender_categories_and_never_raw_values(self):
        handler = self.handler()
        fields = ('AUDIO_UDP_GAP sender_gap_at_ms=%s sender_gap_state=%s sender_gap_wchan=%s '
                  'sender_gap_cpu=%s sender_gap_wait_ms=%s worker_tid=%s path=%s')
        handler.handle(self.record(fields, 54, 'S', 'timer', 4, 16, 5123, '/private'))
        handler.handle(self.record(fields, 999, 'QueueManagerPoo', 'hrtimer_nanosleep',
                                   '5123', -1, 5123, '/private'))
        handler.handle(self.record('AUDIO_UDP_WINDOW sender_gap_state=%s sender_gap_cpu=%s', 'R', 3))
        handler.close()
        good, bad, other = self.read()
        self.assertEqual({key: value for key, value in good.items() if key.startswith('sender_')},
                         {'sender_gap_at_ms': 54, 'sender_gap_state': 'S', 'sender_gap_wchan': 'timer',
                          'sender_gap_cpu': 4, 'sender_gap_wait_ms': 16})
        self.assertEqual(set(good) - set(bad),
                         {'sender_gap_at_ms', 'sender_gap_state', 'sender_gap_wchan',
                          'sender_gap_cpu', 'sender_gap_wait_ms'})
        self.assertEqual(set(bad), {'event', 'time'})
        self.assertEqual(set(other), {'event', 'time'})
    def test_private_jvm_files_export_only_bounded_numeric_pauses_in_order(self):
        self.directory.mkdir(mode=0o700)
        stamp = '[2026-12-13T18:20:56.839+0000]'
        (self.directory / 'pauses.log.0').write_text(
            stamp + '[gc       ] GC(1) Pause Full (private) 0M->0M(10M) 16.321ms\n'
            + stamp + '[gc] GC(2) Pause Minor 9.999ms\n'
            + stamp + '[gc] GC(3) Concurrent Cycle 100.456ms\n')
        (self.directory / 'pauses.log').write_text(
            stamp + '[safepoint] Safepoint "private", arbitrary, Total: 17123000 ns\n'
            + '[2026-99-99T12:23:00.010+0000][gc] GC(9) Pause Full 100.314ms\n'
            + stamp + '[gc] GC(4) Pause Partial 100.001ms')
        lines = list(audio_report.read_pauses(self.directory))
        gc, point = map(json.loads, lines)
        self.assertNotIn('private', ''.join(lines))
        self.assertEqual(gc['time'], '2026-12-13T18:20:56.839+00:00')
        self.assertEqual(gc['event'], 'AUDIO_JVM_PAUSE')
        self.assertEqual((gc['stage'], gc['pause_ms']), ('gc', 16.321))
        self.assertEqual((point['stage'], point['pause_ms']), ('safepoint', 17.123))
        self.assertEqual(len(gc['id']), 32)
        self.assertEqual(list(audio_report.read_pauses(self.directory)), lines)

    def test_excludes_jvm_symlinks(self):
        self.directory.mkdir(mode=0o700)
        (self.directory / 'pauses.log').symlink_to(self.directory / 'missing')
        with self.assertRaises(OSError):
            list(audio_report.read_pauses(self.directory))

    def test_rotation_keeps_newest_events_with_bounded_space(self):
        self.enterContext(patch.object(audio_report, 'FILE_LIMIT', 350))
        handler = self.handler()
        for index in range(24):
            handler.handle(self.record('AUDIO_CONTROL action=volume volume=%s', index))
        handler.close()
        rows = self.read()
        volumes = [row['volume'] for row in rows]
        self.assertEqual(volumes, list(range(volumes[0], 24)))
        self.assertGreater(volumes[0], 0)
        paths = list(self.directory.iterdir())
        self.assertEqual(len(paths), 2)
        self.assertTrue(all(path.stat().st_size <= 350 for path in paths))

    def test_directory_and_log_link_are_not_followed(self):
        target = self.directory.with_name('outside')
        target.mkdir(mode=0o700)
        self.directory.symlink_to(target, target_is_directory=True)
        with self.assertRaises(OSError):
            self.read()
        self.directory.unlink()
        self.directory.mkdir(mode=0o700)
        outside = target / 'private'
        outside.write_text('private data', encoding='utf-8')
        (self.directory / audio_report.LOG_FILE).symlink_to(outside)
        with patch('audio_report.sys.stderr', new_callable=StringIO) as errors:
            handler = self.handler()
            handler.handle(self.record('AUDIO_CONTROL action=stop'))
            handler.handle(self.record('AUDIO_CONTROL action=pause'))
            handler.close()
        self.assertEqual(errors.getvalue(), 'AUDIO_REPORT_WRITE_FAILED\n')
        self.assertEqual(outside.read_text(encoding='utf-8'), 'private data')
        with self.assertRaises(OSError):
            self.read()

    def test_export_checks_existing_rows_and_skips_partial_lines(self):
        self.directory.mkdir(mode=0o700)
        log = self.directory / audio_report.LOG_FILE
        log.touch(mode=0o600)
        valid = {'event': 'AUDIO_VOICE_PING', 'time': '2026-12-13T21:15:00.000+00:00', 'discord_ping_ms': 47}
        with log.open('w', encoding='utf-8') as file:
            file.write(json.dumps({**valid, 'source': 'https://secret.test', 'token': 'secret'}) + '\n')
            file.write(json.dumps({**valid, 'event': 'AUDIO_PRIVATE'}) + '\n')
            file.write(json.dumps(valid))
        self.assertEqual(self.read(), [valid])

    def test_disk_writer_does_not_hold_up_logging_and_backlog_is_bounded(self):
        entered, release = Event(), Event()

        def stalled_write(*_):
            entered.set()
            release.wait(timeout=3)

        self.enterContext(patch.object(audio_report, '_write_event', stalled_write))
        self.enterContext(patch.object(audio_report, 'QUEUE_LIMIT', 2))
        handler = self.handler()
        record = self.record('AUDIO_CONTROL action=stop')
        handler.handle(record)
        try:
            self.assertTrue(entered.wait(timeout=1))
            for _ in range(10):
                handler.handle(record)
            self.assertFalse(release.is_set())
            self.assertEqual(handler._queue.qsize(), 2)
        finally:
            release.set()
        handler.close()
