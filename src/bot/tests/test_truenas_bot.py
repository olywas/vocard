import os
import asyncio
import runpy
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import discord
import aiohttp
from discord.ext import commands

os.environ["VOCARD_GUILD_ID"] = "123456789012345678"
os.environ.setdefault("CLIENT_ID", "123456789012345679")

import main
import update
import voicelink.audio_sources
import voicelink.mongodb
from cogs.listeners import Listeners
from cogs.settings import Settings
from voicelink import Config, IPCClient, MongoDBHandler, Node, Player, Track, VoicelinkException
from voicelink.enums import RequestMethod, SearchType
from voicelink.ipc.methods import addTracks, process_methods, updateVolume
from voicelink.placeholders import PlayerPlaceholder
from voicelink.transformer import encode

GUILD_ID = 123456789012345678
MEMBER_ID = 123456789012345680
RADIO_URL = "https://radio.example/fip.mp3"


class StartupTests(unittest.IsolatedAsyncioTestCase):
    def test_music_domain_uses_offline_database(self):
        from voicelink.utils import extract_domain
        with patch("requests.Session.get", side_effect=AssertionError("expected local suffix data")):
            self.assertEqual(extract_domain("https://music.youtube.com/").domain, "youtube")
            self.assertEqual(extract_domain("https://radio.example.co.uk/").domain, "example")

    def test_requires_a_discord_guild_id(self):
        for value in ("", "word", "0", str(1 << 64)):
            with self.subTest(value=value), patch.dict(os.environ, {"VOCARD_GUILD_ID": value}):
                with self.assertRaisesRegex(ValueError, "VOCARD_GUILD_ID"):
                    Config({"client_id": 1})

    def test_ipc_identifies_the_running_release_before_sync(self):
        bot = SimpleNamespace(user=SimpleNamespace(id=1))
        client = IPCClient(bot, host="localhost", port=8000, password="unused")
        self.assertEqual(client._headers["Client-Version"], update.__version__)

    def test_environment_supplies_the_audio_and_ipc_passwords(self):
        previous_config = Config._instance
        self.addCleanup(setattr, Config, "_instance", previous_config)
        with patch.dict(os.environ, {"VOCARD_AUDIO": "node-from-env", "VOCARD_IPC": "ipc-from-env"}):
            config = Config({"client_id": 1, "nodes": {"DEFAULT": {"password": ""}}, "ipc_client": {"password": ""}})
        self.assertEqual(config.nodes["DEFAULT"]["password"], "node-from-env")
        self.assertEqual(config.ipc_client["password"], "ipc-from-env")

    def test_startup_does_not_depend_on_the_update_service(self):
        with patch.object(update, "check_version", side_effect=update.requests.ConnectionError), patch.object(
            commands.Bot, "run"
        ) as run:
            runpy.run_module("main", run_name="__main__")
        run.assert_called_once()

    async def test_setup_syncs_commands_only_to_the_configured_guild(self):
        tree = SimpleNamespace(set_translator=AsyncMock(), copy_global_to=Mock(), sync=AsyncMock(), translator=main.Translator())
        bot = SimpleNamespace(tree=tree, user=SimpleNamespace(id=1), load_extension=AsyncMock())
        with patch.object(main.MongoDBHandler, "init", new_callable=AsyncMock), patch.object(
            main.os, "listdir", return_value=[]
        ), patch.object(main, "IPCClient", return_value=SimpleNamespace(connect=AsyncMock())), patch.object(main.func, "update_json") as write_settings:
            await main.Vocard.setup_hook(bot)
        write_settings.assert_not_called()
        tree.copy_global_to.assert_called_once()
        self.assertEqual(tree.copy_global_to.call_args.kwargs["guild"].id, GUILD_ID)
        self.assertEqual(tree.sync.call_args.kwargs.get("guild").id, GUILD_ID)

    async def test_database_startup_keeps_the_connection_uri_out_of_logs(self):
        state = {"_client": None, "_db": None, "_settings_db": None, "_users_db": None}
        with patch.multiple(MongoDBHandler, **state), patch.object(voicelink.mongodb, "AsyncIOMotorClient") as connect:
            connect.return_value.server_info = AsyncMock()
            with self.assertLogs("vocard.db", "DEBUG") as logs:
                await MongoDBHandler.init("mongodb://user:test-password@mongo/database", "test")
        self.assertNotIn("test-password", "\n".join(logs.output))

    async def test_ignores_messages_from_other_guilds(self):
        bot = SimpleNamespace(process_commands=AsyncMock(), user=SimpleNamespace(mention="bot"))
        message = SimpleNamespace(author=SimpleNamespace(bot=False), guild=SimpleNamespace(id=GUILD_ID + 1), content="hello")
        with patch.object(main.MongoDBHandler, "get_settings", new_callable=AsyncMock, return_value={}) as settings:
            await main.Vocard.on_message(bot, message)
        settings.assert_not_awaited()
        bot.process_commands.assert_not_awaited()

    async def test_rejects_autocomplete_from_other_guilds(self):
        interaction = SimpleNamespace(
            type=discord.InteractionType.autocomplete, guild_id=GUILD_ID + 1, response=AsyncMock()
        )
        self.assertFalse(await main.CommandCheck.interaction_check(None, interaction))

    def test_debug_is_not_registered(self):
        self.assertNotIn("debug", [command.name for command in Settings.__cog_app_commands__])


class IpcTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ipc = SimpleNamespace(send=AsyncMock(), _logger=Mock())
        self.user = SimpleNamespace(id=MEMBER_ID, mention="member", bot=False)
        self.guild = SimpleNamespace(
            get_member=Mock(return_value=self.user), fetch_member=AsyncMock(return_value=None),
            id=GUILD_ID, voice_client=None, member_count=1, name="Test", icon=None, banner=None,
        )
        self.bot = SimpleNamespace(
            loop=asyncio.get_running_loop(),
            get_guild=Mock(return_value=self.guild),
            get_user=Mock(return_value=self.user),
            user=SimpleNamespace(id=1, display_name="Vocard", display_avatar=SimpleNamespace(url="avatar")),
        )

    async def test_discovery_works_for_a_member_of_the_configured_guild(self):
        await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        self.assertEqual(self.ipc.send.await_args.args[0]["op"], "initBot")

    async def test_discovery_requires_a_member(self):
        self.guild.get_member.return_value = None
        await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        self.assertNotEqual(self.ipc.send.await_args.args[0]["op"] if self.ipc.send.await_args else None, "initBot")

    async def test_guild_list_only_includes_the_configured_server(self):
        await process_methods(self.ipc, self.bot, {
            "op": "getMutualGuilds", "userId": str(MEMBER_ID),
            "guilds": {str(GUILD_ID): {"name": "Allowed"}, str(GUILD_ID + 1): {"name": "Elsewhere"}},
        })
        result = self.ipc.send.await_args.args[0]
        self.assertEqual(list(result["mutualGuilds"]), [str(GUILD_ID)])
        self.assertEqual(result["inviteGuilds"], {})

    async def test_close_operation_leaves_other_guilds_unaffected(self):
        player = SimpleNamespace(_ipc_connection=True)
        self.guild.voice_client = player
        await process_methods(self.ipc, self.bot, {
            "op": "closeConnection", "userId": str(MEMBER_ID), "guildId": str(GUILD_ID + 1),
        })
        self.assertTrue(player._ipc_connection)

    async def test_listener_keeps_processing_after_an_invalid_message(self):
        receive = AsyncMock(side_effect=[
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, "{", ""),
            aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, f'{{"op":"initBot","userId":"{MEMBER_ID}"}}', ""),
            aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None),
        ])
        client = IPCClient(self.bot, host="localhost", port=8000, password="unused")
        client._websocket = SimpleNamespace(receive=receive)
        with patch.object(client, "send", new_callable=AsyncMock) as send:
            await client._listen()
        self.assertEqual(send.await_args.args[0]["op"], "initBot")

    async def test_player_action_uses_configured_guild_without_guild_id(self):
        channel = SimpleNamespace()
        self.user.voice = SimpleNamespace(channel=channel)
        player = SimpleNamespace(channel=channel, is_privileged=Mock(return_value=True), set_repeat=AsyncMock())
        self.guild.voice_client = player
        await process_methods(self.ipc, self.bot, {"op": "repeatTrack", "userId": str(MEMBER_ID)})
        player.set_repeat.assert_awaited_once_with(requester=self.user)

    async def test_panel_snapshot_is_denied_to_a_member_in_a_different_voice_channel(self):
        self.user.voice = SimpleNamespace(channel=SimpleNamespace(id=1))
        self.guild.voice_client = SimpleNamespace(channel=SimpleNamespace(id=2), _ipc_connection=False)
        await process_methods(self.ipc, self.bot, {"op": "initPlayer", "userId": str(MEMBER_ID)})
        response = self.ipc.send.await_args.args[0]
        self.assertEqual(response["op"], "errorMsg")
        self.assertNotIn("users", response)
        self.assertFalse(self.guild.voice_client._ipc_connection)

    async def test_volume_from_web_slider_is_saved_as_an_integer(self):
        self.user.guild_permissions = SimpleNamespace(manage_guild=True)
        player = SimpleNamespace(guild=self.guild, is_privileged=Mock(return_value=True), set_volume=AsyncMock())
        with patch.object(MongoDBHandler, "update_settings", new_callable=AsyncMock) as save:
            await updateVolume(player, self.user, {"volume": "50"})
        save.assert_awaited_once_with(GUILD_ID, {"$set": {"volume": 50}})
        player.set_volume.assert_awaited_once_with(volume=50, requester=self.user)

    async def test_priority_queue_actions_require_dj_rights(self):
        player = SimpleNamespace(is_privileged=Mock(return_value=False), add_track=AsyncMock(), stop=AsyncMock(), is_playing=True)
        for action in ("forcePlay", "addNext"):
            with self.subTest(action=action):
                result = await addTracks(player, self.user, {"type": action, "tracks": []})
                self.assertIsInstance(result, dict)
                self.assertEqual(result["op"], "errorMsg")
        player.add_track.assert_not_awaited()
        player.stop.assert_not_awaited()


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def make_player(self):
        channel = SimpleNamespace(
            id=555, name="Music",
            members=[SimpleNamespace(id=MEMBER_ID, bot=False), SimpleNamespace(id=444, bot=True)],
        )
        player = Player.__new__(Player)
        player.channel = channel
        player._guild = SimpleNamespace(id=GUILD_ID, name="Test", get_channel=Mock(return_value=channel))
        player._node = SimpleNamespace()
        player._voice_state = {}
        player._logger = Mock()
        player._ipc_client = SimpleNamespace(is_connected=True, _is_connected=True, send=AsyncMock())
        player._ipc_connection = False
        player.send = AsyncMock()
        return player

    async def test_lavalink_reconnect_restores_existing_voice_and_paused_playback(self):
        player = self.make_player()
        player._voice_state = {
            "sessionId": "test-session",
            "event": {"endpoint": "voice.example", "token": "test-voice-credential"},
        }
        player._current = SimpleNamespace(length=2000)
        player._last_position = 1500
        player._is_connected = True
        player._paused = True
        player.play = AsyncMock()
        player.set_pause = AsyncMock()
        player.teardown = AsyncMock()
        node = SimpleNamespace(players={GUILD_ID: player})

        with patch("voicelink.pool.asyncio.sleep", new_callable=AsyncMock):
            await Node.reconnect(node)

        player.send.assert_awaited_once_with(method=RequestMethod.PATCH, data={"voice": {
            "token": "test-voice-credential", "endpoint": "voice.example",
            "sessionId": "test-session", "channelId": "555",
        }})
        player.play.assert_awaited_once_with(track=player.current, start=1500)
        player.set_pause.assert_awaited_once_with(True)
        player.teardown.assert_not_awaited()

    async def test_complete_voice_update_is_forwarded_regardless_of_gateway_event_order(self):
        state = {"channel_id": "555", "session_id": "test-session"}
        server = {"endpoint": "voice.example", "token": "test-voice-credential"}
        for server_first in (True, False):
            with self.subTest(server_first=server_first):
                player = self.make_player()
                state_event = (player.on_voice_state_update, state)
                server_event = (player.on_voice_server_update, server)
                first, second = (server_event, state_event) if server_first else (state_event, server_event)

                await first[0](first[1])
                player.send.assert_not_awaited()
                await second[0](second[1])
                player.send.assert_awaited_once_with(method=RequestMethod.PATCH, data={"voice": {
                    "token": "test-voice-credential", "endpoint": "voice.example",
                    "sessionId": "test-session", "channelId": "555",
                }})
                self.assertNotIn(server["token"], str(player._logger.mock_calls))

    async def test_discord_voice_state_announces_a_new_player_before_any_panel_subscription(self):
        player = self.make_player()
        await player.on_voice_state_update({"channel_id": "555", "session_id": "test-session"})
        player._ipc_client.send.assert_awaited_once_with({
            "op": "createPlayer", "memberIds": [str(MEMBER_ID)], "guildId": str(GUILD_ID),
        })

    async def test_bot_voice_move_closes_old_panel_before_announcing_new_members(self):
        player = self.make_player()
        await player.on_voice_state_update({"channel_id": "555", "session_id": "first-session"})
        player._ipc_client.send.reset_mock()
        player._ipc_connection = True
        next_member = SimpleNamespace(id=MEMBER_ID + 42, bot=False)
        player.guild.get_channel.return_value = SimpleNamespace(id=556, members=[next_member])

        await player.on_voice_state_update({"channel_id": "556", "session_id": "second-session"})
        self.assertEqual(player._ipc_client.send.await_args_list, [
            call({"op": "playerClose", "guildId": str(GUILD_ID)}),
            call({"op": "createPlayer", "memberIds": [str(next_member.id)], "guildId": str(GUILD_ID)}),
        ])
        self.assertFalse(player.is_ipc_connected)

    async def test_joining_the_playback_channel_notifies_panel_before_subscription(self):
        channel = SimpleNamespace(id=555, name="Music", members=[])
        member = SimpleNamespace(id=MEMBER_ID, bot=False, name="Listener", display_avatar=SimpleNamespace(url="avatar"))
        channel.members.append(member)
        player = SimpleNamespace(
            channel=channel, dj=member, settings={}, is_ipc_connected=False, send_ws=AsyncMock(),
            _ipc_client=SimpleNamespace(is_connected=True),
        )
        member.guild = SimpleNamespace(id=GUILD_ID, voice_client=player)

        await Listeners.on_voice_state_update(None, member, SimpleNamespace(channel=None), SimpleNamespace(channel=channel))
        player.send_ws.assert_awaited_once_with({
            "op": "updateGuild", "user": {"userId": str(MEMBER_ID), "avatarUrl": "avatar", "name": "Listener"},
            "channelName": "Music", "isJoined": True,
        })

    async def test_connect_registers_the_player_before_sending_the_gateway_request(self):
        player = self.make_player()
        player._node._players = {}

        async def change_voice_state(**kwargs):
            self.assertIs(player._node._players.get(GUILD_ID), player)

        player.guild.change_voice_state = change_voice_state
        await player.connect(timeout=1, reconnect=True)

    async def test_movements_between_unrelated_channels_do_not_change_playback(self):
        listener = SimpleNamespace()
        player = SimpleNamespace(
            channel=SimpleNamespace(id=1, members=[]), is_paused=False, is_ipc_connected=True,
            _schedule_inactive_cleanup_timer=Mock(), dj=None, _ipc_client=SimpleNamespace(send=AsyncMock()),
        )
        member = SimpleNamespace(
            bot=False, id=1, display_avatar=SimpleNamespace(url="avatar"), name="Listener",
            guild=SimpleNamespace(id=GUILD_ID, voice_client=player),
        )
        before = SimpleNamespace(channel=SimpleNamespace(id=2))
        after = SimpleNamespace(channel=SimpleNamespace(id=3))
        await Listeners.on_voice_state_update(listener, member, before, after)
        player._schedule_inactive_cleanup_timer.assert_not_called()
        player._ipc_client.send.assert_not_awaited()


class AudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        radio_env = patch.dict(os.environ, {"VOCARD_RADIO_URLS": RADIO_URL})
        radio_env.start()
        self.addCleanup(radio_env.stop)
        self.previous_config = Config._instance
        Config({"client_id": 1})
        self.addCleanup(setattr, Config, "_instance", self.previous_config)
        self.node = SimpleNamespace(send=AsyncMock(return_value={"loadType": "empty"}))
        self.radio_info = {
            "uri": RADIO_URL,
            "identifier": RADIO_URL,
            "sourceName": "http",
            "isStream": True,
        }

    async def test_forwards_exact_radio_and_music_links_to_lavalink(self):
        for url in (RADIO_URL, "https://youtu.be/example", "https://open.spotify.com/track/example"):
            with self.subTest(url=url):
                await Node.get_tracks(self.node, url, requester=None)
                self.assertIn("loadtracks?identifier=" + url.replace(":", "%3A"), self.node.send.await_args.args[1])

    async def test_rejects_unlisted_radio_urls_before_contacting_lavalink(self):
        with self.assertRaises(VoicelinkException):
            await Node.get_tracks(self.node, RADIO_URL + "?variant=1", requester=None)
        self.node.send.assert_not_awaited()

    async def test_search_accepts_normal_punctuation_and_uses_selected_platform(self):
        await Node.get_tracks(self.node, "Live: 1985", requester=None, search_type=SearchType.YOUTUBE_MUSIC)
        self.assertEqual(self.node.send.await_args.args[1], "loadtracks?identifier=ytmsearch%3ALive%3A%201985")

    async def test_rejects_an_unlisted_encoded_stream_before_playing(self):
        player = SimpleNamespace(
            _node=SimpleNamespace(yt_ratelimit=None), send=AsyncMock(),
            _logger=Mock(), guild=SimpleNamespace(id=GUILD_ID, name="Test"),
        )
        info = {**self.radio_info, "uri": "https://other.example/live", "identifier": "https://other.example/live"}
        track = Track(track_id="stream", info=info, requester=None)
        with self.assertRaises(VoicelinkException):
            await Player.play(player, track)
        player.send.assert_not_awaited()

    async def test_rejects_an_unlisted_stream_before_adding_from_panel(self):
        player = SimpleNamespace(add_track=AsyncMock(), is_playing=True)
        info = {**self.radio_info, "identifier": "https://other.example/live"}
        with patch.object(Track, "decode", return_value=info):
            with self.assertRaises(VoicelinkException):
                await addTracks(player, None, {"tracks": ["stream"]})
        player.add_track.assert_not_awaited()

    async def test_exact_encoded_radio_is_accepted_from_panel(self):
        player = SimpleNamespace(add_track=AsyncMock(), is_playing=True)
        with patch.object(Track, "decode", return_value=self.radio_info):
            await addTracks(player, None, {"tracks": ["stream"]})
        self.assertEqual(player.add_track.await_args.args[0][0].uri, RADIO_URL)

    async def test_radio_redirect_requires_the_exact_track_returned_for_the_station(self):
        destination = "https://cdn.radio.example/live?session=test"
        stream_info = {
            **self.radio_info, "uri": destination, "identifier": destination, "position": 0,
            "title": "Station", "author": "Radio", "length": 0, "artworkUrl": None, "isrc": None,
        }
        source_encoders = {"http": lambda writer, _: writer.write_utf("mp3")}
        track_id = encode(stream_info, source_encoders)
        other_track_id = encode({**stream_info, "title": "Other title"}, source_encoders)
        player = SimpleNamespace(add_track=AsyncMock(), is_playing=True)
        with self.assertRaises(VoicelinkException):
            await addTracks(player, None, {"tracks": [track_id]})

        self.node.send.return_value = {"loadType": "track", "data": {"encoded": track_id, "info": stream_info}}
        await Node.get_tracks(self.node, RADIO_URL, requester=None)

        with self.assertRaises(VoicelinkException):
            await addTracks(player, None, {"tracks": [other_track_id]})
        await addTracks(player, None, {"tracks": [track_id]})
        queued_track = player.add_track.await_args.args[0][0]
        self.assertEqual(queued_track.uri, destination)
        self.assertEqual(queued_track.track_id, track_id)

    async def test_radio_cache_expires_but_an_already_queued_track_can_play(self):
        destination = "https://cdn.radio.example/live?session=long-queue"
        stream_info = {
            **self.radio_info, "uri": destination, "identifier": destination, "position": 0,
            "title": "Station", "author": "Radio", "length": 0, "artworkUrl": None, "isrc": None,
        }
        track_id = encode(stream_info, {"http": lambda writer, _: writer.write_utf("mp3")})
        self.node.send.return_value = {"loadType": "track", "data": {"encoded": track_id, "info": stream_info}}
        player = SimpleNamespace(
            _node=SimpleNamespace(yt_ratelimit=None), send=AsyncMock(), guild=SimpleNamespace(id=GUILD_ID, name="Test"),
            queue=SimpleNamespace(_allow_duplicate=True, put=Mock(return_value=1)), _validate_time=Mock(),
            _logger=Mock(), channel=SimpleNamespace(members=[]), is_ipc_connected=False,
        )
        with patch.object(voicelink.audio_sources, "monotonic", return_value=1000):
            track, = await Node.get_tracks(self.node, RADIO_URL, requester=None)
            self.assertEqual(await Player.add_track(player, track), 1)

        with patch.object(voicelink.audio_sources, "monotonic", return_value=1301):
            with self.assertRaises(VoicelinkException):
                await addTracks(player, None, {"tracks": [track_id]})
            await Player.play(player, track)
            player.send.assert_awaited_once()

            track.info = {**stream_info, "uri": destination + "&modified=1", "identifier": destination + "&modified=1"}
            with self.assertRaises(VoicelinkException):
                await Player.play(player, track)


class PlaceholderTests(unittest.TestCase):
    def test_template_values_are_passed_as_data(self):
        placeholder = PlayerPlaceholder(SimpleNamespace(user=SimpleNamespace(id=1)))
        result = placeholder.replace("{{ @@name@@ != '' ?? Present // Empty }}", {"name": "Don't Stop"})
        self.assertEqual(result, "Present")

    def test_invalid_conditional_does_not_break_remaining_text(self):
        placeholder = PlayerPlaceholder(SimpleNamespace(user=SimpleNamespace(id=1)))
        self.assertEqual(placeholder.replace("Now{{ no conditional }} playing", {}), "Now playing")

    def test_existing_template_supports_names_comparisons_and_numeric_values(self):
        placeholder = PlayerPlaceholder(SimpleNamespace(user=SimpleNamespace(id=1)))
        template = "{{loop_mode != 'Off' ?? Repeat: @@loop_mode@@}} {{@@queue_length@@ >= 2 ?? More // Less}}"
        self.assertEqual(placeholder.replace(template, {"loop_mode": "Track", "queue_length": "2"}), "Repeat: Track More")
