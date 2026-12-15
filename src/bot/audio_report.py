"""Bounded, private audio diagnostics for the Linux container."""

import fcntl
import json
import logging
import os
import re
import stat
import sys
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from uuid import NAMESPACE_OID, UUID, uuid5

EXCHANGE_DIR = {
    'audio-compact': Path('/config/web'),
    'web-compact': Path('/config'),
}.get(os.environ.get('VOCARD_ROLE', '').strip())
REPORT_DIR = EXCHANGE_DIR / 'audio' if EXCHANGE_DIR else Path('/tmp/vocard-audio')
JVM_DIR = EXCHANGE_DIR / 'jvm' if EXCHANGE_DIR else Path('/tmp/vocard-jvm')
LOG_FILE = 'events.jsonl'
PREVIOUS_LOG = 'events.jsonl.1'
CONTAINER_UID = 568
FILE_LIMIT = 1024 * 1024
QUEUE_LIMIT = 256
LINE_LIMIT = 1024

EVENTS = frozenset('''
    AUDIO_PLAYBACK_STATS AUDIO_MEMORY AUDIO_FRAME_GAP AUDIO_NODE_DISCONNECTED AUDIO_NODE_RECOVERED
    AUDIO_NODE_RETRY_FAILED AUDIO_NODE_EVENT_FAILED AUDIO_PLAYER_PENDING_FAILED
    AUDIO_PLAYER_RECOVERY_FAILED AUDIO_VOICE_STATE AUDIO_VOICE_PING AUDIO_CONTROL AUDIO_FILTER_REFRESH_FAILED
    AUDIO_EFFECT_RESTORE_FAILED
    AUDIO_PLAYBACK_START AUDIO_TRACK_EVENT AUDIO_SOURCE_RECOVERY AUDIO_UDP_GAP AUDIO_UDP_WINDOW AUDIO_UDP_UNAVAILABLE
    AUDIO_PREFETCH AUDIO_RADIO_METADATA_FAILED AUDIO_AUTOPLAY_FETCH_FAILED AUDIO_AUTOPLAY_QUEUE_FAILED AUDIO_LIVE_SAMPLE_FAILED
    DJ_SCRATCH_BUSY DJ_SCRATCH_RENDER_FAILED DJ_SCRATCH_UNAVAILABLE DJ_TRANSITION_FAILED DJ_CONTROL_FAILED DJ_PERMISSION_DENIED DJ_MIXER_INVALID
    DJ_TRANSITION_INVALID DJ_TRANSITION_UNAVAILABLE DJ_TRANSITION_ACTIVE DJ_TRANSITION_SAVE_FAILED
'''.split())
ERRORS = frozenset('''
    AttributeError CancelledError ClientConnectionError ClientConnectorError ClientConnectorDNSError
    ClientConnectorSSLError ClientOSError ClientPayloadError ClientResponseError
    ConnectionError ConnectionResetError ConnectionTimeoutError ContentTypeError
    IncompleteReadError InvalidState InvalidURL JSONDecodeError KeyError NodeException
    NodeNotAvailable OSError RuntimeError ServerConnectionError ServerDisconnectedError
    ServerTimeoutError SocketTimeoutError TimeoutError TypeError UnicodeDecodeError
    ValueError WSServerHandshakeError PermissionError FileNotFoundError
'''.split())
# Codes returned by TrackPrefetchPlugin.crossfadeError and its CrossfadeFailure response.
CROSSFADE_CODES = frozenset('''
    CROSSFADE_REQUEST_LOCAL_REQUIRED CROSSFADE_REQUEST_INVALID CROSSFADE_PLAYER_UNAVAILABLE
    CROSSFADE_UNAVAILABLE CROSSFADE_TRACK_INVALID CROSSFADE_PLAYBACK_MISMATCH CROSSFADE_BUSY
    CROSSFADE_TRACK_TOO_SHORT CROSSFADE_CODEC_UNAVAILABLE CROSSFADE_PLAYBACK_UNAVAILABLE
    CROSSFADE_PREPARATION_UNAVAILABLE CROSSFADE_PREPARATION_TIMEOUT CROSSFADE_ADOPTION_TIMEOUT
    CROSSFADE_SOURCE_ENDED CROSSFADE_SOURCE_FAILED CROSSFADE_OUTPUT_FAILED CROSSFADE_OUTPUT_TIMEOUT
'''.split())
ENUMS = {
    'action': frozenset('play volume pause seek filter stop skip back force_play disconnect transition'.split()),
    'component': frozenset('lavalink player voice discord ipc audio'.split()),
    'source': frozenset('http youtube youtubemusic spotify soundcloud other'.split()),
    'reason': ERRORS | frozenset('''
        finished stopped replaced loadFailed cleanup stuck exception unknown closed disconnected
        high_ping recovered BINARY PING PONG CLOSE CLOSING CLOSED ERROR CONTINUATION
        scratch_missing scratch_not_ready scratch_local_required scratch_busy scratch_disabled scratch_render
        invalid_motion playback_changed track_unavailable inactive empty_channel
        dj_required mixer_values transition_values unavailable active effect_tag effect_values operation
    '''.split()),
    'stage': frozenset('player voice audio radio udp prepare fallback enqueue cancel write system bot wait out handoff in restore'.split()),
    'error': ERRORS,
    'origin': frozenset({'user', 'automatic'}),
    'op': frozenset({'updateFilter', 'updateScratch'}),
    'outcome': frozenset({'requested', 'accepted', 'failed'}),
    'sender_gap_state': frozenset({'R', 'S', 'D', 'T', 'other'}),
    'sender_gap_wchan': frozenset({'timer', 'futex', 'socket', 'other', 'unknown'}),
    'severity': frozenset({'common', 'suspicious', 'fault'}),
    'cause_category': frozenset('timeout network tls end_of_stream io interrupted source_unavailable unknown'.split()),
}
INT_FIELDS = {
    'volume': (0, 1000), 'filters': (0, 100), 'code': (0, 9999), 'status': (100, 599),
    'attempt': (1, 100_000), 'sent': (0, 1_000_000_000), 'nulled': (0, 1_000_000_000),
    'deficit': (-1_000_000_000, 1_000_000_000), 'discord_ping_ms': (0, 86_400_000),
    'ping_max_ms': (0, 86_400_000), 'lag_ms': (0, 86_400_000),
    'duration_ms': (0, 86_400_000), 'gap_ms': (0, 86_400_000),
    'transition_ms': (1_000, 12_000),
    'position_ms': (0, 86_400_000), 'expected_end_ms': (0, 86_400_000), 'threshold_ms': (0, 86_400_000),
    'sender_gap_at_ms': (50, 99), 'sender_gap_cpu': (0, 65_535), 'sender_gap_wait_ms': (0, 86_400_000),
    'quiet_max_ms': (0, 86_400_000), 'sample_max_ms': (0, 86_400_000),
    'gaps': (0, 1_000_000_000), 'sndbuf_errors': (0, 1_000_000_000),
    'bursts': (0, 1_000_000_000), 'burst_max': (0, 1_000_000_000), 'sample_delays': (0, 1_000_000_000),
    'throttled_count': (0, 1_000_000_000), 'throttled_ms': (0, 86_400_000),
    'cpu_pressure_ms': (0, 86_400_000), 'memory_pressure_ms': (0, 86_400_000),
    'memory_bytes': (0, 2**50), 'anon_bytes': (0, 2**50), 'file_bytes': (0, 2**50),
    'shmem_bytes': (0, 2**50), 'bot_anon_bytes': (0, 2**50), 'dashboard_anon_bytes': (0, 2**50),
    'lavalink_anon_bytes': (0, 2**50), 'cipher_anon_bytes': (0, 2**50), 'mongo_anon_bytes': (0, 2**50),
    'high_count': (0, 2**53), 'max_count': (0, 2**53), 'oom_count': (0, 2**53), 'oom_kill_count': (0, 2**53),
}
FLOAT_FIELDS = frozenset({'jvm_load', 'system_load'})
BOOL_FIELDS = frozenset({'paused', 'connected', 'live', 'restored', 'resumed', 'early_end', 'playing',
                         'transition_enabled'})
UNKNOWN_FIELDS = FLOAT_FIELDS | {
    'sent', 'nulled', 'deficit', 'discord_ping_ms', 'ping_max_ms', 'lag_ms',
    'memory_bytes', 'memory_pressure_ms', 'cpu_pressure_ms', 'throttled_count', 'throttled_ms', 'sndbuf_errors',
}
# Every accepted release must fit the fixed-width live sample field.
VERSION_BYTES = 16
VERSION = re.compile(
    rf'(?=.{{1,{VERSION_BYTES}}}\Z)'
    r'(?:dev|[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-beta\.[0-9]{1,4})?)'
)
INCIDENT = re.compile(r'[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}')
TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+00:00', re.ASCII)


def normalize_incident(value: str) -> str | None:
    if len(value) not in (32, 36):
        return None
    value = value.lower()
    try:
        incident = UUID(value)
    except ValueError:
        return None
    if value in (incident.hex, str(incident)) and INCIDENT.fullmatch(incident.hex):
        return incident.hex
    return None


def _safe_value(key, value, event):
    if key == 'outcome' and event == 'AUDIO_SOURCE_RECOVERY':
        return value if value in ('resumed', 'failed') else None
    if value == 'no_ack' and (key, event) in (('error', 'AUDIO_SOURCE_RECOVERY'), ('reason', 'DJ_TRANSITION_SAVE_FAILED')):
        return value
    if event != 'AUDIO_UDP_GAP' and key.startswith('sender_gap_'):
        return None
    if key == 'engine_code':
        if event == 'DJ_TRANSITION_FAILED' and type(value) is str and value in CROSSFADE_CODES:
            return value
        return None
    if key == 'stage' and value in ('preparing', 'mix'):
        return value if event == 'DJ_TRANSITION_FAILED' else None
    if key in INT_FIELDS:
        lower, upper = INT_FIELDS[key]
        if type(value) is int and lower <= value <= upper:
            return value
    elif key in FLOAT_FIELDS:
        if type(value) is str and re.fullmatch(r'[01]\.[0-9]{3}', value):
            value = float(value)
        if type(value) in (float, int) and 0 <= value <= 1:
            return value
    elif key in BOOL_FIELDS and type(value) is bool:
        return value
    elif type(value) is str:
        if ((key in ('id', 'playback') and INCIDENT.fullmatch(value)) or
                (key == 'version' and VERSION.fullmatch(value)) or value in ENUMS.get(key, ())):
            return value
    if key in UNKNOWN_FIELDS and type(value) is str and value == 'unknown':
        return value
    return None


def _event_line(record):
    # Inspect the format and arguments separately. Never interpolate free text or traceback objects.
    if record.name != 'vocard' and not record.name.startswith('vocard.'):
        return
    if type(record.msg) is not str or len(record.msg) > LINE_LIMIT or type(record.args) is not tuple:
        return
    parts = record.msg.split()
    if not parts:
        return
    event, *fields = parts
    if event not in EVENTS or sum(field.endswith('=%s') for field in fields) != len(record.args):
        return
    row = {'event': event, 'time': datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec='milliseconds')}
    args = iter(record.args)
    for field in fields:
        key, _, value = field.partition('=')
        value = next(args) if value == '%s' else value
        if (safe := _safe_value(key, value, event)) is not None:
            row[key] = safe
    return (json.dumps(row, separators=(',', ':')) + '\n').encode('ascii')


@contextmanager
def _report_directory(path, *, write=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    owners = {os.geteuid()} if write else {os.geteuid(), CONTAINER_UID}
    if EXCHANGE_DIR and path in (REPORT_DIR, JVM_DIR):
        root_fd = os.open(EXCHANGE_DIR, flags)
        try:
            root = os.fstat(root_fd)
            if root.st_uid not in owners or stat.S_IMODE(root.st_mode) != 0o700:
                raise PermissionError(f'Unsafe audio report directory: {EXCHANGE_DIR}')
            fd = os.open(path.name, flags, dir_fd=root_fd)
        finally:
            os.close(root_fd)
    else:
        if write:
            path.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(path, flags)
    try:
        directory = os.fstat(fd)
        if directory.st_uid not in owners or stat.S_IMODE(directory.st_mode) != 0o700:
            raise PermissionError('Unsafe audio report directory')
        fcntl.flock(fd, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        yield fd, directory.st_uid
    finally:
        os.close(fd)


@contextmanager
def _log_file(directory_fd, owner, name, flags=os.O_RDONLY, *, jvm=False):
    flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    created = False
    if EXCHANGE_DIR and flags & os.O_CREAT:
        # Keep the existing-file path to one open. Only an exclusive create may change permissions.
        try:
            fd = os.open(name, flags & ~os.O_CREAT, dir_fd=directory_fd)
        except FileNotFoundError:
            fd = os.open(name, flags | os.O_EXCL, 0o600, dir_fd=directory_fd)
            created = True
    else:
        fd = os.open(name, flags, 0o600, dir_fd=directory_fd)

    # HotSpot creates 0644 files under a private 0700 directory.
    modes = (0o600, 0o640, 0o644) if jvm else (0o600,)
    if EXCHANGE_DIR:
        # Some filesystems report owner-execute without granting group or other mode bits.
        modes += (0o700,)

    try:
        info = os.fstat(fd)
        try:
            mode = stat.S_IMODE(info.st_mode)
            if (created and mode not in modes and (mode & 0o600) == 0o600
                    and _owned_report_file(info, owner) and info.st_size == 0):
                os.fchmod(fd, 0o600)
                info = os.fstat(fd)
            if (not _owned_report_file(info, owner) or stat.S_IMODE(info.st_mode) not in modes
                    or info.st_size > FILE_LIMIT):
                raise PermissionError('Unsafe audio report file')
        except OSError:
            if created:
                _discard_empty_report(directory_fd, name, info, owner)
            raise
        yield fd, info.st_size
    finally:
        os.close(fd)


def _owned_report_file(info, owner):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == owner


def _discard_empty_report(directory_fd, name, opened, owner):
    # Creation happened while holding the private report directory's write lock.
    with suppress(OSError):
        entry = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        if os.path.samestat(opened, entry) and _owned_report_file(entry, owner) and entry.st_size == 0:
            os.unlink(name, dir_fd=directory_fd)


def _write_event(path, line):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    with _report_directory(path, write=True) as (directory, owner):
        with _log_file(directory, owner, LOG_FILE, flags) as (fd, size):
            if size + len(line) <= FILE_LIMIT:
                _append_line(fd, size, line)
                return
        with suppress(FileNotFoundError), _log_file(directory, owner, PREVIOUS_LOG):
            pass
        os.replace(LOG_FILE, PREVIOUS_LOG, src_dir_fd=directory, dst_dir_fd=directory)
        with _log_file(directory, owner, LOG_FILE, flags) as (fd, size):
            _append_line(fd, size, line)


def _append_line(fd, size, line):
    if os.write(fd, line) != len(line):
        os.ftruncate(fd, size)
        raise OSError('Incomplete audio report write')


def _read_lines(fd, size, tail_bytes):
    offset = max(0, size - tail_bytes) if tail_bytes else 0
    lines = os.pread(fd, size - offset, offset).splitlines(keepends=True)
    return lines[1:] if offset else lines


def read_report(path=REPORT_DIR, *, tail_bytes=None):
    """Return a snapshot in chronological order, including the previous rotation."""
    lines = []
    with suppress(FileNotFoundError), _report_directory(path) as (directory, owner):
        for name in (PREVIOUS_LOG, LOG_FILE):
            with suppress(FileNotFoundError), _log_file(directory, owner, name) as (fd, size):
                lines.extend(_read_lines(fd, size, tail_bytes))
    for line in lines:
        if len(line) > LINE_LIMIT or not line.endswith(b'\n'):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or type(row.get('event')) is not str or row['event'] not in EVENTS:
            continue
        if type(row.get('time')) is not str or not TIMESTAMP.fullmatch(row['time']):
            continue
        safe = {'event': row['event'], 'time': row['time']}
        safe.update((key, result) for key, value in row.items() if (result := _safe_value(key, value, row['event'])) is not None)
        yield json.dumps(safe, separators=(',', ':')) + '\n'


PAUSE = re.compile(
    rb'\[([0-9T:.-]{23})\+0000\]\[(?:gc *\] GC\(\d+\) Pause .*? (\d{1,8}\.\d{1,6})ms'
    rb'|safepoint *\] Safepoint .*? Total: (\d{1,14}) ns)\n'
)


def read_pauses(path=JVM_DIR, version=None, *, tail_bytes=None):
    """Extract only timestamp, stage and duration. Never export arbitrary JVM messages."""
    with suppress(FileNotFoundError), _report_directory(path) as (directory, owner):
        for name in ('pauses.log.0', 'pauses.log'):
            with suppress(FileNotFoundError), _log_file(directory, owner, name, jvm=True) as (fd, size):
                lines = _read_lines(fd, size, tail_bytes)
                for line in lines:
                    if len(line) > LINE_LIMIT or not (match := PAUSE.fullmatch(line)):
                        continue
                    stamp, gc_ms, total_ns = match.groups()
                    elapsed = float(gc_ms) if gc_ms else int(total_ns) / 1_000_000
                    if not 10 <= elapsed <= 86_400_000:
                        continue
                    try:
                        when = datetime.strptime(stamp.decode('ascii'), '%Y-%m-%dT%H:%M:%S.%f')
                    except ValueError:
                        continue
                    stage = 'gc' if gc_ms else 'safepoint'
                    timestamp = when.replace(tzinfo=timezone.utc).isoformat(timespec='milliseconds')
                    row = {'event': 'AUDIO_JVM_PAUSE', 'component': 'jvm', 'time': timestamp,
                           'stage': stage, 'pause_ms': round(elapsed, 3),
                           'id': uuid5(NAMESPACE_OID, f'{timestamp}/{stage}/{elapsed}').hex}
                    if version and VERSION.fullmatch(version):
                        row['version'] = version
                    yield json.dumps(row, separators=(',', ':')) + '\n'


class AudioReportHandler(logging.Handler):
    def __init__(self, path=REPORT_DIR):
        super().__init__(logging.INFO)
        self._path = path
        self._queue = Queue(maxsize=QUEUE_LIMIT)
        self._closing = Event()
        self._thread = Thread(target=self._write, name='vocard-audio-report', daemon=True)
        self._thread.start()

    def emit(self, record):
        if not self._closing.is_set() and (line := _event_line(record)) is not None:
            with suppress(Full):
                self._queue.put_nowait(line)

    def _write(self):
        failure_reported = False
        while not self._closing.is_set() or not self._queue.empty():
            try:
                line = self._queue.get(timeout=0.1)
            except Empty:
                continue
            try:
                _write_event(self._path, line)
            except OSError:
                if not failure_reported:
                    with suppress(OSError, ValueError):
                        print('AUDIO_REPORT_WRITE_FAILED', file=sys.stderr)
                    failure_reported = True

    def close(self):
        self._closing.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)
        super().close()


def main():
    try:
        events = [json.loads(line) for line in read_report()]
        version = next((e['version'] for e in reversed(events) if 'version' in e), None)
        try:
            events.extend(json.loads(line) for line in read_pauses(version=version))
        except OSError:
            print('AUDIO_JVM_REPORT_UNAVAILABLE', file=sys.stderr)
        for event in sorted(events, key=lambda row: row['time']):
            sys.stdout.write(json.dumps(event, separators=(',', ':')) + '\n')
        sys.stdout.flush()
    except BrokenPipeError:
        return 0
    except OSError:
        print('AUDIO_REPORT_UNAVAILABLE: Run the report inside the Vocard container with app or admin permissions.',
              file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
