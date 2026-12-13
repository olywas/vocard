import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

os.environ.setdefault('VOCARD_GUILD_ID', '123456789012345678')
os.environ.setdefault('CLIENT_ID', '123456789012345679')

from voicelink import Node, NodeException, Track, TrackLoadError


SEED_SEARCH = 'ytsearch:The Weeknd Blinding Lights'
ARTIST_SEARCH = 'ytsearch:The Weeknd'
MIX_URL = 'https://www.youtube.com/watch?v=4NRXx6U8ABQ&list=RD4NRXx6U8ABQ'


def youtube_track(identifier, title, *, author='The Weeknd', uri=None, live=False):
    return {
        'encoded': f'encoded-{identifier}',
        'info': {
            'identifier': identifier, 'title': title, 'author': author, 'length': 210_000,
            'sourceName': 'youtube', 'isStream': live, 'isSeekable': not live, 'position': 0,
            'uri': uri or f'https://www.youtube.com/watch?v={identifier}', 'artworkUrl': None, 'isrc': None,
        },
        'pluginInfo': {}, 'userData': {},
    }


def search(*tracks):
    return {'loadType': 'search', 'data': list(tracks)}


def playlist(*tracks):
    return {'loadType': 'playlist', 'data': {'info': {'name': 'Mix', 'selectedTrack': 0}, 'tracks': list(tracks)}}


class RecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.member = SimpleNamespace(id=1, bot=True)
        self.node = Node.__new__(Node)
        self.node._bot = SimpleNamespace(user=self.member)
        self.node._available = True
        self.requests = []
        self.video = youtube_track('4NRXx6U8ABQ', 'Blinding Lights (Official Video)')
        self.other = youtube_track('JZjAg6fK-BQ', 'In Your Eyes')

    def spotify_track(self, **overrides):
        identifier = '0VjIjW4GlUZAMYd2vXMi3b'
        return Track(track_id=f'encoded-{identifier}', requester=self.member, info={
            'sourceName': 'spotify', 'identifier': identifier, 'title': 'Blinding Lights', 'author': 'The Weeknd',
            'uri': f'https://open.spotify.com/track/{identifier}', 'length': 200_040, **overrides,
        })

    def responses(self, responses):
        async def send(_method, path):
            (query,) = parse_qs(urlsplit(path).query)['identifier']
            self.requests.append(query)
            if query.startswith('sprec:'):
                return {'loadType': 'error', 'data': {'message': '403 RBAC access denied', 'severity': 'fault'}}
            result = responses[query]
            if isinstance(result, Exception):
                raise result
            return result

        self.node.send = AsyncMock(side_effect=send)

    async def test_spotify_recommendations_use_matching_youtube_mix(self):
        unrelated = youtube_track('qFLhGq0060w', 'False Alarm')
        impostor = youtube_track('H5hpHwVHJFg', 'Blinding Lights', author='Cover Artist')
        self.responses({
            SEED_SEARCH: search(unrelated, impostor, self.video),
            MIX_URL: playlist(self.video, self.other, self.other),
        })

        tracks = await self.spotify_track().get_recommendations(self.node)

        self.assertEqual([track.identifier for track in tracks], ['JZjAg6fK-BQ'])
        self.assertIs(tracks[0].requester, self.member)
        self.assertEqual(self.requests, [SEED_SEARCH, MIX_URL])

    async def test_spotify_seed_miss_uses_artist_search_without_trying_a_bad_mix_id(self):
        malformed = youtube_track('4NRXx6U8ABQ&list=extra', 'Blinding Lights')
        disallowed = youtube_track('4NRXx6U8ABQ', 'Blinding Lights', uri='https://invalid.example/song')
        self.responses({SEED_SEARCH: search(malformed, disallowed), ARTIST_SEARCH: search(self.video, self.other)})

        tracks = await self.spotify_track().get_recommendations(self.node)

        self.assertEqual([track.identifier for track in tracks], ['JZjAg6fK-BQ'])
        self.assertEqual(self.requests, [SEED_SEARCH, ARTIST_SEARCH])

    async def test_spotify_mix_403_uses_one_artist_search_and_limits_results(self):
        alternatives = [youtube_track(f'track{i:06}', f'Another song {i}') for i in range(12)]
        live = youtube_track('qFLhGq0060w', 'Live performance', live=True)
        self.responses({
            SEED_SEARCH: search(self.video),
            MIX_URL: {'loadType': 'error', 'data': {'message': '403 Forbidden', 'severity': 'fault'}},
            ARTIST_SEARCH: search(self.video, live, *alternatives),
        })

        tracks = await self.spotify_track().get_recommendations(self.node)

        self.assertEqual([track.identifier for track in tracks], [f'track{i:06}' for i in range(10)])
        self.assertEqual(self.requests, [SEED_SEARCH, MIX_URL, ARTIST_SEARCH])

    async def test_spotify_youtube_rate_limit_stops_lookup(self):
        rate_limit = {'loadType': 'error', 'data': {'message': 'Received HTTP 429', 'severity': 'fault'}}
        self.responses({SEED_SEARCH: search(self.video), MIX_URL: rate_limit})

        with self.assertRaises(TrackLoadError) as error:
            await self.spotify_track().get_recommendations(self.node)

        self.assertEqual(error.exception.status, 429)
        self.assertEqual(self.requests, [SEED_SEARCH, MIX_URL])

    async def test_spotify_lavalink_http_rate_limit_stops_lookup(self):
        self.responses({SEED_SEARCH: NodeException('Lavalink response', status=429)})

        with self.assertRaises(NodeException) as error:
            await self.spotify_track().get_recommendations(self.node)

        self.assertEqual(error.exception.status, 429)
        self.assertEqual(self.requests, [SEED_SEARCH])

    async def test_spotify_rejects_unusable_artist_metadata(self):
        self.responses({})

        self.assertEqual(await self.spotify_track(author='  ').get_recommendations(self.node), [])
        self.assertEqual(await self.spotify_track(author='A' * 513).get_recommendations(self.node), [])
        self.assertEqual(self.requests, [])

    async def test_native_youtube_recommendations_continue_to_use_the_original_mix(self):
        self.responses({MIX_URL: playlist(self.video, self.other)})
        track = Track(info=self.video['info'], track_id=self.video['encoded'], requester=self.member)

        tracks = await track.get_recommendations(self.node)

        self.assertEqual([track.identifier for track in tracks], ['4NRXx6U8ABQ', 'JZjAg6fK-BQ'])
        self.assertEqual(self.requests, [MIX_URL])
