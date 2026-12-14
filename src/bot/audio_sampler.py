"""Passive one-second samples collected independently of dashboard traffic."""

import asyncio
import logging
import math
import os
from pathlib import Path
from time import monotonic, monotonic_ns, time
from uuid import uuid4

from audio_cadence import PROC_NET, SECOND, SENDER_COMM, _cgroup_path, _lavalink_pid, _number, _resource_text, _sender_stat

LOG = logging.getLogger("vocard")
SAMPLE_SECONDS = 1.0
PROC = Path("/proc")
MEMORY_INTERVAL = 30 * SECOND


def _memory_breakdown(cgroup):
    """Optional Linux counters. Never read or log command lines or environment contents."""
    fields = {}
    for filename, names, suffix in (
        ("memory.stat", ("anon", "file", "shmem"), "bytes"),
        ("memory.events", ("high", "max", "oom", "oom_kill"), "count"),
    ):
        for line in _resource_text(cgroup, filename).splitlines():
            name, _, raw = line.partition(" ")
            if name in names and (value := _number(raw.strip())) is not None:
                fields[f"{name}_{suffix}"] = value
    for service in ("bot", "dashboard", "lavalink", "mongo", "cipher"):
        pid = "self" if service == "bot" else os.getenv(f"VOCARD_{service.upper()}_PID", "")
        if service != "bot" and not (pid.isascii() and pid.isdecimal() and len(pid) <= 10):
            continue
        for line in _resource_text(PROC / pid, "status").splitlines():
            if line.startswith("RssAnon:"):
                parts = line.split()
                if len(parts) == 3 and parts[2] == "kB" and (kib := _number(parts[1])) is not None:
                    fields[f"{service}_anon_bytes"] = kib * 1024
                break
    return fields


def _read_network(path):
    rows = path.read_text(encoding="ascii").splitlines()
    if len(rows) < 2:
        raise ValueError("Missing interface counters")
    interfaces = {}
    for row in rows[2:]:
        name, separator, counters = row.rpartition(":")
        name = name.strip()
        if name == "lo":
            continue
        columns = counters.split()
        if not separator or not name or len(columns) < 16:
            raise ValueError("Missing interface counters")
        received, sent = _number(columns[0]), _number(columns[8])
        if received is None or sent is None:
            raise ValueError("Invalid interface byte counter")
        interfaces[name] = (received, sent)
    return interfaces


class _SystemSampler:
    def __init__(self, network, cgroup):
        self.network = network
        self.cgroup = cgroup
        self.previous_network = self.previous_cpu = self.previous_time = None

    def sample(self, now):
        try:
            network = _read_network(self.network)
        except (OSError, ValueError):
            network = None
        cpu = None
        for line in _resource_text(self.cgroup, "cpu.stat").splitlines():
            name, _, value = line.partition(" ")
            if name == "usage_usec":
                cpu = _number(value.strip())
                break

        metrics = {}
        memory = _number(_resource_text(self.cgroup, "memory.current").strip())
        if memory is not None:
            metrics["memory_bytes"] = memory
        if self.previous_time is not None and now > self.previous_time:
            elapsed = (now - self.previous_time) / SECOND
            if cpu is not None and self.previous_cpu is not None and cpu >= self.previous_cpu:
                # One core running for the whole interval accounts for 100 percent.
                metrics["cpu_pct"] = (cpu - self.previous_cpu) / 10_000 / elapsed
            metrics.update(self._network_rates(network, elapsed))
        self.previous_network, self.previous_cpu, self.previous_time = network, cpu, now
        return metrics

    def _network_rates(self, current, elapsed):
        previous = self.previous_network
        if previous is None or current is None or previous.keys() != current.keys():
            return {}
        metrics = {}
        # Aggregate every non-loopback interface in the container namespace.
        # Detect counter resets before summing, so traffic elsewhere cannot hide a reset.
        for index, key in enumerate(("rx_bps", "tx_bps")):
            deltas = [current[name][index] - previous[name][index] for name in current]
            if all(delta >= 0 for delta in deltas):
                metrics[key] = sum(deltas) / elapsed
        return metrics


def _bot_metrics(node, now, voice_max_age_ms):
    players = node.players.values()
    metrics = {"playing": any(p.is_playing and not p.is_paused for p in players)}
    if node.bot.ws is not None and node.bot.ws.open:
        latency = node.bot.latency
        if math.isfinite(latency) and latency >= 0:
            metrics["bot_ping_ms"] = latency * 1_000
    if not node.is_connected:
        return metrics

    latest = None
    for player in players:
        if not player.is_connected:
            continue
        ping, updated = player._ping, player._last_ping_update
        if type(ping) is int and ping >= 0 and updated > 0 and 0 <= now - updated <= voice_max_age_ms:
            if latest is None or updated > latest[0]:
                latest = (updated, ping)
    if latest is not None:
        updated, ping = latest
        metrics.update(discord_ping_ms=ping, voice_age_ms=now - updated)
    return metrics


class _SenderSchedule:
    """Linux schedstat deltas for the external sender or Java's fallback worker pool."""
    def __init__(self):
        pid = _lavalink_pid()
        self.root = PROC / pid / "task" if pid else None
        self.workers = ()
        self.helpers = ()
        self.active_worker = None
        self.refresh = self.helper_refresh = 0
        self.last = None

    @staticmethod
    def _sender(task):
        return _resource_text(task, "comm").strip() == SENDER_COMM

    def _helpers(self, now):
        if now < self.helper_refresh and all(
            (stat := _sender_stat(task, only_helper=True)) is not None and stat[0] == started
            for task, started in self.helpers
        ):
            return self.helpers
        self.helper_refresh = now + 2 * SECOND
        # Any Java thread can fork the helper, so use process entries in this namespace.
        found = []
        try:
            for process in PROC.iterdir():
                pid = process.name
                if len(pid) > 10 or not _number(pid):
                    continue
                task = process / "task" / pid
                if (stat := _sender_stat(task, only_helper=True)) is not None:
                    found.append((task, stat[0]))
        except OSError:
            return ()
        return tuple(sorted(found))

    def _java_workers(self, now):
        if now >= self.refresh:
            self.refresh = now + 5 * SECOND
            try:
                self.workers = tuple(sorted(task for task in self.root.iterdir() if self._sender(task)))
            except OSError:
                self.workers = ()
            if self.workers:
                self.refresh = now + 30 * SECOND
        return self.workers

    def sample(self, now, playing):
        previous, self.last = self.last, None
        self.active_worker = None
        if not playing or self.root is None:
            return {}
        helpers = self._helpers(now)
        if helpers != self.helpers:
            previous = None
            self.refresh = 0
        self.helpers = helpers
        if len(helpers) > 1:
            return {}
        workers = (helpers[0][0],) if helpers else self._java_workers(now)
        if not workers:
            return {}
        counters = {}
        for task in workers:
            if not helpers and not self._sender(task):
                self.refresh = 0
                return {}
            parts = _resource_text(task, "schedstat").split()
            if len(parts) != 3 or any(len(p) > 20 or _number(p) is None for p in parts):
                return {}
            counters[task] = tuple(map(int, parts))
        self.last = now, counters
        if helpers:
            self.active_worker = workers[0]
        if previous is None or previous[1].keys() != counters.keys():
            return {}
        then, before = previous
        if not 0 < now - then <= 3 * SECOND:
            return {}
        totals = [0, 0, 0]
        scheduled = []
        for task, values in counters.items():
            for i, count in enumerate(values):
                delta = count - before[task][i]
                if delta < 0:
                    return {}
                totals[i] += delta
            if values != before[task]:
                scheduled.append(task)
        # A single wakeup need not come from active playback.
        if len(scheduled) == 1 and totals[2] >= 2:
            self.active_worker = scheduled[0]
        run, wait, slices = totals
        return dict(sender_interval_ms=(now - then) / 1e6, sender_run_ms=run / 1e6,
                    sender_wait_ms=wait / 1e6, sender_slices=slices)


class _Sampler:
    def __init__(self, cadence):
        self.cadence = cadence
        self.system = None
        self.sender = _SenderSchedule()
        self.version = os.getenv("VOCARD_RELEASE", "dev")
        self.next_warning = {}
        self.next_memory = 0

    def write(self, metrics, bot_error):
        if bot_error is not None:
            self.warn("bot", bot_error)
        try:
            if self.system is None:
                self.system = _SystemSampler(PROC_NET / "dev", _cgroup_path())
            now = monotonic_ns()
            metrics.update(self.system.sample(now))
            metrics.update(self.sender.sample(now, metrics.get("playing")))
            if now >= self.next_memory:
                self.next_memory = now + MEMORY_INTERVAL
                detail = _memory_breakdown(self.system.cgroup)
                if detail:
                    fields = " ".join(f"{key}=%s" for key in detail)
                    LOG.info("AUDIO_MEMORY version=%s component=audio stage=system playing=%s memory_bytes=%s " + fields,
                             self.version, metrics.get("playing"), metrics.get("memory_bytes"), *detail.values())
            if self.cadence is not None:
                self.cadence.set_sender_worker(self.sender.active_worker, now)
        except Exception as error:
            self.warn("system", error)
        if metrics.get("playing"):
            try:
                metrics.update(self.cadence.live_metrics())
            except Exception as error:
                self.warn("udp", error)
        try:
            from audio_live import write_sample
            write_sample(metrics)
        except Exception as error:
            self.warn("write", error)

    def warn(self, stage, error):
        now = monotonic()
        if now >= self.next_warning.get(stage, 0):
            self.next_warning[stage] = now + 60
            LOG.warning("AUDIO_LIVE_SAMPLE_FAILED id=%s version=%s component=audio stage=%s error=%s",
                        uuid4().hex, self.version, stage, type(error).__name__)


def _first_delay(now):
    # Aim for the middle of a UTC slot. Sub-millisecond scheduling noise around
    # the second boundary would otherwise overwrite adjacent good measurements.
    return SAMPLE_SECONDS * 1.5 - now % SAMPLE_SECONDS


async def run_audio_sampler(node, voice_max_age_ms):
    loop = asyncio.get_running_loop()
    sampler = _Sampler(node._cadence)
    deadline = loop.time() + _first_delay(time())
    while True:
        await asyncio.sleep(max(0, deadline - loop.time()))
        metrics = {"loop_lag_ms": max(0, loop.time() - deadline) * 1_000}
        bot_error = None
        try:
            metrics.update(_bot_metrics(node, time() * 1_000, voice_max_age_ms))
        except Exception as error:
            bot_error = error

        # Filesystem and procfs reads stay outside the bot's event loop.
        worker = asyncio.create_task(asyncio.to_thread(sampler.write, metrics, bot_error))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise

        deadline += SAMPLE_SECONDS
        overdue = loop.time() - deadline
        if overdue >= 0:
            # Missed intervals remain missing. Do not write a burst of catch-up samples.
            deadline += (int(overdue / SAMPLE_SECONDS) + 1) * SAMPLE_SECONDS
