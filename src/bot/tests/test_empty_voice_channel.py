import asyncio
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from discord import ChannelType
from cogs.listeners import Listeners
from voicelink import Config, NodePool, Player, Track
from voicelink.enums import RequestMethod


class EmptyVoiceChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop = asyncio.get_running_loop()
        self.loop.set_debug(False)
        clock = self.loop.time
        self.elapsed = 0
        self.enterContext(patch.object(self.loop, "time", lambda: clock() + self.elapsed))
        self.enterContext(patch.object(Config(), "timer_settings", {"inactive_player_cleanup": 120}))
        self.store_settings = self.enterContext(
            patch("voicelink.player.MongoDBHandler.update_settings", new_callable=AsyncMock)
        )

        self.voice_requests = []
        self.guild = SimpleNamespace(id=Config().guild_id, name="Test", voice_client=None)
        self.guild.change_voice_state = self.change_voice_state
        self.person = self.member(1, deaf=True)
        self.bot_member = self.member(2, bot=True, deaf=True)
        self.other_bot = self.member(3, bot=True, deaf=False)
        self.channel = SimpleNamespace(id=55, name="Music", guild=self.guild, members=[])
        self.other_channel = SimpleNamespace(id=56, name="Studio", guild=self.guild, members=[])
        channels = {channel.id: channel for channel in (self.channel, self.other_channel)}
        self.guild.get_channel = channels.get
        self.guild.me = self.bot_member

        ipc = SimpleNamespace(_is_connected=False, send=AsyncMock())
        bot = SimpleNamespace(loop=self.loop, ipc_client=ipc, user=self.bot_member)
        node = SimpleNamespace(_available=True, _players={}, _logger=logging.getLogger("vocard.test.voice"),
                               _session_id="test", yt_ratelimit=None, send=AsyncMock())
        context = SimpleNamespace(author=self.person)
        with patch.object(NodePool, "get_node", return_value=node):
            self.player = Player(bot, self.channel, context, {"stage_announce_template": "", "controller": False})
        self.player.cleanup = self.clear_voice_client
        self.guild.voice_client = self.player

    def member(self, id, *, bot=False, deaf=False):
        return SimpleNamespace(id=id, name=str(id), guild=self.guild, bot=bot,
                               voice=SimpleNamespace(channel=None, self_deaf=deaf),
                               display_avatar=SimpleNamespace(url="avatar"))

    async def change_voice_state(self, *, channel, **kwargs):
        self.voice_requests.append(channel)

    def clear_voice_client(self):
        self.guild.voice_client = None

    async def advance(self, seconds):
        await asyncio.sleep(0)
        self.elapsed += seconds
        for _ in range(12):
            await asyncio.sleep(0)

    def cache_voice(self, member, channel):
        before = member.voice.channel
        if before:
            before.members.remove(member)
        member.voice.channel = channel
        if channel:
            channel.members.append(member)
        return SimpleNamespace(channel=before), SimpleNamespace(channel=channel)

    async def move_member(self, member, channel):
        before, after = self.cache_voice(member, channel)
        await Listeners.on_voice_state_update(None, member, before, after)

    async def bot_voice_event(self):
        channel = self.bot_member.voice.channel
        await self.player.on_voice_state_update({"channel_id": str(channel.id) if channel else None,
                                                 "session_id": "voice-session"})

    async def move_bot(self, channel):
        self.cache_voice(self.bot_member, channel)
        await self.bot_voice_event()

    async def connect(self, *, humans=True):
        if humans:
            self.cache_voice(self.person, self.channel)
        await self.player.connect(timeout=1, reconnect=True)
        await self.move_bot(self.channel)

    def play(self, source, *, paused=False):
        track = Track(track_id="stream", requester=self.person, info={"sourceName": source, "isStream": source == "http"})
        self.player._current = track
        self.player._paused = paused

    def assert_connected(self):
        self.assertIs(self.guild.voice_client, self.player)
        self.assertNotIn(None, self.voice_requests)

    def assert_disconnected(self):
        self.assertTrue(self.guild.voice_client is None, "Discord still has a registered voice client")
        self.assertIsNone(self.player.channel)
        self.assertEqual(self.voice_requests.count(None), 1)
        self.assertNotIn(self.guild.id, self.player.node._players)

    async def test_empty_radio_channel_disconnects_at_a_minute_with_24_7_enabled(self):
        await self.connect()
        self.player.settings["24/7"] = True
        self.play("http")
        self.cache_voice(self.other_bot, self.channel)
        await self.move_member(self.person, None)
        await self.advance(59)
        self.assert_connected()
        await self.advance(1.01)
        self.assert_disconnected()

    async def test_empty_paused_music_channel_disconnects(self):
        await self.connect()
        self.play("youtube", paused=True)
        await self.move_member(self.person, None)
        await self.advance(60.01)
        self.assert_disconnected()

    async def test_deaf_person_returning_cancels_the_countdown_and_leaving_restarts_it(self):
        await self.connect()
        self.play("youtube")
        await self.move_member(self.person, None)
        await self.advance(50)
        await self.move_member(self.person, self.channel)
        await self.advance(30)
        self.assert_connected()
        await self.move_member(self.person, None)
        await self.advance(59)
        self.assert_connected()
        await self.advance(1.01)
        self.assert_disconnected()

    async def test_track_end_does_not_restart_the_empty_channel_countdown(self):
        await self.connect()
        self.play("youtube")
        await self.move_member(self.person, None)
        await self.advance(45)
        self.player._current = None
        await Listeners.on_voicelink_track_end(None, self.player, None, None)
        await self.advance(15.01)
        self.assert_disconnected()

    async def test_initial_connection_to_an_empty_channel_starts_countdown(self):
        await self.connect(humans=False)
        await self.advance(60.01)
        self.assert_disconnected()

    async def test_moving_the_bot_starts_a_new_countdown_for_the_destination_channel(self):
        await self.connect(humans=False)
        await self.advance(50)
        await self.move_bot(self.other_channel)
        await self.advance(59)
        self.assert_connected()
        await self.advance(1.01)
        self.assert_disconnected()

    async def test_gateway_cache_prevents_expiry_when_person_returns_before_listener_runs(self):
        await self.connect()
        self.play("youtube")
        await self.move_member(self.person, None)
        await self.advance(59)
        self.cache_voice(self.person, self.channel)
        await self.advance(1.01)
        self.assert_connected()

    async def test_uncached_voice_state_blocks_departure_until_its_member_leaves(self):
        await self.connect(humans=False)
        await self.advance(59)
        self.channel.voice_states = {self.bot_member.id: self.bot_member.voice, self.person.id: self.person.voice}
        await self.advance(1.01)
        self.assert_connected()
        self.cache_voice(self.person, self.channel)
        del self.channel.voice_states[self.person.id]
        await self.move_member(self.person, None)
        await self.advance(60.01)
        self.assert_disconnected()

    async def test_gateway_cache_prevents_expiry_when_bot_moves_before_protocol_callback_runs(self):
        await self.connect(humans=False)
        await self.advance(59)
        self.cache_voice(self.bot_member, self.other_channel)
        await self.advance(1.01)
        self.assert_connected()
        await self.bot_voice_event()
        await self.advance(60.01)
        self.assert_disconnected()

    async def test_an_expiring_countdown_cannot_disconnect_a_replacement_player(self):
        await self.connect()
        await self.move_member(self.person, None)
        replacement = object()
        self.guild.voice_client = self.player.node._players[self.guild.id] = replacement
        await self.advance(60.01)
        self.assertIs(self.guild.voice_client, replacement)
        self.assertIs(self.player.node._players[self.guild.id], replacement)
        self.assertNotIn(None, self.voice_requests)

    async def test_disconnecting_from_discord_cancels_the_countdown(self):
        await self.connect()
        await self.move_member(self.person, None)
        await self.move_bot(None)
        await self.advance(60.01)
        self.assert_disconnected()

    async def test_shorter_idle_timeout_does_not_disconnect_an_empty_channel_early(self):
        self.enterContext(patch.object(Config(), "timer_settings", {"inactive_player_cleanup": 10}))
        await self.connect()
        await self.player.do_next()
        await self.advance(9)
        await self.move_member(self.person, None)
        await self.advance(50)
        self.assert_connected()
        await self.advance(10.01)
        self.assert_disconnected()

    async def test_idle_player_with_humans_still_uses_configured_timeout(self):
        await self.connect()
        await self.player.do_next()
        await self.advance(119)
        self.assert_connected()
        await self.advance(1.01)
        self.assert_disconnected()

    async def test_gateway_leave_confirmation_does_not_duplicate_cleanup(self):
        await self.connect(humans=False)
        self.channel.type = ChannelType.voice
        self.channel.edit = AsyncMock()
        self.player.settings["stage_announce_template"] = "Music"

        async def change_voice_state(*, channel):
            await self.change_voice_state(channel=channel)
            await self.move_bot(None)

        self.guild.change_voice_state = change_voice_state
        await self.advance(60.01)
        self.assert_disconnected()
        self.store_settings.assert_awaited_once()
        self.channel.edit.assert_awaited_once_with(status=None)
        self.assertEqual(self.player.node.send.await_args.args[0], RequestMethod.DELETE)

    async def test_failed_gateway_request_is_retried_without_forgetting_the_player(self):
        await self.connect(humans=False)
        leave_failed = False

        async def change_voice_state(*, channel):
            nonlocal leave_failed
            if not leave_failed:
                leave_failed = True
                raise ConnectionError("test gateway failure")
            await self.change_voice_state(channel=channel)

        self.guild.change_voice_state = change_voice_state
        with self.assertLogs("vocard.test.voice", level="WARNING") as records:
            await self.advance(60.01)
        self.assertIn("reason=empty_channel error=ConnectionError", records.output[0])
        self.assert_connected()
        self.store_settings.assert_not_awaited()
        await self.advance(10.01)
        self.assert_disconnected()

    async def test_failed_transition_cleanup_does_not_leave_a_stale_player(self):
        await self.connect(humans=False)
        self.player._dj_transition.cancel = AsyncMock(side_effect=RuntimeError("test cleanup failure"))
        with self.assertLogs("vocard.test.voice", level="WARNING"):
            await self.advance(60.01)
        self.assert_disconnected()
