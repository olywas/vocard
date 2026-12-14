import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_dj_audio
from voicelink import MongoDBHandler
from voicelink.enums import RequestMethod
from voicelink.exceptions import NodeException


class DjCrossfadeTests(unittest.IsolatedAsyncioTestCase):
    setUp = test_dj_audio.DjAudioTests.setUp
    start_queue = test_dj_audio.DjAudioTests.start_queue
    end_track = test_dj_audio.DjAudioTests.end_track
    track = test_dj_audio.DjAudioTests.track
    change = test_dj_audio.DjAudioTests.change
    state = test_dj_audio.DjAudioTests.state
    dispatch = test_dj_audio.DjAudioTests.dispatch
    finish_tasks = test_dj_audio.DjAudioTests.finish_tasks

    async def node_request(self, method, query, data=None):
        if query.endswith('/prepare'):
            self.preparations.append(method)
            return {}
        if 'crossfade' in query:
            self.commands.append((method, query, data))
            if method == RequestMethod.DELETE:
                self.cancelled.set()
                return {}
            if method == RequestMethod.POST:
                if self.stalled or sum(method == RequestMethod.POST and body['encodedTrack'] == data['encodedTrack']
                                       for method, _, body in self.commands) == 1:
                    self.preparing.set()
                    return {'phase': 'preparing'}
                self.mixing.set()
                return {'phase': 'mix', 'elapsedMs': 210, 'phaseDurationMs': self.duration_ms}
            if self.fail_get:
                raise NodeException('source unavailable', status=409)
            if not self.complete.is_set():
                return {'phase': 'mix', 'elapsedMs': getattr(self, 'progress_ms', 360), 'phaseDurationMs': self.duration_ms}
            return {'phase': 'complete', 'positionMs': 2340}

        if self.lost_adoption and method == RequestMethod.GET:
            if self.failed_gets:
                self.failed_gets -= 1
                raise TimeoutError
            return self.lost_adoption
        if self.suppress_start and (data or {}).get('track', {}).get('encoded') == 'encoded-second':
            self.patches.append(data)
            reply = {}
        else:
            reply = await test_dj_audio.DjAudioTests.node_request(self, method, query, data or {})
        if (data or {}).get('track', {}).get('encoded') == 'encoded-second':
            reply = {'track': data['track'], 'state': {'position': 2410}}
            if self.adoption_blocked:
                self.adopting.set()
                await self.release_adoption.wait()
            if self.lose_reply:
                self.lost_adoption = reply
                raise TimeoutError
        return reply

    async def enable_node(self, *, duration_ms=2340):
        self.node._crossfade_enabled = True
        self.commands = []
        self.preparations = []
        self.preparing = asyncio.Event()
        self.mixing = asyncio.Event()
        self.complete = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.duration_ms = duration_ms
        self.fail_get = self.stalled = False
        self.adoption_blocked = self.lose_reply = self.suppress_start = False
        self.adopting = asyncio.Event()
        self.release_adoption = asyncio.Event()
        self.lost_adoption = None
        self.failed_gets = 0
        self.assertIsNone(await self.change(type='transition', enabled=False, duration=duration_ms / 1000))

    async def wait_for(self, event):
        await asyncio.wait_for(event.wait(), timeout=1)

    async def wait_for_current(self, track):
        async with asyncio.timeout(1):
            while self.player.current is not track:
                await asyncio.sleep(.005)

    async def test_native_transition_reuses_audio_and_advances_once_when_old_track_ends(self):
        await self.enable_node()
        first, second = await self.start_queue()
        third = self.track('third')
        self.player.queue.put(third)
        old = self.player._playback_id
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.preparing)
        snapshot = await self.state()
        self.assertEqual(snapshot['capabilities']['crossfade'], True)
        self.assertEqual(snapshot['transition']['phase'], 'preparing')
        self.assertEqual(snapshot['transition']['phaseDurationMs'], 2340)
        self.assertEqual(snapshot['transition']['targetTrackId'], second.track_id)
        self.assertEqual(snapshot['transition']['targetQueuePosition'], 2)
        await self.wait_for(self.mixing)
        snapshot = await self.state()
        self.assertEqual(snapshot['transition']['phase'], 'mix')
        self.assertGreaterEqual(snapshot['transition']['elapsedMs'], 210)
        self.assertEqual(snapshot['transition']['phaseDurationMs'], 2340)
        self.assertEqual(self.player.queue._position, 1)
        await self.end_track('finished', playback=old)
        self.assertIs(self.player.current, first)
        self.complete.set()
        await self.wait_for_current(second)
        await self.end_track('finished', playback=old)
        await self.player.do_next()
        self.assertIs(self.player.current, second)
        self.assertEqual(self.player.queue._position, 2)
        self.assertEqual(self.player.queue.tracks(), [third])
        self.assertNotEqual(self.player._playback_id, old)
        self.assertFalse((await self.state())['transition']['active'])
        self.assertGreaterEqual(self.player.position, 2410)
        self.assertEqual(self.patches[-1], {'track': {'encoded': 'encoded-second',
                                                    'userData': {'playbackId': self.player._playback_id}}})
        self.assertFalse(any('encodedTrack' in patch for patch in self.patches))
        self.assertEqual(self.commands[0], (RequestMethod.POST, 'vocard/sessions/fake/players/2/crossfade', {
            'playbackId': old, 'encodedTrack': second.track_id, 'volume': 80, 'durationMs': 2340, 'tempo': 1,
        }))
        self.assertTrue(any(query.endswith(f'/crossfade?playbackId={old}') for _, query, _ in self.commands))
        self.assertFalse(self.cancelled.is_set())

    async def test_stalled_clock_is_broadcast_and_resumes_with_the_next_frame(self):
        await self.enable_node()
        _, second = await self.start_queue()
        await self.change(type='transitionNow')
        await self.wait_for(self.mixing)
        def pulses():
            return [call.args[0] for call in self.player._ipc_client.send.await_args_list
                    if call.args[0].get('type') == 'transitionClock']
        async with asyncio.timeout(1):
            while not any(item.get('stalled') for item in pulses()):
                await asyncio.sleep(.01)
        frozen = (await self.state())['transition']
        self.assertTrue(frozen['stalled'])
        self.assertEqual(frozen['elapsedMs'], 360)
        self.assertEqual(pulses()[-1]['playbackId'], self.player._playback_id)
        self.progress_ms = 480
        async with asyncio.timeout(1):
            while pulses()[-1]['stalled']:
                await asyncio.sleep(.01)
        self.assertEqual(pulses()[-1]['elapsedMs'], 480)
        self.complete.set()
        await self.wait_for_current(second)

    async def test_changed_queue_target_cancels_the_mix_without_consuming_it(self):
        await self.enable_node()
        first, second = await self.start_queue()
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.mixing)
        third = self.track('third')
        await self.player.add_track(third, at_front=True)
        self.complete.set()
        await self.wait_for(self.cancelled)
        self.assertIs(self.player.current, first)
        self.assertEqual(self.player.queue._position, 1)
        self.assertEqual(self.player.queue.tracks(), [third, second])
        self.assertEqual(len(self.patches), 1)

    async def test_unavailable_audio_leaves_target_for_natural_playback(self):
        await self.enable_node()
        first, second = await self.start_queue()
        self.fail_get = True
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.cancelled)
        self.assertIs(self.player.current, first)
        self.assertEqual(self.player.queue.tracks(), [second])
        await self.end_track('finished')
        await self.wait_for_current(second)
        self.assertEqual(self.patches[-1]['position'], 0)

    async def test_preparation_timeout_leaves_both_track_roles_unchanged(self):
        await self.enable_node()
        first, second = await self.start_queue()
        self.stalled = True
        with patch('voicelink.dj_transition.HANDOFF_TIMEOUT', .21):
            self.assertIsNone(await self.change(type='transitionNow'))
            await self.wait_for(self.cancelled)
        self.assertIs(self.player.current, first)
        self.assertEqual(self.player.queue.tracks(), [second])
        self.assertFalse((await self.state())['transition']['active'])

    async def test_queue_edit_at_handoff_waits_until_the_track_has_been_adopted(self):
        await self.enable_node()
        _, second = await self.start_queue()
        self.adoption_blocked = True
        self.assertIsNone(await self.change(type='transitionNow'))
        self.complete.set()
        await self.wait_for(self.adopting)
        third = self.track('third')
        addition = asyncio.create_task(self.player.add_track(third, at_front=True))
        await asyncio.sleep(0)
        self.release_adoption.set()
        await addition
        self.assertIs(self.player.current, second)
        self.assertEqual(self.player.queue.tracks(), [third])

    async def test_lost_handoff_response_is_confirmed_without_a_second_patch(self):
        await self.enable_node()
        _, second = await self.start_queue()
        self.lose_reply = True
        self.assertIsNone(await self.change(type='transitionNow'))
        self.complete.set()
        await self.wait_for_current(second)
        self.assertEqual(len(self.patches), 2)
        self.assertEqual(self.player.queue._position, 2)

    async def test_lost_patch_and_first_lookup_confirm_following_track_before_it_ends(self):
        await self.enable_node()
        _, second = await self.start_queue()
        third = self.track('third')
        self.player.queue.put(third)
        self.lose_reply = True
        self.failed_gets = 1
        self.suppress_start = True
        self.assertIsNone(await self.change(type='transitionNow'))
        self.complete.set()
        await self.wait_for_current(second)
        self.assertEqual(self.failed_gets, 0)
        self.assertEqual(len(self.patches), 2)
        await self.end_track('finished')
        await self.wait_for_current(third)

    async def test_socket_event_confirms_adoption_when_rest_replies_are_unavailable(self):
        await self.enable_node()
        _, second = await self.start_queue()
        old = self.player._playback_id
        self.lose_reply = self.suppress_start = True
        self.failed_gets = 3
        prior_send = self.node.send.side_effect

        async def send_and_dispatch_event(method, query, data=None):
            try:
                return await prior_send(method, query, data)
            finally:
                if (data or {}).get('track', {}).get('encoded') == 'encoded-second':
                    async def events():
                        await self.end_track('replaced', playback=old)
                        await self.player._dispatch_event({'type': 'TrackStartEvent', 'track': data['track']})

                    self.pending.append(asyncio.create_task(events()))

        self.node.send.side_effect = send_and_dispatch_event
        self.assertIsNone(await self.change(type='transitionNow'))
        self.complete.set()
        await self.wait_for_current(second)
        self.assertGreater(self.failed_gets, 0)
        self.assertEqual(len(self.patches), 2)

    async def test_transition_finished_is_published_before_slow_discord_controller_update(self):
        await self.enable_node()
        _, second = await self.start_queue()
        controller_entered, controller_wait = asyncio.Event(), asyncio.Event()

        async def update_controller():
            controller_entered.set()
            await controller_wait.wait()

        self.player.invoke_controller = update_controller
        self.assertIsNone(await self.change(type='transitionNow'))
        self.complete.set()
        try:
            await self.wait_for(controller_entered)
            self.assertIs(self.player.current, second)
            terminal = self.player._ipc_client.send.await_args.args[0]
            self.assertEqual(terminal['type'], 'transitionNow')
            self.assertFalse(terminal['transition']['active'])
        finally:
            controller_wait.set()

    async def test_adopted_track_is_added_to_requester_history_once(self):
        await self.enable_node()
        _, second = await self.start_queue()
        second.requester = SimpleNamespace(id=42, bot=False)
        self.player.bot.loop = asyncio.get_running_loop()
        recorded = asyncio.Event()
        history = AsyncMock(side_effect=lambda *_: recorded.set())
        with patch.object(MongoDBHandler, 'update_user', history):
            self.assertIsNone(await self.change(type='transitionNow'))
            self.complete.set()
            await self.wait_for_current(second)
            await self.player.do_next()
            # The player schedules the history write separately from the handoff.
            await self.wait_for(recorded)
        history.assert_called_once()
        history.assert_awaited_once_with(42, {'$push': {'history': {'$each': ['encoded-second'], '$slice': -25}}})

    async def test_manual_mix_reuses_matching_prefetch_and_cancels_another_track(self):
        await self.enable_node()
        await self.start_queue(position=50_000)
        with patch.object(self.player, '_next_for_preparation', return_value='encoded-second'):
            self.player._prepare_audio(50_000)
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.preparing)
        self.assertEqual(self.preparations, [RequestMethod.POST])
        await self.change(type='transition', enabled=False, duration=4)
        with patch.object(self.player, '_next_for_preparation', return_value='encoded-different'):
            self.player._prepare_audio(50_000)
        self.assertIsNone(await self.change(type='transitionNow'))
        async with asyncio.timeout(1):
            while RequestMethod.DELETE not in self.preparations:
                await asyncio.sleep(.005)
        self.assertEqual(self.preparations, [RequestMethod.POST, RequestMethod.POST, RequestMethod.DELETE])

    async def test_seek_cancels_the_remote_mix_before_changing_lavalink_position(self):
        await self.enable_node()
        first, _ = await self.start_queue()
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.mixing)
        seek_received = asyncio.Event()
        prior_send = self.node.send.side_effect

        async def watch_seek(method, query, data=None):
            if data == {'position': 9000}:
                self.assertTrue(self.cancelled.is_set())
                seek_received.set()
            return await prior_send(method, query, data)

        self.node.send.side_effect = watch_seek
        await self.player.seek(9000)
        self.assertTrue(seek_received.is_set())
        self.assertIs(self.player.current, first)

    async def test_old_session_cannot_adopt_a_track_in_the_new_session(self):
        await self.enable_node()
        first, second = await self.start_queue()
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.mixing)
        running = self.player._dj_transition.task
        self.node._session_id = 'replacement'
        self.complete.set()
        await asyncio.wait_for(running, 1)
        self.assertIs(self.player.current, first)
        self.assertEqual(self.player.queue.tracks(), [second])
        self.assertFalse(self.cancelled.is_set())

    async def test_auto_starts_at_full_duration_even_when_enabled_with_empty_queue(self):
        await self.enable_node(duration_ms=4000)
        _, second = await self.start_queue(position=57_000, with_next=False)
        self.assertIsNone(await self.change(type='transition', enabled=True, duration=4))
        self.assertTrue((await self.state())['transition']['enabled'])
        self.assertEqual(self.commands, [])
        await self.player.add_track(second)
        await self.wait_for(self.preparing)
        self.assertEqual(self.commands[0][2]['durationMs'], 4000)

    async def test_auto_prepares_one_second_early_and_waits_for_the_latest_playhead(self):
        await self.enable_node(duration_ms=4000)
        first, _ = await self.start_queue(position=55_200)
        self.assertIsNone(await self.change(type='transition', enabled=True, duration=4))
        await self.wait_for(self.preparing)
        await asyncio.sleep(.15)
        self.assertEqual([method for method, *_ in self.commands], [RequestMethod.POST])
        await self.player._update_state({'state': {'position': 56_110, 'connected': True, 'ping': 15}})
        await self.wait_for(self.mixing)
        await self.player._update_state({'state': {'position': 57_000, 'connected': True, 'ping': 15}})
        self.assertEqual((await self.state())['transition']['phase'], 'mix')
        self.assertIs(self.player.current, first)
        self.assertFalse(self.cancelled.is_set())

    async def test_auto_prepares_new_head_once_after_earlier_head_changes(self):
        await self.enable_node(duration_ms=4000)
        _, second = await self.start_queue(position=55_200)
        self.assertIsNone(await self.change(type='transition', enabled=True, duration=4))
        await self.wait_for(self.preparing)
        third = self.track('third')
        await self.player.add_track(third, at_front=True)
        async with asyncio.timeout(1):
            while not any(data and data['encodedTrack'] == third.track_id for _, _, data in self.commands):
                await asyncio.sleep(.005)
        await self.player.remove_track(1)
        self.assertIs(self.player.queue.tracks()[0], second)
        async with asyncio.timeout(1):
            while self.player._dj_transition.task:
                await asyncio.sleep(.005)
        self.assertEqual([data['encodedTrack'] for _, _, data in self.commands if data], [second.track_id, third.track_id])

    async def test_native_rejects_clip_end_on_either_track_and_short_b_at_slow_tempo(self):
        await self.enable_node(duration_ms=4000)
        first, second = await self.start_queue()
        for track in (first, second):
            track.end_time = 40_000
            rejected = await self.change(type='transitionNow')
            self.assertIn('DJ_TRANSITION_UNAVAILABLE', rejected['msg'])
            track.end_time = None
        self.player._tempo = .5
        second.length = 4020
        rejected = await self.change(type='transitionNow')
        self.assertIn('DJ_TRANSITION_UNAVAILABLE', rejected['msg'])
        self.assertEqual(self.commands, [])
        second.length = 4021
        self.assertIsNone(await self.change(type='transitionNow'))
        await self.wait_for(self.preparing)
        self.assertEqual(self.commands[0][2]['tempo'], .5)

    async def test_track_events_send_explicit_clip_bounds_to_the_panel(self):
        await self.enable_node()
        first, second = await self.start_queue(with_next=False)
        third, fourth = self.track('third'), self.track('fourth')
        second.position, second.end_time = 3000, 9000
        third.is_seekable = False
        await self.player.add_track([second, third, fourth])
        added = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(added['trackBounds'], [{'startMs': 3000, 'endMs': 9000}, {'isSeekable': False}, {}])
        self.assertEqual(added['tracks'], [track.track_id for track in (second, third, fourth)])
        state = await self.state()
        self.assertEqual(state['tracks'][1]['startMs'], 3000)
        self.assertEqual(state['tracks'][1]['endMs'], 9000)
        self.assertNotIn('startMs', state['tracks'][2])
        self.assertFalse(state['tracks'][2]['isSeekable'])
        await self.player.shuffle('queue')
        shuffled = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(next(track['endMs'] for track in shuffled['tracks'] if track['trackId'] == second.track_id), 9000)
        self.assertFalse(next(track['isSeekable'] for track in shuffled['tracks'] if track['trackId'] == third.track_id))
        await self.player.play(first, end=50_000)
        await self.player._send_track_update()
        self.assertEqual(self.player._ipc_client.send.await_args.args[0]['currentEndMs'], 50_000)
        self.assertEqual((await self.state())['currentEndMs'], 50_000)

    async def test_duration_rejects_excess_precision_and_stale_request_does_not_start_mixing(self):
        await self.enable_node()
        await self.start_queue()
        rejected = await self.change(type='transition', enabled=True, duration=2.345)
        self.assertIn('DJ_TRANSITION_INVALID', rejected['msg'])
        stale = await self.change(type='transitionNow', playbackId='earlier-session')
        self.assertIn('DJ_TRANSITION_UNAVAILABLE', stale['msg'])
        self.assertEqual(self.commands, [])

    async def test_auto_crossfade_reserves_the_prefetch_slot(self):
        await self.enable_node()
        await self.start_queue(position=50_000)
        with patch.object(self.player, '_next_for_preparation', return_value='encoded-second'):
            self.assertIsNone(await self.change(type='transition', enabled=True, duration=4))
            self.player._prepare_audio(50_000)
            self.assertIsNone(self.player._prefetch_job)
