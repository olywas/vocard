import asyncio
import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('VOCARD_GUILD_ID', '123456789012345678')
os.environ.setdefault('CLIENT_ID', '123456789012345679')

from voicelink import Config, IPCClient, Node, NodePool
from aiohttp import WSMsgType
from voicelink.ipc.methods import METHODS, PlayerMethod, getTracks, process_methods, searchAndPlay

from voicelink.panel_search import panel_search
from voicelink.audio_sources import validate_track_source
from voicelink.exceptions import VoicelinkException


SEARCH_DATA = {
    'op': 'getTracks', 'userId': '123', 'callback': 'search-result-tracks',
    'requestId': 7, 'query': 'Live: 1985', 'source': 'both',
}
ARTIST_QUERY = 'https://open.spotify.com/track/0VjIjW4GlUZAMYd2vXMi3b'
ARTIST_DATA = {**SEARCH_DATA, 'callback': 'current-artist', 'source': 'spotify', 'query': ARTIST_QUERY}


class PanelSearchTests(unittest.IsolatedAsyncioTestCase):
    def test_soundcloud_requires_a_trusted_lookup_for_encoded_tracks(self):
        track = {'sourceName': 'soundcloud', 'uri': 'https://soundcloud.com/artist/song'}
        for prefix in ('A', 'U', 'O', 'M'):
            lookup = f'{prefix}:https://api-v2.soundcloud.com/media/track'
            validate_track_source({**track, 'identifier': lookup}, 'track')
        for lookup in ('A:https://example.org/song', 'A:https://me@api-v2.soundcloud.com/media/1',
                       'O:http://api-v2.soundcloud.com/media/1', 'U:https://api-v2.soundcloud.com:81/media/1',
                       'A:https://api-v2.soundcloud.com:bad/media/1', 'A:https://api-v2.soundcloud.com/other',
                       'X:https://api-v2.soundcloud.com/media/1', '123'):
            with self.subTest(lookup=lookup), self.assertRaisesRegex(VoicelinkException, 'AUDIO_SOURCE_NOT_ALLOWED'):
                validate_track_source({**track, 'identifier': lookup}, 'track')

    async def test_all_catalogs_start_together_and_share_the_same_result_list(self):
        started = set()
        ready = asyncio.Event()

        async def load(query):
            name, _, _ = query.partition(':')
            started.add(name)
            if len(started) == 3:
                ready.set()
            await asyncio.wait_for(ready.wait(), .3)
            return [f'{name}{i}' for i in range(12)]

        send = AsyncMock()
        result = await panel_search({**SEARCH_DATA, 'source': 'all'}, load, True, send_partial=send)
        self.assertEqual(result['tracks'], [
            f'{name}{i}' for i in range(10) for name in ('ytsearch', 'spsearch', 'scsearch')
        ])
        self.assertEqual(result['errors'], {})
        send.assert_not_awaited()

    async def test_soundcloud_partial_results_without_spotify_and_after_failure(self):
        for configured in (False, True):
            async def load(query):
                if query.startswith('scsearch:'):
                    return ['sc']
                if query.startswith('spsearch:'):
                    raise TimeoutError
                await asyncio.sleep(.07)
                return ['yt']

            send = AsyncMock()
            with patch('voicelink.panel_search.PARTIAL_RESULT_DELAY', .005):
                result = await panel_search({**SEARCH_DATA, 'source': 'all'}, load, configured, send_partial=send)
            send.assert_awaited_once()
            self.assertEqual(send.await_args.args[0]['tracks'], ['sc'])
            self.assertEqual(result['tracks'], ['yt', 'sc'])
            self.assertEqual(result['errors']['spotify'], 'SEARCH_TIMEOUT' if configured else 'SEARCH_SPOTIFY_UNCONFIGURED')

    async def test_soundcloud_fault_keeps_the_other_sources(self):
        async def load(query):
            if query.startswith('scsearch:'):
                raise RuntimeError('private link')
            return [query.split(':')[0]]

        result = await panel_search({**SEARCH_DATA, 'source': 'all'}, load, True)
        self.assertEqual(result['tracks'], ['ytsearch', 'spsearch'])
        self.assertEqual(result['errors'], {'soundcloud': 'SEARCH_SOURCE_FAILED'})
        self.assertRegex(result['errorIds']['soundcloud'], r'^[0-9a-f]{32}$')
        self.assertNotIn('private', str(result))

    async def test_both_start_concurrently_and_interleave_at_most_ten_from_each(self):
        started = set()
        ready = asyncio.Event()

        async def load(query):
            prefix, _, term = query.partition(':')
            self.assertEqual(term, 'Live: 1985')
            started.add(prefix)
            if len(started) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 0.3)
            return [f'{prefix}-{index}' for index in range(12)]

        result = await panel_search(SEARCH_DATA, load, True)
        self.assertEqual(result, {
            'op': 'getTracks', 'userId': '123', 'callback': 'search-result-tracks', 'requestId': 7,
            'tracks': [f'{prefix}-{index}' for index in range(10) for prefix in ('ytsearch', 'spsearch')],
            'errors': {},
        })

    async def test_unconfigured_spotify_never_calls_loader_and_keeps_youtube(self):
        load = AsyncMock(return_value=['yt'])
        result = await panel_search(SEARCH_DATA, load, False)
        load.assert_awaited_once_with('ytsearch:Live: 1985')
        self.assertEqual(result['tracks'], ['yt'])
        self.assertEqual(result['errors'], {'spotify': 'SEARCH_SPOTIFY_UNCONFIGURED'})

    async def test_independent_timeout_does_not_remove_other_results(self):
        async def load(query):
            if query.startswith('spsearch:'):
                await asyncio.Event().wait()
            return ['yt']

        with patch('voicelink.panel_search.SEARCH_TIMEOUT_SECONDS', 0.01):
            result = await panel_search(SEARCH_DATA, load, True)
        self.assertEqual(result['tracks'], ['yt'])
        self.assertEqual(result['errors'], {'spotify': 'SEARCH_TIMEOUT'})

    async def test_first_results_can_be_used_while_the_second_source_is_pending(self):
        released = asyncio.Event()
        first_page = asyncio.Queue()

        async def load(query):
            if query.startswith('spsearch:'):
                await released.wait()
                return ['sp']
            return [f'yt-{index}' for index in range(12)]

        with patch('voicelink.panel_search.PARTIAL_RESULT_DELAY', 0.01):
            task = asyncio.create_task(panel_search(SEARCH_DATA, load, True, send_partial=first_page.put))
            try:
                first = await asyncio.wait_for(first_page.get(), 0.3)
                self.assertTrue(first['partial'])
                self.assertEqual(first['requestId'], 7)
                self.assertEqual(first['tracks'], [f'yt-{index}' for index in range(10)])
                self.assertFalse(task.done())
                self.assertEqual(first['tracks'][0], 'yt-0')
                released.set()
                final = await asyncio.wait_for(task, 0.3)
                self.assertNotIn('partial', final)
                self.assertEqual(final['tracks'], ['yt-0', 'sp', *[f'yt-{index}' for index in range(1, 10)]])
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_fast_sources_send_only_the_final_interleaving(self):
        send_partial = AsyncMock()
        load = AsyncMock(side_effect=[['yt-1', 'yt-2'], ['sp-1']])
        result = await panel_search(SEARCH_DATA, load, True, send_partial=send_partial)
        self.assertEqual(result['tracks'], ['yt-1', 'sp-1', 'yt-2'])
        send_partial.assert_not_awaited()

    async def test_cancelling_a_partial_search_also_cancels_the_slow_source(self):
        partial = asyncio.Event()
        stopped = asyncio.Event()

        async def load(query):
            if query.startswith('spsearch:'):
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            return ['yt']

        async def send(payload):
            partial.set()

        with patch('voicelink.panel_search.PARTIAL_RESULT_DELAY', 0.01):
            task = asyncio.create_task(panel_search(SEARCH_DATA, load, True, send_partial=send))
            try:
                await asyncio.wait_for(partial.wait(), 0.3)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(stopped.is_set())

    async def test_source_error_and_rate_limit_are_distinct_and_hide_raw_exception(self):
        class Limited(Exception):
            status = 429

        async def load(query):
            if query.startswith('spsearch:'):
                raise Limited('Spotify client secret')
            raise RuntimeError('private request URI')

        with self.assertLogs('voicelink.panel_search', level='WARNING') as logs:
            result = await panel_search(SEARCH_DATA, load, True)
        self.assertEqual(result['tracks'], [])
        self.assertEqual(result['errors'], {'youtube': 'SEARCH_SOURCE_FAILED', 'spotify': 'SEARCH_RATE_LIMIT'})
        for source in result['errors']:
            self.assertRegex(result['errorIds'][source], r'^[0-9a-f]{32}$')
            self.assertIn(result['errorIds'][source], '\n'.join(logs.output))
        self.assertNotIn('secret', str(result) + str(logs.output))
        self.assertNotIn('private', str(result) + str(logs.output))

    async def test_one_source_explicit_prefix_and_allowed_link_use_one_load(self):
        for source, query, target in (
            ('youtube', 'A song', 'ytsearch:A song'),
            ('youtube-music', 'A song', 'ytmsearch:A song'),
            ('spotify', 'A song', 'spsearch:A song'),
            ('soundcloud', 'A song', 'scsearch:A song'),
            ('all', 'scsearch:Demo', 'scsearch:Demo'),
            ('all', 'soundcloud.com/artist/track', 'https://soundcloud.com/artist/track'),
            ('all', 'on.soundcloud.com/link', 'https://on.soundcloud.com/link'),
            ('all', 'https://soundcloud.com/artist/sets/songs', 'https://soundcloud.com/artist/sets/songs'),
            ('both', 'ytmsearch:A song', 'ytmsearch:A song'),
            ('both', 'https://youtu.be/FGBhQbmPwH8', 'https://youtu.be/FGBhQbmPwH8'),
            ('both', 'www.youtube.com/watch?v=FGBhQbmPwH8', 'https://www.youtube.com/watch?v=FGBhQbmPwH8'),
            ('both', 'youtu.be/FGBhQbmPwH8', 'https://youtu.be/FGBhQbmPwH8'),
            ('both', 'open.spotify.com/track/id', 'https://open.spotify.com/track/id'),
            ('both', 'https://radio.example/fip.mp3', 'https://radio.example/fip.mp3'),
        ):
            with self.subTest(source=source, query=query):
                load = AsyncMock(return_value=[])
                result = await panel_search({**SEARCH_DATA, 'source': source, 'query': query}, load, True)
                load.assert_awaited_once_with(target)
                self.assertEqual(result['errors'], {})

    async def test_unconfigured_spotify_links_never_become_text_searches(self):
        load = AsyncMock()
        result = await panel_search({**SEARCH_DATA, 'query': 'open.spotify.com/track/id'}, load, False)
        load.assert_not_awaited()
        self.assertEqual(result['errors'], {'spotify': 'SEARCH_SPOTIFY_UNCONFIGURED'})

    async def test_artist_uses_only_an_exact_spotify_track_and_returns_at_most_one(self):
        load = AsyncMock(return_value=['with-portrait', 'unrelated'])
        result = await panel_search(ARTIST_DATA, load, True)
        load.assert_awaited_once_with(ARTIST_QUERY)
        self.assertEqual(result, {
            'op': 'getTracks', 'userId': '123', 'callback': 'current-artist', 'requestId': 7,
            'tracks': ['with-portrait'],
        })

        for data, configured in (
            ({'query': ARTIST_QUERY + '?si=test'}, True),
            ({'query': ARTIST_QUERY.replace('https://', '')}, True),
            ({'query': ARTIST_QUERY.replace('track', 'playlist')}, True),
            ({'query': ARTIST_QUERY.replace('open.spotify.com', 'spotify.link')}, True),
            ({'source': 'youtube'}, True),
            ({}, False),
        ):
            with self.subTest(data=data, configured=configured):
                load.reset_mock()
                result = await panel_search({**ARTIST_DATA, **data}, load, configured)
                load.assert_not_awaited()
                self.assertEqual(result['tracks'], [])
                self.assertNotIn('errors', result)

    async def test_artist_failure_and_timeout_are_silent_and_cache_is_bounded(self):
        failing = {**ARTIST_DATA, 'query': 'https://open.spotify.com/track/3333333333333333333333'}

        async def hang(query):
            await asyncio.Event().wait()

        with patch('voicelink.panel_search.ARTIST_TIMEOUT_SECONDS', 0.01):
            result = await panel_search(failing, hang, True)
        self.assertEqual(result['tracks'], [])
        failure = AsyncMock(side_effect=RuntimeError('private request URI'))
        result = await panel_search(failing, failure, True)
        self.assertNotIn('errors', result)

        with patch('voicelink.panel_search.ARTIST_CACHE_LIMIT', 1):
            load = AsyncMock(return_value=['portrait'])
            first = {**ARTIST_DATA, 'query': 'https://open.spotify.com/track/1111111111111111111111'}
            second = {**ARTIST_DATA, 'query': 'https://open.spotify.com/track/2222222222222222222222'}
            for data in (first, first, second, first):
                self.assertEqual((await panel_search(data, load, True))['tracks'], ['portrait'])
            self.assertEqual(load.await_count, 3)

    async def test_rejects_unbounded_query_and_invalid_request_id_before_loading(self):
        for data in ({'query': 'a' * 513}, {'requestId': 2**53}, {'requestId': True}, {'requestId': '7'}):
            with self.subTest(data=data):
                load = AsyncMock()
                result = await panel_search({**SEARCH_DATA, **data}, load, True)
                load.assert_not_awaited()
                self.assertEqual(result['tracks'], [])
                self.assertIn('SEARCH_INVALID_QUERY', result['errors'].values())


class PanelIpcTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = Config._instance
        Config({'client_id': 1})
        self.addCleanup(setattr, Config, '_instance', config)

    async def test_legacy_and_search_and_play_keep_the_original_single_query(self):
        node = SimpleNamespace(get_tracks=AsyncMock(return_value=[SimpleNamespace(track_id='original')]))
        legacy = {key: value for key, value in SEARCH_DATA.items() if key != 'source'}
        with patch.object(NodePool, 'get_node', return_value=node):
            self.assertEqual((await getTracks(None, legacy))['tracks'], ['original'])
            with patch('voicelink.ipc.methods.addTracks', new_callable=AsyncMock) as add:
                await searchAndPlay(SimpleNamespace(bot=None), None, {**SEARCH_DATA, 'op': 'searchAndPlay'})
                self.assertEqual(add.await_args.args[2]['tracks'], ['original'])
        self.assertEqual(node.get_tracks.await_count, 2)
        for call in node.get_tracks.await_args_list:
            self.assertEqual(call.kwargs, {'query': 'Live: 1985', 'requester': None})

    async def test_ipc_rejects_an_unapproved_url_before_node_request(self):
        node = SimpleNamespace(send=AsyncMock(return_value={'loadType': 'empty'}))

        async def load(query, requester):
            return await Node.get_tracks(node, query, requester=requester)

        node.get_tracks = load
        with patch.object(NodePool, 'get_node', return_value=node):
            result = await getTracks(None, {**SEARCH_DATA, 'query': 'https://unapproved.example/live'})
        node.send.assert_not_awaited()
        self.assertEqual(result['tracks'], [])
        self.assertEqual(result['errors'], {'link': 'SEARCH_SOURCE_FAILED'})

    async def test_partial_ipc_events_follow_existing_member_authorization(self):
        ipc = SimpleNamespace(send=AsyncMock())
        guild = SimpleNamespace(get_member=lambda member: None, fetch_member=AsyncMock(return_value=None))
        bot = SimpleNamespace(get_guild=lambda *args: guild)
        with patch('voicelink.ipc.methods.panel_search', new_callable=AsyncMock) as search:
            await process_methods(ipc, bot, SEARCH_DATA)
            search.assert_not_awaited()
            ipc.send.assert_not_awaited()
            guild.get_member = lambda member: SimpleNamespace(bot=False)
            search.return_value = {'op': 'getTracks', 'tracks': []}
            await process_methods(ipc, bot, SEARCH_DATA)
            self.assertEqual(search.await_args.kwargs['send_partial'], ipc.send)

    async def test_partial_result_can_be_added_through_ipc_before_spotify_completes(self):
        channel = object()
        member = SimpleNamespace(bot=False, voice=SimpleNamespace(channel=channel))
        guild = SimpleNamespace(get_member=lambda uid: member, voice_client=SimpleNamespace(channel=channel))
        bot = SimpleNamespace(user=SimpleNamespace(id=1), get_guild=lambda *args: guild)
        client = IPCClient(bot)
        inbox, outbox = asyncio.Queue(), asyncio.Queue()
        client._websocket = SimpleNamespace(receive=inbox.get)
        client.send = outbox.put
        added = []
        released = asyncio.Event()

        def enqueue(data):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: data))

        async def load(query, requester):
            if query.startswith('spsearch:'):
                await released.wait()
                return [SimpleNamespace(track_id='spotify')]
            return [SimpleNamespace(track_id='youtube')]

        async def add(player, member, payload):
            added.extend(payload['tracks'])
            released.set()

        with (
            patch.object(NodePool, 'get_node', return_value=SimpleNamespace(get_tracks=load)),
            patch.dict(METHODS, {'addTracks': PlayerMethod(add)}),
            patch.dict(os.environ, {'HAS_SPOTIFY_ID': '1', 'HAS_SPOTIFY_SECRET': '1'}),
            patch('voicelink.panel_search.PARTIAL_RESULT_DELAY', 0.01),
        ):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(SEARCH_DATA)
                partial = await asyncio.wait_for(outbox.get(), 0.3)
                self.assertTrue(partial['partial'])
                self.assertEqual(partial['tracks'], ['youtube'])
                enqueue({'op': 'addTracks', 'userId': '123', 'tracks': partial['tracks']})
                final = await asyncio.wait_for(outbox.get(), 0.3)
                self.assertEqual(added, ['youtube'])
                self.assertEqual(final['tracks'], ['youtube', 'spotify'])
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    async def test_ipc_artist_requires_current_spotify_track_and_voice_channel(self):
        identifier = '4444444444444444444444'
        query = 'https://open.spotify.com/track/' + identifier
        data = {**ARTIST_DATA, 'query': query}
        channel = object()
        member = SimpleNamespace(bot=False, voice=SimpleNamespace(channel=channel))
        player = SimpleNamespace(channel=channel, current=SimpleNamespace(uri=query + '?si=test', source='spotify', identifier=identifier))
        guild = SimpleNamespace(get_member=lambda uid: member, voice_client=player)
        bot = SimpleNamespace(get_guild=lambda *args: guild)
        client = SimpleNamespace(send=AsyncMock(), _logger=SimpleNamespace(error=lambda *args: None))
        node = SimpleNamespace(get_tracks=AsyncMock(return_value=[SimpleNamespace(track_id='approved')]))
        with patch.object(NodePool, 'get_node', return_value=node), patch.dict(os.environ, {'HAS_SPOTIFY_ID': '1', 'HAS_SPOTIFY_SECRET': '1'}):
            await process_methods(client, bot, {**data, 'query': 'https://open.spotify.com/track/9999999999999999999999'})
            self.assertEqual(client.send.await_args.args[0]['tracks'], [])
            member.voice.channel = object()
            await process_methods(client, bot, data)
            self.assertEqual(client.send.await_args.args[0]['tracks'], [])
            node.get_tracks.assert_not_awaited()
            member.voice.channel = channel
            await process_methods(client, bot, data)
            self.assertEqual(client.send.await_args.args[0]['tracks'], ['approved'])

    async def test_ipc_preserves_http_429_and_loadtracks_429_cause(self):
        for status, body in (
            (429, {}),
            (200, {'loadType': 'error', 'data': {'message': 'Failed', 'severity': 'fault', 'cause': 'Upstream HTTP 429'}}),
        ):
            with self.subTest(status=status):
                @asynccontextmanager
                async def request(**kwargs):
                    yield SimpleNamespace(status=status, json=AsyncMock(return_value=body))

                node = SimpleNamespace(_available=True, _rest_uri='http://local', _password='unused', _session=SimpleNamespace(request=request))

                async def send(*args, **kwargs):
                    return await Node.send(node, *args, **kwargs)

                async def load(query, requester):
                    return await Node.get_tracks(node, query, requester=requester)

                node.send = send
                node.get_tracks = load
                with patch.object(NodePool, 'get_node', return_value=node), patch.dict(os.environ, {'HAS_SPOTIFY_ID': '1', 'HAS_SPOTIFY_SECRET': '1'}):
                    result = await getTracks(None, {**SEARCH_DATA, 'source': 'spotify'})
                self.assertEqual(result['errors'], {'spotify': 'SEARCH_RATE_LIMIT'})

    async def test_background_search_spares_queue_actions_and_cancels_stale_and_closed_work(self):
        active = asyncio.Queue()
        cancelled = []
        queue_ops = []
        inbox = asyncio.Queue()
        client = IPCClient(SimpleNamespace(user=SimpleNamespace(id=1)))
        client._websocket = SimpleNamespace(receive=inbox.get)

        def enqueue(data):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: data))

        async def process(client, bot, data):
            if data['op'] == 'getTracks':
                await active.put((data['userId'], data['requestId']))
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled.append((data['userId'], data['requestId']))
                    raise
            else:
                queue_ops.append(data['op'])

        with patch('voicelink.ipc.client.process_methods', side_effect=process):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(SEARCH_DATA)
                self.assertEqual(await asyncio.wait_for(active.get(), 0.3), ('123', 7))
                enqueue({**SEARCH_DATA, 'userId': '124', 'requestId': 8})
                self.assertEqual(await asyncio.wait_for(active.get(), 0.3), ('124', 8))
                enqueue({'op': 'addTracks', 'userId': '123'})
                enqueue({'op': 'skipTo', 'userId': '123'})
                enqueue({**SEARCH_DATA, 'requestId': 9})
                self.assertEqual(await asyncio.wait_for(active.get(), 0.3), ('123', 9))
                self.assertEqual(cancelled, [('123', 7)])
                self.assertEqual(queue_ops, ['addTracks', 'skipTo'])
                inbox.put_nowait(SimpleNamespace(type=WSMsgType.CLOSE))
                await asyncio.wait_for(listener, 0.3)
                self.assertCountEqual(cancelled, [('123', 7), ('124', 8), ('123', 9)])
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    async def test_background_search_limit_releases_slot_on_user_close(self):
        inbox = asyncio.Queue()
        events = asyncio.Queue()
        client = IPCClient(SimpleNamespace(user=SimpleNamespace(id=1)))
        client._websocket = SimpleNamespace(receive=inbox.get)
        client.send = AsyncMock()

        def enqueue(data):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: data))

        async def process(client, bot, data):
            await events.put((data['op'], data['userId']))
            if data['op'] == 'getTracks':
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    events.put_nowait(('cancelled', data['userId']))
                    raise

        with patch('voicelink.ipc.client.process_methods', side_effect=process), patch('voicelink.ipc.client.MAX_PANEL_SEARCHES', 1):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(SEARCH_DATA)
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), ('getTracks', '123'))
                enqueue({**SEARCH_DATA, 'userId': '124', 'requestId': 8})
                enqueue({'op': 'closeConnection', 'userId': '123'})
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), ('cancelled', '123'))
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), ('closeConnection', '123'))
                client.send.assert_awaited_once()
                busy = client.send.await_args.args[0]
                self.assertEqual((busy['op'], busy['userId'], busy['requestId']), ('getTracks', '124', 8))
                self.assertEqual(busy['callback'], 'search-result-tracks')
                self.assertEqual(busy['errors'], {'query': 'IPC_REQUEST_RATE_LIMITED'})
                self.assertRegex(busy['errorIds']['query'], r'^[0-9a-f]{32}$')
                enqueue({**SEARCH_DATA, 'userId': '124', 'requestId': 9})
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), ('getTracks', '124'))
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)

    async def test_artist_lookup_capacity_is_separate_and_replies_empty_when_full(self):
        inbox = asyncio.Queue()
        events = asyncio.Queue()
        client = IPCClient(SimpleNamespace(user=SimpleNamespace(id=1)))
        client._websocket = SimpleNamespace(receive=inbox.get)
        client.send = AsyncMock()

        def enqueue(data):
            inbox.put_nowait(SimpleNamespace(type=WSMsgType.TEXT, json=lambda: data))

        async def process(client, bot, data):
            await events.put(data['callback'])
            await asyncio.Event().wait()

        with patch('voicelink.ipc.client.process_methods', side_effect=process), patch('voicelink.ipc.client.MAX_ARTIST_LOOKUPS', 1):
            listener = asyncio.create_task(client._listen())
            try:
                enqueue(ARTIST_DATA)
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), 'current-artist')
                enqueue({**ARTIST_DATA, 'requestId': 8})
                enqueue({**SEARCH_DATA, 'requestId': 9})
                self.assertEqual(await asyncio.wait_for(events.get(), 0.3), 'search-result-tracks')
                client.send.assert_awaited_once_with({
                    'op': 'getTracks', 'userId': '123', 'callback': 'current-artist', 'requestId': 8, 'tracks': [],
                })
            finally:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
