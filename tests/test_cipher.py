"""Offline checks for the pinned, user-side yt-cipher download."""
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from docker import cipher


class CipherTests(unittest.TestCase):
    def setUp(self):
        path = tempfile.TemporaryDirectory()
        self.addCleanup(path.cleanup)
        self.root = Path(path.name)
        self.cache = self.root / "cache" / "binary"
        self.target = self.root / "yt-server"
        self.binary = b"example for testing"
        attrs = patch.multiple(cipher, CACHE=self.cache, TARGET=self.target,
                               BINARY_SHA=sha256(self.binary).hexdigest(),
                               BINARY_BYTES=len(self.binary))
        attrs.start()
        self.addCleanup(attrs.stop)

    def test_bad_fetch_cannot_be_executed(self):
        with patch.object(cipher, "_download", return_value=b"X" * len(self.binary)):
            with self.assertRaises(RuntimeError):
                cipher.install()
        self.assertFalse(self.target.exists())

    def test_authenticated_cache_and_replacement(self):
        with patch.object(cipher, "_download", return_value=self.binary) as fetch:
            self.assertEqual(cipher.install(), str(self.target))
            self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)
            self.target.unlink()
            cipher.install()
            fetch.assert_called_once()
            self.cache.write_bytes(b"X" * len(self.binary))
            cipher.install()
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(self.target.read_bytes(), self.binary)
