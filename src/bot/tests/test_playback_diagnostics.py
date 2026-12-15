import asyncio
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from audio_report import AudioReportHandler, read_report
from cogs.basic import Basic
from cogs.listeners import Listeners
from voicelink import LangHandler, NodePool, Player, Track
from voicelink.enums import LoopType, RequestMethod
from voicelink.ipc.methods import skipTo, updatePause


class PlaybackDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory())
        self.directory = Path(scratch) / 'events'
        self.report = AudioReportHandler(self.directory)
        self.addCleanup(self.report.close)
        logger = logging.Logger('vocard.test.playback', logging.INFO)
        logger.addHandler(self.report)
        self.node = SimpleNamespace(_session_id='private-session', _logger=logger,
                                    _available=True, yt_ratelimit=None, send=AsyncMock(return_value={}))
        self.member = SimpleNamespace(id=123456789012345679, bot=True,
                                      guild_permissions=SimpleNamespace(manage_guild=True))
        guild = SimpleNamespace(id=123456789012345678, name='private-guild',
                                me=SimpleNamespace(voice=True))
        channel = SimpleNamespace(guild=guild, members=[self.member])
        self.bot = SimpleNamespace(user=SimpleNamespace(id=1),
                                   ipc_client=SimpleNamespace(_is_connected=False), dispatch=lambda *_: None)
        with patch.object(NodePool, 'get_node', return_value=self.node):
            self.player = Player(self.bot, channel, SimpleNamespace(author=self.member),
                                 {'controller': False, 'stage_announce_template': ''})
        self.player._is_connected = True

    def track(self, identifier='example'):
        return Track(track_id=f'encoded-{identifier}', requester=self.member, info={
            'length': 60_000, 'sourceName': 'youtube', 'isStream': False, 'identifier': identifier,
            'uri': f'https://youtu.be/{identifier}', 'title': 'private-track-title',
        })

    def event(self, event_type, *, position=12_000, **fields):
        payload = self.node.send.await_args.kwargs['data']['track']
        return {'op': 'event', 'type': event_type, 'guildId': str(self.player.guild.id),
                'track': {**payload, 'info': {**self.player.current.info, 'position': position}}, **fields}

    async def events(self, *names):
        await asyncio.to_thread(self.report.close)
        return [row for line in read_report(self.directory) if (row := json.loads(line))['event'] in names]

    def watch_track_end(self):
        advances = []

        def dispatch(name, *args):
            if name == 'voicelink_track_end':
                advances.append(asyncio.create_task(Listeners.on_voicelink_track_end(None, *args)))

        self.bot.dispatch = dispatch
        return advances

    async def test_exception_and_early_finish_are_correlated_without_private_data(self):
        await self.player.play(self.track())
        await self.player._dispatch_event(self.event('TrackStartEvent', position=0))
        await self.player._dispatch_event(self.event('TrackExceptionEvent', exception={
            'severity': 'suspicious', 'message': 'private-exception-token',
            'cause': 'java.net.SocketTimeoutException: private-host', 'causeStackTrace': 'private-trace',
        }))
        await self.player._dispatch_event(self.event('TrackEndEvent', reason='finished', position=18_000))
        start, failure, finish = await self.events('AUDIO_PLAYBACK_START', 'AUDIO_TRACK_EVENT')
        self.assertRegex(start.get('playback', ''), r'^[0-9a-f]{32}$')
        self.assertEqual(start['playback'], failure['playback'])
        self.assertEqual(start['playback'], finish['playback'])
        self.assertEqual((failure['reason'], failure['severity'], failure['cause_category']),
                         ('exception', 'suspicious', 'timeout'))
        self.assertEqual((finish['reason'], finish['position_ms'], finish['expected_end_ms'], finish['early_end']),
                         ('finished', 18_000, 60_000, True))
        self.assertNotIn('private-', json.dumps([start, failure, finish]))
        self.assertNotIn('123456789012345678', json.dumps([start, failure, finish]))

    async def test_track_controls_report_effect_exit_and_seek_under_the_same_playback(self):
        self.player._dj_transition.enabled = True
        self.player._dj_transition.duration = 9.57
        await self.player.play(self.track())
        effect = {"durationMs": 2850, "from": {"timescale": {"rate": 1.25}}, "to": {}}
        await self.player.send(RequestMethod.PATCH, data={"filters": {"pluginFilters": {"vocardFx": effect}}})
        await self.player.seek(19_000)
        start, reset, seek = await self.events("AUDIO_PLAYBACK_START", "AUDIO_CONTROL")
        self.assertEqual((start["transition_enabled"], start["transition_ms"]), (True, 9570))
        self.assertEqual((reset["filters"], reset["duration_ms"]), (0, 2850))
        self.assertEqual(seek["position_ms"], 19_000)
        self.assertEqual(reset["playback"], start["playback"])
        self.assertEqual(seek["playback"], start["playback"])
        self.assertNotIn("private-", json.dumps([start, reset, seek]))

    async def test_requested_end_time_is_used_to_evaluate_finish(self):
        await self.player.play(self.track(), end=15_000)
        await self.player._dispatch_event(self.event('TrackEndEvent', reason='finished', position=14_980))
        [finish] = await self.events('AUDIO_TRACK_EVENT')
        self.assertEqual(finish.get('expected_end_ms'), 15_000)
        self.assertIs(finish['early_end'], False)

    async def test_stuck_and_unrecognized_exception_do_not_imply_end(self):
        track = self.track()
        await self.player.play(track)
        await self.player._dispatch_event(self.event('TrackStuckEvent', thresholdMs=10_000))
        await self.player._dispatch_event(self.event('TrackExceptionEvent', exception={
            'severity': 'private-severity', 'cause': 'private-class: details',
        }))
        stuck, exception = await self.events('AUDIO_TRACK_EVENT')
        self.assertIs(self.player.current, track)
        self.assertEqual((stuck['reason'], stuck.get('threshold_ms')), ('stuck', 10_000))
        self.assertEqual(exception.get('cause_category'), 'unknown')
        self.assertNotIn('early_end', stuck)
        self.assertNotIn('private-', json.dumps([stuck, exception]))

    async def test_an_ended_live_stream_has_no_expected_end(self):
        track = Track(track_id='encoded-stream', requester=self.member, info={
            **self.track().info, 'isStream': True, 'length': (1 << 63) - 1,
        })
        await self.player.play(track)
        await self.player._dispatch_event(self.event('TrackEndEvent', reason='finished'))
        [finish] = await self.events('AUDIO_TRACK_EVENT')
        self.assertIs(finish.get('live'), True)
        self.assertNotIn('early_end', finish)
        self.assertNotIn('expected_end_ms', finish)

    async def test_pause_reports_user_and_automatic_requests(self):
        await self.player.play(self.track())
        await updatePause(self.player, self.member, {'pause': True})
        await self.player.set_pause(False)
        requested, accepted, automatic, resumed = await self.events('AUDIO_CONTROL')
        self.assertEqual((requested['action'], requested['origin'], requested['paused'], requested['outcome']),
                         ('pause', 'user', True, 'requested'))
        self.assertEqual((requested['id'], accepted['outcome']), (accepted['id'], 'accepted'))
        self.assertEqual((automatic['origin'], resumed['paused'], resumed['outcome']),
                         ('automatic', False, 'accepted'))
        self.assertEqual(accepted['playback'], resumed['playback'])

    async def test_leave_command_reports_user_disconnect(self):
        await self.player.play(self.track())
        self.player.guild.voice_client = self.player
        actor = SimpleNamespace(guild=self.player.guild, author=self.member)
        with patch('cogs.basic.send_localized_message', new_callable=AsyncMock):
            await Basic.leave.callback(None, actor)
        [request] = await self.events('AUDIO_CONTROL')
        self.assertEqual((request['action'], request['origin'], request['outcome']),
                         ('disconnect', 'user', 'requested'))

    async def test_discord_exception_shows_localized_help_and_the_report_reference(self):
        self.enterContext(patch.multiple(LangHandler, _langs={}, _local_langs={}))
        LangHandler.init()
        self.player.context.send = AsyncMock()
        await self.player.play(self.track())
        notices = []

        def dispatch(name, *args):
            if name == 'voicelink_track_exception':
                notices.append(asyncio.create_task(Listeners.on_voicelink_track_exception(None, *args)))

        self.bot.dispatch = dispatch
        for language in ('PL', 'FR'):
            self.player.settings['lang'] = language
            await self.player._dispatch_event(self.event('TrackExceptionEvent', exception={
                'message': 'private-track-token', 'severity': 'fault', 'cause': 'java.io.EOFException',
            }))
            await notices.pop()
        failures = await self.events('AUDIO_TRACK_EVENT')
        messages = [call.args[0] for call in self.player.context.send.await_args_list]
        self.assertEqual(len(failures), 2)
        self.assertEqual(len(messages), 2)
        self.assertIn('Spróbuj odtworzyć utwór ponownie', messages[0])
        self.assertIn('Try playing it again', messages[1])
        for failure, message in zip(failures, messages, strict=True):
            self.assertIn(f'AUDIO_TRACK_EVENT · {failure["id"]}', message)
            self.assertNotIn('private-track-token', message)
        self.assertIsNotNone(self.player.current)

    async def test_failed_stop_keeps_current_playback_and_logs_rejection(self):
        track = self.track()
        await self.player.play(track)
        self.node.send.side_effect = TimeoutError('private-request-token')
        with self.assertRaises(TimeoutError):
            await self.player.stop()
        self.assertIs(self.player.current, track)
        request, failed = await self.events('AUDIO_CONTROL')
        self.assertEqual((request['action'], request['outcome'], failed['outcome'], failed['error']),
                         ('stop', 'requested', 'failed', 'TimeoutError'))
        self.assertEqual(request['id'], failed['id'])
        self.assertNotIn('private-', json.dumps([request, failed]))

    async def test_old_replaced_and_stopped_do_not_advance_the_new_playback(self):
        track = self.track()
        await self.player.play(track)
        old_end = self.event('TrackEndEvent', reason='replaced')
        await self.player.play(track)
        self.player.queue.put(self.track('queued'))
        advances = self.watch_track_end()
        await self.player._dispatch_event(old_end)
        await self.player._dispatch_event({**old_end, 'reason': 'stopped'})
        await asyncio.gather(*advances)
        self.assertIs(self.player.current, track)
        self.assertEqual(self.player.queue._position, 0)
        self.assertFalse(advances)

    async def test_source_error_moves_on_without_sleep_and_rate_limits_a_failure_run(self):
        tracks = [self.track(name) for name in ('bad', 'bad2', 'good')]
        for track in tracks:
            self.player.queue.put(track)
        advances = self.watch_track_end()
        await self.player.do_next()
        await self.player.set_repeat(LoopType.TRACK)
        with patch('voicelink.player.asyncio.sleep', new_callable=AsyncMock) as sleep:
            await self.player._dispatch_event(self.event('TrackExceptionEvent', exception={}))
            self.assertIs(self.player.current, tracks[0])
            await self.player._dispatch_event(self.event('TrackEndEvent', reason='finished'))
            await asyncio.gather(*advances)
            sleep.assert_not_awaited()
            self.assertIs(self.player.current, tracks[1])
            self.assertEqual(self.player.queue._repeat.mode, LoopType.OFF)
            await self.player._dispatch_event(self.event('TrackEndEvent', reason='loadFailed'))
            await asyncio.gather(*advances)
            sleep.assert_awaited_once()
            self.assertTrue(0 < sleep.await_args.args[0] <= 5)
            self.assertIs(self.player.current, tracks[2])

    async def test_finished_and_load_failed_each_start_one_successor(self):
        tracks = [self.track(identifier) for identifier in ('first', 'second', 'third')]
        for track in tracks:
            self.player.queue.put(track)
        advances = self.watch_track_end()
        await self.player.do_next()
        for index, reason in enumerate(('finished', 'loadFailed'), start=1):
            with self.subTest(reason=reason):
                end = self.event('TrackEndEvent', reason=reason)
                await self.player._dispatch_event(end)
                await self.player._dispatch_event(end)
                await asyncio.gather(*advances)
                self.assertIs(self.player.current, tracks[index])
                self.assertEqual(len(advances), index)

    async def test_fast_end_during_skip_waits_for_rest_and_advances_once(self):
        player = self.player
        first, second = self.track('first'), self.track('second')
        player.queue.put(first)
        player.queue.put(second)
        await player.do_next()
        await player._dispatch_event(self.event('TrackStartEvent', position=0))
        end = self.event('TrackEndEvent', reason='stopped')
        advances = self.watch_track_end()
        entered, reply = asyncio.Event(), asyncio.Event()

        async def send(method, query, data):
            if data == {'encodedTrack': None}:
                entered.set()
                await reply.wait()
            return {}

        self.node.send.side_effect = send
        skipping = asyncio.create_task(skipTo(player, self.member, {'index': 1}))
        async with asyncio.timeout(2):
            await entered.wait()
            ending = asyncio.create_task(player._dispatch_event(end))
            await asyncio.sleep(0)
            try:
                self.assertIs(player.current, first)
                self.assertFalse(advances)
            finally:
                reply.set()
                await asyncio.gather(skipping, ending)
            await asyncio.gather(*advances)
            await player._dispatch_event(end)
        self.assertIs(player.current, second)
        self.assertEqual(len(advances), 1)
        first_start, requested, accepted, stopped, second_start = await self.events(
            'AUDIO_PLAYBACK_START', 'AUDIO_CONTROL', 'AUDIO_TRACK_EVENT',
        )
        self.assertEqual((requested['action'], requested['outcome'], accepted['outcome'], stopped['reason']),
                         ('skip', 'requested', 'accepted', 'stopped'))
        self.assertEqual(first_start['playback'], stopped['playback'])
        self.assertEqual(stopped['playback'], requested['playback'])
        self.assertNotEqual(first_start['playback'], second_start['playback'])
