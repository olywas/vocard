import os
import asyncio
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch
from uuid import UUID

import discord
import aiohttp
from discord.ext import commands

os.environ["VOCARD_GUILD_ID"] = "123456789012345678"
os.environ.setdefault("CLIENT_ID", "123456789012345679")

import main
import update
import voicelink.audio_sources
import voicelink.mongodb
from cogs.basic import Basic
from cogs.listeners import Listeners
from cogs.settings import Settings
from voicelink import Config, IPCClient, MongoDBHandler, Node, Player, Track, VoicelinkException
from voicelink.enums import LoopType, RequestMethod, SearchType
from voicelink.filters import Filters, Rotation, Tremolo
from voicelink.exceptions import DuplicateTrack, NodeNotAvailable
from voicelink.ipc.methods import METHODS, addTracks, process_methods, updateVolume
from voicelink.objects import Playlist
from voicelink.placeholders import PlayerPlaceholder
from voicelink.queue import Queue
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
            fetch_guild=AsyncMock(return_value=None),
            get_user=Mock(return_value=self.user),
            user=SimpleNamespace(id=1, display_name="Vocard", display_avatar=SimpleNamespace(url="avatar")),
        )

    async def test_discovery_works_for_a_member_of_the_configured_guild(self):
        await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        self.assertEqual(self.ipc.send.await_args.args[0]["op"], "initBot")
        self.bot.fetch_guild.assert_not_awaited()
        self.guild.fetch_member.assert_not_awaited()

    async def test_discovery_requires_a_member(self):
        self.guild.get_member.return_value = None
        await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        self.assert_discovery_error("IPC_MEMBER_UNAVAILABLE", "member_missing")

    def assert_discovery_error(self, code, cause):
        self.ipc.send.assert_awaited_once()
        response = self.ipc.send.await_args.args[0]
        self.assertEqual(set(response), {"op", "userId", "code", "reference"})
        self.assertEqual(response["op"], "botUnavailable")
        self.assertEqual(response["userId"], str(MEMBER_ID))
        self.assertEqual(response["code"], code)
        self.assertEqual(UUID(hex=response["reference"]).version, 4)
        self.assertEqual(len(response["reference"]), 32)
        log_entry = str(self.ipc._logger.mock_calls)
        for value in (code, response["reference"], Config().version, cause):
            self.assertIn(value, log_entry)
        self.assertNotIn("sensitive detail", log_entry + str(response))

    async def test_discovery_reports_a_guild_missing_from_discord(self):
        self.bot.get_guild.return_value = None
        await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        self.assert_discovery_error("IPC_GUILD_UNAVAILABLE", "guild_missing")
        self.bot.fetch_guild.assert_awaited_once_with(GUILD_ID, with_counts=False)

    async def test_discovery_distinguishes_discord_rest_denials(self):
        for stage, status, error_type, code in (
            ("guild", 403, discord.Forbidden, "IPC_GUILD_UNAVAILABLE"),
            ("guild", 404, discord.NotFound, "IPC_GUILD_UNAVAILABLE"),
            ("member", 403, discord.Forbidden, "IPC_MEMBER_UNAVAILABLE"),
            ("member", 404, discord.NotFound, "IPC_MEMBER_UNAVAILABLE"),
        ):
            with self.subTest(stage=stage, status=status):
                self.ipc.send.reset_mock()
                self.ipc._logger.reset_mock()
                self.bot.get_guild.return_value = None if stage == "guild" else self.guild
                self.guild.get_member.return_value = None
                endpoint = self.bot.fetch_guild if stage == "guild" else self.guild.fetch_member
                endpoint.side_effect = error_type(SimpleNamespace(status=status, reason="reason"), "sensitive detail")
                await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
                self.assert_discovery_error(code, error_type.__name__)

    async def test_discovery_reports_unexpected_errors_without_exception_text(self):
        for error in (RuntimeError, VoicelinkException):
            with self.subTest(error=error.__name__):
                self.ipc.send.reset_mock()
                self.ipc._logger.reset_mock()
                method = AsyncMock(side_effect=error("sensitive detail"))
                with patch.object(METHODS["initBot"], "function", method):
                    await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
                self.assert_discovery_error("IPC_INIT_FAILED", error.__name__)

    async def test_rest_recovery_allows_discovery_profile_and_search_without_voice_state(self):
        self.bot.get_guild.return_value = None
        rest_guild = SimpleNamespace(id=GUILD_ID, get_member=Mock(return_value=None), fetch_member=AsyncMock(return_value=self.user))
        self.bot.fetch_guild.return_value = rest_guild
        node = SimpleNamespace(get_tracks=AsyncMock(return_value=[SimpleNamespace(track_id="song")]))
        with (
            patch.object(MongoDBHandler, "get_user", new=AsyncMock(return_value={"inbox": []})),
            patch("voicelink.ipc.methods.NodePool.get_node", return_value=node),
        ):
            for payload, expected_op in (
                ({"op": "initBot"}, "initBot"),
                ({"op": "initUser"}, "initUser"),
                ({"op": "getTracks", "callback": "search-result-tracks", "source": "youtube", "query": "Song"}, "getTracks"),
            ):
                with self.subTest(op=expected_op):
                    self.ipc.send.reset_mock()
                    await process_methods(self.ipc, self.bot, {**payload, "userId": str(MEMBER_ID)})
                    self.ipc.send.assert_awaited_once()
                    result = self.ipc.send.await_args.args[0]
                    self.assertEqual(result["op"], expected_op)
                    if expected_op == "getTracks":
                        self.assertEqual(result["tracks"], ["song"])
        self.assertEqual(rest_guild.fetch_member.await_args_list, [call(MEMBER_ID)] * 3)
        self.assertIsNone(self.bot.get_guild(GUILD_ID))

    async def test_opening_the_player_does_not_report_an_error_without_a_voice_channel(self):
        self.user.voice = None
        self.guild.voice_client = SimpleNamespace(channel=object())
        await process_methods(self.ipc, self.bot, {"op": "initPlayer", "userId": str(MEMBER_ID)})
        self.ipc.send.assert_not_awaited()

    async def test_opening_the_player_waits_for_an_uninitialized_player_channel(self):
        self.user.voice = SimpleNamespace(channel=object())
        self.guild.voice_client = SimpleNamespace(channel=None)
        await process_methods(self.ipc, self.bot, {"op": "initPlayer", "userId": str(MEMBER_ID)})
        self.ipc.send.assert_not_awaited()

    async def test_playback_still_requires_voice(self):
        self.user.voice = None
        await process_methods(self.ipc, self.bot, {"op": "addTracks", "userId": str(MEMBER_ID)})
        self.ipc.send.assert_awaited_once()
        response = self.ipc.send.await_args.args[0]
        self.assertEqual(response["op"], "errorMsg")
        self.assertTrue(response["msg"].startswith("IPC_VOICE_CHANNEL_REQUIRED:"))
        self.assertIn("private channel", response["msg"])

    def private_channel(self):
        self.guild.me = self.bot.user
        bot_permissions = discord.Permissions(view_channel=True, connect=True, speak=True)
        member_permissions = discord.Permissions(view_channel=True, connect=True)
        channel = SimpleNamespace(
            guild=self.guild, connect=AsyncMock(),
            permissions_for=lambda member: bot_permissions if member is self.guild.me else member_permissions,
        )
        self.user.voice = SimpleNamespace(channel=channel)
        return channel, bot_permissions, member_permissions

    async def radio(self, station="rmf-fm", action="addToQueue"):
        from voicelink.radio import STATIONS, station_track
        await process_methods(self.ipc, self.bot, {
            "userId": str(MEMBER_ID), "op": "addTracks", "type": action,
            "tracks": [station_track(STATIONS[station])],
        })

    async def test_station_catalogue_omits_private_urls_and_names_public_overrides(self):
        from voicelink.radio import STATIONS

        kut = STATIONS["kut"]
        allowed = {
            kut["url"],
            "https://icecast.radiofrance.fr/fip-midfi.mp3",
            "https://example.invalid/private",
            "https://audio.broadcaster.org/live?signature=secret-marker",
            "https://live.broadcaster.org/mount",
        }
        with patch.object(Config(), "radio_urls", allowed):
            await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
        catalogue = self.ipc.send.await_args.args[0]["radioStations"]
        fip, built_in_us, manual = catalogue
        self.assertEqual(fip["id"], "fip")
        self.assertEqual(set(fip), {"id", "name", "genre", "logo", "trackId", "custom", "country"})
        self.assertEqual(Track.decode(fip["trackId"])["title"], "FIP")
        self.assertEqual((fip["custom"], fip["country"]), (False, "FR"))
        self.assertEqual((built_in_us["id"], built_in_us["custom"], built_in_us["country"]), ("kut", False, "US"))
        self.assertEqual(Track.decode(built_in_us["trackId"])["uri"], kut["url"])
        self.assertIn("?aw_0_1st.playerid=", kut["url"])
        self.assertEqual((manual["name"], manual["logo"], manual["custom"]), ("live.broadcaster.org", "", True))
        self.assertEqual(Track.decode(manual["trackId"])["uri"], "https://live.broadcaster.org/mount")

    async def test_import_only_appends_with_defaults_and_can_queue_an_approved_stream(self):
        from voicelink.radio import STATIONS, station_track

        station = "https://audio.broadcaster.org/live"
        blocked = "https://other.broadcaster.org/other.mp3"
        fip = STATIONS["fip"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "radio.json"
            path.write_text(json.dumps([
                {"name": "First", "url": station, "country": "ca"},
                {"name": "Second", "url": blocked},
                {"name": "Duplicate", "url": fip["url"]},
            ]), encoding="utf-8")
            env = {"VOCARD_RADIO_DEFAULTS": "1", "VOCARD_RADIO_URLS": fip["url"]}
            channel, _, _ = self.private_channel()
            player = self.guild.voice_client = SimpleNamespace(
                channel=channel, is_playing=True, add_track=AsyncMock(), do_next=AsyncMock(),
            )
            with patch.object(Config, "_instance", None), patch("voicelink.config.IMPORT_FILE", path):
                with patch.dict(os.environ, env):
                    config = Config({"client_id": 1})
                    self.assertEqual(config.radio_urls, {fip["url"], station, blocked})
                    await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
                    rows = self.ipc.send.await_args.args[0]["radioStations"]
                    original, imported, _ = rows
                    self.assertEqual(original["trackId"], station_track(fip))
                    self.assertEqual((imported["name"], imported["country"], imported["custom"]), ("First", "CA", True))
                with patch.dict(os.environ, {"VOCARD_RADIO_DEFAULTS": "0", "VOCARD_RADIO_URLS": station}):
                    self.assertEqual(Config({"client_id": 1}).radio_urls, {station})
                    await process_methods(self.ipc, self.bot, {"op": "initBot", "userId": str(MEMBER_ID)})
                    self.assertEqual(self.ipc.send.await_args.args[0]["radioStations"], [imported])
                    for row in (imported, original):
                        await process_methods(self.ipc, self.bot, {
                            "op": "addTracks", "userId": str(MEMBER_ID), "type": "addToQueue", "tracks": [row["trackId"]],
                        })
            player.add_track.assert_awaited_once()
            self.assertEqual(player.add_track.await_args.args[0][0].uri, station)
            self.assertIn("AUDIO_SOURCE_NOT_ALLOWED", self.ipc.send.await_args.args[0]["msg"])

    async def test_radio_settings_require_discord_administrator_or_owner(self):
        self.user.guild_permissions = discord.Permissions(manage_guild=True)
        request = {"op": "getRadioConfig", "userId": str(MEMBER_ID), "requestId": "read"}
        await process_methods(self.ipc, self.bot, request)
        error = self.ipc.send.await_args.args[0]
        self.assertEqual((error["op"], error["requestId"], error["error"]["code"]),
                         ("radioConfig", "read", "RADIO_CONFIG_FORBIDDEN"))
        self.assertNotIn("stations", error)

        self.guild.owner_id = MEMBER_ID
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "radio.json"
            with (
                patch.object(Config, "_instance", None), patch("voicelink.config.IMPORT_FILE", path),
                patch.dict(os.environ, {"VOCARD_RADIO_DEFAULTS": "0", "VOCARD_RADIO_URLS": ""}),
            ):
                await process_methods(self.ipc, self.bot, request)
                read = self.ipc.send.await_args.args[0]
                self.assertEqual((read["error"], read["editable"], read["override"]), (None, False, True))
                await process_methods(self.ipc, self.bot, {**request, "op": "setRadioConfig",
                                                           "revision": read["revision"], "stations": []})
                self.assertEqual(self.ipc.send.await_args.args[0]["error"]["code"], "RADIO_CONFIG_OVERRIDE")
            self.assertFalse(path.exists())

    async def test_radio_settings_apply_and_broadcast_atomic_changes_while_running(self):
        self.user.guild_permissions = discord.Permissions(administrator=True)
        station = {"url": "https://radio.broadcaster.org/live", "name": "New station", "country": "pl"}
        request = {"userId": str(MEMBER_ID), "requestId": "read"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "radio.json"
            with (
                patch.object(Config, "_instance", None), patch("voicelink.config.IMPORT_FILE", path),
                patch.dict(os.environ, {"VOCARD_RADIO_DEFAULTS": "1", "VOCARD_RADIO_URLS": ""}),
            ):
                await process_methods(self.ipc, self.bot, {**request, "op": "getRadioConfig"})
                read = self.ipc.send.await_args.args[0]
                self.assertEqual((read["error"], read["editable"], read["override"]), (None, True, False))
                save = {**request, "op": "setRadioConfig", "revision": read["revision"], "stations": [station]}
                await process_methods(self.ipc, self.bot, save)
                reply, event = [args.args[0] for args in self.ipc.send.await_args_list[-2:]]
                self.assertEqual((reply["op"], reply["error"]), ("radioConfig", None))
                self.assertNotEqual(reply["revision"], read["revision"])
                self.assertEqual((event["op"], event["guildId"]), ("radioStations", str(GUILD_ID)))
                self.assertEqual(event["radioStations"], reply["radioStations"])
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), reply["stations"])
                self.assertIn(station["url"], Config().radio_urls)

                await process_methods(self.ipc, self.bot, {**save, "stations": []})
                self.assertEqual(self.ipc.send.await_args.args[0]["error"]["code"], "RADIO_CONFIG_CONFLICT")
                self.assertIn(station["url"], Config().radio_urls)
                await process_methods(self.ipc, self.bot, {**save, "revision": reply["revision"], "stations": []})
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [])
                self.assertNotIn(station["url"], Config().radio_urls)

    async def test_disabled_station_cannot_be_queued_from_a_stale_card(self):
        channel, _, _ = self.private_channel()
        player = self.guild.voice_client = SimpleNamespace(channel=channel, add_track=AsyncMock())
        with patch.object(Config(), "radio_urls", set()):
            await self.radio()
        self.assertIn("AUDIO_SOURCE_NOT_ALLOWED", self.ipc.send.await_args.args[0]["msg"])
        player.add_track.assert_not_awaited()

    async def test_radio_needs_voice_and_uses_only_the_configured_track(self):
        with patch.object(Config(), "radio_urls", {"https://rs201-krk.rmfstream.pl/rmf_fm"}):
            self.user.voice = None
            await self.radio()
            self.assertIn("IPC_VOICE_CHANNEL_REQUIRED", self.ipc.send.await_args.args[0]["msg"])
            channel, _, _ = self.private_channel()
            player = SimpleNamespace(add_track=AsyncMock(), do_next=AsyncMock(), is_playing=False)
            channel.connect.return_value = player
            with (
                patch.object(MongoDBHandler, "get_settings", new=AsyncMock(return_value={})),
                patch("voicelink.ipc.methods.Player", return_value=player),
            ):
                await self.radio()
            channel.connect.assert_awaited_once()
            track = player.add_track.await_args.args[0][0]
            self.assertIs(track.requester, self.user)
            self.assertEqual(track.uri, "https://rs201-krk.rmfstream.pl/rmf_fm")
            self.assertEqual(Track.decode(track.track_id)["title"], "RMF FM")
            self.assertTrue(track.is_stream)
            player.do_next.assert_awaited_once()

    async def test_radio_joins_queue_without_stopping_or_granting_dj_rights(self):
        channel, _, _ = self.private_channel()
        player = self.guild.voice_client = SimpleNamespace(
            channel=channel, is_playing=True, stop=AsyncMock(), do_next=AsyncMock(),
            add_track=AsyncMock(), is_privileged=Mock(return_value=False),
        )
        with patch.object(Config(), "radio_urls", {"https://icecast.radiofrance.fr/fip-midfi.mp3"}):
            await self.radio("fip")
            await self.radio("fip", "forcePlay")
            self.assertIn("DJ", self.ipc.send.await_args.args[0]["msg"])
            await self.radio("fip", "addNext")
        player.add_track.assert_awaited_once()
        player.stop.assert_not_awaited()
        player.do_next.assert_not_awaited()

    async def test_panel_add_tracks_connects_to_the_members_private_voice_channel(self):
        channel, _, _ = self.private_channel()
        player = SimpleNamespace(add_track=AsyncMock(), do_next=AsyncMock(), is_playing=False)
        channel.connect.return_value = player
        track = {"uri": "https://www.youtube.com/watch?v=example", "identifier": "example", "sourceName": "youtube"}
        with (
            patch.object(MongoDBHandler, "get_settings", new=AsyncMock(return_value={})),
            patch("voicelink.ipc.methods.Player", return_value=player),
            patch.object(Track, "decode", return_value=track),
        ):
            await process_methods(self.ipc, self.bot, {"op": "addTracks", "userId": str(MEMBER_ID), "tracks": ["song"]})
        channel.connect.assert_awaited_once_with(cls=player)
        queued = player.add_track.await_args.args[0]
        self.assertEqual([item.track_id for item in queued], ["song"])
        self.assertIs(queued[0].requester, self.user)
        player.do_next.assert_awaited_once()

    async def test_panel_does_not_connect_when_effective_channel_permissions_deny_access(self):
        for role, denied in (
            ("bot", "view_channel"), ("bot", "connect"), ("bot", "speak"),
            ("member", "view_channel"), ("member", "connect"),
        ):
            with self.subTest(role=role, denied=denied):
                self.ipc.send.reset_mock()
                channel, bot_permissions, member_permissions = self.private_channel()
                setattr(bot_permissions if role == "bot" else member_permissions, denied, False)
                with patch.object(MongoDBHandler, "get_settings", new_callable=AsyncMock) as get_settings:
                    await process_methods(self.ipc, self.bot, {"op": "addTracks", "userId": str(MEMBER_ID), "tracks": ["song"]})
                get_settings.assert_not_awaited()
                channel.connect.assert_not_awaited()
                self.ipc.send.assert_awaited_once()
                response = self.ipc.send.await_args.args[0]
                code = "IPC_VOICE_PERMISSION_DENIED" if role == "bot" else "IPC_VOICE_MEMBER_ACCESS_DENIED"
                self.assertEqual(response["op"], "errorMsg")
                self.assertTrue(response.get("msgId", "").startswith(code + ":"))
                self.assertEqual(UUID(hex=response["msgArgs"][0]).version, 4)

    async def test_play_explains_joining_and_private_permissions_in_polish(self):
        self.user.voice = None
        ctx = SimpleNamespace(author=self.user, user=self.user, guild=self.guild, interaction=SimpleNamespace(locale=discord.Locale.polish))
        with patch.object(MongoDBHandler, "get_settings", new=AsyncMock(return_value={"lang": "EN"})):
            with self.assertRaisesRegex(VoicelinkException, r"Dołącz do kanału głosowego.*prywatn"):
                await Basic.play.callback(None, ctx, query="song")

    async def test_play_cannot_bypass_a_private_channel_deny_with_manage_guild(self):
        channel, _, member_permissions = self.private_channel()
        member_permissions.view_channel = False
        player = SimpleNamespace(channel=channel, is_user_join=Mock(return_value=True), get_tracks=AsyncMock(return_value=[]))
        self.guild.voice_client = player
        interaction = SimpleNamespace(locale=discord.Locale.polish, response=SimpleNamespace(defer=AsyncMock()))
        ctx = SimpleNamespace(author=self.user, guild=self.guild, interaction=interaction)
        with (
            patch.object(MongoDBHandler, "get_settings", new=AsyncMock(return_value={})),
            patch("cogs.basic.send_localized_message", new_callable=AsyncMock),
        ):
            with self.assertRaisesRegex(VoicelinkException, r"IPC_VOICE_MEMBER_ACCESS_DENIED"):
                await Basic.play.callback(None, ctx, query="song")
        player.get_tracks.assert_not_awaited()

    async def test_missing_gateway_guild_never_enables_other_operations_via_rest(self):
        self.bot.get_guild.return_value = None
        self.bot.fetch_guild.return_value = self.guild
        for payload in (
            {"op": "initPlayer"},
            {"op": "getTracks", "callback": "current-artist"},
            {"op": "getTracks", "callback": "global-top-tracks"},
            {"op": "initBot", "guildId": str(GUILD_ID + 1)},
        ):
            with self.subTest(payload=payload):
                await process_methods(self.ipc, self.bot, {**payload, "userId": str(MEMBER_ID)})
                self.bot.fetch_guild.assert_not_awaited()
                self.ipc.send.assert_not_awaited()

    async def test_missing_gateway_guild_explains_why_playback_and_settings_cannot_run(self):
        self.bot.get_guild.return_value = None
        self.bot.fetch_guild.return_value = self.guild
        with (
            patch.object(MongoDBHandler, "get_settings", new_callable=AsyncMock) as get_settings,
            patch.object(MongoDBHandler, "update_settings", new_callable=AsyncMock) as update_settings,
        ):
            for op in ("addTracks", "updatePause", "getSettings", "updateSettings"):
                with self.subTest(op=op):
                    self.ipc.send.reset_mock()
                    await process_methods(self.ipc, self.bot, {"op": op, "userId": str(MEMBER_ID)})
                    self.ipc.send.assert_awaited_once()
                    response = self.ipc.send.await_args.args[0]
                    self.assertEqual(response["op"], "errorMsg")
                    self.assertEqual(response["level"], "error")
                    self.assertTrue(response["msg"].startswith("IPC_GUILD_UNAVAILABLE ("))
                    self.assertIn("Try again", response["msg"])
                    self.assertEqual(UUID(hex=response["msgArgs"][0]).version, 4)
                    self.assertIn(response["msgArgs"][0], str(self.ipc._logger.mock_calls))
            self.bot.fetch_guild.assert_not_awaited()
            get_settings.assert_not_awaited()
            update_settings.assert_not_awaited()

    async def test_missing_rest_member_cannot_read_profile_or_guild_or_search(self):
        self.bot.get_guild.return_value = None
        self.guild.get_member.return_value = None
        self.bot.fetch_guild.return_value = self.guild
        with (
            patch.object(MongoDBHandler, "get_user", new_callable=AsyncMock) as get_user,
            patch("voicelink.ipc.methods.NodePool.get_node") as get_node,
        ):
            for payload in (
                {"op": "initUser"},
                {"op": "getMutualGuilds"},
                {"op": "getTracks", "callback": "search-result-tracks", "source": "youtube", "query": "Song"},
            ):
                await process_methods(self.ipc, self.bot, {**payload, "userId": str(MEMBER_ID)})
            get_user.assert_not_awaited()
            get_node.assert_not_called()
        self.ipc.send.assert_awaited_once()
        response = self.ipc.send.await_args.args[0]
        self.assertEqual(response["op"], "initUser")
        self.assertEqual(response["error"]["code"], "IPC_MEMBER_UNAVAILABLE")
        self.assertNotIn("data", response)

    async def test_guild_list_only_includes_the_configured_server(self):
        await process_methods(self.ipc, self.bot, {
            "op": "getMutualGuilds", "userId": str(MEMBER_ID),
            "guilds": {str(GUILD_ID): {"name": "Allowed"}, str(GUILD_ID + 1): {"name": "Elsewhere"}},
        })
        result = self.ipc.send.await_args.args[0]
        self.assertEqual(list(result["mutualGuilds"]), [str(GUILD_ID)])
        self.assertEqual(result["mutualGuilds"][str(GUILD_ID)]["memberCount"], 1)
        self.assertEqual(result["inviteGuilds"], {})
        self.bot.get_guild.assert_called_once_with(GUILD_ID)
        self.bot.fetch_guild.assert_not_awaited()

    async def test_guild_list_uses_authorized_rest_data_without_claiming_a_member_count(self):
        self.bot.get_guild.return_value = None
        self.guild.get_member.return_value = None
        self.guild.fetch_member.return_value = self.user
        self.guild.member_count = None
        self.bot.fetch_guild.return_value = self.guild
        await process_methods(self.ipc, self.bot, {"op": "getMutualGuilds", "userId": str(MEMBER_ID)})
        self.ipc.send.assert_awaited_once_with({
            "op": "getMutualGuilds",
            "mutualGuilds": {str(GUILD_ID): {"name": "Test", "avatar": None, "banner": None, "memberCount": None}},
            "inviteGuilds": {},
            "userId": str(MEMBER_ID),
        })
        self.bot.get_guild.assert_called_once_with(GUILD_ID)
        self.bot.fetch_guild.assert_awaited_once_with(GUILD_ID, with_counts=False)
        self.guild.fetch_member.assert_awaited_once_with(MEMBER_ID)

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
        player._next_lock = asyncio.Lock()
        player._play_lock = asyncio.Lock()
        player._voice_lock = asyncio.Lock()
        player._last_voice = None
        player._playback_id = None
        player._recommendation_attempt = None
        player._recommendation_task = None
        player._prepared_recommendations = None
        player._prefetch_key = None
        player._prefetch_job = None
        player._pending_next = False
        player._volume = 100
        player._peak_ping = None
        player.channel = channel
        player._guild = SimpleNamespace(id=GUILD_ID, name="Test", get_channel=Mock(return_value=channel))
        player._node = SimpleNamespace(_available=True)
        player._voice_state = {}
        player._logger = Mock()
        player._ipc_client = SimpleNamespace(is_connected=True, _is_connected=True, send=AsyncMock())
        player._ipc_connection = False
        player.settings = {}
        player.send = AsyncMock()
        return player

    def make_timed_player(self):
        player = self.make_player()
        player._is_connected = True
        player._paused = False
        player._current = Track(
            track_id="timed-track", requester=SimpleNamespace(bot=True),
            info={"length": 60_000, "position": 7_000, "sourceName": "youtube", "identifier": "example", "uri": "https://youtu.be/example"},
        )
        player._last_update = 100_000
        player._last_ping_update = 99_000
        player._last_position = 12_000
        player._ipc_connection = True
        player._node.yt_ratelimit = None
        for votes in ("pause", "resume", "skip", "previous", "shuffle", "stop"):
            setattr(player, f"{votes}_votes", set())
        return player

    def make_forceplay_case(self):
        player = self.make_timed_player()
        player._ipc_connection = False
        player.settings = {}
        player.is_privileged = Mock(return_value=True)
        player.queue = Queue(30, False, player.get_msg)
        player.queue.put(player.current)
        player.queue.get()
        player.queue._repeat.set_mode(LoopType.TRACK)
        player.do_next = AsyncMock()
        player.guild.voice_client = player
        context = SimpleNamespace(guild=player.guild, author=player.current.requester, interaction=None)
        return player, context

    async def test_forceplay_rejected_duplicate_preserves_the_current_track_and_repeat(self):
        player, context = self.make_forceplay_case()
        current = player.current
        player.get_tracks = AsyncMock(return_value=[current])
        with patch("cogs.basic.LangHandler.get_lang", new=AsyncMock(return_value=["Live", "Playing"])):
            with self.assertRaises(DuplicateTrack):
                await Basic.forceplay.callback(None, context, query=current.uri)

        self.assertIs(player.current, current)
        self.assertEqual(player.queue._repeat.mode, LoopType.TRACK)
        player.send.assert_not_awaited()
        player.do_next.assert_not_awaited()

    async def test_forceplay_playlist_with_no_new_tracks_does_not_report_success_or_start_playback(self):
        player, context = self.make_forceplay_case()
        current, player._current = player.current, None
        player.get_tracks = AsyncMock(return_value=Playlist(
            playlist_info={"name": "Duplicate playlist"},
            tracks=[{"encoded": "first", "info": current.info}, {"encoded": "second", "info": current.info}],
            requester=context.author,
        ))
        with patch("cogs.basic.send_localized_message", new_callable=AsyncMock) as notify:
            await Basic.forceplay.callback(None, context, query="duplicate playlist")

        self.assertEqual(player.queue._repeat.mode, LoopType.TRACK)
        player.send.assert_not_awaited()
        player.do_next.assert_not_awaited()
        notify.assert_awaited_once_with(context, "queue.errors.duplicateTrack")

    async def test_forceplay_switches_at_position_zero_when_discord_confirmation_fails(self):
        player, context = self.make_forceplay_case()
        replacement = Track(track_id="next", requester=context.author, info={
            **player.current.info, "identifier": "next", "uri": "https://youtu.be/next",
        })
        player.get_tracks = AsyncMock(return_value=[replacement])
        put_at_front = player.queue.put_at_front

        def insert_at_zero(track):
            put_at_front(track)
            return 0

        with (
            patch.object(player.queue, "put_at_front", side_effect=insert_at_zero),
            patch("cogs.basic.LangHandler.get_lang", new=AsyncMock(return_value=["Live", "Playing"])),
            patch("cogs.basic.dispatch_message", new=AsyncMock(side_effect=RuntimeError("notification failed"))),
        ):
            with self.assertRaisesRegex(RuntimeError, "notification failed"):
                await Basic.forceplay.callback(None, context, query=replacement.uri)

        self.assertEqual(player.queue._repeat.mode, LoopType.OFF)
        self.assertIs(player.queue.get(), replacement)
        player.send.assert_awaited_once_with(method=RequestMethod.PATCH, data={"encodedTrack": None})

    async def test_panel_forceplay_with_no_new_tracks_keeps_the_player_and_returns_an_error(self):
        for playing in (True, False):
            with self.subTest(playing=playing):
                player, _ = self.make_forceplay_case()
                current = player.current
                if not playing:
                    player._current = None
                member = SimpleNamespace(id=MEMBER_ID)

                with patch.object(Track, "decode", return_value=current.info):
                    response = await addTracks(player, member, {"type": "forcePlay", "tracks": ["first", "second"]})

                self.assertIs(player.current, current if playing else None)
                self.assertEqual(player.queue._repeat.mode, LoopType.TRACK)
                player.send.assert_not_awaited()
                player.do_next.assert_not_awaited()
                self.assertEqual(response["op"], "errorMsg")
                self.assertEqual(response["userId"], str(MEMBER_ID))

    async def test_panel_forceplay_without_tracks_reports_the_existing_error(self):
        player, _ = self.make_forceplay_case()
        member = SimpleNamespace(id=MEMBER_ID)

        response = await addTracks(player, member, {"type": "forcePlay", "tracks": []})

        self.assertEqual(response["op"], "errorMsg")
        self.assertEqual(response["userId"], str(MEMBER_ID))
        player.send.assert_not_awaited()
        player.do_next.assert_not_awaited()

    async def test_panel_forceplay_accepts_position_zero(self):
        player, _ = self.make_forceplay_case()
        member = SimpleNamespace(id=MEMBER_ID)
        put_at_front = player.queue.put_at_front

        def insert_at_zero(track):
            put_at_front(track)
            return 0

        with (
            patch.object(Track, "decode", return_value={
                **player.current.info, "identifier": "next", "uri": "https://youtu.be/next",
            }),
            patch.object(player.queue, "put_at_front", side_effect=insert_at_zero),
        ):
            response = await addTracks(player, member, {"type": "forcePlay", "tracks": ["next"]})

        self.assertIsNone(response)
        self.assertEqual(player.queue.count, 1)
        player.send.assert_awaited_once_with(method=RequestMethod.PATCH, data={"encodedTrack": None})

    async def test_seek_returns_the_requested_position_and_reanchors_before_the_next_sample(self):
        player = self.make_timed_player()
        with patch("voicelink.player.time.time", return_value=101) as clock:
            self.assertEqual(await player.seek(25_000), 25_000)
            self.assertEqual(player.position, 25_000)
            clock.return_value = 101.5
            self.assertEqual(player.position, 25_500)
        self.assertEqual(player._last_ping_update, 99_000)
        player._ipc_client.send.assert_awaited_once_with({"op": "updatePosition", "position": 25_000, "guildId": str(GUILD_ID)})

    def filter_case(self):
        player = self.make_timed_player()
        player._filters = Filters()
        player._playback_id = "current"
        player.send.return_value = {
            "state": {"position": 13780},
            "track": {"userData": {"playbackId": "current"}, "info": {
                "isSeekable": True, "isStream": False, "length": 60_000,
            }},
        }
        return player

    async def test_filter_changes_refresh_only_the_confirmed_playhead(self):
        player = self.filter_case()
        for action in ("add", "remove", "add", "reset"):
            player.send.reset_mock()
            player._ipc_client.send.reset_mock()
            if action == "add":
                await player.add_filter(Rotation())
            elif action == "remove":
                await player.remove_filter("rotation")
            else:
                await player.reset_filter()
            filters = {"rotation": {"rotationHz": 5}} if action == "add" else {}
            self.assertEqual(player.send.await_args_list, [
                call(method=RequestMethod.PATCH, data={"filters": filters}),
                call(method=RequestMethod.PATCH, data={"position": 13780}),
            ])
            self.assertEqual([msg.args[0]["op"] for msg in player._ipc_client.send.await_args_list], ["updateFilter"])
            self.assertTrue(player.is_playing)

    async def test_filter_must_not_seek_streams_or_guess_a_position(self):
        for case in ("radio", "live", "unseekable", "changed", "bad_position", "missing", "end", "off"):
            with self.subTest(case=case):
                player = self.filter_case()
                response = player.send.return_value
                if case == "radio":
                    player.current.source = "http"
                elif case == "live":
                    response["track"]["info"]["isStream"] = True
                elif case == "unseekable":
                    response["track"]["info"]["isSeekable"] = False
                elif case == "changed":
                    response["track"]["userData"]["playbackId"] = "previous"
                elif case == "bad_position":
                    response["state"]["position"] = True
                elif case == "missing":
                    response["track"] = None
                elif case == "end":
                    response["state"]["position"] = 59_999
                await player.add_filter(Rotation(), fast_apply=case != "off")
                player.send.assert_awaited_once_with(method=RequestMethod.PATCH, data={"filters": Rotation().payload})

    async def test_optional_refresh_failure_keeps_the_accepted_effect(self):
        player = self.filter_case()
        player.send.side_effect = [player.send.return_value, TimeoutError("private details")]
        await player.add_filter(Rotation())
        self.assertTrue(player.filters.has_filter(filter_tag="rotation"))
        self.assertEqual(player._ipc_client.send.await_args.args[0]["type"], "add")
        self.assertIn("AUDIO_FILTER_REFRESH_FAILED", player._logger.warning.call_args.args[0])
        self.assertNotIn("private details", str(player._logger.warning.call_args))

    async def test_manual_seek_during_filter_change_has_the_last_word(self):
        player = self.filter_case()
        started = asyncio.Event()
        proceed = asyncio.Event()
        async def send(method, data):
            if "filters" in data:
                started.set()
                await proceed.wait()
                return player.send.return_value
        player.send.side_effect = send
        async with asyncio.timeout(2):
            change = asyncio.create_task(player.add_filter(Rotation()))
            await started.wait()
            manual = asyncio.create_task(player.seek(42_000))
            await asyncio.sleep(0)
            proceed.set()
            await asyncio.gather(change, manual)
        self.assertEqual(player.send.await_args.kwargs["data"], {"position": 42_000})
        self.assertEqual(player._last_position, 42_000)

    async def test_stopped_track_cannot_be_refreshed_by_an_old_filter_response(self):
        player = self.filter_case()
        async def stop_during_request(method, data):
            player._current = None
            return player.send.return_value
        player.send.side_effect = stop_during_request
        await player.add_filter(Rotation())
        self.assertEqual(player.send.await_count, 1)

    def make_radio_player(self):
        from voicelink.radio import STATIONS, station_track
        player = self.make_timed_player()
        player._current = None
        player._track_failed = False
        player.guild.me = SimpleNamespace(voice=True)
        player.queue = Queue(30, False, player.get_msg)
        player.invoke_controller = AsyncMock()
        player.update_voice_status = AsyncMock()
        for key in ("radio-357", "rmf-fm"):
            encoded = station_track(STATIONS[key])
            player.queue.put(Track(track_id=encoded, info=Track.decode(encoded),
                                   requester=SimpleNamespace(bot=True, id=MEMBER_ID)))
        return player

    async def test_concurrent_requests_cannot_skip_a_resolving_station(self):
        player = self.make_radio_player()
        first, second = player.queue._queue
        resolving, ready = asyncio.Event(), asyncio.Event()

        async def resolve(node, track):
            if track is first:
                resolving.set()
                await ready.wait()
            return track.track_id

        with patch.object(Config(), "radio_urls", {first.uri, second.uri}), patch("voicelink.player.playback_id", resolve):
            start = asyncio.create_task(player.do_next())
            await asyncio.wait_for(resolving.wait(), 1)
            concurrent = asyncio.create_task(player.do_next())
            await asyncio.sleep(0)
            ready.set()
            await asyncio.wait_for(asyncio.gather(start, concurrent), 1)
        self.assertIs(player.current, first)
        self.assertIs(player.queue.get(), second)
        player.send.assert_awaited_once()

    async def test_failed_radio_before_subscription_notifies_requester_and_plays_next(self):
        player = self.make_radio_player()
        player._ipc_connection = False
        first, second = player.queue._queue
        with (
            patch.object(Config(), "radio_urls", {first.uri, second.uri}),
            patch("voicelink.player.playback_id", side_effect=[TimeoutError(), second.track_id]),
        ):
            await asyncio.wait_for(player.do_next(), 1)
        self.assertIs(player.current, second)
        player._ipc_client.send.assert_awaited_once()
        payload = player._ipc_client.send.await_args.args[0]
        self.assertEqual(payload["op"], "errorMsg")
        self.assertEqual(payload["userId"], str(MEMBER_ID))
        self.assertIn("RADIO_STREAM_UNAVAILABLE", payload["msg"])
        self.assertNotIn(first.uri, payload["msg"])
        self.assertIn(payload["msgArgs"][0], payload["msg"])

    async def test_queued_track_update_starts_from_the_track_position(self):
        for connected in (True, False):
            with self.subTest(connected=connected):
                player = self.make_timed_player()
                track, player._current = player.current, None
                player._is_connected = connected
                player.guild.me = SimpleNamespace(voice=True)
                player.queue = SimpleNamespace(get=Mock(return_value=track), _position=2)
                player._track_failed = False
                player.invoke_controller = AsyncMock()
                player.update_voice_status = AsyncMock()

                with patch("voicelink.player.time.time", return_value=101):
                    await asyncio.wait_for(player.do_next(), 1)
                    self.assertEqual(player.position, 7_000 if connected else 0)
                self.assertEqual(player._last_ping_update, 99_000)
                self.assertEqual(player._ipc_client.send.await_args.args[0]["currentPosition"], 7_000)

    async def test_paused_clock_freezes_at_the_confirmed_position_and_resume_ignores_paused_time(self):
        player = self.make_timed_player()
        player.send.side_effect = [{"state": {"position": 13_120}}, {}]
        with patch("voicelink.player.time.time", return_value=101) as clock:
            self.assertTrue(await player.set_pause(True))
            clock.return_value = 150
            self.assertEqual(player.position, 13_120)
            self.assertFalse(await player.set_pause(False))
            clock.return_value = 151
            self.assertEqual(player.position, 14_120)
        self.assertEqual(player._last_ping_update, 99_000)
        self.assertEqual([entry.args[0]["currentPosition"] for entry in player._ipc_client.send.await_args_list], [13_120, 13_120])

    async def test_pause_resume_and_stop_update_monitor_without_waiting_for_server_stats(self):
        player = self.make_timed_player()
        player._node.players = {1: player}
        monitor = player._node._cadence = Mock()
        await player.set_pause(True)
        monitor.set_active.assert_called_once_with(False)
        await player.set_pause(False)
        monitor.set_active.assert_called_with(True)
        await player.stop()
        monitor.set_active.assert_called_with(False)
        self.assertEqual(monitor.set_active.call_count, 3)

    async def test_failed_controls_leave_the_position_and_pause_state_unchanged(self):
        player = self.make_timed_player()
        player.send.side_effect = RuntimeError("rejected")
        with self.assertRaises(RuntimeError):
            await player.seek(25_000)
        with self.assertRaises(RuntimeError):
            await player.set_pause(True)
        self.assertFalse(player.is_paused)
        self.assertEqual((player._last_position, player._last_update, player._last_ping_update), (12_000, 100_000, 99_000))
        player._ipc_client.send.assert_not_awaited()

    async def test_ping_sample_timestamp_changes_only_on_a_player_update(self):
        player = self.make_timed_player()
        with patch("voicelink.player.time.time", return_value=101) as clock:
            await player._update_state({"state": {"connected": True, "position": 13_000, "ping": 14}})
            clock.return_value = 103
            await player.seek(5_000)
        self.assertEqual(player._ping, 14)
        self.assertEqual(player._last_ping_update, 101_000)
        self.assertEqual(player._last_update, 103_000)

    async def test_voice_diagnostics_keep_short_ping_peaks_and_detect_connection_transitions(self):
        player = self.make_timed_player()
        for connected, ping in [(True, 14), (True, 318), (True, 20), (False, -1), (True, 18)]:
            await player._update_state({"state": {"connected": connected, "position": 13000, "ping": ping}})
        self.assertEqual(player._peak_ping, 318)
        messages = [call.args[0] for call in player._logger.method_calls if call.args]
        self.assertEqual(sum(m.startswith("AUDIO_VOICE_STATE") for m in messages), 2)
        self.assertEqual(sum(m.startswith("AUDIO_VOICE_PING") for m in messages), 1)

    async def test_voice_disconnect_keeps_the_last_confirmed_position(self):
        player = self.make_timed_player()
        await player._update_state({"state": {"connected": False, "position": 0, "ping": -1}})
        self.assertEqual(player._last_position, 12000)
        await player._update_state({"state": {"connected": True, "position": 0, "ping": 14}})
        self.assertEqual(player._last_position, 0)

    async def test_changed_voice_during_outage_is_sent_once_after_resume(self):
        player = self.make_player()
        player._current = None
        await player.on_voice_state_update({"channel_id": "555", "session_id": "test-session"})
        player.send.side_effect = [NodeNotAvailable("offline"), None]
        await player.on_voice_server_update({"endpoint": "voice.example", "token": "test-voice-credential"})
        self.assertTrue(player._pending_voice)
        node = SimpleNamespace(players={42: player}, _logger=Mock())
        await Node._continue_pending_players(node, "test-incident")
        await Node._continue_pending_players(node, "test-incident")
        self.assertFalse(player._pending_voice)
        self.assertEqual(player.send.await_count, 2)
        self.assertEqual(player.send.await_args.kwargs["data"]["voice"]["endpoint"], "voice.example")

    async def test_retry_after_a_failed_voice_patch_uses_the_same_session(self):
        player = self.make_player()
        await player.on_voice_state_update({"channel_id": "555", "session_id": "test-session"})
        server = {"endpoint": "voice.example", "token": "test-voice-credential"}
        player.send.side_effect = [RuntimeError(), None]
        with self.assertRaises(RuntimeError):
            await player.on_voice_server_update(server)
        await player.on_voice_server_update(server)
        self.assertEqual(player.send.await_count, 2)

    async def test_control_log_does_not_expose_track_or_connection_values(self):
        player = self.make_timed_player()
        player._node._session_id = "private-session"
        player._node.send = AsyncMock(return_value={})
        await Player.send(player, RequestMethod.PATCH, data={"voice": {"token": "private-token"}})
        await Player.send(player, RequestMethod.PATCH, data={"volume": 24})
        self.assertIn("AUDIO_CONTROL", str(player._logger.mock_calls))
        self.assertIn("24", str(player._logger.mock_calls))
        self.assertNotIn("private", str(player._logger.mock_calls))

    def test_running_clock_does_not_wrap_before_the_end_event(self):
        player = self.make_timed_player()
        with patch("voicelink.player.time.time", return_value=200):
            self.assertEqual(player.position, player.current.length)

    async def test_lavalink_reconnect_restores_existing_voice_and_paused_playback(self):
        player = self.make_player()
        player._voice_state = {
            "sessionId": "test-session",
            "event": {"endpoint": "voice.example", "token": "test-voice-credential"},
        }
        player._current = SimpleNamespace(length=2000, end_time=None, is_stream=False)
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
        player.play.assert_awaited_once_with(track=player.current, start=1500, restore_state=True)
        player.set_pause.assert_not_awaited()
        player.teardown.assert_not_awaited()

    async def test_duplicate_voice_updates_only_dispatch_once_until_credentials_change(self):
        player = self.make_player()
        state = {"channel_id": "555", "session_id": "test-session"}
        server = {"endpoint": "voice.example", "token": "test-voice-credential"}
        await player.on_voice_state_update(state)
        await asyncio.gather(player.on_voice_server_update(server), player.on_voice_server_update(server))
        await player.on_voice_state_update({**state, "self_mute": True})
        self.assertEqual(player.send.await_count, 1)
        await player.on_voice_server_update({**server, "token": "second-voice-credential"})
        self.assertEqual(player.send.await_count, 2)
        await player._dispatch_voice_update(force=True)
        self.assertEqual(player.send.await_count, 3)

    async def test_unavailable_audio_node_keeps_the_queued_item(self):
        player = self.make_radio_player()
        player._node._available = False
        first = player.queue._queue[0]
        await player.do_next()
        self.assertTrue(player._pending_next)
        self.assertEqual(player.queue._position, 0)
        player._node._available = True
        with patch.object(Config(), "radio_urls", {first.uri}), patch("voicelink.player.playback_id", return_value="radio"):
            await player.do_next()
        self.assertIs(first, player.current)
        self.assertFalse(player._pending_next)

    async def test_play_honors_saved_volume_and_reconnect_is_atomic(self):
        player = self.make_timed_player()
        player.queue = Queue(30, False, player.get_msg)
        player.queue.put(player.current)
        player.queue.get()
        player._volume = 37
        await player.play(player.current)
        initial = player.send.await_args.kwargs["data"]
        self.assertEqual(initial["volume"], 37)
        player._filters = Filters()
        player._filters.add_filter(filter=Tremolo(depth=0.5, frequency=2))
        player._paused = True
        await player.play(player.current, start=1500, restore_state=True)
        recovered = player.send.await_args.kwargs["data"]
        self.assertEqual(recovered["position"], 1500)
        self.assertTrue(recovered["paused"])
        self.assertEqual(recovered["volume"], 37)
        self.assertEqual(recovered["filters"], player.filters.get_all_payloads())
        self.assertEqual(player.send.await_count, 2)

    async def test_previous_end_event_cannot_stop_a_new_play_of_the_same_track(self):
        player = self.make_timed_player()
        player._bot = Mock()
        player._ending_track = player.current
        await player.play(player.current)
        old = player.send.await_args.kwargs["data"]["track"]
        await player.play(player.current)
        current = player.send.await_args.kwargs["data"]["track"]
        self.assertNotEqual(old["userData"], current["userData"])
        event = {"type": "TrackEndEvent", "reason": "finished"}
        await player._dispatch_event({**event, "track": old})
        self.assertIsNotNone(player.current)
        player._bot.dispatch.assert_not_called()
        await player._dispatch_event({**event, "track": current})
        self.assertIsNone(player.current)
        player._bot.dispatch.assert_called_once()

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
            _ipc_client=SimpleNamespace(is_connected=True), _update_empty_channel_timer=Mock(),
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

    async def test_live_redirect_is_resolved_for_playback_without_changing_the_shared_station(self):
        from voicelink.radio import STATIONS, station_track
        station = STATIONS["radio-357"]
        encoded = station_track(station)
        track = Track(track_id=encoded, info=Track.decode(encoded), requester=None)
        target = "https://cdn.example/live"
        stream_info = {**track.info, "identifier": target, "uri": target}
        self.node.send.return_value = {"loadType": "track", "data": {"encoded": "temporary", "info": stream_info}}
        self.node.get_tracks = lambda *a, **kw: Node.get_tracks(self.node, *a, **kw)
        self.node.yt_ratelimit = None
        player = SimpleNamespace(_node=self.node, send=AsyncMock(), guild=SimpleNamespace(name="Test", id=GUILD_ID),
                                 _logger=Mock(), volume=100, _play_lock=asyncio.Lock(),
                                 _invalidate_recommendations=Mock())
        player._set_playback = MethodType(Player._set_playback, player)
        with patch.object(Config(), "radio_urls", {station["url"]}):
            await Player.play(player, track)
        self.assertEqual(player.send.await_args.kwargs["data"]["track"]["encoded"], "temporary")
        self.assertEqual(track.track_id, encoded)
        self.assertEqual(track.uri, station["url"])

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
            _invalidate_recommendations=Mock(),
            volume=100, _play_lock=asyncio.Lock(),
            _logger=Mock(), channel=SimpleNamespace(members=[]), is_ipc_connected=False,
        )
        player._set_playback = MethodType(Player._set_playback, player)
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
