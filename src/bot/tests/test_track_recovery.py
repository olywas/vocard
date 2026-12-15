import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cogs.listeners import Listeners
from voicelink import NodePool, Player, Track
from voicelink.enums import LoopType, RequestMethod
from voicelink.filters import Timescale


EXCEPTION = {'severity': 'suspicious', 'cause': 'java.lang.RuntimeException: decoder error'}


class TrackRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.make_player()

    def make_player(self):
        self.remote_track = None
        self.remote_filters = {}
        self.plays = []
        self.advances = []
        self.recovery_reply = None
        logger = logging.Logger('test.source.recovery', logging.INFO)
        logger.addHandler(logging.NullHandler())
        self.node = SimpleNamespace(_session_id='session', _available=True, yt_ratelimit=None,
                                    _logger=logger, send=self.send)
        self.member = SimpleNamespace(id=1, bot=True)
        guild = SimpleNamespace(id=2, name='test', me=SimpleNamespace(voice=True))
        channel = SimpleNamespace(guild=guild, members=[self.member], name='voice')
        bot = SimpleNamespace(user=self.member, loop=asyncio.get_running_loop(),
                              ipc_client=SimpleNamespace(_is_connected=False),
                              dispatch=self.dispatch)
        with patch.object(NodePool, 'get_node', return_value=self.node):
            self.player = Player(bot, channel, SimpleNamespace(author=self.member),
                                 {'controller': False, 'stage_announce_template': ''})
        self.player._is_connected = True
        self.addCleanup(self.player._cancel_inactive_cleanup_timer)

    def dispatch(self, name, *args):
        if name == 'voicelink_track_end':
            self.advances.append(asyncio.create_task(Listeners.on_voicelink_track_end(None, *args)))

    async def send(self, method, query, data):
        if method == RequestMethod.PATCH and 'filters' in data:
            self.remote_filters = data['filters']
        if method == RequestMethod.PATCH and 'track' in data:
            self.plays.append(data)
            if self.recovery_reply is not None and data['position'] > 0:
                reply, self.recovery_reply = self.recovery_reply, None
                return await reply(data)
            self.remote_track = data['track']
        elif data == {'encodedTrack': None}:
            self.remote_track = None
        return {'track': self.remote_track, 'filters': self.remote_filters,
                'state': {'position': data.get('position', 0)}}

    def track(self, name='finite', **info):
        return Track(track_id=f'encoded-{name}', requester=self.member, info={
            'length': 178_166, 'sourceName': 'youtube', 'isStream': False, 'isSeekable': True,
            'identifier': name, 'uri': f'https://youtu.be/{name}', 'title': name, **info,
        })

    def event(self, event_type, *, position, **fields):
        track = {**self.remote_track, 'info': {**self.player.current.info, 'position': position}}
        return {'type': event_type, 'track': track, **fields}

    async def start(self, track, *next_tracks):
        for item in (track, *next_tracks):
            self.player.queue.put(item)
        await self.player.do_next()
        await self.player._dispatch_event(self.event('TrackStartEvent', position=0))

    async def source_error(self, *, position=159_204, exception=EXCEPTION):
        await self.player._dispatch_event(self.event('TrackExceptionEvent', position=position, exception=exception))

    async def finish(self, *, position=166_884, reason='finished'):
        event = self.event('TrackEndEvent', position=position, reason=reason)
        self.remote_track = None
        await self.player._dispatch_event(event)
        await asyncio.gather(*self.advances)
        return event

    async def test_recovers_final_track_after_decoder_exception_and_buffer_drain(self):
        track = self.track()
        self.player._dj_transition.enabled = True
        self.player._tempo = 1.5
        with patch.object(self.player, '_record_track_history', wraps=self.player._record_track_history) as history:
            await self.start(track)
            original_playback = self.player._playback_id
            with patch('voicelink.player.monotonic', return_value=100):
                await self.source_error()
            self.assertEqual(len(self.plays), 1)
            with patch('voicelink.player.monotonic', return_value=107.680):
                old_end = await self.finish()
            self.assertEqual([play['position'] for play in self.plays], [0, 166_884])
            self.assertEqual(self.remote_track['encoded'], track.track_id)
            self.assertIs(self.player.current, track)
            self.assertEqual(self.player._playback_id, original_playback)
            self.assertEqual(self.player.queue._position, 1)
            self.assertTrue(self.player.queue.is_empty)
            self.assertFalse(self.player._track_failed)
            history.assert_called_once_with(track)

            await self.player._dispatch_event(old_end)
            self.assertIs(self.player.current, track)
            self.assertFalse(self.advances)
            await self.player._dispatch_event(self.event('TrackStartEvent', position=166_884))
            await self.finish(position=178_050)
            self.assertIsNone(self.player.current)
            self.assertEqual(len(self.advances), 1)

    async def test_second_failure_respects_queue_and_disables_repeat_after_spending_recovery(self):
        track, successor = self.track(), self.track('next')
        track.end_time = 177_000
        await self.start(track, successor)
        await self.player.set_repeat(LoopType.TRACK)
        await self.source_error()
        await self.finish()
        self.assertIs(self.player.current, track)
        self.assertEqual(self.plays[-1]['endTime'], '177000')
        await self.player._dispatch_event(self.event('TrackStartEvent', position=166_884))
        await self.source_error(position=166_905)
        await self.finish(position=166_930)
        self.assertIs(self.player.current, successor)
        self.assertEqual(self.player.queue._repeat.mode, LoopType.OFF)
        self.assertEqual([play['track']['encoded'] for play in self.plays],
                         ['encoded-finite', 'encoded-finite', 'encoded-next'])

    async def test_only_confirmed_premature_finish_is_recoverable(self):
        cases = (
            ('without exception', {}, None, 166_884, 'finished'),
            ('near natural end', {}, 159_204, 177_900, 'finished'),
            ('only exception position', {}, 159_204, None, 'finished'),
            ('only finish position', {}, None, 166_884, 'finished'),
            ('position moved backwards', {}, 159_204, 150_000, 'finished'),
            ('live', {'isStream': True}, 159_204, 166_884, 'finished'),
            ('nonseekable', {'isSeekable': False}, 159_204, 166_884, 'finished'),
            ('stopped', {}, 159_204, 166_884, 'stopped'),
            ('load failed', {}, 159_204, 166_884, 'loadFailed'),
        )
        for case, info, failure, position, reason in cases:
            with self.subTest(case=case):
                self.make_player()
                await self.start(self.track(**info))
                if case != 'without exception':
                    await self.source_error(position=failure)
                await self.finish(position=position, reason=reason)
                self.assertEqual(len(self.plays), 1)
                self.assertIsNone(self.player.current)

    async def test_seek_or_pause_invalidates_previous_exception(self):
        for control in ('seek', 'late exception after seek', 'pause', 'pause and resume', 'expired'):
            with self.subTest(control=control):
                self.make_player()
                await self.start(self.track())
                with patch('voicelink.player.monotonic', return_value=100):
                    await self.source_error()
                if 'seek' in control:
                    with patch('voicelink.player.monotonic', return_value=106):
                        await self.player.seek(165_000)
                        if control == 'late exception after seek':
                            await self.source_error(position=165_050)
                elif control.startswith('pause'):
                    await self.player.set_pause(True)
                    if control == 'pause and resume':
                        await self.player.set_pause(False)
                with patch('voicelink.player.monotonic', return_value=120 if control == 'expired' else 108):
                    await self.finish()
                self.assertEqual(len(self.plays), 1)

    async def test_source_access_failure_never_restarts(self):
        await self.start(self.track())
        await self.source_error(exception={**EXCEPTION, 'message': 'This content isn’t available.'})
        await self.finish()
        self.assertEqual(len(self.plays), 1)
        self.assertIsNone(self.player.current)

    async def test_recovery_uses_the_steady_filter_settings_for_the_new_decoder(self):
        await self.start(self.track())
        nightcore = Timescale.nightcore()
        await self.player.add_filter(nightcore, fade_ms=500, panel_effect=True)
        await self.player.remove_filter(nightcore.tag, fade_ms=500)
        self.assertIn('vocardFx', self.remote_filters['pluginFilters'])

        await self.source_error()
        await self.finish()
        self.assertEqual(self.plays[-1]['filters'], {})
        self.assertEqual(self.remote_filters, {})

    async def test_start_event_and_manual_seek_wait_for_recovery_acknowledgement(self):
        track = self.track()
        await self.start(track)
        playback = self.player._playback_id
        await self.source_error()
        entered, release = asyncio.Event(), asyncio.Event()

        async def patch_waits_for_reply(data):
            self.remote_track = data['track']
            entered.set()
            await release.wait()
            return {'track': self.remote_track}

        self.recovery_reply = patch_waits_for_reply
        async with asyncio.timeout(2):
            ending = asyncio.create_task(self.finish())
            await entered.wait()
            starting = asyncio.create_task(self.player._dispatch_event(self.event('TrackStartEvent', position=166_884)))
            seeking = asyncio.create_task(self.player.seek(170_000, playback_id=playback))
            release.set()
            _, _, accepted = await asyncio.gather(ending, starting, seeking)
        self.assertEqual(accepted, 170_000)
        self.assertEqual(self.player._last_position, 170_000)
        self.assertIs(self.player._ending_track, track)
        self.assertFalse(self.advances)

    async def test_lost_patch_response_is_reconciled_without_replaying(self):
        track = self.track()
        await self.start(track)
        await self.source_error()

        async def accept_without_response(data):
            self.remote_track = data['track']
            raise TimeoutError('response lost')

        self.recovery_reply = accept_without_response
        await self.finish()
        self.assertIs(self.player.current, track)
        self.assertEqual(len(self.plays), 2)
        self.assertFalse(self.advances)

    async def test_failed_patch_advances_once_to_successor(self):
        track, successor = self.track(), self.track('next')
        await self.start(track, successor)
        await self.source_error()

        async def fail_without_remote_track(data):
            raise TimeoutError('patch not accepted')

        self.recovery_reply = fail_without_remote_track
        original_end = await self.finish()
        await self.player._dispatch_event(original_end)
        self.assertIs(self.player.current, successor)
        self.assertEqual(len(self.advances), 1)
        self.assertEqual([play['track']['encoded'] for play in self.plays],
                         ['encoded-finite', 'encoded-finite', 'encoded-next'])
