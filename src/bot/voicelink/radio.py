"""Named public radio stations. The deployment allowlist remains authoritative."""
import asyncio
import json
from pathlib import Path

from .audio_sources import validate_track_source
from .config import Config
from .transformer import encode


STATIONS = {row["id"]: row for row in json.loads(Path(__file__).with_name("stations.json").read_text("utf-8"))}
RESOLVE_ON_PLAY = frozenset(row["url"] for row in STATIONS.values() if row.get("resolve"))


def catalogue():
    allowed = Config().radio_urls
    return [
        dict(id=row["id"], name=row["name"], genre=row["genre"], logo=row["logo"], trackId=station_track(row))
        for row in STATIONS.values() if row["url"] in allowed
    ]


def station_track(row):
    # Keep one stable identifier in the queue, history and playlists. HTTP tracks
    # require a container probe before the position field in Lavalink v3 encoding.
    info = dict(title=row["name"], author="Radio", identifier=row["url"], uri=row["url"],
                artworkUrl=row["logo"], length=(1 << 63) - 1, isStream=True,
                position=0, isrc=None, sourceName="http")
    return encode(info, {"http": lambda writer, _: writer.write_utf("mp3")})


async def playback_id(node, track):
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
