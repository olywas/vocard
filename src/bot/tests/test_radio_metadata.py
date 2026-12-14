import asyncio
import io
import json
import unittest
from unittest.mock import patch

import aiohttp

from voicelink import radio_metadata
from voicelink.radio import STATIONS


NOW = 1797256800
ESKA = "https://front-api.grupazprmedia.pl/music/v2/now_playing/2380/"
EUROZET = "https://rds.eurozet.pl/reader/var/antyradio.json?callback=rdsData"
FIP = "https://api.radiofrance.fr/livemeta/pull/7"
ZLOTE_PRZEBOJE = STATIONS["radio-zlote-przeboje"]["url"]


class Body:
    def __init__(self, value):
        self.stream = io.BytesIO(value)
        self.bytes_read = 0

    async def readexactly(self, size):
        data = self.stream.read(size)
        self.bytes_read += len(data)
        if len(data) != size:
            raise asyncio.IncompleteReadError(data, size)
        return data


class Response:
    def __init__(self, payload, *, headers=None, status=200):
        self.status = status
        self.content = Body(payload)
        self.headers = headers or {}
        self.content_length = self.headers.get("Content-Length")
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    def raise_for_status(self):
        if self.status >= 400:
            raise aiohttp.ClientResponseError(None, (), status=self.status)


class Session:
    def __init__(self, routes):
        self.routes = routes
        self.requests = []

    def get(self, url, **kwargs):
        self.requests.append((url, kwargs))
        result = self.routes[url]
        if isinstance(result, Exception):
            raise result
        return result


def json_body(payload):
    return json.dumps(payload, ensure_ascii=False).encode()


def eurozet_body(payload):
    return b"rdsData(" + json_body(payload) + b");"


def icy_frame(value):
    block = f"StreamTitle='{value}';".encode()
    blocks = (len(block) + 15) // 16
    return b"\x00" * 16000 + bytes([blocks]) + block.ljust(blocks * 16, b"\x00")


class RadioMetadataTests(unittest.IsolatedAsyncioTestCase):
    async def current(self, session, station_id):
        with patch("time.time", return_value=NOW):
            return await radio_metadata.now_playing(session, STATIONS[station_id])

    async def test_provider_fields_are_normalized_and_omit_other_metadata(self):
        response = Response(json_body({"current": {
            "artists": ["  MGMT  ", "Christine &amp; the Queens"],
            "name": "  Dancing&nbsp;in   Babylon ",
            "image": "https://images.example.invalid/cover.png",
        }}))
        session = Session({ESKA: response})

        result = await self.current(session, "radio-eska")

        self.assertEqual(result, {"artist": "MGMT, Christine & the Queens", "title": "Dancing in Babylon"})
        self.assertFalse(session.requests[0][1].get("allow_redirects", True))
        self.assertLessEqual(session.requests[0][1]["timeout"].total, 10)
        self.assertTrue(response.closed)

    async def test_eska_never_returns_past_track_as_current(self):
        session = Session({ESKA: Response(json_body({
            "current": None,
            "pasts": [{"artists": ["Artist"], "name": "Past title"}],
        }))})

        self.assertIsNone(await self.current(session, "radio-eska"))

    async def test_eska_rejects_autopromotion_and_invalid_values(self):
        for artist, title in (
            ("ESKA Warszawa", "Hity Na Czasie"),
            ("Artist", "Pobierz apkę i słuchaj wszędzie!"),
            ("Artist", "STOP_AD_BREAK"),
            ("Artist", "https://example.invalid/audio?secret=value"),
            ({"name": "Artist"}, "Title"),
            ("Artist", "<script>Title</script>"),
            ("Artist", "Title\x00"),
        ):
            with self.subTest(artist=artist, title=title):
                session = Session({ESKA: Response(json_body({"current": {
                    "artists": [artist], "name": title,
                }}))})
                self.assertIsNone(await self.current(session, "radio-eska"))

    async def test_eurozet_returns_current_artist_and_title(self):
        session = Session({EUROZET: Response(eurozet_body({
            "now": {"artist": "NICKELBACK", "title": "Rockstar", "startDate": "2026-12-14 14:57:00"},
            "prev": {"artist": "Other", "title": "Previous"},
        }))})

        self.assertEqual(await self.current(session, "antyradio"), {"artist": "NICKELBACK", "title": "Rockstar"})

    async def test_eurozet_rejects_stale_or_non_json_response(self):
        payloads = (
            eurozet_body({"now": {"artist": "Artist", "title": "Previous", "startDate": "2026-12-13 12:00:00"}}),
            b'wrongCallback({"now":{"artist":"Artist","title":"Title"}});',
            b'rdsData({"now":{"artist":"Artist","title":"Title"}}); runOtherCode();',
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                self.assertIsNone(await self.current(Session({EUROZET: Response(payload)}), "antyradio"))

    async def test_fip_selects_only_current_track_from_schedule(self):
        steps = {
            "future": {"start": NOW + 100, "end": NOW + 250, "title": "Future", "authors": "Artist", "embedType": "song"},
            "past": {"start": NOW - 250, "end": NOW - 100, "title": "Previous", "authors": "Artist", "embedType": "song"},
            "current": {"start": NOW - 100, "end": NOW + 100, "title": "Adore", "authors": "Prince", "embedType": "song"},
        }
        session = Session({FIP: Response(json_body({"steps": steps}))})
        self.assertEqual(await self.current(session, "fip"), {"artist": "Prince", "title": "Adore"})

        del steps["current"]
        session = Session({FIP: Response(json_body({"steps": steps}))})
        self.assertIsNone(await self.current(session, "fip"))

    async def test_icy_reads_bounded_metadata_and_ignores_ad_markers(self):
        payload = icy_frame("STOP_AD_BREAK") + icy_frame("Shakin' Stevens / Merry Christmas Everyone")
        response = Response(payload + b"\x00" * 1000000, headers={
            "Content-Type": "audio/mpeg",
            "icy-metaint": "16000",
        })
        session = Session({ZLOTE_PRZEBOJE: response})

        self.assertEqual(await self.current(session, "radio-zlote-przeboje"),
                         {"artist": "Shakin' Stevens", "title": "Merry Christmas Everyone"})
        self.assertEqual(session.requests[-1][1]["headers"]["Icy-MetaData"], "1")
        self.assertEqual(response.content.bytes_read, len(payload))
        self.assertTrue(response.closed)

    async def test_icy_ignores_large_intervals_and_truncated_blocks(self):
        for interval, payload in (("10000000", b"\x00" * 100000), ("16000", b"\x00" * 16000 + b"\xff_")):
            with self.subTest(interval=interval):
                response = Response(payload, headers={"Content-Type": "audio/mpeg", "icy-metaint": interval})
                self.assertIsNone(await self.current(Session({ZLOTE_PRZEBOJE: response}), "radio-zlote-przeboje"))
                self.assertLess(response.content.bytes_read, 17000)

    async def test_hidden_redirect_is_never_followed(self):
        response = Response(b"", headers={"Location": "https://untrusted.invalid/private"}, status=302)
        session = Session({ESKA: response})

        self.assertIsNone(await self.current(session, "radio-eska"))
        self.assertEqual([url for url, _ in session.requests], [ESKA])
        self.assertTrue(response.closed)

    async def test_catalogue_entry_cannot_be_used_with_arbitrary_url(self):
        session = Session({})
        for station in (
            {"id": "radio-zlote-przeboje", "url": "http://127.0.0.1/private"},
            {"id": "radio-zlote-przeboje", "url": "https://trusted.invalid@127.0.0.1/private"},
            {"id": "unknown", "url": ZLOTE_PRZEBOJE},
        ):
            with self.subTest(station=station):
                self.assertIsNone(await radio_metadata.now_playing(session, station))
        self.assertEqual(session.requests, [])

    async def test_oversized_and_stale_http_responses_do_not_supply_titles(self):
        payload = json_body({"current": {"artists": ["Artist"], "name": "Title"}})
        for response in (
            Response(payload + b" " * 1000000),
            Response(payload, headers={"Content-Length": 1000000}),
            Response(payload, headers={"Age": "600"}),
        ):
            with self.subTest(headers=response.headers):
                self.assertIsNone(await self.current(Session({ESKA: response}), "radio-eska"))
                self.assertLess(response.content.bytes_read, 300000)
                self.assertTrue(response.closed)

    async def test_transport_failures_reach_the_caller(self):
        for problem in (aiohttp.ClientConnectionError(), TimeoutError(), Response(b"", status=503)):
            with self.subTest(problem=type(problem)):
                with self.assertRaises((aiohttp.ClientError, TimeoutError)):
                    await self.current(Session({ESKA: problem}), "radio-eska")


    async def test_rmf_playlist_respects_current_slot_and_declared_duration(self):
        for station_id, station_number in (("rmf-fm", 5), ("rmf-maxxx", 6), ("rmf-classic", 7)):
            with self.subTest(station=station_id):
                url = f"https://api.rmfon.pl/stations/{station_number}/playlist"
                current = {"order": 0, "timestamp": NOW - 60, "lenght": "180",
                           "author": "Florence &amp; The Machine", "title": "Dog Days Are Over"}
                previous = dict(current, order=-1, timestamp=NOW - 180, title="Last song")
                next_track = dict(current, order=1, timestamp=NOW + 120, title="Next song")
                playlist = [previous, current, next_track]
                session = Session({url: Response(json_body(playlist))})
                self.assertEqual(await self.current(session, station_id),
                                 {"artist": "Florence & The Machine", "title": "Dog Days Are Over"})

                current["timestamp"] = NOW - 300
                next_track["timestamp"] = NOW - 30
                session = Session({url: Response(json_body(playlist))})
                self.assertIsNone(await self.current(session, station_id))

    async def test_radio357_uses_recent_song_and_drops_program_promotion(self):
        url = "https://stream.radio357.pl/now/playing.json"
        payload = {"s": "Jon and Roy - Mountain Town", "t": "2026-12-14 14:58:00",
                   "p": {"n": "Program name", "a": "Host name"}}
        session = Session({url: Response(json_body(payload))})
        self.assertEqual(await self.current(session, "radio-357"), {"artist": "Jon and Roy", "title": "Mountain Town"})

        for updates in (
            {"s": "Radio 357 - Najlepszy radiowy adres na świecie!"},
            {"t": "2026-12-14 14:00:00"},
            {"s": None},
        ):
            session = Session({url: Response(json_body(dict(payload, **updates)))})
            self.assertIsNone(await self.current(session, "radio-357"))



    async def test_nowy_swiat_uses_provider_field_order_and_rejects_programme(self):
        url = f"https://nowyswiat.online/api/oZeta/stat?tsapi={NOW * 1000}"
        payload = {"status": True, "data": {
            "title": "The Black Keys", "artist": "Stay In Your Grave", "ts": NOW - 10,
        }}
        session = Session({url: Response(json_body(payload))})
        self.assertEqual(await self.current(session, "radio-nowy-swiat"),
                         {"artist": "The Black Keys", "title": "Stay In Your Grave"})

        payload["data"].update({"title": "Radio Nowy Świat", "artist": "Pion i poziom!"})
        session = Session({url: Response(json_body(payload))})
        self.assertIsNone(await self.current(session, "radio-nowy-swiat"))


    async def test_eurozet_uses_available_duration_to_reject_expired_song(self):
        session = Session({EUROZET: Response(eurozet_body({
            "now": {"artist": "Artist", "title": "Past title",
                    "startDate": "2026-12-14 14:57:30", "duration": "120"},
        }))})

        self.assertIsNone(await self.current(session, "antyradio"))

    async def test_fip_rejects_programme_in_current_schedule_slot(self):
        session = Session({FIP: Response(json_body({"steps": {
            "previous": {"start": NOW - 180, "end": NOW + 2, "embedType": "song",
                         "title": "Previous song", "authors": "Artist"},
            "current": {"start": NOW - 3, "end": NOW + 100, "embedType": "program",
                        "title": "Program name", "authors": "Host name"},
        }}))})

        self.assertIsNone(await self.current(session, "fip"))

    async def test_nowy_swiat_ignores_schedule_entries_and_expired_songs(self):
        url = f"https://nowyswiat.online/api/oZeta/stat?tsapi={NOW * 1000}"
        for extra in ({"schedule_img": "https://images.example.invalid/show.png"}, {"ts": NOW - 601}):
            payload = {"status": True, "data": dict(
                {"title": "Name", "artist": "Title", "ts": NOW - 10}, **extra,
            )}
            self.assertIsNone(await self.current(Session({url: Response(json_body(payload))}), "radio-nowy-swiat"))

    async def test_icy_drops_station_jingles_without_fabricating_a_song(self):
        for station, jingle in (
            ("radio-zlote-przeboje", "ZLOTE PRZEBOJE / ZLOTE PRZEBOJE"),
            ("radio-pogoda", "RADIO POGODA / RADIO POGODA"),
        ):
            with self.subTest(station=station):
                response = Response(icy_frame(jingle), headers={"Content-Type": "audio/mpeg", "icy-metaint": "16000"})
                self.assertIsNone(await self.current(Session({STATIONS[station]["url"]: response}), station))
