"""Read current songs from known radio broadcasters."""

import asyncio
from datetime import datetime
import html
import json
import re
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp

from .radio import STATIONS


_JSON_LIMIT = 256 * 1024
_ICY_LIMIT = 64 * 1024
_ICY_FRAMES = 3
_TIMEOUT = aiohttp.ClientTimeout(total=6, connect=3, sock_read=3)
_WARSAW = ZoneInfo("Europe/Warsaw")

_ESKA = {"radio-eska": 2380, "vox-fm": 3990, "eska-rock": 5380, "radio-eska2": 1380}
_EUROZET = {"radio-zet": "radiozet", "antyradio": "antyradio", "chillizet": "zetchilli"}
_RMF = {"rmf-fm": 5, "rmf-maxxx": 6, "rmf-classic": 7}
_ICY_URLS = {
    "radio-zlote-przeboje": "https://radiostream.pl/tuba9-1.mp3",
    "radio-pogoda": "https://radiostream.pl/tuba138-1.mp3",
}

_LABELS = {
    "ad", "reklama", "reklamy", "wiadomości", "jingle", "unknown", "null", "none", "n/a",
    "eska warszawa", "radio eskarock", "radio eska2", "radio 357", "radio nowy świat",
    "złote przeboje", "zlote przeboje", "radio pogoda",
}
_TECHNICAL = re.compile(
    r"(?i)(?:\b(?:[a-z][a-z0-9+.-]*://|www\.)|</?\w|"
    r"\b(?:start|stop)[ _-]ad[ _-]break\b|\bpobierz apk[ęe]\b|"
    r"\b(?:hity na czasie|w rytmie hitów|dobrze rockuje|najlepsze polskie hity|"
    r"najlepszy radiowy adres na świecie)\b)"
)
_STREAM_TITLE = re.compile(r"(?:^|;)\s*StreamTitle='(.*?)';", re.IGNORECASE)
_TEXT_SEPARATOR = re.compile(r"\s+(?:[-–—/])\s+")


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _integer(value):
    if type(value) not in (int, str):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _clean(value):
    if not isinstance(value, str):
        return None
    text = " ".join(html.unescape(value).split())
    if not text or len(text) > 250 or not text.isprintable() or _TECHNICAL.search(text):
        return None
    if text.casefold() in _LABELS or not any(char.isalnum() for char in text):
        return None
    return text


def _song(artist, title, station):
    names = [_clean(name) for name in (artist if isinstance(artist, list) else [artist])]
    if not names or not all(names):
        return None
    artist = ", ".join(names)
    title = _clean(title)
    if title and len(artist) <= 250 and artist.casefold() != station["name"].casefold():
        return {"artist": artist, "title": title}
    return None


def _split_song(value, station):
    if not isinstance(value, str):
        return None
    parts = _TEXT_SEPARATOR.split(value, maxsplit=1)
    if len(parts) == 2:
        return _song(parts[0], parts[1], station)
    return None


def _recent(timestamp):
    return timestamp is not None and -20 <= time.time() - timestamp <= 600


def _polish_timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=_WARSAW)
        return stamp.timestamp()
    except (ValueError, OverflowError):
        return None


def _eska(payload, station):
    current = _mapping(_mapping(payload).get("current"))
    artists = current.get("artists")
    if isinstance(artists, list):
        return _song(artists, current.get("name"), station)
    return None


def _eurozet(payload, station):
    current = _mapping(_mapping(payload).get("now"))
    start = _polish_timestamp(current.get("startDate"))
    if not _recent(start):
        return None
    duration = _integer(current.get("duration"))
    if duration and duration > 0 and time.time() >= start + duration:
        return None
    return _song(current.get("artist"), current.get("title"), station)


def _rmf(payload, station):
    if not isinstance(payload, list):
        return None
    now = time.time()
    for current in payload:
        current = _mapping(current)
        if _integer(current.get("order")) != 0:
            continue
        start = _integer(current.get("timestamp"))
        length = _integer(current.get("lenght"))
        if start is not None and length is not None and 0 < length <= 3600 and start <= now < start + length:
            return _song(current.get("author"), current.get("title"), station)
    return None


def _fip(payload, station):
    steps = _mapping(_mapping(payload).get("steps"))
    now = time.time()
    latest_start = 0
    current = None
    for step in steps.values():
        step = _mapping(step)
        start = _integer(step.get("start"))
        end = _integer(step.get("end"))
        if start is not None and end is not None and latest_start <= start <= now < end:
            latest_start = start
            current = step
    if current and current.get("embedType") == "song":
        return _song(current.get("authors"), current.get("title"), station)
    return None


def _radio357(payload, station):
    current = _mapping(payload)
    if _recent(_polish_timestamp(current.get("t"))):
        return _split_song(current.get("s"), station)
    return None


def _nowy_swiat(payload, station):
    payload = _mapping(payload)
    current = _mapping(payload.get("data"))
    if payload.get("status") is not True or current.get("schedule_img") or not _recent(_integer(current.get("ts"))):
        return None
    # The broadcaster's player uses title for the artist and artist for the song.
    return _song(current.get("title"), current.get("artist"), station)


_JSON_SOURCES = {
    **{station: ("front-api.grupazprmedia.pl", f"/music/v2/now_playing/{number}/", _eska)
       for station, number in _ESKA.items()},
    **{station: ("rds.eurozet.pl", f"/reader/var/{name}.json?callback=rdsData", _eurozet)
       for station, name in _EUROZET.items()},
    **{station: ("api.rmfon.pl", f"/stations/{number}/playlist", _rmf)
       for station, number in _RMF.items()},
    "fip": ("api.radiofrance.fr", "/livemeta/pull/7", _fip),
    "radio-357": ("stream.radio357.pl", "/now/playing.json", _radio357),
    "radio-nowy-swiat": ("nowyswiat.online", "/api/oZeta/stat", _nowy_swiat),
}


def _request(session, url, host, icy=False):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != host or parsed.fragment:
        raise ValueError("Invalid radio metadata source")
    headers = {"Accept-Encoding": "identity", "Cache-Control": "no-cache"}
    if icy:
        headers["Icy-MetaData"] = "1"
    return session.get(
        url, headers=headers, timeout=_TIMEOUT, allow_redirects=False,
        auto_decompress=False, read_bufsize=8192, raise_for_status=False,
    )


def _usable(response):
    response.raise_for_status()
    age = _integer(response.headers.get("Age"))
    return (
        response.status == 200 and (age is None or 0 <= age <= 90)
        and response.headers.get("Content-Encoding", "identity").lower() == "identity"
    )


async def _json_payload(session, url, host):
    async with _request(session, url, host) as response:
        if not _usable(response) or (response.content_length or 0) > _JSON_LIMIT:
            return None
        try:
            await response.content.readexactly(_JSON_LIMIT + 1)
        except asyncio.IncompleteReadError as error:
            body = error.partial
        else:
            return None
    try:
        text = body.decode("utf-8-sig").strip()
        if host == "rds.eurozet.pl":
            text = text.removesuffix(";").rstrip()
            if not text.startswith("rdsData(") or not text.endswith(")"):
                return None
            text = text[len("rdsData("):-1]
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _icy_title(payload):
    block = payload.rstrip(b"\x00")
    try:
        text = block.decode("utf-8")
    except UnicodeDecodeError:
        text = block.decode("cp1250", errors="replace")
    match = _STREAM_TITLE.search(text)
    return match.group(1) if match else None


async def _icy_metadata(session, url, station):
    async with _request(session, url, "radiostream.pl", icy=True) as response:
        if not _usable(response) or not response.headers.get("Content-Type", "").lower().startswith("audio/"):
            return None
        interval = _integer(response.headers.get("icy-metaint"))
        if interval is None or not 1 <= interval < _ICY_LIMIT:
            return None
        budget = _ICY_LIMIT
        try:
            for _ in range(_ICY_FRAMES):
                if interval + 1 > budget:
                    break
                await response.content.readexactly(interval)
                length = (await response.content.readexactly(1))[0] * 16
                budget -= interval + 1 + length
                if budget < 0:
                    break
                song = _split_song(_icy_title(await response.content.readexactly(length)), station)
                if song:
                    return song
        except asyncio.IncompleteReadError:
            pass
    return None


async def now_playing(session, station) -> dict | None:
    """Return a current song or None, letting aiohttp and timeout errors propagate."""
    station_id = _mapping(station).get("id")
    if not isinstance(station_id, str):
        return None
    known = STATIONS.get(station_id)
    if known is None or known["url"] != station.get("url"):
        return None
    if source := _JSON_SOURCES.get(station_id):
        host, path, extract = source
        if station_id == "radio-nowy-swiat":
            path += f"?tsapi={int(time.time() * 1000)}"
        return extract(await _json_payload(session, f"https://{host}{path}", host), known)
    if (url := _ICY_URLS.get(station_id)) == known["url"]:
        return await _icy_metadata(session, url, known)
    return None
