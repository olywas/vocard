"""Run inside Linux with the path to the freshly compiled UDP pacer."""
import contextlib
import os
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

PACER = sys.argv.pop(1)
FRAME_COUNT = 24


@contextlib.contextmanager
def receiver(family):
    host = "::1" if family == socket.AF_INET6 else "127.0.0.1"
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.bind((host, 0))
        sock.settimeout(1)
        yield sock


def record(sock, payload):
    ip = socket.inet_pton(sock.family, sock.getsockname()[0])
    family = 6 if sock.family == socket.AF_INET6 else 4
    return struct.pack("!BHH16s", family, sock.getsockname()[1], len(payload), ip) + payload


class PacerTest(unittest.TestCase):
    @contextlib.contextmanager
    def pacer(self, executable=PACER):
        with subprocess.Popen([executable], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, bufsize=0) as process:
            try:
                self.assertEqual(self.read(process, 1), b"\x7f", "missing ready byte")
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                self.assertEqual(process.stderr.read(), b"")

    def read(self, process, count):
        data = bytearray()
        deadline = time.monotonic() + 2
        while len(data) < count:
            timeout = max(deadline - time.monotonic(), 0)
            self.assertTrue(select.select([process.stdout], [], [], timeout)[0],
                            "timed out waiting for pacer protocol")
            chunk = process.stdout.read(count - len(data))
            if not chunk:
                break
            data += chunk
        return bytes(data)

    def test_fragmented_ipv4_record_and_stable_source(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            frame = record(sock, b"\x00\xff\x02")
            for part in (frame[:2], frame[2:20], frame[20:22], frame[22:]):
                process.stdin.write(part)
                time.sleep(0.002)
            payload, source = sock.recvfrom(4096)
            self.assertEqual(payload, b"\x00\xff\x02")
            self.assertEqual(self.read(process, 1), b"\x01")

            process.stdin.write(record(sock, bytes(4096)))
            self.assertEqual(sock.recvfrom(4096), (bytes(4096), source))
            self.assertEqual(self.read(process, 1), b"\x01")

    def test_ipv6_destination(self):
        with receiver(socket.AF_INET6) as sock, self.pacer() as process:
            process.stdin.write(record(sock, b"IPv6"))
            self.assertEqual(sock.recv(4096), b"IPv6")
            self.assertEqual(self.read(process, 1), b"\x01")

    def test_startup_reserve_smooths_gap_after_three_frames(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            frames = [record(sock, bytes([index])) for index in range(8)]
            started = time.monotonic()
            process.stdin.write(b"".join(frames[:3]))

            def write_remaining():
                time.sleep(max(started + 0.083 - time.monotonic(), 0))
                process.stdin.write(b"".join(frames[3:]))

            writer = threading.Thread(target=write_remaining, daemon=True)
            writer.start()
            arrivals = []
            for index in range(len(frames)):
                self.assertEqual(sock.recv(4096), bytes([index]))
                arrivals.append(time.monotonic())
            writer.join()

            elapsed = (arrivals[3] - arrivals[2]) * 1000
            startup = (arrivals[0] - started) * 1000
            print(f"startup: {startup:.2f} ms, gap from packet 3 to 4: {elapsed:.2f} ms", flush=True)
            self.assertLess(elapsed, 35)
            self.assertGreater(elapsed, 10)
            self.assertGreater(startup, 20)
            self.assertLess(startup, 45)

    def test_queued_frames_keep_time_during_parent_pause(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            input_frames = b"".join(record(sock, bytes([index])) for index in range(FRAME_COUNT))
            process.stdin.write(input_frames)
            # Nothing is written to the pacer for the next 23 × 20 ms.
            arrivals = []
            for index in range(FRAME_COUNT):
                self.assertEqual(sock.recv(4096), bytes([index]))
                arrivals.append(time.monotonic())
            intervals = [(after - before) * 1000 for before, after in zip(arrivals, arrivals[1:])]
            print(f"queued: min={min(intervals):.2f} max={max(intervals):.2f} ms",
                  flush=True)
            self.assertGreater(min(intervals), 10)
            self.assertLess(max(intervals), 40)
            self.assertAlmostEqual(arrivals[-1] - arrivals[0], 0.46, delta=0.07)
            self.assertEqual(self.read(process, FRAME_COUNT), b"\x01" * FRAME_COUNT)

    def test_late_wakeup_does_not_send_a_burst(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            process.stdin.write(b"".join(record(sock, bytes([index])) for index in range(8)))
            self.assertEqual(sock.recv(4096), bytes([0]))
            os.kill(process.pid, signal.SIGSTOP)
            time.sleep(0.12)
            os.kill(process.pid, signal.SIGCONT)
            arrivals = []
            for index in range(1, 8):
                self.assertEqual(sock.recv(4096), bytes([index]))
                arrivals.append(time.monotonic())
            intervals = [(after - before) * 1000 for before, after in zip(arrivals, arrivals[1:])]
            print(f"after scheduler stop: min={min(intervals):.2f} ms", flush=True)
            self.assertGreater(min(intervals), 10)

    @unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
    def test_slow_sendto_does_not_send_a_burst(self):
        # Delay the second send before it reaches the actual UDP socket.
        wrapper = """
#define _POSIX_C_SOURCE 200809L
#include <sys/socket.h>
#include <time.h>

ssize_t __real_sendto(int, const void *, size_t, int, const struct sockaddr *, socklen_t);

ssize_t __wrap_sendto(int fd, const void *buf, size_t n, int flags,
                      const struct sockaddr *addr, socklen_t addrlen)
{
    static int calls = 0;
    if (++calls == 2) {
        const struct timespec delay = {.tv_nsec = 180000000};
        nanosleep(&delay, 0);
    }
    return __real_sendto(fd, buf, n, flags, addr, addrlen);
}
"""
        with tempfile.TemporaryDirectory() as directory:
            wrapper_source = Path(directory) / "delay.c"
            wrapper_source.write_text(wrapper, encoding="utf-8")
            wrapped_pacer = Path(directory) / "test-pacer"
            subprocess.run(
                ["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-std=c11",
                 Path(__file__).with_name("pacer.c"), wrapper_source, "-Wl,--wrap=sendto",
                 "-o", wrapped_pacer], check=True)

            with receiver(socket.AF_INET) as sock, self.pacer(wrapped_pacer) as process:
                process.stdin.write(b"".join(record(sock, bytes([index])) for index in range(3)))
                arrivals = []
                for index in range(3):
                    self.assertEqual(sock.recv(4096), bytes([index]))
                    arrivals.append(time.monotonic())

                self.assertGreater(arrivals[1] - arrivals[0], 0.15)
                elapsed = (arrivals[2] - arrivals[1]) * 1000
                print(f"after delayed sendto: {elapsed:.2f} ms", flush=True)
                self.assertGreater(elapsed, 10)

    def test_pipe_backpressure_preserves_order(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            payloads = [bytes([index]) * 4096 for index in range(100)]
            frames = memoryview(b"".join(record(sock, payload) for payload in payloads))
            write_errors = []

            def write_frames():
                try:
                    pending = frames
                    while pending:
                        pending = pending[process.stdin.write(pending):]
                except OSError as error:
                    write_errors.append(error)

            writer = threading.Thread(target=write_frames, daemon=True)
            writer.start()
            for payload in payloads:
                self.assertEqual(sock.recv(4096), payload)
            writer.join(timeout=1)
            self.assertFalse(writer.is_alive())
            self.assertEqual(write_errors, [])
            self.assertEqual(self.read(process, len(payloads)), b"\x01" * len(payloads))

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "requires a pidfd-capable Python")
    def test_parent_death_stops_child_with_input_pipe_open(self):
        try:
            os.close(os.pidfd_open(os.getpid()))
        except OSError as error:
            self.skipTest(f"pidfd_open unavailable: {error.strerror}")

        # The test runner keeps the input pipe open after killing the launcher.
        # Only the pacer holds the output write end after the launcher dies.
        input_read, input_write = os.pipe()
        output_read, output_write = os.pipe()
        launcher = (
            "import subprocess, sys;"
            "child = subprocess.Popen([sys.argv[1]], stdin=int(sys.argv[2]), stdout=int(sys.argv[3]));"
            "child.wait()"
        )
        with subprocess.Popen([sys.executable, "-c", launcher, PACER, str(input_read),
                               str(output_write)], pass_fds=(input_read, output_write)) as parent:
            os.close(input_read)
            os.close(output_write)
            try:
                self.assertTrue(select.select([output_read], [], [], 1)[0])
                self.assertEqual(os.read(output_read, 1), b"\x7f")
                parent.kill()
                parent.wait(timeout=1)
                self.assertTrue(select.select([output_read], [], [], 1)[0])
                self.assertEqual(os.read(output_read, 1), b"")
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=1)
                os.close(input_write)
                os.close(output_read)

    def test_idle_uses_new_deadline(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            process.stdin.write(record(sock, b"start"))
            self.assertEqual(sock.recv(4096), b"start")
            time.sleep(0.12)
            resumed_at = time.monotonic()
            process.stdin.write(record(sock, b"resume") + record(sock, b"next"))
            self.assertEqual(sock.recv(4096), b"resume")
            resumed = time.monotonic()
            self.assertLess(resumed - resumed_at, 0.025)
            self.assertEqual(sock.recv(4096), b"next")
            self.assertGreater(time.monotonic() - resumed, 0.01)

    def test_invalid_frame_exits_without_ack(self):
        malformed = (
            struct.pack("!BHH16s", 5, 5000, 1, bytes(16)),
            struct.pack("!BHH16s", 4, 5000, 0, bytes(16)),
            struct.pack("!BHH16s", 4, 5000, 4097, bytes(16)),
            struct.pack("!BHH16s", 4, 5000, 1, b"\x7f\0\0\1" + b"\xff" * 12),
        )
        for header in malformed:
            with self.subTest(header_length=len(header)), self.pacer() as process:
                process.stdin.write(header)
                self.assertEqual(process.wait(timeout=1), 1)
                self.assertEqual(self.read(process, 1), b"")

    def test_send_failure_acknowledged_and_stream_continues(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            frame = record(sock, b"failure")
            process.stdin.write(frame[:1] + bytes(2) + frame[3:] + record(sock, b"valid"))
            self.assertEqual(self.read(process, 2), b"\x00\x01")
            self.assertEqual(sock.recv(4096), b"valid")

    def test_closed_input_terminates_immediately(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            process.stdin.write(record(sock, b"queued") * FRAME_COUNT)
            process.stdin.close()
            self.assertEqual(process.wait(timeout=0.3), 0)

    def test_closed_input_rejects_an_incomplete_record(self):
        with receiver(socket.AF_INET) as sock, self.pacer() as process:
            process.stdin.write(record(sock, b"partial")[:-1])
            time.sleep(0.03)
            process.stdin.close()
            self.assertEqual(process.wait(timeout=1), 1)
            self.assertEqual(self.read(process, 1), b"")


if __name__ == "__main__":
    unittest.main()
