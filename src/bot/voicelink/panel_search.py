"""Search the requested catalogs with a common, provider-independent response."""

import asyncio
import logging
import re
from collections import OrderedDict
from itertools import zip_longest
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from .audio_sources import MUSIC_HOSTS


SEARCH_TIMEOUT_SECONDS = 8
PARTIAL_RESULT_DELAY = 0.3
RESULTS_PER_SOURCE = 10
MAX_QUERY_LENGTH = 512
MAX_REQUEST_ID = (1 << 53) - 1
ARTIST_TIMEOUT_SECONDS = 4
ARTIST_CACHE_LIMIT = 64
ARTIST_CACHE_TTL_SECONDS = 600
SPOTIFY_TRACK_URI = re.compile(r'https://open\.spotify\.com/track/[A-Za-z0-9]{22}')
PREFIXES = {'youtube': 'ytsearch', 'youtube-music': 'ytmsearch', 'spotify': 'spsearch', 'soundcloud': 'scsearch'}
PREFIX_SOURCES = {prefix: source for source, prefix in PREFIXES.items()} | {'sprec': 'spotify'}
SPOTIFY_HOSTS = {'open.spotify.com', 'www.open.spotify.com', 'spotify.link'}
YOUTUBE_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be'}
BARE_LINK_HOSTS = SPOTIFY_HOSTS | YOUTUBE_HOSTS | MUSIC_HOSTS['soundcloud'] | {'music.youtube.com'}
LOGGER = logging.getLogger(__name__)
_ARTIST_CACHE = OrderedDict()


def load_error_is_rate_limited(detail):
    return bool(re.search(r'\b429\b', str(detail)))


def _request_id(value):
    return value if type(value) is int and 0 <= value <= MAX_REQUEST_ID else None


def empty_artist_reply(data):
    response = {'op': 'getTracks', 'userId': data.get('userId'), 'callback': 'current-artist', 'tracks': []}
    if (request_id := _request_id(data.get('requestId'))) is not None:
        response['requestId'] = request_id
    return response


async def _lookup_artist(data, load, spotify_enabled):
    response = empty_artist_reply(data)
    query = data.get('query')
    if not (spotify_enabled and data.get('source') == 'spotify' and isinstance(query, str) and SPOTIFY_TRACK_URI.fullmatch(query)):
        return response
    if 'requestId' in data and 'requestId' not in response:
        return response

    if cached := _ARTIST_CACHE.get(query):
        expires, track = cached
        if expires > monotonic():
            _ARTIST_CACHE.move_to_end(query)
            response['tracks'] = [track]
            return response
        _ARTIST_CACHE.pop(query, None)

    try:
        tracks = await asyncio.wait_for(load(query), timeout=ARTIST_TIMEOUT_SECONDS)
    except Exception as error:
        LOGGER.debug('Optional Spotify artist lookup failed exception=%s', type(error).__name__)
        return response
    if tracks:
        track = tracks[0]
        _ARTIST_CACHE[query] = (monotonic() + ARTIST_CACHE_TTL_SECONDS, track)
        _ARTIST_CACHE.move_to_end(query)
        if len(_ARTIST_CACHE) > ARTIST_CACHE_LIMIT:
            _ARTIST_CACHE.popitem(last=False)
        response['tracks'] = [track]
    return response


def _queries(query, source):
    # Explicit search identifiers and links go through the caller's existing validation once.
    prefix, _, _ = query.partition(':')
    if prefix in PREFIX_SOURCES:
        return [(PREFIX_SOURCES[prefix], query)]
    if query.partition('/')[0].lower() in BARE_LINK_HOSTS:
        query = 'https://' + query
    if '://' in query:
        try:
            host = urlsplit(query).hostname
        except ValueError:
            host = None
        if host in SPOTIFY_HOSTS:
            return [('spotify', query)]
        if host in YOUTUBE_HOSTS:
            return [('youtube', query)]
        if host == 'music.youtube.com':
            return [('youtube-music', query)]
        if host in MUSIC_HOSTS['soundcloud']:
            return [('soundcloud', query)]
        return [('link', query)]
    if source in tuple(PREFIXES):
        return [(source, f'{PREFIXES[source]}:{query}')]
    # Keep older clients' two-source requests and explicit links unchanged.
    catalogs = ('youtube', 'spotify', 'soundcloud') if source == 'all' else ('youtube', 'spotify')
    return [(name, f'{PREFIXES[name]}:{query}') for name in catalogs]


async def _load_source(source, query, load, spotify_enabled):
    if source == 'spotify' and not spotify_enabled:
        return [], 'SEARCH_SPOTIFY_UNCONFIGURED', None
    try:
        tracks = await asyncio.wait_for(load(query), timeout=SEARCH_TIMEOUT_SECONDS)
    except Exception as error:
        code = getattr(error, 'code', None)
        if isinstance(error, TimeoutError) or code in ('SEARCH_TIMEOUT', 'LIVE_SEARCH_TIMEOUT'):
            code = 'SEARCH_TIMEOUT'
        elif getattr(error, 'status', None) == 429 or code in ('SEARCH_RATE_LIMIT', 'LIVE_SEARCH_429'):
            code = 'SEARCH_RATE_LIMIT'
        else:
            code = 'SEARCH_SOURCE_FAILED'
        error_id = uuid4().hex
        LOGGER.warning('Panel search failed source=%s code=%s error_id=%s exception=%s',
                       source, code, error_id, type(error).__name__)
        return [], code, error_id
    return tracks, None, None


def _interleave(sources):
    return [track for group in zip_longest(*sources) for track in group if track is not None]


async def _load_with_partial(loads, response, send_partial):
    tasks = [asyncio.create_task(load) for load in loads]
    try:
        # A disabled catalog or an early error must not block other partial results.
        done, pending = await asyncio.wait(tasks, timeout=PARTIAL_RESULT_DELAY)
        while pending:
            ready = [task.result()[0][:RESULTS_PER_SOURCE] for task in tasks if task in done]
            if any(ready):
                await send_partial({**response, 'partial': True, 'tracks': _interleave(ready), 'errors': {}})
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def panel_search(data, load, spotify_enabled, *, send_partial=None) -> dict:
    if data.get('callback') == 'current-artist':
        return await _lookup_artist(data, load, spotify_enabled)

    request_id = _request_id(data.get('requestId'))
    response = {
        'op': 'getTracks', 'userId': data.get('userId'), 'callback': data.get('callback'),
        'requestId': request_id, 'tracks': [], 'errors': {},
    }
    query = data.get('query')
    if ('requestId' in data and request_id is None) or not (
        isinstance(query, str) and 0 < len(query) <= MAX_QUERY_LENGTH and query.isprintable() and query.strip()
    ):
        response['errors']['query'] = 'SEARCH_INVALID_QUERY'
        return response

    requests = _queries(query.strip(), data.get('source'))
    loads = [
        _load_source(source, identifier, load, spotify_enabled) for source, identifier in requests
    ]
    if send_partial is not None and len(requests) > 1:
        results = await _load_with_partial(loads, response, send_partial)
    else:
        results = await asyncio.gather(*loads)
    sources = []
    error_ids = {}
    for (source, _), (tracks, error, error_id) in zip(requests, results):
        if error:
            response['errors'][source] = error
        if error_id:
            error_ids[source] = error_id
        sources.append(tracks[:RESULTS_PER_SOURCE] if len(requests) > 1 else tracks)
    if error_ids:
        response['errorIds'] = error_ids
    response['tracks'] = _interleave(sources)
    return response
