"""Passive diagnostics for the container's aggregate UDP egress during playback."""

import logging
from collections import deque
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from os import getenv, pread
from pathlib import Path
from threading import Event, Lock, Thread
from time import monotonic_ns
from uuid import uuid4

LOG = logging.getLogger('vocard')
PROC_NET = Path('/proc/net')
CGROUP = Path('/sys/fs/cgroup')
MS = 1_000_000
SECOND = 1_000 * MS
SENDER_COMM = 'QueueManagerPoo'
UDP_HELPER_COMM = 'vocard-udp'
SENDER_MAX_AGE = 2 * SECOND
LATE_READ = 40 * MS
WAIT_CHANNELS = {
    'hrtimer_nanosleep': 'timer', 'do_nanosleep': 'timer',
    'futex_wait': 'futex', 'futex_wait_queue': 'futex', 'futex_wait_queue_me': 'futex',
    'futex_wait_multiple': 'futex',
    'sk_wait_data': 'socket', 'sk_stream_wait_memory': 'socket',
    'sock_alloc_send_pskb': 'socket', '__skb_wait_for_more_packets': 'socket',
}


@contextmanager
def _udp_reader(path=PROC_NET):
    with ExitStack() as stack:
        ipv4 = stack.enter_context((path / 'snmp').open('rb', buffering=0)).fileno()
        ipv6 = None
        with suppress(FileNotFoundError):
            ipv6 = stack.enter_context((path / 'snmp6').open('rb', buffering=0)).fileno()
        yield lambda: _read_udp(ipv4, ipv6)


def _udp6_counter(data, field):
    _, marker, value = data.partition(field)
    return int(value.partition(b'\n')[0]) if marker else None


def _read_udp(ipv4_fd, ipv6_fd):
    # These are bounded kernel counter tables. Read them from offset zero each time.
    ipv4 = (b'\n' + pread(ipv4_fd, 16_384, 0)).split(b'\nUdp:', 2)
    if len(ipv4) != 3:
        raise ValueError('Missing UDP counter')
    header = ipv4[1].partition(b'\n')[0].split()
    values = ipv4[2].partition(b'\n')[0].split()
    counters = dict(zip(header, values))
    if b'OutDatagrams' not in counters:
        raise ValueError('Missing UDP counter')
    sent = int(counters[b'OutDatagrams'])
    errors = int(counters[b'SndbufErrors']) if b'SndbufErrors' in counters else None
    if ipv6_fd is None:
        return sent, errors
    ipv6 = b'\n' + pread(ipv6_fd, 16_384, 0)
    sent6 = _udp6_counter(ipv6, b'\nUdp6OutDatagrams')
    if sent6 is None:
        raise ValueError('Missing IPv6 UDP counter')
    errors6 = _udp6_counter(ipv6, b'\nUdp6SndbufErrors')
    return sent + sent6, errors + errors6 if errors is not None and errors6 is not None else None


def _cgroup_path():
    try:
        for line in Path('/proc/self/cgroup').read_text(encoding='utf-8').splitlines():
            if line.startswith('0::/'):
                path = Path(line[4:])
                if '..' not in path.parts:
                    return CGROUP / path
    except (OSError, UnicodeError):
        pass
    return None


def _resource_text(path, name):
    try:
        return (path / name).read_text(encoding='ascii') if path is not None else ''
    except (OSError, UnicodeError):
        return ''


def _number(value):
    return int(value) if value.isascii() and value.isdecimal() else None


def _pressure(path, name):
    for row in _resource_text(path, name).splitlines():
        if row.startswith('some '):
            for field in row.split()[1:]:
                if field.startswith('total='):
                    return _number(field[6:])
    return None


def _read_resources(path):
    cpu = dict(line.split(maxsplit=1) for line in _resource_text(path, 'cpu.stat').splitlines() if ' ' in line)
    return (
        _number(cpu.get('nr_throttled', '')), _number(cpu.get('throttled_usec', '')),
        _pressure(path, 'cpu.pressure'), _pressure(path, 'memory.pressure'),
        _number(_resource_text(path, 'memory.current').strip()),
    )


def _delta(before, after, unit=1):
    if before is None or after is None or after < before:
        return 'unknown'
    return (after - before) // unit


def _lavalink_pid():
    pid = getenv('VOCARD_LAVALINK_PID', '')
    return pid if len(pid) <= 10 and _number(pid) else None


def _sender_stat(task, only_helper=False):
    head, _, tail = _resource_text(task, 'stat').rpartition(') ')
    comm = head.partition(' (')[2]
    fields = tail.split()
    # These are state (3), ppid (4), starttime (22) and processor (39) in proc_pid_stat(5).
    if len(fields) < 37:
        return None
    if comm == UDP_HELPER_COMM:
        if fields[1] != _lavalink_pid() or fields[0] in ('Z', 'X', 'x'):
            return None
    elif only_helper or comm != SENDER_COMM:
        return None
    if len(fields[19]) > 20 or (started := _number(fields[19])) is None:
        return None
    state = fields[0]
    state = state.upper() if state in ('R', 'S', 'D', 'T', 't') else 'other'
    cpu = _number(fields[36]) if len(fields[36]) <= 5 else None
    return started, state, cpu if cpu is not None and cpu <= 65_535 else None


def _sender_wait(task):
    fields = _resource_text(task, 'schedstat').split()
    if len(fields) == 3 and len(fields[1]) <= 20:
        return _number(fields[1])
    return None


@dataclass(frozen=True, slots=True)
class _SenderProbe:
    task: Path
    started: int
    waited: int | None
    at_ms: int
    state: str
    wchan: str
    cpu: int | None

    @classmethod
    def read(cls, task, at_ms):
        if (stat := _sender_stat(task)) is None:
            return None
        started, state, cpu = stat
        symbol = _resource_text(task, 'wchan').strip()
        wchan = WAIT_CHANNELS.get(symbol, 'other') if symbol not in ('', '0') else 'unknown'
        return cls(task, started, _sender_wait(task), at_ms, state, wchan, cpu)

    def fields(self, timely_resume):
        extra = dict(sender_gap_at_ms=self.at_ms, sender_gap_state=self.state, sender_gap_wchan=self.wchan)
        if self.cpu is not None:
            extra['sender_gap_cpu'] = self.cpu
        if timely_resume and self.waited is not None:
            resumed = _sender_stat(self.task)
            if resumed is not None and resumed[0] == self.started:
                wait = _delta(self.waited, _sender_wait(self.task), MS)
                if isinstance(wait, int):
                    extra['sender_gap_wait_ms'] = wait
        return extra


@dataclass(frozen=True, slots=True)
class _Sample:
    before: int
    after: int
    out: int
    errors: int | None


def _sample(read):
    before = monotonic_ns()
    out, errors = read()
    return _Sample(before, monotonic_ns(), out, errors)


class _Window:
    def __init__(self, first):
        self.last = first
        self.last_change = None
        self.quiet = 0
        self.roll()

    def roll(self):
        self.start = self.last
        self.sample_max = self.quiet_max = self.gaps = 0
        self.bursts = self.burst_max = self.sample_delays = 0

    def observe(self, sample):
        if sample.out < self.last.out:
            raise ValueError('UDP counter went backwards')
        interval = sample.after - self.last.after
        self.sample_max = max(self.sample_max, interval)
        if interval >= LATE_READ:
            self.sample_delays += 1
        # A late counter read can accumulate normal traffic. Count a group only
        # if the entire interval, including both reads, fits inside one frame.
        sent = sample.out - self.last.out
        if sent >= 3 and sample.after - self.last.before <= 20 * MS:
            self.bursts += 1
            self.burst_max = max(self.burst_max, sent)
        gap = None
        if sent:
            if self.quiet >= 60 * MS:
                self.gaps += 1
                gap = self.quiet // MS
            self.last_change = sample.after
            self.quiet = 0
        elif self.last_change is not None:
            # Only count time between completed positive and begun unchanged reads.
            self.quiet = sample.before - self.last_change
            self.quiet_max = max(self.quiet_max, self.quiet)
        self.last = sample
        return gap


class _LiveWindow:
    """Keep enough counter reads for a one-second view, plus an ongoing quiet interval."""

    def __init__(self, first):
        self.samples = deque([(first, 0, 0)])
        self.quiet_since = first.after
        self.quiet = 0

    def observe(self, sample):
        previous = self.samples[-1][0]
        if sample.out == previous.out:
            self.quiet = sample.before - self.quiet_since
            quiet = self.quiet
        else:
            # Keep the last confirmed duration on the read that found new traffic.
            quiet = self.quiet
            self.quiet_since = sample.after
            self.quiet = 0
        self.samples.append((sample, quiet, sample.after - previous.after))
        while self.samples[0][0].after < sample.after - SECOND:
            self.samples.popleft()

    def metrics(self, now):
        since = now - SECOND
        recent = [entry for entry in self.samples if entry[0].after >= since]
        latest = self.samples[-1][0]
        metrics = {
            # Also show a stalled probe, without treating its unmeasured time as silence.
            'sample_max_ms': max(now - latest.after, max((interval for _, _, interval in recent), default=0)) / MS,
        }
        quiet = max((value for _, value, interval in recent if interval > 0), default=None)
        if quiet is not None:
            metrics['quiet_max_ms'] = quiet / MS
        if len(recent) >= 2:
            first = recent[0][0]
            elapsed = latest.after - first.after
            if elapsed > 0:
                metrics['udp_pps'] = (latest.out - first.out) * SECOND / elapsed
            errors = _delta(first.errors, latest.errors)
            if isinstance(errors, int):
                metrics['sndbuf_errors'] = errors
        return metrics


class AudioCadence:
    """Set active while any local player is playing and unpaused."""

    def __init__(self, version):
        self._version = version
        self._lock = Lock()
        self._thread = None
        self._session = None
        self._live = None
        self._closed = False
        self._sender_worker = (None, 0)
        self._next_gap = self._next_error = 0

    def set_active(self, active):
        with self._lock:
            if self._closed or active == (self._session is not None):
                return
            if not active:
                self._stop()
                return
            self._session = Event()
            if self._thread is None:
                self._thread = Thread(target=self._run, name='vocard-audio-cadence', daemon=True)
                try:
                    self._thread.start()
                except RuntimeError as error:
                    self._thread = None
                    self._stop()
                    self._unavailable(error)

    def close(self):
        """Request a final flush without blocking the caller."""
        with self._lock:
            self._closed = True
            self._stop()

    def live_metrics(self):
        with self._lock:
            return self._live.metrics(monotonic_ns()) if self._live is not None else {}

    def set_sender_worker(self, task, measured_at):
        """Publish the latest unambiguous choice without reading procfs under the lock."""
        with self._lock:
            if self._session is not None:
                self._sender_worker = task, measured_at

    def _probe_sender(self, sample, quiet):
        with self._lock:
            task, measured_at = self._sender_worker
        if task is not None and 0 <= sample.after - measured_at <= SENDER_MAX_AGE:
            return _SenderProbe.read(task, quiet // MS)
        return None

    def _stop(self):
        self._sender_worker = (None, 0)
        if self._session is not None:
            self._session.set()
            self._session = None
        self._live = None

    def _run(self):
        cgroup = _cgroup_path()
        while True:
            with self._lock:
                stop = self._session
                if stop is None:
                    self._thread = None
                    return
            try:
                with _udp_reader() as read:
                    self._observe(stop, cgroup, read)
            except (OSError, ValueError) as error:
                with self._lock:
                    if self._session is stop:
                        self._live = None
                if not stop.is_set():
                    self._unavailable(error)
                    stop.wait(5)

    def _observe(self, stop, cgroup, read):
        resources = _read_resources(cgroup)
        if stop.is_set():
            return
        window = _Window(_sample(read))
        live = _LiveWindow(window.last)
        with self._lock:
            if self._session is not stop:
                return
            self._live = live
        probe = None
        probed = False
        try:
            while not stop.wait(0.01):
                sample = _sample(read)
                if stop.is_set():
                    break
                previous = window.last
                gap = window.observe(sample)
                timely = sample.after - previous.after < LATE_READ
                with self._lock:
                    live.observe(sample)
                if sample.out != previous.out:
                    if gap is not None and sample.after >= self._next_gap:
                        self._next_gap = sample.after + 10 * SECOND
                        fields = probe.fields(timely) if probe is not None else {}
                        suffix = ''.join(f' {name}=%s' for name in fields)
                        LOG.warning('AUDIO_UDP_GAP version=%s component=audio stage=udp id=%s gap_ms=%s '
                                    'sample_max_ms=%s' + suffix, self._version, uuid4().hex,
                                    gap, window.sample_max // MS, *fields.values())
                    probe, probed = None, False
                elif (not probed and timely and 50 * MS <= window.quiet < 100 * MS
                      and sample.after >= self._next_gap):
                    # One early observation per quiet interval. Keep the UDP reader independent of late probes.
                    probed = True
                    probe = self._probe_sender(sample, window.quiet)
                if sample.after - window.start.after >= 30 * SECOND:
                    resources = self._summary(window, resources, cgroup)
                    window.roll()
        finally:
            if window.start is not window.last:
                self._summary(window, resources, cgroup)

    def _summary(self, window, previous, cgroup):
        resources = _read_resources(cgroup)
        memory = resources[-1]
        LOG.info('AUDIO_UDP_WINDOW version=%s component=audio stage=udp duration_ms=%s sent=%s sndbuf_errors=%s '
                 'quiet_max_ms=%s gaps=%s sample_max_ms=%s throttled_count=%s throttled_ms=%s cpu_pressure_ms=%s '
                 'memory_pressure_ms=%s memory_bytes=%s bursts=%s burst_max=%s sample_delays=%s',
                 self._version, (window.last.after - window.start.after) // MS, window.last.out - window.start.out,
                 _delta(window.start.errors, window.last.errors), window.quiet_max // MS, window.gaps,
                 window.sample_max // MS, _delta(previous[0], resources[0]), _delta(previous[1], resources[1], 1000),
                 _delta(previous[2], resources[2], 1000), _delta(previous[3], resources[3], 1000),
                 memory if memory is not None else 'unknown', window.bursts, window.burst_max, window.sample_delays)
        return resources

    def _unavailable(self, error):
        now = monotonic_ns()
        if now >= self._next_error:
            self._next_error = now + 60 * SECOND
            LOG.warning('AUDIO_UDP_UNAVAILABLE version=%s component=audio stage=udp id=%s error=%s',
                        self._version, uuid4().hex, type(error).__name__)
