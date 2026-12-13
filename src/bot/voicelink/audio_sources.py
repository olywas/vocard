import re
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import sha256
from time import monotonic
from urllib.parse import urlsplit

from .config import Config
from .enums import SearchType
from .exceptions import VoicelinkException


MUSIC_HOSTS = {
    "youtube": {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"},
    "spotify": {"open.spotify.com", "www.open.spotify.com", "spotify.link"},
    "soundcloud": {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com", "on.soundcloud.com"},
    "twitch": {"twitch.tv", "www.twitch.tv", "m.twitch.tv", "clips.twitch.tv"},
    "vimeo": {"vimeo.com", "www.vimeo.com", "player.vimeo.com"},
    "nico": {"nicovideo.jp", "www.nicovideo.jp", "nico.ms"},
}
SOURCE_ALIASES = {"youtube_music": "youtube", "niconico": "nico"}
SEARCH_PREFIXES = {SearchType.YOUTUBE.value, SearchType.YOUTUBE_MUSIC.value, SearchType.SPOTIFY.value, SearchType.SOUNDCLOUD.value}
RADIO_APPROVAL_TTL = 300
MAX_RADIO_APPROVALS = 128


@dataclass(frozen=True)
class RadioApproval:
    station_url: str
    track_digest: bytes
    identifier: str
    uri: str | None


_radio_approvals: OrderedDict[bytes, tuple[float, RadioApproval]] = OrderedDict()


def _http_host(url: str) -> str | None:
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        return None
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname and parts.username is None and parts.password is None:
            return parts.hostname
    except ValueError:
        pass
    return None


def _music_source(url: str) -> str | None:
    host = _http_host(url)
    if not host:
        return None
    try:
        if urlsplit(url).port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    if host.endswith(".bandcamp.com") or host == "bandcamp.com":
        return "bandcamp"
    return next((source for source, hosts in MUSIC_HOSTS.items() if host in hosts), None)


def _unavailable_source() -> VoicelinkException:
    return VoicelinkException(
        "AUDIO_SOURCE_NOT_ALLOWED: use a supported music link or an approved radio station URL."
    )


def search_identifier(query: str, search_type: SearchType) -> str:
    query = query.strip()
    prefix, _, term = query.partition(":")
    if _http_host(query):
        if query in Config().radio_urls or _music_source(query):
            return query
        raise _unavailable_source()
    if prefix in SEARCH_PREFIXES and term.strip() and not term.startswith("//"):
        return query
    if re.fullmatch(r"sprec:mix:track:[A-Za-z0-9]{22}", query):
        return query
    if search_type.value in SEARCH_PREFIXES:
        return f"{search_type}:{query}"
    raise _unavailable_source()


def remember_radio_track(station_url: str, info: dict, track_id: str) -> None:
    identifier = info.get("identifier")
    uri = info.get("uri")
    if not (
        station_url in Config().radio_urls and info.get("sourceName") == "http" and track_id
        and _http_host(identifier) and (uri is None or uri == identifier)
    ):
        return

    digest = sha256(track_id.encode()).digest()
    _radio_approvals[digest] = (monotonic() + RADIO_APPROVAL_TTL, RadioApproval(station_url, digest, identifier, uri))
    _radio_approvals.move_to_end(digest)
    if len(_radio_approvals) > MAX_RADIO_APPROVALS:
        _radio_approvals.popitem(last=False)


def validate_track_source(
    info: dict, track_id: str, queued_approval: RadioApproval | None = None,
) -> RadioApproval | None:
    source = info.get("sourceName", "")
    identifier = info.get("identifier")
    uri = info.get("uri")
    if source == "http":
        if _http_host(identifier) and (uri is None or uri == identifier):
            if identifier in Config().radio_urls:
                return None

            digest = sha256(track_id.encode()).digest()
            approval = queued_approval
            if approval is None and (cached := _radio_approvals.get(digest)):
                expires, cached_approval = cached
                if monotonic() < expires:
                    approval = cached_approval
                else:
                    _radio_approvals.pop(digest, None)

            if (
                approval and approval.station_url in Config().radio_urls
                and (approval.track_digest, approval.identifier, approval.uri) == (digest, identifier, uri)
            ):
                return approval
        raise _unavailable_source()

    source = SOURCE_ALIASES.get(source, source)
    if source == "soundcloud":
        # Lavaplayer stores a second URL after the format prefix. The public
        # permalink alone doesn't establish where playback will connect.
        if (_music_source(uri) == source and isinstance(identifier, str)
                and re.fullmatch(r"[AUOM]:https://api(?:-v2)?\.soundcloud\.com(?::443)?/media/[^\s\\\x00-\x1f\x7f]+", identifier)):
            return None
        raise _unavailable_source()
    if _music_source(uri) == source and identifier:
        if not _http_host(identifier) or _music_source(identifier) == source:
            return
    raise _unavailable_source()
