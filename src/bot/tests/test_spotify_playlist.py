import os
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

from voicelink import spotify_playlist
from voicelink.audio_sources import validate_track_source
from voicelink.transformer import decode


PLAYLIST_ID = '1234567890123456789012'
PLAYLIST_URL = f'https://open.spotify.com/playlist/{PLAYLIST_ID}'
API_URL = f'https://api.spotify.com/v1/playlists/{PLAYLIST_ID}'
TRACK_ONE = '0000000000000000000001'
TRACK_TWO = '0000000000000000000002'
TOKEN_URL = 'https://accounts.spotify.com/api/token'
CREDENTIALS = {'SPOTIFY_CLIENT_ID': 'testing-id', 'SPOTIFY_CLIENT_SECRET': 'testing-secret'}


def metadata(total, *, legacy=False, snapshot='revision-0'):
    return {'name': 'Lista z koncertu', 'snapshot_id': snapshot, 'tracks' if legacy else 'items': {'total': total}}


def track(track_id):
    return {
        'id': track_id, 'type': 'track', 'name': 'Utwór 🎼', 'duration_ms': 123_456,
        'artists': [{'name': 'Zespół'}], 'album': {'images': [{'url': 'https://i.scdn.co/image/cover'}]},
        'external_urls': {'spotify': f'https://open.spotify.com/track/{track_id}'},
        'external_ids': {'isrc': 'PLAA10000001'},
    }


def page(items, *, total, offset=0, next_url=None):
    return {'items': items, 'offset': offset, 'limit': 100, 'total': total, 'next': next_url}


class SpotifyPlaylistTests(unittest.IsolatedAsyncioTestCase):
    async def load(self, responses, query=PLAYLIST_URL, limit=500, credentials=CREDENTIALS):
        requests = iter(responses)

        class SpotifyFixture:
            async def __aenter__(session):
                return session

            async def __aexit__(self, *_):
                pass

            @asynccontextmanager
            async def request(session, method, url, *, allow_redirects, headers=None, data=None, params=None):
                self.assertFalse(allow_redirects)
                self.assertIn(url, (TOKEN_URL, API_URL, f'{API_URL}/items', f'{API_URL}/tracks'))
                request = next(requests, None)
                self.assertIsNotNone(request, f'Unexpected request to {url}')
                expected_method, expected_url, expected_offset, status, payload = request
                self.assertEqual((method, url), (expected_method, expected_url))
                if method == 'POST':
                    self.assertEqual(data, {'grant_type': 'client_credentials'})
                    self.assertTrue(headers.get('Authorization', '').startswith('Basic '))
                else:
                    self.assertEqual(headers, {'Authorization': 'Bearer testing-token'})
                    self.assertEqual(params.get('market'), 'PL')
                    if expected_offset is not None:
                        self.assertEqual(params.get('offset'), expected_offset)
                        self.assertEqual(params.get('limit'), 100)
                if isinstance(payload, Exception):
                    raise payload

                class Response:
                    async def json(self):
                        return payload

                response = Response()
                response.status = status
                yield response

        with patch.dict(os.environ, credentials, clear=True), patch.object(spotify_playlist.aiohttp, 'ClientSession', return_value=SpotifyFixture()):
            try:
                return await spotify_playlist.load_spotify_playlist(query, limit=limit)
            finally:
                self.assertIsNone(next(requests, None), 'Fixture response left unused')

    @staticmethod
    def token():
        return ('POST', TOKEN_URL, None, 200, {'access_token': 'testing-token', 'token_type': 'Bearer', 'expires_in': 3600})

    @staticmethod
    def details(total, **kwargs):
        return ('GET', API_URL, None, 200, metadata(total, **kwargs))

    @staticmethod
    def items(payload, *, offset=0, status=200, endpoint='items'):
        return ('GET', f'{API_URL}/{endpoint}', offset, status, payload)

    async def test_owner_is_optional_and_profile_url_is_canonical(self):
        for owner, name, url in [
            (None, "", ""),
            ({"id": "piano", "display_name": "Jan & Ela", "external_urls": {"spotify": "https://example.org"}},
             "Jan & Ela", "https://open.spotify.com/user/piano"),
            ({"id": "dj", "display_name": None}, "dj", "https://open.spotify.com/user/dj"),
            ({"id": "../other", "display_name": "Studio"}, "Studio", ""),
            ({"id": "..", "display_name": None}, "", ""),
        ]:
            info = self.details(1)
            info[-1]['owner'] = owner
            result = await self.load([self.token(), info, self.items(page([{'item': track(TRACK_ONE)}], total=1)), info])
            self.assertEqual((result.owner_name, result.owner_url), (name, url))

    async def test_pages_in_order_preserving_repeated_track_ids(self):
        first_page = [{'item': track(TRACK_ONE)}, *[{'item': None} for _ in range(99)]]
        second_page = [{'item': track(TRACK_TWO)}, {'item': track(TRACK_ONE)}]
        responses = [self.token(), self.details(102), self.items(page(first_page, total=102, next_url=f'{API_URL}/items?offset=100')),
                     self.items(page(second_page, total=102, offset=100), offset=100), self.details(102)]
        result = await self.load(responses)
        name, encoded, skipped = result.name, result.tracks, result.skipped
        self.assertEqual((name, skipped), ('Lista z koncertu', 99))
        self.assertEqual([decode(value)['identifier'] for value in encoded], [TRACK_ONE, TRACK_TWO, TRACK_ONE])

    async def test_lavalink_track_v3_preserves_emoji_and_spotify_metadata(self):
        responses = [self.token(), self.details(1), self.items(page([{'item': track(TRACK_ONE)}], total=1)), self.details(1)]
        result = await self.load(responses, f'https://open.spotify.com/intl-pl/playlist/{PLAYLIST_ID}?si=xyz')
        _, [encoded], skipped = result.name, result.tracks, result.skipped
        self.assertEqual(skipped, 0)
        self.assertEqual(decode(encoded), {
            'title': 'Utwór 🎼', 'author': 'Zespół', 'length': 123_456, 'identifier': TRACK_ONE, 'isStream': False,
            'uri': f'https://open.spotify.com/track/{TRACK_ONE}', 'isSeekable': True, 'sourceName': 'spotify',
            'position': 0, 'artworkUrl': 'https://i.scdn.co/image/cover', 'isrc': 'PLAA10000001',
        })

    async def test_legacy_endpoint_when_metadata_has_tracks_and_items_returns_not_found(self):
        responses = [self.token(), self.details(1, legacy=True), self.items({}, status=404),
                     self.items(page([{'track': track(TRACK_ONE)}], total=1), endpoint='tracks'), self.details(1, legacy=True)]
        result = await self.load(responses, f'spotify:playlist:{PLAYLIST_ID}')
        _, [encoded], skipped = result.name, result.tracks, result.skipped
        self.assertEqual((decode(encoded)['identifier'], skipped), (TRACK_ONE, 0))

    async def test_unavailable_entries_are_counted(self):
        unavailable = [
            {'item': None}, {'is_local': True, 'item': track(TRACK_ONE)},
            {'item': {**track(TRACK_ONE), 'type': 'episode'}}, {'item': {**track(TRACK_ONE), 'id': None}},
            {'item': {**track(TRACK_ONE), 'is_playable': False}},
            {'item': {**track(TRACK_ONE), 'restrictions': {'reason': 'market'}}},
        ]
        entries = [*unavailable, {'item': track(TRACK_TWO)}]
        result = await self.load([self.token(), self.details(7), self.items(page(entries, total=7)), self.details(7)])
        _, encoded, skipped = result.name, result.tracks, result.skipped
        self.assertEqual(([decode(item)['identifier'] for item in encoded], skipped), ([TRACK_TWO], 6))

    async def test_untrusted_or_non_playlist_links_are_rejected_without_network_calls(self):
        for query in ('https://open.spotify.com@outside.example/playlist/' + PLAYLIST_ID,
                      'https://open.spotify.com:99/playlist/' + PLAYLIST_ID,
                      'http://open.spotify.com/playlist/' + PLAYLIST_ID,
                      'https://open.spotify.com/track/' + PLAYLIST_ID, 'spotify:playlist:short'):
            with self.subTest(query=query), self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_INVALID$'):
                await self.load([], query)

    async def test_missing_credentials_do_not_attempt_network_calls(self):
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_UNCONFIGURED$'):
            await self.load([], credentials={'SPOTIFY_CLIENT_ID': 'testing-id'})

    async def test_capacity_failure_does_not_return_a_partial_import(self):
        entries = [{'item': track(TRACK_ONE)}, {'item': track(TRACK_TWO)}]
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_TOO_LARGE$'):
            await self.load([self.token(), self.details(2), self.items(page(entries, total=2))], limit=1)

    async def test_snapshot_change_does_not_return_a_partial_import(self):
        responses = [self.token(), self.details(1), self.items(page([{'item': track(TRACK_ONE)}], total=1)), self.details(1, snapshot='revision-1')]
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_CHANGED$'):
            await self.load(responses)

    async def test_missing_rows_do_not_return_a_partial_import(self):
        responses = [self.token(), self.details(2), self.items(page([{'item': track(TRACK_ONE)}], total=2))]
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_CHANGED$'):
            await self.load(responses)

    async def test_untrusted_next_does_not_receive_a_request(self):
        next_url = 'https://outside.example/items?offset=100'
        entries = [{'item': track(TRACK_ONE)}, *[{'item': None} for _ in range(99)]]
        responses = [self.token(), self.details(101), self.items(page(entries, total=101, next_url=next_url))]
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_FAILED$'):
            await self.load(responses)

    async def test_access_denial_does_not_try_the_legacy_route(self):
        for status in (403, 404):
            responses = [self.token(), self.details(1), self.items({}, status=status)]
            with self.subTest(status=status), self.assertRaises(spotify_playlist.SpotifyImportError) as error:
                await self.load(responses)
            self.assertEqual(error.exception.code, 'SPOTIFY_IMPORT_UNAVAILABLE')

    async def test_endpoint_failures_have_stable_error_codes(self):
        for status, payload, expected in (
            (429, {}, 'RATE_LIMIT'), (503, {}, 'FAILED'), (200, TimeoutError(), 'TIMEOUT'), (302, {}, 'FAILED'),
        ):
            responses = [self.token(), self.details(1), self.items(payload, status=status)]
            with self.subTest(status=status, expected=expected), self.assertRaises(spotify_playlist.SpotifyImportError) as error:
                await self.load(responses)
            self.assertEqual(error.exception.code, f'SPOTIFY_IMPORT_{expected}')

    async def test_empty_playlist_has_stable_error_code(self):
        responses = [self.token(), self.details(0), self.items(page([], total=0)), self.details(0)]
        with self.assertRaisesRegex(spotify_playlist.SpotifyImportError, '^SPOTIFY_IMPORT_EMPTY$'):
            await self.load(responses)

    def test_consumers_can_use_their_own_full_error_code(self):
        error = spotify_playlist.SpotifyImportError('SPOTIFY_IMPORT_DESTINATION')
        self.assertEqual(error.code, 'SPOTIFY_IMPORT_DESTINATION')

    async def test_encoded_import_can_be_queued_without_a_second_spotify_lookup(self):
        responses = [self.token(), self.details(1), self.items(page([{'item': track(TRACK_ONE)}], total=1)), self.details(1)]
        result = await self.load(responses)
        _, [encoded], _ = result.name, result.tracks, result.skipped
        self.assertIsNone(validate_track_source(decode(encoded), encoded))

    def test_online_playlist_link_forms_match_the_dashboard(self):
        for query in (
            f'https://www.open.spotify.com/playlist/{PLAYLIST_ID}',
            f'open.spotify.com/playlist/{PLAYLIST_ID}?si=xyz',
            f'https://open.spotify.com/user/old.profile/playlist/{PLAYLIST_ID}',
            f'https://open.spotify.com/intl-de/playlist/{PLAYLIST_ID}',
            f'https://open.spotify.com/intl-pt-br/playlist/{PLAYLIST_ID}?si=share-token#view',
            f'https://open.spotify.com/embed/playlist/{PLAYLIST_ID}?utm_source=generator',
            f'https://open.spotify.com/intl-fr/embed/playlist/{PLAYLIST_ID}/#view',
            f'HTTPS://OPEN.SPOTIFY.COM/INTL-EN/PLAYLIST/{PLAYLIST_ID}?si=share-token',
            f'SPOTIFY:PLAYLIST:{PLAYLIST_ID}',
        ):
            with self.subTest(query=query):
                self.assertEqual(spotify_playlist.spotify_playlist_id(query), PLAYLIST_ID)
        for query in (f'https://open.spotify.com/playlist/{PLAYLIST_ID}?with whitespace',
                      f'https://open.spotify.com/embed/track/{PLAYLIST_ID}',
                      f'https://open.spotify.com/intl-long/playlist/{PLAYLIST_ID}'):
            with self.subTest(query=query):
                self.assertIsNone(spotify_playlist.spotify_playlist_id(query))
