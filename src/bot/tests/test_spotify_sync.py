import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from voicelink import spotify_sync as sync
from voicelink.spotify_playlist import SpotifyImportError, SpotifyPlaylist

ID = '1234567890123456789012'
LINK = 'https://open.spotify.com/playlist/' + ID
NOW = 1_800_000_000


async def rows(*docs):
    for doc in docs:
        yield doc


class PlaylistSyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.item = dict(type='link', uri=LINK, name='Moja nazwa', perms={'read': []},
                         tracks=['before'], syncedAt=NOW, spotifyId=ID)
        self.doc = {'_id': 42, 'playlist': {'201': self.item}}
        self.db = Mock(find_one=AsyncMock(return_value=self.doc))
        self.cas = AsyncMock(return_value=True)
        self.player = SimpleNamespace(ipc_client=SimpleNamespace(send=AsyncMock()))
        self.load = AsyncMock(return_value=SpotifyPlaylist('Source', ['new', 'new'], 1))
        self.enterContext(patch.object(sync.MongoDBHandler, '_users_db', self.db))
        self.enterContext(patch.object(sync.MongoDBHandler, 'compare_and_set_playlist', self.cas, create=True))
        self.enterContext(patch.object(sync, 'load_spotify_playlist', self.load))
        self.enterContext(patch.object(sync.Config, 'get_playlist_config', return_value=(5, 800, 'Favourite')))
        self.enterContext(patch.object(sync.time, 'time', return_value=NOW))

    async def test_refresh_replaces_owner_but_never_importer(self):
        self.item.update(importedByName='Ola', spotifyOwnerName='Old', spotifyOwnerUrl='https://open.spotify.com/user/old')
        self.load.return_value = SpotifyPlaylist('Name', ['new'], 0, 'Studio')
        item, _ = await sync.sync_playlist(42, '201')
        self.assertEqual((item['importedByName'], item['spotifyOwnerName']), ('Ola', 'Studio'))
        self.assertNotIn('spotifyOwnerUrl', item)

    async def test_manual_refresh_preserves_local_name_and_permissions_and_invalidates_old_selection(self):
        item, skipped = await sync.sync_playlist(42, '201')
        self.assertEqual(skipped, 1)
        self.load.assert_awaited_once_with(LINK, limit=500)
        self.assertEqual(item, {**self.item, 'tracks': ['new', 'new'], 'syncedAt': NOW + 1})
        self.assertEqual(self.item['tracks'], ['before'])
        self.cas.assert_awaited_once_with(42, self.doc['playlist'], '201', item)

    async def test_manual_refresh_upgrades_legacy_online_link(self):
        self.doc['playlist']['201'] = dict(type='link', uri=LINK + '?si=test', name='Radio')
        item, _ = await sync.sync_playlist(42, '201')
        self.assertEqual((item['spotifyId'], item['uri'], item['syncedAt']), (ID, LINK, NOW))

    async def test_reject_foreign_local_or_missing_playlist(self):
        for kind in ('share', 'playlist', 'link'):
            self.item.update(type=kind, uri='https://example.org/playlist')
            with self.assertRaisesRegex(SpotifyImportError, 'DESTINATION'):
                await sync.sync_playlist(42, '201')
        with self.assertRaisesRegex(SpotifyImportError, 'DESTINATION'):
            await sync.sync_playlist(42, '202')
        self.load.assert_not_awaited()
        self.cas.assert_not_awaited()

    async def test_failed_or_oversize_refresh_keeps_copy_and_no_recreation_after_delete(self):
        self.load.side_effect = SpotifyImportError('RATE_LIMIT')
        with self.assertRaisesRegex(SpotifyImportError, 'RATE_LIMIT'):
            await sync.sync_playlist(42, '201')
        self.load.side_effect = None
        self.load.return_value = SpotifyPlaylist('ok', ['x' * (2**21 + 1)], 0)
        with self.assertRaisesRegex(SpotifyImportError, 'TOO_LARGE'):
            await sync.sync_playlist(42, '201')
        self.cas.assert_not_awaited()
        self.load.return_value = SpotifyPlaylist('ok', ['new'], 0)
        self.cas.return_value = False
        with self.assertRaisesRegex(SpotifyImportError, 'CONFLICT'):
            await sync.sync_playlist(42, '201')

    async def test_automatic_refresh_only_when_due_and_notify_owner(self):
        self.db.aggregate.return_value = rows({'_id': 42, 'key': '201', 'uri': LINK})
        self.item['syncedAt'] = NOW - 86400
        await sync.sync_due_playlists(self.player)
        self.assertEqual(self.load.await_count, 1)
        message = self.player.ipc_client.send.await_args.args[0]
        self.assertEqual((message['userId'], message['playlistId'], message['status']), ('42', '201', 'spotifySynced'))
        self.assertEqual(message['data']['tracks'], ['new', 'new'])
        self.item['syncedAt'] += 1
        self.db.aggregate.return_value = rows({'_id': 42, 'key': '201', 'uri': LINK})
        await sync.sync_due_playlists(self.player)
        self.assertEqual(self.load.await_count, 1)

    async def test_throttling_ends_batch_and_logs_only_failure_code(self):
        self.db.aggregate.return_value = rows({'_id': 42, 'key': '201', 'uri': LINK}, {'_id': 43, 'key': '201', 'uri': LINK})
        self.item['syncedAt'] -= 86400
        self.load.side_effect = SpotifyImportError('RATE_LIMIT')
        with self.assertLogs('vocard.spotify', level='WARNING') as logs:
            await sync.sync_due_playlists(self.player)
        self.assertEqual(self.load.await_count, 1)
        self.assertIn('SPOTIFY_IMPORT_RATE_LIMIT', logs.output[0])
        self.assertNotIn(ID, logs.output[0])
        self.cas.assert_not_awaited()
        self.player.ipc_client.send.assert_not_awaited()

    async def test_cancel_during_read_releases_lock(self):
        self.load.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await sync.sync_playlist(42, '201')
        self.load.side_effect = None
        await sync.sync_playlist(42, '201')
        self.cas.assert_awaited_once()
