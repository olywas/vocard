"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import re
from typing import Optional, List, TYPE_CHECKING
from discord import Member

from .audio_sources import validate_track_source
from .enums import SearchType, TrackRecType
from .config import Config
from .exceptions import TrackLoadError, VoicelinkException
from .panel_search import MAX_QUERY_LENGTH, RESULTS_PER_SOURCE
from .utils import extract_domain, format_ms
from .transformer import encode, decode

if TYPE_CHECKING:
    from .pool import Node


YOUTUBE_VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def _search_metadata(value: str) -> str:
    if not isinstance(value, str) or not value.isprintable():
        return ""
    text = value.strip()
    if len(text) > MAX_QUERY_LENGTH or text.casefold() == "unknown":
        return ""
    return text


def _match_text(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", _search_metadata(value).casefold()))


async def _load_tracks(node: Node, query: str) -> List[Track]:
    tracks = await node.get_tracks(query=query, requester=node.bot.user)
    return tracks.tracks if isinstance(tracks, Playlist) else tracks or []


def _is_youtube_video(track: Track) -> bool:
    if (track.source not in ("youtube", "youtube_music") or track.is_stream
            or not isinstance(track.identifier, str) or not YOUTUBE_VIDEO_ID.fullmatch(track.identifier)):
        return False
    try:
        validate_track_source(track.info, track.track_id)
    except VoicelinkException:
        return False
    return True


class Track:
    """The base track object. Returns critical track information needed for parsing by Lavalink.
       You can also pass in commands.Context to get a discord.py Context object in your track.
    """

    __slots__ = (
        "_track_id",
        "info",
        "identifier",
        "title",
        "author",
        "uri",
        "source",
        "_search_type",
        "thumbnail",
        "emoji",
        "length",
        "requester",
        "is_stream",
        "is_seekable",
        "position",
        "end_time",
        "_radio_approval",
    )

    def __init__(
        self,
        *,
        track_id: str = None,
        info: dict,
        requester: Member,
        search_type: SearchType = None,
    ):
        if not search_type:
            search_type = Config().search_platform

        self._track_id: Optional[str] = track_id
        self.info: dict = info

        self.identifier: str = info.get("identifier")
        self.title: str = info.get("title", "Unknown")
        self.author: str = info.get("author", "Unknown")
        self.uri: str = info.get("uri", "https://discord.com/application-directory/605618911471468554")
        self.source: str = info.get("sourceName") or extract_domain(self.uri or "").domain
        self._search_type: SearchType = search_type

        self.thumbnail: str = info.get("artworkUrl")
        self.emoji: str = Config().get_source_config(self.source, "emoji")
        self.length: float = info.get("length")

        self.requester: Member = requester
        self.is_stream: bool = info.get("isStream", False)
        self.is_seekable: bool = info.get("isSeekable", True)
        self.position: int = info.get("position", 0)

        self.end_time: Optional[int] = None
        self._radio_approval = None

    @property
    def queue_bounds(self) -> dict:
        bounds = {}
        if self.position:
            bounds["startMs"] = self.position
        if self.end_time:
            bounds["endMs"] = self.end_time
        if self.is_seekable is False:
            bounds["isSeekable"] = False
        return bounds

    @property
    def queue_payload(self) -> dict:
        return {"trackId": self.track_id, "requesterId": str(self.requester.id), **self.queue_bounds}

    def __eq__(self, other) -> bool:
        """Checks equality between two tracks."""
        if isinstance(other, Track):
            return other.track_id == self.track_id

        return False

    def __str__(self) -> str:
        """String representation of the track."""
        return self.title

    def __repr__(self) -> str:
        return f"<Voicelink.track title={self.title!r} uri=<{self.uri!r}> length={self.length}>"

    async def get_recommendations(self, node: Node) -> List[Track]:
        """Fetches recommended tracks based on the current track."""
        if not node or not node._available:
            return []

        rec_type = TrackRecType.from_platform(self.source)
        if not rec_type:
            return []
        if rec_type is TrackRecType.SPOTIFY:
            return await self._get_spotify_recommendations(node)

        return await _load_tracks(node, rec_type.format(track_id=self.identifier))

    async def _get_spotify_recommendations(self, node: Node) -> List[Track]:
        # Spotify's radio endpoint denies access. Match the seed using the YouTube catalog.
        author = _search_metadata(self.author)
        artist_words = _match_text(author)
        if not artist_words or author.startswith("//"):
            return []
        title = _search_metadata(self.title)
        title_words = _match_text(title)

        def matches_seed(track):
            if not title_words or f" {title_words} " not in f" {_match_text(track.title)} ":
                return False
            return (f" {artist_words} " in f" {_match_text(track.author)} "
                    or f" {artist_words} " in f" {_match_text(track.title)} ")

        def distinct_videos(tracks, exclude):
            results = []
            for track in tracks:
                if not _is_youtube_video(track) or track.identifier in exclude or matches_seed(track):
                    continue
                exclude.add(track.identifier)
                results.append(track)
                if len(results) >= RESULTS_PER_SOURCE:
                    break
            return results

        term = f"{author} {title}"
        exclude = set()
        if title_words and len(term) <= MAX_QUERY_LENGTH:
            matches = await _load_tracks(node, f"{SearchType.YOUTUBE.value}:{term}")
            video = next((track for track in matches if _is_youtube_video(track) and matches_seed(track)), None)
            if video:
                exclude.add(video.identifier)
                query = TrackRecType.YOUTUBE.format(track_id=video.identifier)
                try:
                    results = distinct_videos(await _load_tracks(node, query), exclude)
                except TrackLoadError as error:
                    if error.status == 429:
                        raise
                else:
                    if results:
                        return results

        tracks = await _load_tracks(node, f"{SearchType.YOUTUBE.value}:{author}")
        return distinct_videos(tracks, exclude)

    @property
    def track_id(self) -> str:
        if not self._track_id:
            self._track_id = encode(self.info)

        return self._track_id

    @property
    def formatted_length(self) -> str:
        return format_ms(self.length)

    @property
    def data(self) -> dict:
        return {
            "track_id": self.track_id,
            "requester_id": self.requester.id
        }

    @classmethod
    def decode(cls, track_id: str) -> dict:
        return decode(track_id)

    @classmethod
    def encode(cls, track_info: dict) -> 'Track':
        return encode(track_info)

class Playlist:
    """The base playlist object.
       Returns critical playlist information needed for parsing by Lavalink.
       You can also pass in commands.Context to get a discord.py Context object in your tracks.
    """

    __slots__ = (
        "playlist_info",
        "name",
        "thumbnail",
        "uri",
        "tracks"
    )

    def __init__(
        self,
        *,
        playlist_info: dict,
        tracks: list,
        requester: Member = None,
    ):
        self.playlist_info: dict = playlist_info
        self.name: str = playlist_info.get("name")
        self.thumbnail: str = None
        self.uri: str = None

        self.tracks = [
            Track(track_id=track["encoded"], info=track["info"], requester=requester)
            for track in tracks
        ]

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<Voicelink.playlist name={self.name!r} track_count={len(self.tracks)}>"

    @property
    def track_count(self) -> int:
        return len(self.tracks)
