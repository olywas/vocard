"""Read and validate a public Spotify playlist before it is added to Vocard."""

import asyncio
import os
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qs, quote, urlsplit

import aiohttp

from .transformer import encode


TOKEN_URL = 'https://accounts.spotify.com/api/token'
PLAYLISTS_URL = 'https://api.spotify.com/v1/playlists'
PLAYLIST_ID = re.compile(r'[A-Za-z0-9]{22}')
PLAYLIST_URI = re.compile(r'spotify:playlist:([A-Za-z0-9]{22})', re.IGNORECASE | re.ASCII)
PLAYLIST_LINK = re.compile(
    r'(?:https://)?(?:www\.)?open\.spotify\.com/(?:intl-[a-z]{2}(?:-[a-z]{2})?/)?'
    r'(?:embed/|user/[^/?#\s]+/)?playlist/([A-Za-z0-9]{22})/?(?:[?#][^\s]*)?',
    re.IGNORECASE | re.ASCII,
)
PAGE_SIZE = 100


class SpotifyImportError(Exception):
    def __init__(self, code: str, *, status: int | None = None):
        self.code = code if code.startswith('SPOTIFY_IMPORT_') else f'SPOTIFY_IMPORT_{code}'
        self.status = status
        super().__init__(self.code)


def spotify_playlist_id(query: str) -> str | None:
    if not isinstance(query, str) or not (value := query.strip()).isprintable():
        return None
    match = PLAYLIST_URI.fullmatch(value) or PLAYLIST_LINK.fullmatch(value)
    return match[1] if match else None


async def _request_json(session, method, url, **kwargs):
    async with session.request(method, url, allow_redirects=False, **kwargs) as response:
        if response.status == 429:
            raise SpotifyImportError('RATE_LIMIT', status=response.status)
        if response.status in (401, 403, 404) or (url == TOKEN_URL and response.status == 400):
            raise SpotifyImportError('UNAVAILABLE', status=response.status)
        if response.status != 200:
            raise SpotifyImportError('FAILED', status=response.status)
        payload = await response.json()
        if not isinstance(payload, dict):
            raise SpotifyImportError('FAILED')
        return payload


def _next_offset(reference: str, endpoint: str) -> int:
    if not isinstance(reference, str) or not reference.isprintable():
        raise SpotifyImportError('FAILED')
    try:
        url = urlsplit(reference)
        if url.scheme != 'https' or url.netloc != 'api.spotify.com' or url.fragment:
            raise SpotifyImportError('FAILED')
        if url.path != urlsplit(endpoint).path:
            raise SpotifyImportError('FAILED')
        offsets = parse_qs(url.query).get('offset', [])
        if len(offsets) == 1 and offsets[0].isascii() and offsets[0].isdecimal():
            return int(offsets[0])
    except ValueError:
        raise SpotifyImportError('FAILED') from None
    raise SpotifyImportError('FAILED')


def _encoded_track(entry: dict) -> str | None:
    if not isinstance(entry, dict) or not ('item' in entry or 'track' in entry):
        raise SpotifyImportError('FAILED')
    track = entry.get('item', entry.get('track'))
    if track is None or entry.get('is_local') is True:
        return None
    if not isinstance(track, dict):
        raise SpotifyImportError('FAILED')
    if (
        track.get('type') != 'track' or track.get('is_local') is True or track.get('is_playable') is False
        or (track.get('restrictions') or {}).get('reason')
    ):
        return None
    identifier, length = track.get('id'), track.get('duration_ms')
    if not isinstance(identifier, str) or not PLAYLIST_ID.fullmatch(identifier) or type(length) is not int or length < 0:
        return None
    artists = track.get('artists') or []
    author = artists[0].get('name') if artists else None
    images = (track.get('album') or {}).get('images') or []
    artwork = images[0].get('url') if images else None
    isrc = (track.get('external_ids') or {}).get('isrc')
    return encode({
        'title': track.get('name') or 'Unknown', 'author': author or 'Unknown', 'length': length,
        'identifier': identifier, 'isStream': False, 'uri': f'https://open.spotify.com/track/{identifier}',
        'artworkUrl': artwork, 'isrc': isrc, 'sourceName': 'spotify', 'position': 0,
    })


async def _read_tracks(session, url, headers, *, legacy, limit):
    endpoint = f'{url}/items'
    offset = 0
    total = None
    tracks = []
    skipped = 0
    while True:
        params = {'market': 'PL', 'limit': PAGE_SIZE, 'offset': offset}
        try:
            page = await _request_json(session, 'GET', endpoint, headers=headers, params=params)
        except SpotifyImportError as error:
            # Switch only when the metadata describes the legacy playlist response.
            if offset or not legacy or error.status != 404 or endpoint.endswith('/tracks'):
                raise
            endpoint = f'{url}/tracks'
            page = await _request_json(session, 'GET', endpoint, headers=headers, params=params)

        rows = page.get('items')
        page_total = page.get('total')
        if not isinstance(rows, list) or type(page_total) is not int or page_total < 0 or 'next' not in page:
            raise SpotifyImportError('FAILED')
        if page.get('offset') != offset or (total is not None and page_total != total):
            raise SpotifyImportError('CHANGED')
        total = page_total
        for row in rows:
            if (encoded := _encoded_track(row)) is None:
                skipped += 1
            else:
                tracks.append(encoded)
                if len(tracks) > limit:
                    raise SpotifyImportError('TOO_LARGE')

        offset += len(rows)
        if page['next'] is None:
            if offset != total:
                raise SpotifyImportError('CHANGED')
            return tracks, skipped
        if not rows or offset >= total or _next_offset(page['next'], endpoint) != offset:
            raise SpotifyImportError('CHANGED')


@dataclass(frozen=True)
class SpotifyPlaylist:
    name: str
    tracks: list[str]
    skipped: int
    owner_name: str = ''
    owner_url: str = ''

    def owner_fields(self) -> dict[str, str]:
        fields = {}
        if self.owner_name:
            fields['spotifyOwnerName'] = self.owner_name
        if self.owner_url:
            fields['spotifyOwnerUrl'] = self.owner_url
        return fields


def profile_name(value: object) -> str:
    if not isinstance(value, str):
        return ''
    text = ' '.join(value.split())
    return ''.join(c for c in text if unicodedata.category(c) not in ('Cc', 'Cf', 'Cs'))[:100].strip()


def _owner(details: dict) -> tuple[str, str]:
    owner = details.get('owner')
    if not isinstance(owner, dict):
        return '', ''
    identifier = owner.get('id')
    name = profile_name(owner.get('display_name'))
    if (not isinstance(identifier, str) or not re.fullmatch(r'[\w.+~-]{1,128}', identifier)
            or identifier in ('.', '..')):
        return name, ''
    # Build the link from the Spotify user ID, never a URL supplied by the panel.
    return name or identifier, f'https://open.spotify.com/user/{quote(identifier, safe="")}'


async def load_spotify_playlist(query: str, *, limit: int) -> SpotifyPlaylist:
    playlist_id = spotify_playlist_id(query)
    if playlist_id is None or type(limit) is not int or limit < 0:
        raise SpotifyImportError('INVALID')
    client_id = os.getenv('SPOTIFY_CLIENT_ID', '').strip()
    client_secret = os.getenv('SPOTIFY_CLIENT_SECRET', '').strip()
    if not client_id or not client_secret:
        raise SpotifyImportError('UNCONFIGURED')

    try:
        async with asyncio.timeout(40), aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            authorization = aiohttp.encode_basic_auth(client_id, client_secret)
            token_payload = await _request_json(
                session, 'POST', TOKEN_URL, data={'grant_type': 'client_credentials'}, headers={'Authorization': authorization},
            )
            token = token_payload.get('access_token')
            if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/-]+=*', token):
                raise SpotifyImportError('FAILED')
            headers = {'Authorization': f'Bearer {token}'}
            url = f'{PLAYLISTS_URL}/{playlist_id}'
            params = {'market': 'PL', 'fields': 'name,snapshot_id,owner(id,display_name),items(total),tracks(total)'}
            details = await _request_json(session, 'GET', url, headers=headers, params=params)
            name, snapshot = details.get('name'), details.get('snapshot_id')
            if not isinstance(name, str) or not isinstance(snapshot, str) or not snapshot:
                raise SpotifyImportError('FAILED')
            legacy = details.get('items') is None and isinstance(details.get('tracks'), dict)
            tracks, skipped = await _read_tracks(session, url, headers, legacy=legacy, limit=limit)
            final_details = await _request_json(session, 'GET', url, headers=headers, params=params)
            if final_details.get('snapshot_id') != snapshot:
                raise SpotifyImportError('CHANGED')
            if not tracks:
                raise SpotifyImportError('EMPTY')
            return SpotifyPlaylist(name, tracks, skipped, *_owner(final_details))
    except TimeoutError:
        raise SpotifyImportError('TIMEOUT') from None
    except (aiohttp.ClientError, AttributeError, TypeError, ValueError, OverflowError):
        raise SpotifyImportError('FAILED') from None
