"""Private, one-hour ring shared by the recorder and the dashboard (Linux)."""

from contextlib import suppress
from datetime import datetime, timezone
import json
import math
import os
from struct import Struct
from time import time_ns

from audio_report import JVM_DIR, REPORT_DIR, VERSION, VERSION_BYTES, _log_file, _report_directory

SLOTS = 3600
LEGACY_RING = 'samples-v3.bin'
PACER_RING = 'samples-v4.bin'
RING = 'samples-v5.bin'
BOT = ('bot_ping_ms', 'discord_ping_ms', 'voice_age_ms', 'rx_bps', 'tx_bps',
       'udp_pps', 'quiet_max_ms', 'sample_max_ms', 'sndbuf_errors', 'loop_lag_ms',
       'cpu_pct', 'memory_bytes', 'playing')
# Window counters are normalised by the measured duration, not a nominal timer.
RATES = {
    'opus_frames': 'opus_fps', 'opus_bytes': 'opus_bps', 'source_bytes': 'source_bps',
    'opus_encode_calls': 'encode_fps', 'opus_encode_ms': 'encode_ms',
    'opus_passthrough_packets': 'passthrough_fps',
}
ENGINE = ('buffer_ms', 'frame_misses', 'max_gap_ms', 'peak_opus_encode_ms',
          'active_players', 'voice_players', 'interval_ms')
# Per-window counters and short durations fit float32. Keep bytes and rates in float64.
SENDER = ('koe_poll_ticks', 'koe_queue_full_ticks', 'koe_transport_blocked_ticks', 'koe_dave_blocked_ticks',
          'koe_udp_packets_queued', 'koe_udp_queue_rejected', 'koe_poll_gap_ms', 'koe_poll_to_provide_ms',
          'koe_provide_ms', 'koe_write_ms', 'koe_ready_to_queue_ms', 'koe_ready_to_next_poll_ms',
          'koe_queue_remaining_min', 'koe_queue_remaining_max')
SCHEDULER = ('sender_wait_ms', 'sender_run_ms', 'sender_slices', 'sender_interval_ms')
FIELDS = (*BOT, *RATES.values(), *ENGINE, *SENDER, *SCHEDULER)
PACER = ('pacer_sent', 'pacer_send_errors', 'pacer_fallbacks', 'pacer_active',
         'koe_deferred_misses', 'koe_silence_frames')
PACER_MISSING = (65535, 65535, 65535, 255, 65535, 65535)
# Each fixed-size hourly ring is below 1 MiB. For the original fields, negative = absent.
LEGACY_RECORD = Struct(f'<QQ{VERSION_BYTES}s' + 'd' * (len(BOT) + len(RATES))
                       + 'f' * (len(ENGINE) + len(SENDER) + len(SCHEDULER)))
PACER_RECORD = Struct(LEGACY_RECORD.format + 'HHHB')
# 'playing' only holds -1, 0 or 1. Its spare four bytes fit the two new counters.
RECORD = Struct(f'<QQ{VERSION_BYTES}s' + 'd' * BOT.index('playing') + 'f' + 'd' * len(RATES)
                + 'f' * (len(ENGINE) + len(SENDER) + len(SCHEDULER)) + 'HHHBHH')
RELEASE = os.getenv('VOCARD_RELEASE', 'dev')
RELEASE = RELEASE if VERSION.fullmatch(RELEASE) else 'dev'


def _number(value):
    return type(value) in (float, int) and 0 <= value <= 2**53 and math.isfinite(value)


def _engine_snapshot(jvm, now):
    try:
        with _report_directory(jvm) as (directory, owner):
            with _log_file(directory, owner, 'live.json', jvm=True) as (fd, size):
                if not 0 < size <= 4096:
                    return {}
                raw = json.loads(os.read(fd, size))
        if not isinstance(raw, dict) or raw.get('schema') != 1:
            return {}
        stamp, duration = raw.get('sampled_at_ms'), raw.get('interval_ms')
        if type(stamp) is not int or not 0 <= now - stamp <= 2500 or not _number(duration) or not duration:
            return {}
        return raw
    except (OSError, ValueError, RecursionError):
        return {}


def _position(second, record=RECORD):
    return record.size * (second % SLOTS)


def _pacer_number(value, missing):
    maximum = 1 if missing == 255 else missing - 1
    return type(value) is int and 0 <= value <= maximum


def write_sample(metrics, *, path=REPORT_DIR, jvm=JVM_DIR, now_ms=None):
    """Called from a worker, never from the audio thread. No per-user data."""
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    engine = _engine_snapshot(jvm, now)
    data = {field: metrics.get(field) for field in (*BOT, *SCHEDULER)}
    data['playing'] = int(data['playing']) if type(data['playing']) is bool else None
    second = now // 1000
    with _report_directory(path, write=True) as (directory, owner):
        with _log_file(directory, owner, RING, os.O_CREAT | os.O_RDWR) as (fd, _):
            stamp = engine.get('sampled_at_ms', 0)
            if stamp:
                # The two clocks tick independently. Don't count a JVM window twice.
                for earlier in range(second, second - 4, -1):
                    prefix = os.pread(fd, 16, _position(earlier))
                    if len(prefix) == 16 and int.from_bytes(prefix[8:], 'little') == stamp:
                        stamp = 0
                        break
            if stamp:
                data.update((field, engine.get(field)) for field in (*ENGINE, *SENDER))
                for source, field in RATES.items():
                    value = engine.get(source)
                    if _number(value):
                        data[field] = value * 1000 / engine['interval_ms']
            values = [value if _number(value := data.get(field)) else -1 for field in FIELDS]
            pacer = engine if stamp else {}
            for field, missing in zip(PACER, PACER_MISSING):
                value = pacer.get(field)
                values.append(value if _pacer_number(value, missing) else missing)
            record = RECORD.pack(now, stamp, RELEASE.encode('ascii'), *values)
            if os.pwrite(fd, record, _position(second)) != RECORD.size:
                raise OSError('Incomplete sample')


def _read_ring(directory, owner, name, record, first, end, now):
    # Read at most two contiguous ranges. Release the shared lock before decoding.
    blocks = []
    with suppress(FileNotFoundError), _log_file(directory, owner, name) as (fd, _):
        start = first
        while start < end:
            stop = min(end, start + SLOTS - start % SLOTS)
            blocks.append(os.pread(fd, (stop - start) * record.size, _position(start, record)))
            start = stop

    for block in blocks:
        for index in range(0, len(block) - record.size + 1, record.size):
            stamp, engine_stamp, release, *values = record.unpack_from(block, index)
            if not stamp or not first * 1000 <= stamp <= now:
                continue
            version = release.rstrip(b'\x00').decode('ascii', errors='replace')
            if not VERSION.fullmatch(version):
                continue
            when = datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat(timespec='milliseconds')
            row = {'event': 'AUDIO_LIVE', 'time': when, 'version': version, 'component': 'audio'}
            if 0 < engine_stamp <= stamp:
                row['engine_age_ms'] = stamp - engine_stamp
            for field, value in zip(FIELDS, values):
                if _number(value):
                    row[field] = bool(value) if field == 'playing' else (
                        int(value) if value.is_integer() else round(value, 3))
            for field, value, missing in zip(PACER, values[len(FIELDS):], PACER_MISSING):
                if _pacer_number(value, missing):
                    row[field] = value
            yield stamp // 1000, row


def read_samples(path=REPORT_DIR, *, seconds=SLOTS, now_ms=None):
    now = time_ns() // 1_000_000 if now_ms is None else now_ms
    end = now // 1000 + 1
    first = end - min(SLOTS, max(0, seconds))
    rows = {}
    with suppress(FileNotFoundError), _report_directory(path) as (directory, owner):
        for name, record in ((LEGACY_RING, LEGACY_RECORD), (PACER_RING, PACER_RECORD), (RING, RECORD)):
            rows.update(_read_ring(directory, owner, name, record, first, end, now))
    return [rows[second] for second in sorted(rows)]
