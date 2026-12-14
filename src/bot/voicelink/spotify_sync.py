"""Refresh Spotify-backed online playlists without touching the live queue."""

import logging
import os
import secrets
import time

from .config import Config
from .mongodb import MongoDBHandler
from .spotify_playlist import SpotifyImportError, load_spotify_playlist, spotify_playlist_id


logger = logging.getLogger('vocard.spotify')
DAY = 24 * 60 * 60
_active: set[tuple[int, str]] = set()


def check_track_size(tracks: list[str]) -> None:
    # Leave space for the JSON envelope in the 4 MiB bot-to-panel channel.
    if sum(map(len, tracks)) > 2 * 1024 * 1024:
        raise SpotifyImportError('TOO_LARGE')


async def sync_playlist(user_id: int, playlist_id: str, *, only_due=False):
    """Refresh a single owned link. Never recreate a deleted user or playlist."""
    if not isinstance(playlist_id, str) or not playlist_id.isascii() or not playlist_id.isdigit():
        raise SpotifyImportError('DESTINATION')
    key = (user_id, playlist_id)
    if key in _active:
        raise SpotifyImportError('BUSY')
    _active.add(key)
    try:
        user = await MongoDBHandler._users_db.find_one({'_id': user_id}, {'playlist': 1})
        expected = (user or {}).get('playlist', {})
        entry = expected.get(playlist_id, {})
        source_id = spotify_playlist_id(entry.get('uri'))
        if (entry.get('type') != 'link' or not source_id
                or entry.get('spotifyId', source_id) != source_id):
            raise SpotifyImportError('DESTINATION')
        previous = entry.get('syncedAt', 0)
        if only_due and previous > time.time() - DAY:
            return None
        link = f'https://open.spotify.com/playlist/{source_id}'
        limit = min(Config.get_playlist_config()[1], 500)
        remote = await load_spotify_playlist(link, limit=limit)
        check_track_size(remote.tracks)
        # The local importer stays the same even when the Spotify owner changes.
        updated = dict(entry, uri=link, spotifyId=source_id, tracks=remote.tracks,
                       syncedAt=max(int(time.time()), previous + 1))
        updated.pop('spotifyOwnerName', None)
        updated.pop('spotifyOwnerUrl', None)
        updated.update(remote.owner_fields())
        if not await MongoDBHandler.compare_and_set_playlist(user_id, expected, playlist_id, updated):
            raise SpotifyImportError('CONFLICT')
        return updated, remote.skipped
    finally:
        _active.discard(key)


def _report(error: Exception, stage: str):
    code = error.code if isinstance(error, SpotifyImportError) else 'SPOTIFY_SYNC_FAILED'
    logger.warning('%s reference=%s version=%s component=bot stage=%s error=%s',
                   code, secrets.token_hex(16), os.getenv('VOCARD_RELEASE', 'dev'), stage, type(error).__name__)


async def sync_due_playlists(bot):
    """Only enumerate due keys. Do not retain all users' histories or audio in memory."""
    pipeline = [
        {'$project': {'entries': {'$objectToArray': '$playlist'}}},
        {'$unwind': '$entries'},
        {'$match': {'entries.v.type': 'link', '$or': [
            {'entries.v.syncedAt': {'$lte': int(time.time()) - DAY}},
            {'entries.v.syncedAt': {'$exists': False}},
        ]}},
        {'$project': {'key': '$entries.k', 'uri': '$entries.v.uri'}},
    ]
    try:
        async for record in MongoDBHandler._users_db.aggregate(pipeline):
            if not spotify_playlist_id(record.get('uri')):
                continue
            try:
                result = await sync_playlist(record['_id'], record['key'], only_due=True)
                if result is None:
                    continue
                updated, skipped = result
                await bot.ipc_client.send({
                    'op': 'updatePlaylist', 'status': 'spotifySynced', 'userId': str(record['_id']),
                    'playlistId': record['key'], 'data': updated,
                    'count': len(updated['tracks']), 'skipped': skipped,
                })
            except Exception as error:
                _report(error, 'auto_refresh')
                if isinstance(error, SpotifyImportError) and error.code in (
                        'SPOTIFY_IMPORT_RATE_LIMIT', 'SPOTIFY_IMPORT_UNCONFIGURED'):
                    break
    except Exception as error:
        _report(error, 'scan')
