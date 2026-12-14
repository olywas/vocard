import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from cogs.basic import Basic
from voicelink import LangHandler, MongoDBHandler


NOW = 1_800_000_000.0
GUILD = 123456789012345678
LOCALES = Path(__file__).resolve().parents[1] / "langs"


class PingCommandTests(unittest.IsolatedAsyncioTestCase):
    async def render(self, language="EN", player=None, gateway_latency=0.1328, gateway_open=True):
        catalogs = {
            path.stem: LangHandler._flatten_json(json.loads(path.read_text(encoding="utf-8")))
            for path in LOCALES.glob("*.json")
        }
        bot = SimpleNamespace(latency=gateway_latency, ws=SimpleNamespace(open=gateway_open) if gateway_open is not None else None)
        ctx = SimpleNamespace(guild=SimpleNamespace(id=GUILD, voice_client=player))
        with patch.object(LangHandler, "_langs", catalogs), patch.object(
            MongoDBHandler, "get_settings", new=AsyncMock(return_value={"lang": language})
        ), patch("cogs.basic.time", return_value=NOW, create=True), patch("cogs.basic.dispatch_message", new=AsyncMock()) as send:
            await Basic.ping.callback(SimpleNamespace(bot=bot), ctx)
        send.assert_awaited_once()
        actual_ctx, embed = send.await_args.args
        self.assertIs(actual_ctx, ctx)
        self.assertIsInstance(embed, discord.Embed)
        self.assertEqual(len(embed.fields), 2)
        return tuple(field.value for field in embed.fields)

    def player(self, **overrides):
        defaults = dict(
            is_connected=True, is_playing=False, channel=SimpleNamespace(rtc_region="rotterdam"),
            _ping=37, _last_ping_update=NOW * 1000 - 20_000, ping=0.04,
            node=SimpleNamespace(_identifier="Test", player_count=1),
        )
        return SimpleNamespace(**(defaults | overrides))

    async def test_polish_uses_milliseconds_and_channel_setting(self):
        guild, voice = await self.render("PL", self.player())
        self.assertIn("133 ms", guild)
        self.assertIn("37 ms", voice)
        self.assertIn("rotterdam", voice)
        self.assertNotIn("St Louis", guild)
        self.assertNotIn("0/0", guild)
        self.assertNotIn("40 ms", voice)
        self.assertIn("bramy", guild)
        self.assertIn("głosowego", voice)
        self.assertIn("Węzeł: Test", voice)
        self.assertIn("Odtwarzacze: 1", voice)

    async def test_english_reports_automatic_region_while_connected_but_idle(self):
        gateway, voice = await self.render(player=self.player(channel=SimpleNamespace(rtc_region=None)))
        self.assertIn("133 ms", gateway)
        self.assertIn("Gateway", gateway)
        self.assertIn("37 ms", voice)
        self.assertIn("Automatic", voice)
        self.assertIn("Node: Test", voice)
        self.assertIn("Players: 1", voice)
        self.assertNotIn("None", voice)

    async def test_no_voice_connection_and_closed_gateway(self):
        for player in (None, self.player(is_connected=False), self.player(channel=None)):
            with self.subTest(player=player):
                gateway, voice = await self.render(player=player, gateway_open=False)
                self.assertIn("Unavailable", gateway)
                self.assertNotIn("133 ms", gateway)
                self.assertIn("Not connected", voice)
                self.assertNotIn("rotterdam", voice)
                self.assertNotIn("37 ms", voice)

    async def test_polish_no_gateway_socket_and_no_voice_connection(self):
        gateway, voice = await self.render("PL", gateway_open=None)
        self.assertIn("Brak danych", gateway)
        self.assertIn("Brak połączenia z kanałem głosowym", voice)

    async def test_missing_stale_invalid_or_future_voice_ping_preserves_setting(self):
        for patch_values in (
            {"_last_ping_update": NOW * 1000 - 30_001},
            {"_last_ping_update": NOW * 1000 + 1},
            {"_last_ping_update": None},
            {"_last_ping_update": 0},
            {"_ping": -1},
            {"_ping": None},
            {"_ping": True},
        ):
            with self.subTest(patch_values=patch_values):
                _, voice = await self.render(player=self.player(**patch_values))
                self.assertIn("Unavailable", voice)
                self.assertIn("rotterdam", voice)
                self.assertNotIn("37 ms", voice)

    async def test_unavailable_gateway_and_region_never_show_sentinels(self):
        for latency in (None, -1.0, float("nan"), float("inf")):
            with self.subTest(latency=latency):
                gateway, voice = await self.render(player=self.player(channel=SimpleNamespace()), gateway_latency=latency)
                self.assertIn("Unavailable", gateway)
                self.assertIn("37 ms", voice)
                self.assertIn("Unavailable", voice)
                self.assertNotIn("Automatic", voice)

    async def test_default_zero_voice_ping_is_unavailable_but_zero_gateway_ping_is_valid(self):
        gateway, voice = await self.render(player=self.player(_ping=0), gateway_latency=0.0)
        self.assertIn("0 ms", gateway)
        self.assertIn("Unavailable", voice)
        self.assertNotIn("0 ms", voice)

    async def test_positive_voice_ping_is_valid_at_the_freshness_boundary(self):
        _, voice = await self.render(player=self.player(_last_ping_update=NOW * 1000 - 30_000))
        self.assertIn("37 ms", voice)

    async def test_node_details_are_independent_and_only_shown_when_known(self):
        for node in (None, SimpleNamespace(_identifier="", player_count=-1)):
            with self.subTest(node=node):
                _, voice = await self.render(player=self.player(node=node))
                self.assertNotIn("Node:", voice)
                self.assertNotIn("Players:", voice)
        _, voice = await self.render(player=self.player(node=SimpleNamespace(player_count=0)))
        self.assertNotIn("Node:", voice)
        self.assertIn("Players: 0", voice)

    async def test_existing_catalogs_render_without_losing_ping_locale_keys(self):
        for path in sorted(LOCALES.glob("*.json")):
            with self.subTest(locale=path.stem):
                gateway, voice = await self.render(path.stem, self.player())
                self.assertIn("133 ms", gateway)
                self.assertIn("37 ms", voice)
                self.assertNotIn("Not found!", gateway + voice)
                legacy = json.loads(path.read_text(encoding="utf-8"))["ping"]
                self.assertIn(legacy["node"].format("Test"), voice)
                self.assertIn(legacy["players"].format(1), voice)
                self.assertTrue(legacy["field1"].format("0", "1", 0.13, "", "test"))
                self.assertTrue(legacy["field2"].format("test", 0.037, 1, "test"))
