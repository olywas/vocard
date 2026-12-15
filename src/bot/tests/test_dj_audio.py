import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from voicelink import NodePool, Player, Timescale, Track
from voicelink.exceptions import NodeException, VoicelinkException
from voicelink.ipc.methods import initPlayer, updateFilter, updatePosition
from voicelink.dj_transition import DjTransition
from voicelink.mongodb import MongoDBHandler


class DjAudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.save_settings = self.enterContext(patch.object(MongoDBHandler, "update_settings", return_value=True))
        self.patches = []
        self.pending = []
        self.next_started = asyncio.Event()
        self.node = SimpleNamespace(
            _session_id="fake", _scratch_enabled=True, _logger=logging.getLogger(__name__), _available=True,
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

    async def confirm_filters(self, method, query, data):
        await self.node_request(method, query, data)
        return {
            "filters": data.get("filters", {}), "state": {"position": 12_000},
            "track": {"userData": {"playbackId": self.player._playback_id},
                      "info": {"isSeekable": True, "isStream": False, "length": 60_000}},
        }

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

    async def test_auto_transition_survives_a_new_player_and_explicit_disable(self):
        persisted = {}
        async def save(guild_id, updates):
            self.assertEqual(guild_id, self.player.guild.id)
            self.assertFalse(self.player._play_lock.locked())
            persisted.update(updates["$set"])
            return True

        self.save_settings.side_effect = save
        for enabled in (True, False):
            self.assertIsNone(await self.change(type="transition", enabled=enabled, duration=9.57))
            fresh = DjTransition(SimpleNamespace(settings=persisted.copy()))
            self.assertEqual((fresh.enabled, fresh.duration, fresh.phase), (enabled, 9.57, None))
            self.assertEqual(self.player.settings["dj_transition"], persisted["dj_transition"])
            self.assertIsNone(await self.change(type="transition", enabled=enabled, duration=9.57))
        self.assertEqual(self.save_settings.await_count, 2)

    async def test_transition_write_failure_never_confirms_or_arms_a_fade(self):
        self.save_settings.side_effect = ConnectionError("private connection details")
        result = await self.change(type="transition", enabled=True, duration=3)
        self.assertIn("DJ_TRANSITION_SAVE_FAILED", result["msg"])
        self.assertNotIn("private", result["msg"])
        self.assertFalse(self.player._dj_transition.enabled)
        self.assertNotIn("dj_transition", self.player.settings)

    async def test_transition_settings_are_validated_as_a_pair(self):
        for value in (None, [], {"enabled": "true", "duration": 8}, {"enabled": True, "duration": True},
                      *({"enabled": True, "duration": d} for d in (0, 0.99, 12.01, float("nan"), 4.126))):
            effect = DjTransition(SimpleNamespace(settings={"dj_transition": value}))
            self.assertEqual((effect.enabled, effect.duration), (False, 4))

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

    async def test_mixer_independent_ramps_keep_remaining_time_and_avoid_repeated_seeks(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()
        with patch("voicelink.player.monotonic", create=True, return_value=100) as clock:
            self.assertIsNone(await self.change(type="mixer", speed=1.2, speedFadeMs=1_000))
            self.assertEqual(self.patches[-1], {"position": 12_000})
            clock.return_value = 100.25
            self.assertIsNone(await self.change(type="mixer", pitch=1.4, pitchFadeMs=2_000))
            ramp = self.patches[-1]["filters"]["pluginFilters"]["vocardFx"]
            self.assertEqual(ramp["speedDurationMs"], 750)
            self.assertEqual(ramp["pitchDurationMs"], 2_000)
            self.assertAlmostEqual(ramp["from"]["timescale"]["speed"], 1.03125)
            self.assertEqual(ramp["to"]["timescale"], {"speed": 1.2, "pitch": 1.4, "rate": 1})
            clock.return_value = 100.5
            self.assertIsNone(await self.change(type="mixer", speed=1, speedFadeMs=0))
            ramp = self.patches[-1]["filters"]["pluginFilters"]["vocardFx"]
            self.assertEqual(ramp["speedDurationMs"], 0)
            self.assertEqual(ramp["pitchDurationMs"], 1_750)
            self.assertEqual(ramp["to"]["timescale"]["speed"], 1)
        self.assertEqual(sum("position" in request for request in self.patches), 1)

    async def test_mixer_rejects_bad_or_orphaned_fade_durations(self):
        for values in ({"speed": 1.1, "speedFadeMs": n} for n in (-1, 5_001, True, 10.1, "500")):
            with self.assertLogs(level="WARNING"):
                result = await self.change(type="mixer", **values)
            self.assertIn("DJ_MIXER_INVALID", result["msg"])
        with self.assertLogs(level="WARNING"):
            result = await self.change(type="mixer", pitch=0.8, speedFadeMs=500)
        self.assertIn("DJ_MIXER_INVALID", result["msg"])
        self.assertEqual(self.patches, [])

    async def test_effect_timing_does_not_replace_independent_mixer_ramps(self):
        await self.start_queue(live=True, with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()
        with patch("voicelink.player.monotonic", create=True, return_value=100) as clock:
            await self.change(type="mixer", speed=1.2, speedFadeMs=1_000, pitch=1.4, pitchFadeMs=2_000)
            clock.return_value = 100.25
            await self.change(type="add", tag="rotation", fadeMs=500)
            ramp = self.patches[-1]["filters"]["pluginFilters"]["vocardFx"]
            self.assertEqual(ramp["durationMs"], 500)
            self.assertEqual(ramp["speedDurationMs"], 750)
            self.assertEqual(ramp["pitchDurationMs"], 1_750)
            self.assertEqual(ramp["to"]["rotation"], {"rotationHz": 5})
            clock.return_value = 100.5
            await self.change(type="resetEffects", fadeMs=0)
            ramp = self.patches[-1]["filters"]["pluginFilters"]["vocardFx"]
            self.assertEqual(ramp["durationMs"], 0)
            self.assertEqual(ramp["speedDurationMs"], 500)
            self.assertEqual(ramp["pitchDurationMs"], 1_500)
            self.assertNotIn("rotation", ramp["to"])
        self.assertEqual(sum("position" in request for request in self.patches), 0)

    async def test_effect_edits_while_paused_set_final_values_without_scheduling_a_fade(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        await self.player.set_pause(True, self.member)
        self.patches.clear()
        await self.change(type="add", tag="vaporwave", fadeMs=3_000)
        await self.change(type="remove", tag="vaporwave", fadeMs=3_000)
        preset = {"timescale": {"speed": 0.8, "pitch": 0.8, "rate": 1}}
        self.assertEqual([patch["filters"] for patch in self.patches if "filters" in patch], [
            {"pluginFilters": {"vocardFx": {"durationMs": 1, "from": preset, "to": preset}}}, {},
        ])
        self.assertIsNone(self.player._active_effect_fade)
        self.assertTrue(self.player.is_paused)

    async def test_karaoke_fade_preserves_the_filter_band_and_mono_settings(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        for expected in [dict(level=1, monoLevel=1, filterBand=220, filterWidth=100),
                         dict(level=1, monoLevel=0.75, filterBand=180, filterWidth=80)]:
            custom = {} if expected["monoLevel"] == 1 else {"payload": {"karaoke": expected}}
            self.patches.clear()
            self.assertIsNone(await self.change(type="add", tag="karaoke", fadeMs=500, **custom))
            self.assertEqual(self.patches[0]["filters"]["pluginFilters"]["vocardFx"]["to"]["karaoke"], expected)

    async def test_effect_fade_preserves_eq_and_refreshes_once_at_confirmed_position(self):
        levels = [0.2] + [0] * 14
        await self.change(type="mixer", equalizer=levels)
        await self.change(type="add", tag="rotation")
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()

        result = await self.change(type="add", tag="lowpass", fadeMs=3_000, requestId="fade-low")

        self.assertIsNone(result)
        self.assertEqual(self.patches, [{"filters": {
            "equalizer": [{"band": i, "gain": gain} for i, gain in enumerate(levels)],
            "pluginFilters": {"vocardFx": {"durationMs": 3_000,
                "from": {"rotation": {"rotationHz": 5}},
                "to": {"rotation": {"rotationHz": 5}, "lowPass": {"smoothing": 20}}}},
        }}, {"position": 12_000}])
        state = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(state["requestId"], "fade-low")
        self.assertEqual([effect["tag"] for effect in state["filters"]], ["rotation", "lowpass"])

    async def test_effect_fade_switches_presets_and_resets_to_manual_values(self):
        await self.change(type="mixer", speed=1.1, pitch=0.9)
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        nightcore = {"timescale": {"speed": 1.25, "pitch": 1.3, "rate": 1}}
        vaporwave = {"timescale": {"speed": 0.8, "pitch": 0.8, "rate": 1}}
        manual = {"timescale": {"speed": 1.1, "pitch": 0.9, "rate": 1}}

        for index, (action, start, end) in enumerate([
            ({"type": "add", "tag": "nightcore"}, manual, nightcore),
            ({"type": "add", "tag": "vaporwave"}, nightcore, vaporwave),
            ({"type": "resetEffects"}, vaporwave, manual),
        ]):
            with self.subTest(action=action), patch("voicelink.player.monotonic", create=True, return_value=100 + index):
                self.patches.clear()
                self.assertIsNone(await self.change(**action, fadeMs=900))
                self.assertEqual(self.patches, [{"filters": {"pluginFilters": {"vocardFx": {
                    "durationMs": 900, "from": start, "to": end,
                }}}}, {"position": 12_000}])
                self.assertEqual(self.player._tempo, end["timescale"]["speed"])
        self.assertEqual((await self.state())["filters"], [])

    async def test_panel_timescale_presets_replace_each_other_and_restore_manual_values(self):
        await self.change(type="mixer", speed=1.1, pitch=0.9)
        await self.change(type="add", tag="rotation")
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters

        for tag, speed in (("nightcore", 1.25), ("vaporwave", 0.8), ("nightcore", 1.25)):
            with self.subTest(tag=tag):
                self.assertIsNone(await self.change(type="add", tag=tag, fadeMs=900))
                state = self.player._ipc_client.send.await_args.args[0]
                self.assertEqual([effect["tag"] for effect in state["filters"]], ["rotation", tag])
                self.assertEqual(state["mixer"]["speed"], speed)

        self.assertIsNone(await self.change(type="remove", tag="nightcore", fadeMs=900))
        state = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual([effect["tag"] for effect in state["filters"]], ["rotation"])
        self.assertEqual((state["mixer"]["speed"], state["mixer"]["pitch"]), (1.1, 0.9))
        self.assertEqual(self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]["to"], {
            "timescale": {"speed": 1.1, "pitch": 0.9, "rate": 1}, "rotation": {"rotationHz": 5},
        })

    async def test_panel_rotation_presets_replace_each_other(self):
        await self.change(type="add", tag="rotation")
        await self.change(type="add", tag="8d")
        self.assertEqual([effect["tag"] for effect in (await self.state())["filters"]], ["8d"])
        self.assertEqual(self.patches[-1]["filters"], {"rotation": {"rotationHz": 0.2}})
        await self.change(type="add", tag="rotation")
        self.assertEqual([effect["tag"] for effect in (await self.state())["filters"]], ["rotation"])
        self.assertEqual(self.patches[-1]["filters"], {"rotation": {"rotationHz": 5}})
        await self.change(type="remove", tag="rotation")
        self.assertEqual((await self.state())["filters"], [])
        self.assertEqual(self.patches[-1]["filters"], {})

    async def test_panel_distortion_preset_is_used_with_fade_ms_and_no_manual_settings(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        defaults = {"sinOffset": 0, "sinScale": 1, "cosOffset": 0, "cosScale": 1,
                    "tanOffset": 0, "tanScale": 1, "offset": 0, "scale": 1}
        preset = {**defaults, "sinScale": 0.99, "cosScale": 0, "tanOffset": 1, "tanScale": 0}

        self.assertIsNone(await self.change(type="add", tag="distortion", fadeMs=900))
        self.assertEqual(self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]["to"], {"distortion": preset})
        for fields, expected in (
            ({"fadeMs": 0}, preset),
            ({"fadeMs": 0, "payload": {"distortion": {"sinScale": 0.95}}}, {**defaults, "sinScale": 0.95}),
            ({}, defaults),
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(await self.change(type="add", tag="distortion", **fields))
                settings = {"distortion": expected}
                if "fadeMs" in fields:
                    self.assertEqual(self.patches[-2]["filters"],
                                     {"pluginFilters": {"vocardFx": {"durationMs": 1, "from": settings, "to": settings}}})
                else:
                    self.assertEqual(self.patches[-2]["filters"], settings)

    async def test_timescale_fade_starts_from_the_current_values_when_reversed(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters

        with patch("voicelink.player.monotonic", create=True, return_value=100) as clock:
            await self.change(type="add", tag="vaporwave", fadeMs=1_000)
            clock.return_value = 100.25
            self.assertIsNone(await self.change(type="remove", tag="vaporwave", fadeMs=1_000))

        fade = self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]
        self.assertEqual(fade, {
            "durationMs": 1_000, "from": {"timescale": {"speed": 0.96875, "pitch": 0.96875, "rate": 1}}, "to": {},
        })

    async def test_eq_edit_keeps_the_remaining_timescale_fade_and_explicit_zero_ends_it(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters

        with patch("voicelink.player.monotonic", create=True, return_value=100) as clock:
            await self.change(type="add", tag="nightcore", fadeMs=1_000)
            clock.return_value = 100.25
            levels = [0.2] + [0] * 14
            self.assertIsNone(await self.change(type="mixer", equalizer=levels))
            updated = self.patches[-2]["filters"]
            clock.return_value = 100.5
            self.assertIsNone(await self.change(type="add", tag="vaporwave", fadeMs=0))

        equalizer = [{"band": i, "gain": gain} for i, gain in enumerate(levels)]
        self.assertEqual(updated["equalizer"], equalizer)
        self.assertEqual(updated["pluginFilters"]["vocardFx"], {
            "durationMs": 750, "from": {"timescale": {"speed": 1.0390625, "pitch": 1.046875, "rate": 1}},
            "to": {"timescale": {"speed": 1.25, "pitch": 1.3, "rate": 1}},
        })
        preset = {"timescale": {"speed": 0.8, "pitch": 0.8, "rate": 1}}
        self.assertEqual(self.patches[-2]["filters"], {
            "equalizer": equalizer,
            "pluginFilters": {"vocardFx": {"durationMs": 1, "from": preset, "to": preset}},
        })

    async def test_timescale_ramp_from_previous_play_is_not_used_for_new_track(self):
        track, _ = await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters

        with patch("voicelink.player.monotonic", create=True, return_value=100) as clock:
            await self.change(type="add", tag="vaporwave", fadeMs=1_000)
            clock.return_value = 100.25
            await self.player.play(track)
            self.assertIsNone(await self.change(type="add", tag="nightcore", fadeMs=800))

        fade = self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]
        self.assertEqual(fade["from"], {"timescale": {"speed": 0.8, "pitch": 0.8, "rate": 1}})

    async def test_effect_fade_uses_native_filters_for_plugin_incompatible_values(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        tremolo = {"frequency": 0, "depth": 0.5}
        vaporwave = {"speed": 0.8, "pitch": 0.8, "rate": 1}
        tiny_timescale = {"speed": 0.01, "pitch": 1, "rate": 1}

        self.assertIsNone(await self.change(type="add", tag="tremolo", fadeMs=900,
                                           payload={"tremolo": {"frequency": 0}}))
        self.assertEqual(self.patches[-2]["filters"], {"tremolo": tremolo})
        self.assertIsNone(await self.change(type="add", tag="vaporwave", fadeMs=900))
        self.assertEqual(self.patches[-2]["filters"], {"tremolo": tremolo, "timescale": vaporwave})
        self.assertIsNone(await self.change(type="resetEffects", fadeMs=900))
        self.assertEqual(self.patches[-2]["filters"], {})
        await self.player.add_filter(Timescale(speed=0.01))
        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=900))
        self.assertEqual(self.patches[-2]["filters"], {"timescale": tiny_timescale, "rotation": {"rotationHz": 5}})

    async def test_effect_fade_removal_carries_the_target_filters_to_the_next_play_once(self):
        await self.change(type="add", tag="tremolo")
        await self.change(type="add", tag="rotation")
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()
        tremolo = {"tremolo": {"frequency": 2.0, "depth": 0.5}}

        self.assertIsNone(await self.change(type="remove", tag="rotation", fadeMs=700))
        self.assertEqual(self.patches, [{"filters": {"pluginFilters": {"vocardFx": {
            "durationMs": 700, "from": {**tremolo, "rotation": {"rotationHz": 5}}, "to": tremolo,
        }}}}, {"position": 12_000}])
        await self.player.play(self.track("replacement"))
        self.assertEqual(self.patches[-1]["filters"], tremolo)
        await self.player.play(self.track("fresh"))
        self.assertNotIn("filters", self.patches[-1])

    async def test_effect_fade_falls_back_when_the_node_omits_the_plugin_filter(self):
        await self.start_queue(with_next=False)

        async def unconfigured_node(method, query, data):
            result = await self.confirm_filters(method, query, data)
            result["filters"] = {key: value for key, value in result["filters"].items()
                                 if key != "pluginFilters"}
            return result

        self.node.send.side_effect = unconfigured_node
        self.patches.clear()
        with self.assertLogs(__name__, logging.WARNING) as logs:
            self.assertIsNone(await self.change(type="add", tag="vaporwave", fadeMs=900))

        target = {"timescale": {"speed": 0.8, "pitch": 0.8, "rate": 1}}
        self.assertEqual(self.patches, [
            {"filters": {"pluginFilters": {"vocardFx": {"durationMs": 900, "from": {}, "to": target}}}},
            {"filters": target},
            {"position": 12_000},
        ])
        self.assertRegex(logs.output[0], r"AUDIO_EFFECT_FADE_UNAVAILABLE id=[a-f0-9]{32} version=\S+")
        self.assertEqual((await self.state())["mixer"]["speed"], 0.8)
        await self.player.play(self.track("next-with-native-filters"))
        self.assertNotIn("filters", self.patches[-1])

    async def test_effect_fade_never_seeks_a_live_track(self):
        await self.start_queue(live=True, with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=1_000))
        self.assertEqual(self.patches, [{"filters": {"pluginFilters": {"vocardFx": {
            "durationMs": 1_000, "from": {}, "to": {"rotation": {"rotationHz": 5}},
        }}}}])

    async def test_effect_fade_does_not_interrupt_an_unchanged_effect(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        await self.change(type="add", tag="rotation", fadeMs=1_000)
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=1_000))
        self.assertEqual(self.patches, [])

    async def test_repeated_immediate_effect_keeps_the_playhead_and_confirms_the_panel_request(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        await self.change(type="add", tag="rotation", fadeMs=0)
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=0, requestId="same-effect"))
        self.assertEqual(self.patches, [])
        reply = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual(reply["requestId"], "same-effect")
        self.assertEqual([effect["tag"] for effect in reply["filters"]], ["rotation"])

    async def test_repeated_effect_clear_does_not_refresh_buffered_audio(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        await self.change(type="add", tag="rotation", fadeMs=0)
        await self.change(type="resetEffects", fadeMs=0)
        self.patches.clear()

        self.assertIsNone(await self.change(type="resetEffects", fadeMs=0))
        self.assertEqual(self.patches, [])
        self.assertEqual((await self.state())["filters"], [])

    async def test_repeated_equalizer_setting_does_not_refresh_buffered_audio(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        bands = [0.2] + [0] * 14
        await self.change(type="mixer", equalizer=bands)
        self.patches.clear()

        self.assertIsNone(await self.change(type="mixer", equalizer=bands))
        self.assertEqual(self.patches, [])
        self.assertEqual((await self.state())["mixer"]["equalizer"], bands)

    async def test_live_dsp_changes_effects_and_tuning_without_automatic_seeks(self):
        await self.start_queue(with_next=False)
        self.node._live_dsp_enabled = True
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=1_000))
        self.assertIsNone(await self.change(type="mixer", speed=1.2, speedFadeMs=1_000))
        self.assertIsNone(await self.change(type="resetEffects", fadeMs=0))
        self.assertEqual([set(payload) for payload in self.patches], [{"filters"}] * 3)
        self.assertEqual((await self.state())["mixer"]["speed"], 1.2)

        await self.player.seek(24_000, self.member)
        self.assertEqual(self.patches[-1], {"position": 24_000})

    async def test_non_boolean_live_dsp_capability_keeps_legacy_filter_refresh(self):
        await self.start_queue(with_next=False)
        self.node._live_dsp_enabled = "true"
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=0))
        self.assertEqual(self.patches[-1], {"position": 12_000})

    async def test_filter_confirmation_is_invalidated_by_a_lost_response_or_new_session(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        await self.change(type="add", tag="rotation", fadeMs=0)

        self.node.send.side_effect = TimeoutError("REST response lost")
        with self.assertLogs(level="WARNING"):
            reply = await self.change(type="resetEffects", fadeMs=0)
        self.assertEqual(reply["op"], "errorMsg")
        self.node.send.side_effect = self.confirm_filters
        self.patches.clear()

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=0))
        self.assertEqual(self.patches[-1], {"position": 12_000})
        self.patches.clear()
        self.node._session_id = "replacement-session"

        self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=0))
        self.assertEqual(self.patches[-1], {"position": 12_000})

    async def test_effect_fade_is_steady_while_idle_and_removal_at_zero_is_immediate(self):
        self.node.send.side_effect = self.confirm_filters
        self.assertIsNone(await self.change(type="add", tag="lowpass", fadeMs=800))
        preset = {"lowPass": {"smoothing": 20}}
        self.assertEqual(self.patches[-1], {"filters": {
            "pluginFilters": {"vocardFx": {"durationMs": 1, "from": preset, "to": preset}},
        }})
        await self.start_queue(with_next=False)
        self.patches.clear()

        self.assertIsNone(await self.change(type="remove", tag="lowpass", fadeMs=0))
        self.assertEqual(self.patches, [{"filters": {}}, {"position": 12_000}])

    async def test_effect_fade_rejects_invalid_durations_before_changing_audio(self):
        for action in ({"type": "add", "tag": "rotation"},
                       {"type": "remove", "tag": "rotation"}, {"type": "resetEffects"}):
            for value in (True, None, "650", 0.5, -1, 5_001):
                with self.subTest(action=action, value=value):
                    with self.assertLogs("vocard.ipc_client", logging.WARNING) as logs:
                        response = await self.change(**action, fadeMs=value, requestId="bad-fade")
                    self.assertIn("DJ_CONTROL_FAILED", response["msg"])
                    self.assertEqual(response["requestId"], "bad-fade")
                    self.assertIn("reason=effect_fade_invalid", logs.output[0])
        self.assertEqual(self.patches, [])

    async def test_reset_uses_the_mix_audible_during_overlapping_fixed_effect_changes(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        low_pass = {"lowPass": {"smoothing": 20}}
        rotation = {"rotation": {"rotationHz": 5}}

        with patch("voicelink.player.monotonic", return_value=100) as clock:
            await self.change(type="add", tag="lowpass", fadeMs=1_000)
            clock.return_value = 100.5
            await self.change(type="add", tag="rotation", fadeMs=1_000)
            clock.return_value = 101
            self.assertIsNone(await self.change(type="resetEffects", fadeMs=1_000))

        fade = self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]
        self.assertEqual(fade.get("fromMix"), [
            {"effects": {}, "weight": 0.25},
            {"effects": low_pass, "weight": 0.25},
            {"effects": {**low_pass, **rotation}, "weight": 0.5},
        ])
        self.assertEqual(fade["to"], {})
        self.assertEqual((await self.state())["filters"], [])

    async def test_effect_fade_accepts_all_panel_durations(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        for duration in (500, 1000, 1500, 2000, 3000, 4000, 5000):
            with self.subTest(duration=duration):
                self.assertIsNone(await self.change(type="add", tag="lowpass", fadeMs=duration))
                self.assertEqual(self.patches[-2]["filters"]["pluginFilters"]["vocardFx"]["durationMs"], duration)
                self.assertIsNone(await self.change(type="remove", tag="lowpass", fadeMs=0))

    async def test_immediate_panel_effect_uses_one_steady_dsp_chain_for_a_later_fade(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        preset = {"tremolo": {"frequency": 0.5, "depth": 1}}
        self.assertIsNone(await self.change(type="add", tag="tremolo", payload=preset, fadeMs=0))
        immediate = self.patches[-2]["filters"].get("pluginFilters", {}).get("vocardFx")
        self.assertEqual(immediate, {"durationMs": 1, "from": preset, "to": preset})
        self.assertIsNone(self.player._active_effect_fade)

        self.assertIsNone(await self.change(type="remove", tag="tremolo", fadeMs=1_000))
        self.assertEqual(self.patches[-2]["filters"]["pluginFilters"]["vocardFx"],
                         {"durationMs": 1_000, "from": preset, "to": {}})

    async def test_next_track_starts_a_panel_preset_at_its_steady_target(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.assertIsNone(await self.change(type="add", tag="tremolo", fadeMs=1_000))
        preset = {"tremolo": {"frequency": 2, "depth": 0.5}}

        await self.player.play(self.track("replacement"))
        patch = self.patches[-1]
        self.assertIn("track", patch)
        steady = patch["filters"].get("pluginFilters", {}).get("vocardFx")
        self.assertEqual(steady, {"durationMs": 1, "from": preset, "to": preset})
        self.assertIsNone(self.player._active_effect_fade)
        await self.player.play(self.track("fresh"))
        self.assertNotIn("filters", self.patches[-1])

    async def test_steady_effect_falls_back_to_native_without_restarting_the_track(self):
        await self.start_queue(with_next=False)
        self.node.send.side_effect = self.confirm_filters
        self.assertIsNone(await self.change(type="add", tag="tremolo", fadeMs=1_000))

        async def unconfigured_node(method, query, data):
            result = await self.confirm_filters(method, query, data)
            result["filters"] = {key: value for key, value in result["filters"].items()
                                 if key != "pluginFilters"}
            return result

        self.node.send.side_effect = unconfigured_node
        self.patches.clear()
        with self.assertLogs(__name__, logging.WARNING):
            await self.player.play(self.track("replacement"))
        preset = {"tremolo": {"frequency": 2, "depth": 0.5}}
        self.assertEqual(len(self.patches), 2)
        self.assertIn("track", self.patches[0])
        self.assertEqual(self.patches[1], {"filters": preset})

        self.patches.clear()
        with self.assertLogs(__name__, logging.WARNING):
            self.assertIsNone(await self.change(type="add", tag="rotation", fadeMs=0))
        combined = {**preset, "rotation": {"rotationHz": 5}}
        self.assertEqual(self.patches, [
            {"filters": {"pluginFilters": {"vocardFx": {"durationMs": 1, "from": combined, "to": combined}}}},
            {"filters": combined},
            {"position": 12_000},
        ])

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

    async def test_panel_knows_new_playback_before_updating_discord_controller(self):
        await self.start_queue()
        sent_at_controller = []

        async def controller(*_):
            sent_at_controller.extend(message.args[0]["playbackId"] for message in
                                      self.player._ipc_client.send.await_args_list
                                      if message.args[0]["op"] == "trackUpdate")

        with patch.object(Player, "invoke_controller", controller):
            await self.end_track("finished")
            await asyncio.gather(*self.pending)
        self.assertIn(self.player._playback_id, sent_at_controller)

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

    async def test_repeated_volume_does_not_rebuild_buffered_audio(self):
        await self.start_queue(with_next=False)
        self.patches.clear()

        self.assertEqual(await self.player.set_volume(80, self.member), 80)
        self.assertEqual(await self.player.set_volume(73, self.member), 73)
        self.assertEqual(await self.player.set_volume(73, self.member), 73)
        self.assertEqual(self.patches, [{"volume": 73}])
        reply = self.player._ipc_client.send.await_args.args[0]
        self.assertEqual((reply["op"], reply["volume"]), ("updateVolume", 73))

    async def test_volume_is_sent_again_after_a_lost_response_or_new_session(self):
        await self.start_queue(with_next=False)

        self.node.send.side_effect = TimeoutError("REST response lost")
        with self.assertRaises(TimeoutError):
            await self.player.set_volume(60)
        self.node.send.side_effect = self.node_request
        self.patches.clear()

        self.assertEqual(await self.player.set_volume(80), 80)
        self.node._session_id = "replacement-session"
        self.assertEqual(await self.player.set_volume(80), 80)
        self.assertEqual(self.patches, [{"volume": 80}, {"volume": 80}])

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

    async def test_vinyl_sends_bounded_rates_and_release_without_seeking_or_changing_master_volume(self):
        from voicelink.ipc.methods import updateScratch
        await self.start_queue()
        token = self.player._playback_id
        for rate, release in [(-1.25, False), (0, True)]:
            data = {"playbackId": token, "rate": rate, "release": release, "untrusted": "skip"}
            self.assertIsNone(await updateScratch(self.player, self.member, data))
            sent = self.node.send.await_args.kwargs
            self.assertEqual(sent["query"], "vocard/sessions/fake/players/2/scratch")
            self.assertEqual(sent["method"].value, "post")
            self.assertEqual(sent["data"], {"playbackId": token, "rate": rate, "release": release})
        self.assertTrue((await self.state())["vinyl"])
        self.assertEqual(self.player.volume, 80)

    async def test_vinyl_rejects_non_dj_stale_malformed_or_live_controls(self):
        from voicelink.ipc.methods import updateScratch
        track, _ = await self.start_queue()
        valid = {"playbackId": self.player._playback_id, "rate": 1, "release": False}
        before = self.node.send.await_count
        with patch.object(Player, "is_privileged", return_value=False):
            self.assertIn("DJ_PERMISSION_DENIED", (await updateScratch(self.player, self.member, valid))["msg"])
        for invalid in [{"playbackId": "stale"}, {"rate": True}, {"rate": float("nan")},
                        {"rate": -3.1}, {"rate": "1"}, {"release": 1}]:
            self.assertIn("DJ_SCRATCH", (await updateScratch(self.player, self.member, {**valid, **invalid}))["msg"])
        self.assertEqual(self.node.send.await_count, before)
        await self.player.play(self.track("live", live=True))
        before = self.node.send.await_count
        result = await updateScratch(self.player, self.member, {**valid, "playbackId": self.player._playback_id})
        self.assertIn("DJ_SCRATCH", result["msg"])
        self.assertEqual(self.node.send.await_count, before)

    def test_vinyl_budget_is_separate_and_recovers(self):
        from voicelink.ipc.methods import _take_scratch_tick, SCRATCH_COUNTER
        with patch.dict(SCRATCH_COUNTER, clear=True):
            self.assertTrue(all(_take_scratch_tick(1, i / 25) for i in range(250)))
            self.assertTrue(all(_take_scratch_tick(2, 10) for _ in range(6)))
            self.assertFalse(_take_scratch_tick(2, 10))
            self.assertTrue(_take_scratch_tick(1, 10))
            self.assertTrue(_take_scratch_tick(2, 11))
            self.assertNotIn(1, SCRATCH_COUNTER)

    async def test_vinyl_unavailable_without_node_support(self):
        from voicelink.ipc.methods import updateScratch
        await self.start_queue()
        self.node._scratch_enabled = False
        self.assertFalse((await self.state())["vinyl"])
        before = self.node.send.await_count
        error = await updateScratch(self.player, self.member,
                                    {"playbackId": self.player._playback_id, "rate": 1, "release": False})
        self.assertIn("DJ_SCRATCH_UNAVAILABLE", error["msg"])
        self.assertEqual(self.node.send.await_count, before)

    async def test_vinyl_error_matches_the_sanitised_report(self):
        import json
        import audio_report
        from voicelink.ipc.methods import updateScratch
        await self.start_queue()
        self.node.send.side_effect = NodeException("private URL", status=429)
        with self.assertLogs("vocard.ipc_client", level="WARNING") as logs:
            error = await updateScratch(self.player, self.member,
                                        {"playbackId": self.player._playback_id, "rate": 1, "release": False})
        line = audio_report._event_line(logs.records[0])
        event = json.loads(line)
        self.assertEqual(event["op"], "updateScratch")
        self.assertEqual(event["event"], "DJ_SCRATCH_BUSY")
        self.assertEqual(event["reason"], "scratch_busy")
        self.assertEqual(event["stage"], "audio")
        self.assertIn(event["id"], error["msg"])
        self.assertNotIn(b"private", line)
        self.node.send.side_effect = self.node_request

    async def test_vinyl_renderer_failure_recovers_the_engine_reference(self):
        from voicelink.ipc.methods import updateScratch
        await self.start_queue()
        ref = "34754afe53bb4227b667e79f07c27fd3"
        self.node.send.side_effect = NodeException("failed", status=503, reference=ref)
        error = await updateScratch(self.player, self.member,
                                    {"playbackId": self.player._playback_id, "rate": -1, "release": False})
        self.assertIn("DJ_SCRATCH_RENDER_FAILED", error["msg"])
        self.assertIn(ref, error["msg"])
        self.node.send.side_effect = self.node_request
