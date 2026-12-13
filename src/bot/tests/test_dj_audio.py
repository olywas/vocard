import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from voicelink import NodePool, Player, Track
from voicelink.exceptions import NodeException, VoicelinkException
from voicelink.ipc.methods import initPlayer, updateFilter, updatePosition


class DjAudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.patches = []
        self.pending = []
        self.next_started = asyncio.Event()
        self.node = SimpleNamespace(
            _session_id="fake", _logger=logging.getLogger(__name__), _available=True,
            yt_ratelimit=None, send=AsyncMock(side_effect=self.node_request),
        )
        self.member = SimpleNamespace(id=1, name="DJ", bot=True,
                                      display_avatar=SimpleNamespace(url="avatar"),
                                      guild_permissions=SimpleNamespace(manage_guild=True))
        guild = SimpleNamespace(id=2, name="Test", me=SimpleNamespace(voice=True))
        channel = SimpleNamespace(guild=guild, name="Voice", members=[self.member])
        ipc = SimpleNamespace(is_connected=True, _is_connected=True, send=AsyncMock())
        bot = SimpleNamespace(user=SimpleNamespace(id=3), ipc_client=ipc, dispatch=self.dispatch)
        with patch.object(NodePool, "get_node", return_value=self.node):
            self.player = Player(bot, channel, SimpleNamespace(author=self.member),
                                 {"controller": False, "stage_announce_template": "", "volume": 80})
        self.player._is_connected = True
        self.player._volume = 80
        self.player._ipc_connection = True
        guild.voice_client = self.player
        self.addAsyncCleanup(self.finish_tasks)

    def track(self, identifier, *, live=False, length=60_000):
        return Track(track_id=f"encoded-{identifier}", requester=self.member, info={
            "length": length, "sourceName": "youtube", "isStream": live, "identifier": identifier,
            "uri": f"https://youtu.be/{identifier}", "title": identifier,
        })

    async def finish_tasks(self):
        await self.change(type="transition", enabled=False, duration=4)
        await asyncio.gather(*self.pending)

    def dispatch(self, event, *_):
        if event == "voicelink_track_end":
            self.pending.append(asyncio.create_task(self.player.do_next()))

    async def node_request(self, method, query, data):
        self.patches.append(data)
        if "track" in data and data["track"]["encoded"] == "encoded-second":
            self.next_started.set()
            self.pending.append(asyncio.create_task(self.player._dispatch_event({
                "type": "TrackStartEvent", "track": data["track"],
            })))
        if data.get("encodedTrack", False) is None:
            self.pending.append(asyncio.create_task(self.end_track("stopped")))
        return {}

    async def end_track(self, reason, playback=None):
        await self.player._dispatch_event({
            "type": "TrackEndEvent", "reason": reason,
            "track": {"userData": {"playbackId": playback or self.player._playback_id}},
        })

    async def start_queue(self, *, position=0, live=False, with_next=True):
        first, second = self.track("first", live=live), self.track("second")
        self.player.queue.put(first)
        self.player.queue.get()
        if with_next:
            self.player.queue.put(second)
        await self.player.play(first, start=position)
        return first, second

    async def change(self, **data):
        if data.get("type") == "transitionNow":
            data.setdefault("playbackId", self.player._playback_id)
        return await updateFilter(self.player, self.member, data)

    async def state(self):
        return await initPlayer(self.player, self.member, {"userId": "1"})

    def fade_volumes(self):
        return [data["volume"] for data in self.patches if data.keys() == {"volume"}]

    async def wait_for_volume(self, first, last):
        async with asyncio.timeout(2):
            while not any(first <= volume <= last for volume in self.fade_volumes()):
                await asyncio.sleep(0.01)

    async def test_mixer_sends_real_equalizer_and_independent_timescale(self):
        levels = [-0.25, 1, 0.125] + [0] * 12
        await self.change(type="mixer", equalizer=levels, speed=1.2)
        await self.change(type="mixer", pitch=0.85)
        sent = self.patches[-1]["filters"]
        self.assertEqual(sent["equalizer"], [{"band": i, "gain": gain} for i, gain in enumerate(levels)])
        self.assertEqual(sent["timescale"], {"speed": 1.2, "pitch": 0.85, "rate": 1})
        expected = {"equalizer": levels, "speed": 1.2, "pitch": 0.85}
        self.assertEqual((await self.state())["mixer"], expected)
        self.assertEqual(self.player._ipc_client.send.await_args.args[0]["mixer"], expected)

    async def test_mixer_edit_replaces_conflicting_preset_and_retains_other_effects(self):
        await self.change(type="add", tag="nightcore")
        await self.change(type="add", tag="rotation")
        await self.change(type="mixer", speed=1.2)
        self.assertEqual(self.patches[-1]["filters"], {
            "rotation": {"rotationHz": 5}, "timescale": {"speed": 1.2, "pitch": 1.3, "rate": 1},
        })
        state = await self.state()
        self.assertEqual([effect["tag"] for effect in state["filters"]], ["rotation"])
        await self.change(type="resetEffects")
        self.assertEqual(self.patches[-1]["filters"], {
            "timescale": {"speed": 1.2, "pitch": 1.3, "rate": 1},
        })
        await self.change(type="reset")
        self.assertEqual(self.patches[-1]["filters"], {})

    async def test_invalid_controls_leave_playback_unchanged(self):
        for data in [
            {"type": "mixer", "equalizer": [False] * 15},
            {"type": "mixer", "equalizer": [0] * 14},
            {"type": "mixer", "equalizer": [1.01] * 15},
            {"type": "mixer", "speed": float("inf")},
            {"type": "mixer", "speed": 10**400},
            {"type": "mixer", "pitch": 0},
            {"type": "mixer", "pitch": "1.25"},
            {"type": "mixer"},
            {"type": "transition", "enabled": 1, "duration": 4},
            {"type": "transition", "enabled": True, "duration": float("nan")},
            {"type": "transition", "enabled": True, "duration": 13},
        ]:
            with self.subTest(data=data):
                result = await self.change(**data)
                self.assertEqual(result["op"], "errorMsg")
                self.assertRegex(result["msg"], r"DJ_[A-Z_]+.*[a-f0-9]{32}")
        self.assertFalse(self.patches)
        self.assertEqual((await self.state())["mixer"]["speed"], 1)
        self.assertEqual((await self.state())["transition"]["duration"], 4)

    async def test_audio_controls_require_dj_rights(self):
        other = SimpleNamespace(id=4, name="Listener", display_avatar=SimpleNamespace(url="avatar"),
                                guild_permissions=SimpleNamespace(manage_guild=False))
        self.player.channel.members.append(other)
        for data in [
            {"type": "mixer", "speed": 1.15},
            {"type": "transition", "enabled": True, "duration": 1},
            {"type": "transitionNow"},
        ]:
            result = await updateFilter(self.player, other, data)
            self.assertEqual(result["op"], "errorMsg")
        self.assertFalse(self.patches)
        self.assertIs((await self.state())["transition"]["enabled"], False)

    async def test_manual_transition_plays_next_track_at_zero_then_restores_volume(self):
        _, second = await self.start_queue()
        await self.change(type="transition", enabled=False, duration=1)
        self.assertIsNone(await self.change(type="transitionNow"))
        self.assertTrue((await self.state())["transition"]["active"])
        await asyncio.wait_for(self.next_started.wait(), 2)
        async with asyncio.timeout(2):
            while (await self.state())["transition"]["active"]:
                await asyncio.sleep(0.01)
        self.assertIs(self.player.current, second)
        position = next(i for i, data in enumerate(self.patches) if data.get("encodedTrack", False) is None)
        self.assertEqual(self.patches[position - 1], {"volume": 0})
        self.assertEqual(self.patches[position + 1]["volume"], 0)
        self.assertEqual(self.fade_volumes()[-1], 80)
        self.assertEqual(self.player.volume, 80)
        self.assertNotIn("updateVolume", [msg.args[0]["op"] for msg in self.player._ipc_client.send.await_args_list])

    async def test_automatic_transition_waits_for_the_natural_end(self):
        _, second = await self.start_queue(position=59_550)
        await self.change(type="transition", enabled=True, duration=1)
        await self.wait_for_volume(0, 60)
        await self.end_track("finished")
        await asyncio.wait_for(self.next_started.wait(), 2)
        async with asyncio.timeout(2):
            while (await self.state())["transition"]["active"]:
                await asyncio.sleep(0.01)
        self.assertIs(self.player.current, second)
        self.assertFalse(any("encodedTrack" in data for data in self.patches))
        self.assertEqual(next(data["volume"] for data in self.patches if data.get("track", {}).get("encoded") == "encoded-second"), 0)
        self.assertEqual(self.fade_volumes()[-1], 80)

    async def test_seek_cancels_the_transition_and_restores_latest_user_volume(self):
        first, _ = await self.start_queue()
        await self.change(type="transition", enabled=False, duration=1)
        await self.change(type="transitionNow")
        await self.wait_for_volume(1, 64)
        await self.player.set_volume(123)
        await self.player.seek(14_000)
        await asyncio.sleep(0.6)
        self.assertFalse(self.next_started.is_set())
        self.assertIs(self.player.current, first)
        self.assertIs((await self.state())["transition"]["active"], False)
        self.assertEqual(self.player.volume, 123)
        self.assertEqual(self.fade_volumes()[-1], 123)

    async def test_stale_seek_is_ignored_when_the_next_track_is_shorter(self):
        await self.start_queue(with_next=False)
        previous = (await self.state())["playbackId"]
        await self.player.play(self.track("short", length=10_000))
        self.patches.clear()
        self.player._ipc_client.send.reset_mock()

        result = await updatePosition(self.player, self.member, {
            "position": 30_000, "playbackId": previous,
        })

        self.assertIsNone(result)
        self.assertEqual(self.patches, [])
        self.player._ipc_client.send.assert_not_awaited()

    async def test_seek_waiting_for_the_play_lock_cannot_seek_a_replay_of_the_same_track(self):
        track, _ = await self.start_queue(with_next=False)
        previous = (await self.state())["playbackId"]
        play_sent, play_ready = asyncio.Event(), asyncio.Event()

        async def hold_replay(method, query, data):
            if "track" in data:
                play_sent.set()
                await play_ready.wait()
            return await self.node_request(method, query, data)

        self.node.send.side_effect = hold_replay
        async with asyncio.timeout(2), asyncio.TaskGroup() as tasks:
            tasks.create_task(self.player.play(track))
            await play_sent.wait()
            seek = tasks.create_task(updatePosition(self.player, self.member, {
                "position": 25_000, "playbackId": previous,
            }))
            await asyncio.sleep(0)
            play_ready.set()

        self.assertIsNone(seek.result())
        self.assertNotEqual((await self.state())["playbackId"], previous)
        self.assertFalse(any(data == {"position": 25_000} for data in self.patches))
        self.player._ipc_client.send.assert_not_awaited()

    async def test_seek_applies_for_the_current_playback_or_a_legacy_request(self):
        await self.start_queue(with_next=False)
        current = (await self.state())["playbackId"]

        await updatePosition(self.player, self.member, {"position": 10_000, "playbackId": current})
        await updatePosition(self.player, self.member, {"position": 20_000})

        self.assertEqual(self.patches[-2:], [{"position": 10_000}, {"position": 20_000}])

    async def test_live_and_empty_queue_do_not_transition(self):
        await self.start_queue(live=True)
        for kind in ("live", "empty"):
            with self.subTest(kind=kind):
                if kind == "empty":
                    self.player.queue.clear()
                    await self.player.play(self.track("finite"))
                result = await self.change(type="transitionNow")
                self.assertIn("DJ_TRANSITION_UNAVAILABLE", result["msg"])
                self.assertIs((await self.state())["transition"]["active"], False)
        self.assertEqual(self.fade_volumes(), [])


    async def test_only_requested_user_receives_an_error_with_the_request_id(self):
        result = await self.change(type="mixer", speed=100, requestId="dj-ok-1")
        self.assertEqual((result["requestId"], result["userId"]), ("dj-ok-1", "1"))
        result = await self.change(type="mixer", speed=100, requestId="<script>")
        self.assertNotIn("requestId", result)
        other = SimpleNamespace(id=4, guild_permissions=SimpleNamespace(manage_guild=False))
        self.player.channel.members.append(other)
        result = await updateFilter(self.player, other, {"type": "mixer", "speed": 1.15, "requestId": "dj-other-1"})
        self.assertEqual((result["requestId"], result["userId"]), ("dj-other-1", "4"))
        self.assertIn("DJ_PERMISSION_DENIED", result["msg"])

    async def test_legacy_filter_payload_accepts_valid_options_but_rejects_tag_override(self):
        await self.change(type="add", tag="rotation", payload={"rotation": {"rotationHz": 0.4}})
        self.assertEqual(self.patches[-1]["filters"], {"rotation": {"rotationHz": 0.4}})
        result = await self.change(type="add", tag="rotation", payload={"rotation": {"tag": "nightcore"}})
        self.assertEqual(result["op"], "errorMsg")
        self.assertEqual((await self.state())["filters"][0]["tag"], "rotation")

    async def test_engine_rejection_preserves_the_previous_mixer(self):
        await self.change(type="mixer", speed=1.2)
        self.node.send.side_effect = NodeException("private engine response")
        result = await self.change(type="mixer", speed=0.8, requestId="dj-1")
        self.assertEqual(result["requestId"], "dj-1")
        self.assertIn("DJ_CONTROL_FAILED", result["msg"])
        self.assertNotIn("private", result["msg"])
        self.assertEqual((await self.state())["mixer"]["speed"], 1.2)

    async def test_failed_volume_change_does_not_skip_the_track(self):
        first, _ = await self.start_queue()

        async def reject_at_midpoint(method, query, data):
            if data.keys() == {"volume"} and data["volume"] < 80:
                self.patches.append(data)
                raise OSError("private decoder problem")
            return await self.node_request(method, query, data)

        self.node.send.side_effect = reject_at_midpoint
        await self.change(type="transition", enabled=False, duration=1)
        await self.change(type="transitionNow")
        async with asyncio.timeout(2):
            while (await self.state())["transition"]["active"]:
                await asyncio.sleep(0.01)
        self.assertEqual(self.fade_volumes()[-1], 80)
        self.assertIs(self.player.current, first)
        self.assertFalse(any("encodedTrack" in data for data in self.patches))
        issues = [msg.args[0]["msg"] for msg in self.player._ipc_client.send.await_args_list
                  if msg.args[0]["op"] == "errorMsg"]
        self.assertEqual(len(issues), 1)
        self.assertIn("DJ_TRANSITION_FAILED", issues[0])

    async def test_restore_retries_after_a_resumed_node_becomes_available(self):
        first, _ = await self.start_queue()
        await self.change(type="transition", enabled=False, duration=2)
        await self.change(type="transitionNow")
        await self.wait_for_volume(1, 64)
        self.node._available = False
        self.node.send.side_effect = NodeException("transport unavailable")
        async with asyncio.timeout(2):
            while (await self.state())["transition"]["active"]:
                await asyncio.sleep(0.01)
        self.node._available = True
        self.node.send.side_effect = self.node_request
        await self.player._update_state({"state": {"connected": True, "position": 8000, "ping": 25}})
        async with asyncio.timeout(2):
            while self.fade_volumes()[-1] != 80:
                await asyncio.sleep(0.01)
        self.assertIs(self.player.current, first)
        self.assertFalse(self.next_started.is_set())

    async def test_listeners_cannot_change_audio_with_discord_commands(self):
        from cogs.effect import Effect

        listener = SimpleNamespace(id=4, name="Listener", display_avatar=SimpleNamespace(url="avatar"),
                                   guild_permissions=SimpleNamespace(manage_guild=False))
        self.player.channel.members.append(listener)
        ctx = SimpleNamespace(guild=self.player.guild, author=listener)
        levels = [0.2] + [0] * 14
        await self.change(type="mixer", equalizer=levels, speed=1.2)
        original_patches = self.patches.copy()

        with patch("cogs.effect.send_localized_message", new_callable=AsyncMock):
            for command, args in (
                (Effect.cleareffect, ()), (Effect.speed, (1.5,)),
                (Effect.nightcore, ()), (Effect.vaporwave, ()),
            ):
                with self.subTest(command=command.name):
                    with self.assertRaises(VoicelinkException):
                        await command.callback(None, ctx, *args)

        self.assertEqual(self.patches, original_patches)
        self.assertEqual((await self.state())["mixer"], {"equalizer": levels, "speed": 1.2, "pitch": 1})

    async def test_discord_clear_effects_preserves_manual_mixer(self):
        from cogs.effect import Effect

        role = SimpleNamespace(id=20)
        dj = SimpleNamespace(id=4, name="Assigned DJ", display_avatar=SimpleNamespace(url="avatar"),
                             guild_permissions=SimpleNamespace(manage_guild=False), roles=[role])
        self.player.channel.members.append(dj)
        self.player.settings["dj"] = role.id
        ctx = SimpleNamespace(guild=self.player.guild, author=dj)
        levels = [0.2] + [0] * 14
        await self.change(type="mixer", equalizer=levels, speed=1.2, pitch=0.9)
        await self.change(type="add", tag="nightcore")
        await self.change(type="add", tag="rotation")

        with patch("cogs.effect.send_localized_message", new_callable=AsyncMock):
            await Effect.cleareffect.callback(None, ctx)

        state = await self.state()
        self.assertEqual(state["filters"], [])
        self.assertEqual(state["mixer"], {"equalizer": levels, "speed": 1.2, "pitch": 0.9})
        self.assertEqual(self.patches[-1]["filters"]["timescale"], {"speed": 1.2, "pitch": 0.9, "rate": 1})

    async def test_discord_controller_none_only_clears_effects(self):
        from voicelink.views.controller import Effects

        await self.change(type="mixer", speed=1.2)
        await self.change(type="add", tag="vaporwave")
        controller = SimpleNamespace(player=self.player, values=["None"], send=AsyncMock())
        interaction = SimpleNamespace(user=self.member, response=SimpleNamespace(defer=AsyncMock()))
        await Effects.callback(controller, interaction)

        state = await self.state()
        self.assertEqual(state["filters"], [])
        self.assertEqual(state["mixer"]["speed"], 1.2)

    async def test_manual_handoff_accepts_a_natural_end_racing_with_stop(self):
        _, second = await self.start_queue()

        async def natural_end_during_stop(method, query, data):
            if data.get("encodedTrack", False) is None:
                self.patches.append(data)
                self.pending.append(asyncio.create_task(self.end_track("finished", self.player._playback_id)))
                await asyncio.sleep(0)
                return {}
            return await self.node_request(method, query, data)

        self.node.send.side_effect = natural_end_during_stop
        await self.change(type="transition", enabled=False, duration=1)
        await self.change(type="transitionNow")
        await asyncio.wait_for(self.next_started.wait(), 2)
        async with asyncio.timeout(2):
            while (await self.state())["transition"]["active"]:
                await asyncio.sleep(0.01)

        self.assertIs(self.player.current, second)
        next_play = next(data for data in self.patches if data.get("track", {}).get("encoded") == "encoded-second")
        self.assertEqual(next_play["volume"], 0)
        self.assertEqual(self.fade_volumes()[-1], 80)

    async def test_old_request_cannot_skip_a_new_play_of_the_same_track(self):
        track, _ = await self.start_queue()
        old_id = self.player._playback_id
        await self.player.play(track)
        new_id = self.player._playback_id
        self.assertNotEqual(old_id, new_id)

        missing = await updateFilter(self.player, self.member, {"type": "transitionNow"})
        self.assertIn("DJ_TRANSITION_UNAVAILABLE", missing["msg"])
        stale = await self.change(type="transitionNow", playbackId=old_id, requestId="dj-old")
        self.assertIn("DJ_TRANSITION_UNAVAILABLE", stale["msg"])
        self.assertEqual(stale["requestId"], "dj-old")
        self.assertEqual(self.fade_volumes(), [])
        self.assertFalse((await self.state())["transition"]["active"])

        accepted = await self.change(type="transitionNow", playbackId=new_id, requestId="dj-new")
        self.assertIsNone(accepted)
        self.assertIs((await self.state())["transition"]["active"], True)
        self.assertEqual(self.player._ipc_client.send.await_args.args[0]["requestId"], "dj-new")

    async def test_playback_id_is_validated_when_the_request_obtains_the_lock(self):
        track, _ = await self.start_queue()
        previous = self.player._playback_id
        play_sent, play_ready = asyncio.Event(), asyncio.Event()

        async def hold_handoff(method, query, data):
            if "track" in data:
                play_sent.set()
                await play_ready.wait()
            return await self.node_request(method, query, data)

        self.node.send.side_effect = hold_handoff
        replacement = asyncio.create_task(self.player.play(track))
        async with asyncio.timeout(2):
            await play_sent.wait()
            old_request = asyncio.create_task(self.change(type="transitionNow", playbackId=previous))
            await asyncio.sleep(0)
            play_ready.set()
            await replacement
            rejected = await old_request
        self.assertIn("DJ_TRANSITION_UNAVAILABLE", rejected["msg"])
        self.assertEqual(self.fade_volumes(), [])
        self.assertFalse((await self.state())["transition"]["active"])

    async def test_init_and_track_update_publish_the_current_playback_id(self):
        self.player.bot.loop = asyncio.get_running_loop()
        self.addCleanup(self.player._cancel_inactive_cleanup_timer)
        self.assertIsNone((await self.state())["playbackId"])
        self.player.queue.put(self.track("first"))
        await self.player.do_next()
        current = self.player._playback_id
        self.assertEqual((await self.state())["playbackId"], current)
        self.assertEqual(self.player._ipc_client.send.await_args.args[0]["playbackId"], current)
        await self.end_track("finished")
        await asyncio.gather(*self.pending)
        idle_update = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(idle_update["op"], "trackUpdate")
        self.assertIsNone(idle_update["playbackId"])

    async def test_player_recovery_publishes_the_new_playback_id(self):
        track, _ = await self.start_queue()
        original = self.player._playback_id
        self.player._paused = True
        await self.player.play(track, start=12_000, restore_state=True)
        recovered = self.player._playback_id
        self.assertNotEqual(original, recovered)
        notice = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(notice["op"], "trackUpdate")
        self.assertEqual(notice["playbackId"], recovered)
        self.assertEqual(notice["trackId"], track.track_id)
        self.assertEqual(notice["currentPosition"], 12_000)
        self.assertTrue(notice["isPaused"])
