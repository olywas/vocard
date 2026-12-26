"""Named public radio stations. The deployment allowlist remains authoritative."""
import asyncio
import json
from pathlib import Path
from urllib.parse import urlsplit

from .audio_sources import validate_track_source
from .config import Config
from .radio_catalogue import custom_station, radio_url_key
from .radio_relay import relay
from .transformer import encode


STATIONS = {row["id"]: row for row in json.loads(Path(__file__).with_name("stations.json").read_text("utf-8"))}
RESOLVE_ON_PLAY = frozenset(row["url"] for row in STATIONS.values() if row.get("resolve"))
_BY_URL = {row["url"]: row for row in STATIONS.values()}


def station_for_url(url):
    config = Config()
    if url in config.radio_urls:
        return _BY_URL.get(url) or custom_station(url, config.named_radio_stations)
    return None


def catalogue():
    config = Config()
    rows = {radio_url_key(row["url"]): row for row in STATIONS.values() if row["url"] in config.radio_urls}
    for url in sorted(config.radio_urls.difference(_BY_URL)):
        row = custom_station(url, config.named_radio_stations)
        if row:
            rows.setdefault(radio_url_key(url), row)
    return [
        dict(
            id=row["id"], name=row["name"], genre=row["genre"], logo=row.get("logo", ""),
            country=row.get("country", "FR" if row["id"] == "fip" else "PL"),
            custom=row.get("custom", False), trackId=station_track(row),
        )
        for row in rows.values()
    ]


def station_track(row):
    # Keep one stable identifier in the queue, history and playlists. HTTP tracks
    # require a container probe before the position field in Lavalink v3 encoding.
    info = dict(title=row["name"], author="Radio", identifier=row["url"], uri=row["url"],
                artworkUrl=row.get("logo") or "", length=(1 << 63) - 1, isStream=True,
                position=0, isrc=None, sourceName="http")
    return encode(info, {"http": lambda writer, _: writer.write_utf("mp3")})


async def playback_id(node, track):
    if track.source == "http" and track.identifier in Config().managed_radio_urls:
        # Lavalink gets only a private loopback endpoint for imported stations.
        local = urlsplit(node._rest_uri).hostname
        if local not in {"127.0.0.1", "::1", "localhost"}:
            raise ValueError("RADIO_STREAM_UNAVAILABLE")
        station = station_for_url(track.identifier)
        if station is None:
            raise ValueError("RADIO_STREAM_UNAVAILABLE")
        url = await relay.endpoint(station["id"])
        return station_track(dict(station, url=url))

    # Some broadcasters issue short-lived per-listener redirect URLs. Obtain
    # the current stream only at playback, never store the redirect in history.
    if track.source != "http" or track.identifier not in RESOLVE_ON_PLAY:
        return track.track_id
    async with asyncio.timeout(7):
        tracks = await node.get_tracks(track.identifier, requester=track.requester)
    if not isinstance(tracks, list) or len(tracks) != 1 or tracks[0].source != "http" or not tracks[0].is_stream:
        raise ValueError("RADIO_STREAM_UNAVAILABLE")
    actual = tracks[0]
    validate_track_source(actual.info, actual.track_id)
    return actual.track_id
