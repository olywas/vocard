import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicelink.radio_catalogue import (
    MAX_BYTES, MAX_ROWS, RadioConfigError, custom_station, public_stream_host, read_import, write_import,
)


STREAM = "https://audio.broadcaster.org/live"
ENTRY = {"url": STREAM, "name": "  Łódź na żywo  ", "genre": " Jazz ", "country": "pl"}


class RadioImportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "radio.json"

    def write(self, records):
        self.path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8-sig")

    def test_import_normalizes_fields_and_deduplicates_without_rewriting_stream_url(self):
        alternate = "https://AUDIO.broadcaster.org:443/live"
        self.write([ENTRY, {**ENTRY, "name": "Duplicate", "url": alternate}])
        stations, _ = read_import(self.path)
        self.assertEqual(list(stations.values()), [{"url": STREAM, "name": "Łódź na żywo", "genre": "Jazz", "country": "PL"}])
        first = custom_station(STREAM, stations)
        fallback = custom_station(alternate, {})
        self.assertEqual(first["id"], fallback["id"])
        self.assertEqual(fallback["name"], "audio.broadcaster.org")
        self.assertEqual(fallback["url"], alternate)
        self.assertEqual(first["logo"], "")

    def test_bad_rows_do_not_stop_the_import_or_leak_data(self):
        self.write([
            ENTRY,
            {**ENTRY, "name": 24},
            {**ENTRY, "name": "Too long" * 20},
            {**ENTRY, "genre": "a" * 61},
            {**ENTRY, "name": "\u202e"},
            {**ENTRY, "name": "<b>station</b>"},
            {**ENTRY, "country": "ZZ"},
            {**ENTRY, "logo": "https://images.broadcaster.org/logo.png"},
            {**ENTRY, "url": f"{STREAM}?signature=secret-marker"},
        ])
        with self.assertLogs("vocard.radio", level="WARNING") as logs:
            self.assertEqual(len(read_import(self.path)[0]), 1)
        self.assertIn("AUDIO_RADIO_IMPORT_ROWS", logs.output[0])
        self.assertIn("8 invalid station rows", logs.output[0])
        self.assertNotIn("secret-marker", logs.output[0])

    def test_missing_invalid_or_large_file_falls_back_to_empty_import(self):
        self.assertEqual(read_import(self.path)[0], {})
        for data, reason in (
            (b"[", "JSON"),
            (b"\xff", "JSON"),
            (b"[" * 1500, "JSON"),
            (b" " * (MAX_BYTES + 1), "SIZE"),
            (b"{}", "LIST"),
            (json.dumps([ENTRY] * (MAX_ROWS + 1)).encode(), "LIST"),
        ):
            with self.subTest(reason=reason), self.assertLogs("vocard.radio", level="WARNING") as logs:
                self.path.write_bytes(data)
                self.assertEqual(read_import(self.path), ({}, None))
                self.assertIn(f"AUDIO_RADIO_IMPORT_{reason}", logs.output[0])

    def test_failed_or_stale_replacement_keeps_the_existing_file(self):
        self.write([ENTRY])
        raw = self.path.read_bytes()
        _, revision = read_import(self.path)
        for replacement, expected, failure in (
            ([{**ENTRY, "url": "https://192.168.10.3/live"}], "VALIDATION", None),
            ([ENTRY, ENTRY], "VALIDATION", None),
            ([], "WRITE", OSError("permission lost")),
        ):
            with self.subTest(expected=expected), patch("voicelink.radio_catalogue.os.replace", side_effect=failure):
                with self.assertRaisesRegex(RadioConfigError, f"RADIO_CONFIG_{expected}"):
                    write_import(self.path, replacement, revision)
                self.assertEqual(self.path.read_bytes(), raw)
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.write([])
        with self.assertRaisesRegex(RadioConfigError, "RADIO_CONFIG_CONFLICT"):
            write_import(self.path, [ENTRY], revision)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8-sig")), [])

    def test_public_stream_filters_legacy_sensitive_addresses(self):
        for url in (
            "https://audio.broadcaster.org",
            STREAM,
            f"{STREAM}/",
            "https://ext.broadcaster.org:443/mounts/jazz-mp3",
            "https://stream.broadcaster.org/stream.MP3",
        ):
            with self.subTest(url=url):
                self.assertIsNotNone(public_stream_host(url))
        for url in (
            "http://audio.broadcaster.org/live",
            "https://user:password@audio.broadcaster.org/live",
            "https://audio.broadcaster.org:8443/live",
            "https://audio.broadcaster.org:/live",
            f"{STREAM}?",
            f"{STREAM}#",
            f"{STREAM}?signature=test",
            f"{STREAM}/token/secret",
            f"{STREAM}/../jazz",
            f"{STREAM}/%2fother",
            "https://audio.broadcaster.org/aac",
            "https://audio.broadcaster.org/jazz-aacp",
            "https://audio.broadcaster.org/radio.m3u8",
            "https://audio.broadcaster.org/playlist/",
            "https://192.168.10.3/live",
            "https://[::1]/live",
            "https://internal/live",
            "https://music.internal/live",
            "https://example.invalid/live",
            f"{STREAM}/" + "a" * 512,
        ):
            with self.subTest(url=url):
                self.assertIsNone(public_stream_host(url))
