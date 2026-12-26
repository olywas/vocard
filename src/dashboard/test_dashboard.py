import asyncio
import json
import os
import re
import unittest
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from quart.testing import WebsocketResponseError
from quart.testing.connections import WebsocketDisconnectError

ORIGIN = "https://panel.example.test"
GUILD_ID = "123456789012345600"
OTHER_GUILD = "223456789012345678"
USER_ID = "323456789012345678"
BOT_ID = "423456789012345678"
ACCESS_TOKEN = "fixture-discord-access-token"
BOT_PASSWORD = "fixture-internal-password"
AUDIO_REPORT = "/api/audio-report"
AUDIO_DOWNLOAD = "/api/audio-report/download"

with patch.dict(os.environ, {
    "VOCARD_GUILD_ID": GUILD_ID,
    "PASSWORD": BOT_PASSWORD,
    "CLIENT_ID": BOT_ID,
    "CLIENT_SECRET_ID": "fixture-discord-client-secret",
    "SECRET_KEY": "fixture-quart-secret-for-integration-tests",
    "REDIRECT_URL": f"{ORIGIN}/callback",
}):
    os.environ.pop("VOCARD_RELEASE", None)
    import main
    from objects import BotPool, UserPool


class DashboardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.object(main, "_audio_report", main._AudioRead()))
        self.enterContext(patch.object(main, "_live_read", main._AudioRead()))
        self.enterContext(patch.object(main, "pending_logins", {}))
        self.enterContext(patch.object(UserPool, "_users", {}))
        self.enterContext(patch.object(UserPool, "_sessions", {}))
        self.enterContext(patch.object(BotPool, "_bots", {}))
        self.client = main.app.test_client()
        self.guilds = [{
            "id": GUILD_ID, "name": "Test server", "icon": None, "banner": None,
            "owner": False, "permissions": "32",
        }, {
            "id": OTHER_GUILD, "name": "Different server", "icon": None, "banner": None,
            "owner": True, "permissions": "1275593889",
        }]

        async def discord_api(url, method="GET", data=None, headers=None):
            self.discord_calls.append((url, method))
            if url.endswith("/oauth2/token") and method == "POST":
                self.assertEqual(data["redirect_uri"], f"{ORIGIN}/callback")
                return {"access_token": ACCESS_TOKEN, "token_type": "Bearer", "expires_in": 3600,
                        "scope": "identify guilds", "refresh_token": "fixture-discord-refresh-token"}
            if headers == {"Authorization": f"Bearer {ACCESS_TOKEN}"}:
                if url.endswith("/users/@me"):
                    return {"id": USER_ID, "global_name": "Test Listener", "username": "listener",
                            "avatar": "fixture-avatar", "locale": "en-US"}
                if url.endswith("/users/@me/guilds"):
                    return self.guilds
            raise AssertionError(f"Nieoczekiwane żądanie testowe {method} {url}")

        self.discord_calls = []
        self.enterContext(patch.object(main, "requests_api", side_effect=discord_api))

    async def begin_login(self, client=None):
        client = client or self.client
        response = await client.get("/login", scheme="https")
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlsplit(response.location).query)
        return response, query

    async def finish_login(self, state, client=None):
        client = client or self.client
        return await client.get("/callback", scheme="https", query_string={
            "code": "fixture-authorization-code", "state": state, "iss": "https://discord.com",
        })

    async def login(self):
        _, query = await self.begin_login()
        self.assertIn("state", query)
        response = await self.finish_login(query["state"][0])
        self.assertEqual(response.status_code, 302)
        return response

    def report_directories(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        audio, jvm = root / "audio", root / "jvm"
        audio.mkdir(mode=0o700)
        jvm.mkdir(mode=0o700)
        self.enterContext(patch.multiple(main, create=True, AUDIO_REPORT_DIR=audio, JVM_REPORT_DIR=jvm))
        return audio, jvm

    async def assert_report_error(self, url, status, code):
        response = await self.client.get(url, scheme="https")
        self.assertEqual(response.status_code, status)
        payload = await response.get_json()
        self.assertEqual(payload, {"code": code, "reference": payload["reference"]})
        self.assertRegex(payload["reference"], r"^[a-f0-9]{32}$")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertNotIn("Content-Disposition", response.headers)

    async def test_stream_requires_membership_and_discord_verification(self):
        path = AUDIO_REPORT + "/live"
        await self.assert_report_error(path, 401, "AUDIO_REPORT_SIGN_IN_REQUIRED")
        await self.login()
        self.guilds[0]["permissions"] = "0"
        await self.assert_report_error(path, 403, "AUDIO_REPORT_ACCESS_DENIED")
        with patch.object(main, "discord_guild", return_value=(None, False)):
            await self.assert_report_error(path, 503, "AUDIO_REPORT_ACCESS_UNAVAILABLE")

    async def test_live_history_download_and_stream_revoke(self):
        import audio_live
        audio, jvm = self.report_directories()
        await self.login()
        with patch.object(audio_live, "RELEASE", "1.1.9-beta.1"):
            audio_live.write_sample({"quiet_max_ms": 229, "token": "private", "playing": True,
                                     "sender_wait_ms": 72.771, "sender_slices": 50, "sender_tid": 1234},
                                    path=audio, jvm=jvm)
        history = await self.client.get(AUDIO_REPORT, scheme="https")
        rows = (await history.get_json())["events"]
        self.assertEqual(len(rows), 1)
        row, = rows
        self.assertEqual(row["event"], "AUDIO_LIVE")
        self.assertEqual(row["version"], "1.1.9-beta.1")
        self.assertEqual(row["quiet_max_ms"], 229)
        self.assertEqual(row["sender_wait_ms"], 72.771)
        self.assertEqual(row["sender_slices"], 50)
        self.assertNotIn("sender_tid", row)
        self.assertNotIn("token", row)
        download = await self.client.get(AUDIO_DOWNLOAD, scheme="https")
        self.assertEqual(json.loads(await download.get_data()), row)
        async with self.client.request(AUDIO_REPORT + "/live", method="GET", scheme="https",
                                       headers={"Accept": "text/event-stream"}) as stream:
            await stream.send_complete()
            with patch.object(main, "LIVE_ACCESS_SECONDS", 0):
                data = await asyncio.wait_for(stream.receive(), 2)
                self.assertEqual(stream.status_code, 200)
                self.assertIn("text/event-stream", stream.headers["content-type"])
                self.assertEqual(stream.headers["cache-control"], "no-store")
                self.assertIn(row, json.loads(data.decode().removeprefix("data:"))["events"])
                self.guilds[0] = {**self.guilds[0], "permissions": "0"}
                failure = await asyncio.wait_for(stream.receive(), 2)
                self.assertIn(b"event: problem", failure)
                self.assertIn(b"AUDIO_REPORT_ACCESS_DENIED", failure)
                self.assertNotIn(b"AUDIO_LIVE", failure)

    async def test_concurrent_live_streams_share_one_read(self):
        from audio_live import write_sample
        audio, jvm = self.report_directories()
        write_sample({"quiet_max_ms": 229}, path=audio, jvm=jvm)
        await self.login()
        path = AUDIO_REPORT + "/live"
        with patch.object(main, "_live_batch", wraps=main._live_batch) as read:
            async with (
                self.client.request(path, method="GET", scheme="https") as first,
                self.client.request(path, method="GET", scheme="https") as second,
            ):
                await asyncio.gather(first.send_complete(), second.send_complete())
                responses = await asyncio.wait_for(asyncio.gather(first.receive(), second.receive()), 2)
                for response in responses:
                    payload = json.loads(response.decode().removeprefix("data:"))
                    self.assertEqual(payload["events"][0]["quiet_max_ms"], 229)
                self.assertEqual(read.call_count, 1)
                await asyncio.gather(first.disconnect(), second.disconnect())

    async def test_finished_audio_reads_release_results_without_another_request(self):
        self.report_directories()
        with patch.object(main, 'AUDIO_REPORT_TTL', 0.02), patch.object(main, 'LIVE_BATCH_TTL', 0.02):
            await asyncio.gather(main._audio_snapshot(), main._shared_live_batch())
            await asyncio.sleep(0.06)
            self.assertIsNone(main._audio_report.task)
            self.assertIsNone(main._live_read.task)

    async def test_live_stream_timeout_does_not_replace_a_running_read(self):
        await self.login()
        user = next(iter(UserPool._sessions.values()))
        release = Event()
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def slow_read():
            loop.call_soon_threadsafe(started.set)
            release.wait(2)
            return datetime.now(timezone.utc), []

        with patch.object(main, "_live_batch", side_effect=slow_read) as read:
            try:
                with patch.object(main, "AUDIO_REPORT_TIMEOUT", 0.05):
                    for _ in range(2):
                        async with aclosing(main._audio_stream(user)) as stream:
                            self.assertIn(b"AUDIO_REPORT_READ_FAILED", await anext(stream))
                await asyncio.wait_for(started.wait(), 1)
                self.assertEqual(read.call_count, 1)
            finally:
                release.set()

    async def test_first_jvm_pause_uses_beta_release_across_report_endpoints(self):
        _, jvm = self.report_directories()
        await self.login()
        stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        (jvm / "pauses.log").write_text(f"[{stamp[:23]}+0000][gc] GC(7) Pause Full 31.250ms\n")

        with patch.dict(main.app.jinja_env.globals, {"asset_version": "1.1.9-beta.1"}):
            overview = await self.client.get(AUDIO_REPORT, scheme="https")
            self.assertEqual(overview.status_code, 200)
            rows = (await overview.get_json())["events"]
            self.assertEqual([(row["event"], row.get("version")) for row in rows],
                             [("AUDIO_JVM_PAUSE", "1.1.9-beta.1")])

            download = await self.client.get(AUDIO_DOWNLOAD, scheme="https")
            self.assertEqual(download.status_code, 200)
            self.assertEqual([json.loads(line) for line in (await download.get_data()).splitlines()], rows)

            async with self.client.request(AUDIO_REPORT + "/live", method="GET", scheme="https",
                                           headers={"Accept": "text/event-stream"}) as stream:
                await stream.send_complete()
                data = await asyncio.wait_for(stream.receive(), 2)
                await stream.disconnect()
                self.assertEqual(stream.status_code, 200)
                self.assertEqual(json.loads(data.decode().removeprefix("data:"))["events"], rows)

    async def test_unavailable_optional_pause_log_keeps_sample_stream_and_export(self):
        from audio_live import write_sample
        audio, jvm = self.report_directories()
        await self.login()
        write_sample({"quiet_max_ms": 229}, path=audio, jvm=jvm)
        bad = jvm / "pauses.log"
        bad.write_text("private")
        bad.chmod(0o664)
        overview = await self.client.get(AUDIO_REPORT, scheme="https")
        self.assertEqual(overview.status_code, 200)
        rows = (await overview.get_json())["events"]
        self.assertEqual({row["event"] for row in rows}, {"AUDIO_LIVE", "AUDIO_JVM_REPORT_UNAVAILABLE"})
        self.assertNotIn("private", json.dumps(rows))
        download = await self.client.get(AUDIO_DOWNLOAD, scheme="https")
        self.assertEqual(rows, [json.loads(line) for line in (await download.get_data()).splitlines()])
        self.assertEqual(rows, sorted(main._live_batch()[1], key=lambda row: row["time"]))

    async def test_live_stream_stops_on_local_logout(self):
        self.report_directories()
        await self.login()
        async with self.client.request(AUDIO_REPORT + "/live", method="GET", scheme="https",
                                       headers={"Accept": "text/event-stream"}) as stream:
            await stream.send_complete()
            await asyncio.wait_for(stream.receive(), 2)
            UserPool.remove(next(iter(UserPool._sessions.values())))
            failure = await asyncio.wait_for(stream.receive(), 2)
            self.assertIn(b"AUDIO_REPORT_SIGN_IN_REQUIRED", failure)

    async def test_audio_report_requires_a_session_on_both_routes(self):
        for url in (AUDIO_REPORT, AUDIO_DOWNLOAD):
            with self.subTest(url=url):
                await self.assert_report_error(url, 401, "AUDIO_REPORT_SIGN_IN_REQUIRED")

    async def test_audio_report_requires_permission_on_the_configured_guild(self):
        self.guilds[0]["permissions"] = "0"
        await self.login()
        for url in (AUDIO_REPORT, AUDIO_DOWNLOAD):
            with self.subTest(url=url):
                await self.assert_report_error(url, 403, "AUDIO_REPORT_ACCESS_DENIED")

    async def test_audio_report_rechecks_a_previously_authorized_role(self):
        self.report_directories()
        await self.login()
        self.assertEqual((await self.client.get(AUDIO_REPORT, scheme="https")).status_code, 200)
        self.guilds[0] = {**self.guilds[0], "permissions": "0"}
        await self.assert_report_error(AUDIO_DOWNLOAD, 403, "AUDIO_REPORT_ACCESS_DENIED")

    async def test_audio_report_rechecks_previously_authorized_membership(self):
        await self.login()
        self.guilds.pop(0)
        await self.assert_report_error(AUDIO_REPORT, 403, "AUDIO_REPORT_ACCESS_DENIED")

    async def test_audio_report_has_an_empty_result_and_empty_attachment(self):
        self.report_directories()
        await self.login()
        response = await self.client.get(AUDIO_REPORT, scheme="https")
        self.assertEqual(response.status_code, 200)
        payload = await response.get_json()
        generated = datetime.fromisoformat(payload["generated_at"])
        self.assertEqual(generated.utcoffset(), timedelta(0))
        self.assertEqual(payload["events"], [])
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        attachment = await self.client.get(AUDIO_DOWNLOAD, scheme="https")
        self.assertEqual(attachment.status_code, 200)
        self.assertEqual(await attachment.get_data(), b"")
        self.assertEqual(attachment.headers["Cache-Control"], "no-store")

    async def test_audio_report_filters_private_fields_and_downloads_complete_sorted_history(self):
        audio, jvm = self.report_directories()
        now = datetime.now(timezone.utc)
        old, middle, recent = (
            (now - delta).isoformat(timespec="milliseconds")
            for delta in (timedelta(hours=2), timedelta(minutes=2), timedelta(minutes=1))
        )
        playback = {"event": "AUDIO_VOICE_PING", "time": recent, "discord_ping_ms": 42, "version": "1.1.9-beta.1"}
        old_playback = {**playback, "time": old, "discord_ping_ms": 71, "version": "1.1.7"}
        (audio / "events.jsonl.1").write_text(json.dumps({**old_playback, "user_id": USER_ID}) + "\n")
        (audio / "events.jsonl.1").chmod(0o600)
        (audio / "events.jsonl").write_text(
            json.dumps({**playback, "url": "https://private.example.test/song", "source": ACCESS_TOKEN}) + "\n"
            + json.dumps({"event": "RAW_LOG", "time": recent, "text": ACCESS_TOKEN}) + "\n",
        )
        (audio / "events.jsonl").chmod(0o600)
        (jvm / "pauses.log").write_text(
            f"[{middle[:23]}+0000][gc] GC(7) Pause private text 31.250ms\n"
            f"[{recent[:23]}+0000][info] raw private text\n",
        )
        await self.login()
        response = await self.client.get(AUDIO_REPORT, scheme="https")
        self.assertEqual(response.status_code, 200)
        events = (await response.get_json())["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[1], playback)
        pause = dict(events[0])
        self.assertRegex(pause.pop("id"), r"^[a-f0-9]{32}$")
        self.assertEqual(pause, {"event": "AUDIO_JVM_PAUSE", "time": middle, "pause_ms": 31.25,
                                 "component": "jvm", "stage": "gc", "version": "1.1.9-beta.1"})
        response = await self.client.get(AUDIO_DOWNLOAD, scheme="https")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "application/x-ndjson")
        self.assertEqual(response.headers["Content-Disposition"], 'attachment; filename="vocard-audio-report.jsonl"')
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        download = await response.get_data(as_text=True)
        self.assertTrue(download.endswith("\n"))
        self.assertEqual([json.loads(line) for line in download.splitlines()], [old_playback, *events])

    async def test_audio_report_unsafe_files_return_a_correlated_error(self):
        audio, _ = self.report_directories()
        (audio / "events.jsonl").write_text("private data")
        (audio / "events.jsonl").chmod(0o644)
        await self.login()
        with self.assertLogs(main.LOGGER, level="WARNING") as logs:
            await self.assert_report_error(AUDIO_REPORT, 503, "AUDIO_REPORT_READ_FAILED")
        self.assertIn("AUDIO_REPORT_READ_FAILED", logs.output[0])
        self.assertIn("PermissionError", logs.output[0])
        self.assertNotIn(str(audio), logs.output[0])

    async def test_login_redirect_uses_random_state_and_secure_cookie(self):
        first, query = await self.begin_login()
        _, second_query = await self.begin_login()
        self.assertEqual(query["redirect_uri"], [f"{ORIGIN}/callback"])
        self.assertEqual(query["scope"], ["identify guilds"])
        self.assertIn("state", query)
        self.assertNotEqual(query["state"], second_query["state"])
        cookie = first.headers["Set-Cookie"]
        for attribute in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/"):
            self.assertIn(attribute, cookie)

    async def test_existing_grant_can_skip_consent_and_interactive_retry_happens_once(self):
        _, query = await self.begin_login()
        self.assertEqual(query["prompt"], ["none"])
        response = await self.client.get("/callback", scheme="https", query_string={
            "state": query["state"][0], "error": "consent_required",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/login")
        _, retry = await self.begin_login()
        self.assertEqual(retry["prompt"], ["consent"])
        self.assertNotEqual(query["state"], retry["state"])
        denied = await self.client.get("/callback", scheme="https", query_string={
            "state": retry["state"][0], "error": "consent_required",
        })
        self.assertEqual(denied.status_code, 400)
        self.assertEqual(self.discord_calls, [])

    async def test_explicit_denial_does_not_restart_the_oauth_flow(self):
        _, query = await self.begin_login()
        response = await self.client.get("/callback", scheme="https", query_string={
            "state": query["state"][0], "error": "access_denied",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.discord_calls, [])

    async def test_panel_defaults_to_polish_with_an_english_discord_profile(self):
        await self.login()
        home = await self.client.get("/", scheme="https")
        self.assertIn('<html lang="pl">', await home.get_data(as_text=True))

    async def test_only_server_managers_get_an_install_link_for_the_configured_guild(self):
        await self.login()
        home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        link = re.search(r'id="install-bot" href="([^"]+)"', html)
        self.assertIn('id="audio-diagnostics"', html)
        self.assertIn("diagnostics.min.js", html)
        self.assertIn("chart.umd.min.js", html)
        self.assertIsNotNone(link)
        url = urlsplit(unescape(link[1]))
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "discord.com", "/oauth2/authorize"))
        query = parse_qs(url.query)
        self.assertEqual(query["client_id"], [BOT_ID])
        self.assertEqual(query["guild_id"], [GUILD_ID])
        self.assertEqual(query["integration_type"], ["0"])
        self.assertEqual(query["disable_guild_select"], ["true"])
        self.assertEqual(query["scope"], ["bot applications.commands"])
        self.assertEqual(int(query["permissions"][0]), (1<<10)|(1<<11)|(1<<14)|(1<<16)|(1<<20)|(1<<21))
        UserPool.get(user_id=USER_ID).allowed_guild["permissions"] = "0"
        home = await self.client.get("/", scheme="https")
        self.assertNotIn('id="install-bot"', await home.get_data(as_text=True))
        self.assertNotIn('id="audio-diagnostics"', await home.get_data(as_text=True))
        self.assertNotIn("diagnostics.min.js", await home.get_data(as_text=True))

    async def test_shared_search_controls_render_in_polish_and_english(self):
        await self.login()
        home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        search_markup = html.split('id="search-bar">', 1)[1].split('<div class="header-btn">', 1)[0]
        self.assertIn('id="search-query"', search_markup)
        self.assertIn('id="search-submit" aria-label="Szukaj"', search_markup)
        self.assertIn('id="search-result-tracks"', search_markup)
        self.assertIn('Upuść link Spotify, aby wyszukać', search_markup)
        self.assertIn('Upuść link Spotify tutaj', html)
        self.assertNotIn('<select', search_markup)
        self.assertIn('/static/js/search.min.js', html)
        self.assertIn('/static/js/library.min.js', html)
        self.assertIn('id="poland-top-tracks"', html)
        self.assertNotIn('id="global-top-tracks"', html)
        await self.client.get("/language/en", scheme="https")
        home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        self.assertIn('id="search-submit" aria-label="Search Now"', html)
        self.assertIn('Drop a Spotify link to search', html)
        self.assertIn('Drop a Spotify link here', html)

    async def test_manual_language_survives_sign_out_and_another_login(self):
        await self.login()
        selected = await self.client.get("/language/en", scheme="https")
        self.assertEqual(selected.status_code, 302)
        home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        self.assertIn('<html lang="en">', html)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html)[1]
        await self.client.post("/logout", scheme="https", form={"csrf_token": csrf})
        await self.login()
        home = await self.client.get("/", scheme="https")
        self.assertIn('<html lang="en">', await home.get_data(as_text=True))

    async def test_translation_round_trips_as_json_inside_the_script(self):
        await self.login()
        translation = 'Tekst "z cytatem", ukośnikiem \\ i <znakiem>\noraz nową linią'
        with patch.dict(main.app.jinja_env.globals, {"_": lambda text: translation if text == "Cancel" else text}):
            home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        encoded = re.search(r"^\s*cancel: (.*),$", html, re.MULTILINE)[1]
        self.assertNotIn("<", encoded)
        self.assertEqual(json.loads(encoded), translation)

    async def test_callback_requires_an_oauth_flow_in_the_same_browser(self):
        _, query = await self.begin_login()
        response = await self.finish_login(query.get("state", [""])[0], main.app.test_client())
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.discord_calls, [])

    async def test_callback_consumes_state_once(self):
        _, query = await self.begin_login()
        state = query.get("state", [""])[0]
        response = await self.finish_login(state)
        self.assertEqual(response.status_code, 302)
        repeated = await self.finish_login(state)
        self.assertEqual(repeated.status_code, 400)
        token_calls = [url for url, _ in self.discord_calls if url.endswith("/oauth2/token")]
        self.assertEqual(len(token_calls), 1)

    async def test_callback_limits_access_to_the_configured_guild(self):
        self.guilds.pop(0)
        _, query = await self.begin_login()
        response = await self.finish_login(query.get("state", [""])[0])
        self.assertEqual(response.status_code, 403)
        self.assertTrue((await self.client.get("/", scheme="https")).location.endswith("/login"))

    async def test_successful_login_keeps_discord_token_out_of_browser_session(self):
        response = await self.login()
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")
        async with self.client.session_transaction() as browser_session:
            self.assertNotIn("discord_token", browser_session)
            self.assertNotIn(ACCESS_TOKEN, browser_session.values())
        home = await self.client.get("/", scheme="https")
        self.assertEqual(home.status_code, 200)
        html = await home.get_data(as_text=True)
        self.assertIn('href="/source.zip"', html)
        self.assertNotIn(ACCESS_TOKEN, html)

    async def test_user_websocket_requires_a_dashboard_session(self):
        with self.assertRaises(WebsocketResponseError) as rejected:
            async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as socket:
                await asyncio.wait_for(socket.receive(), timeout=1)
        self.assertEqual(rejected.exception.response.status_code, 403)

    async def test_signing_out_invalidates_the_server_session(self):
        await self.login()
        home = await self.client.get("/", scheme="https")
        html = await home.get_data(as_text=True)
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        self.assertIsNotNone(match)
        response = await self.client.post("/logout", scheme="https", form={"csrf_token": match[1]})
        self.assertEqual(response.status_code, 302)
        home = await self.client.get("/", scheme="https")
        self.assertTrue(home.location.endswith("/login"))
        _, query = await self.begin_login()
        self.assertEqual(query["prompt"], ["consent"])

    async def test_dashboard_sends_a_fresh_script_nonce_on_each_response(self):
        await self.login()
        first = await self.client.get("/", scheme="https")
        second = await self.client.get("/", scheme="https")
        first_policy = first.headers.get("Content-Security-Policy", "")
        self.assertRegex(first_policy, r"script-src 'nonce-[A-Za-z0-9_=-]+' 'strict-dynamic'")
        nonce = re.search(r"'nonce-([^']+)'", first_policy)[1]
        html = await first.get_data(as_text=True)
        script_nonces = re.findall(r'<script\b[^>]*\bnonce="([^"]+)"', html)
        self.assertEqual(len(script_nonces), len(re.findall(r"<script\b", html)))
        self.assertEqual(set(script_nonces), {nonce})
        self.assertNotEqual(first_policy, second.headers.get("Content-Security-Policy"))

    async def test_dashboard_starts_offline_and_serves_health(self):
        async with main.app.test_app() as application:
            client = application.test_client()
            response = await client.get("/health")
            css = await client.get("/static/css/dashboard-style.css")
            self.assertEqual(css.status_code, 200)
            self.assertIn("#bot-not-found", await css.get_data(as_text=True))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(await response.get_json(), {"status": "ok"})

    async def test_dashboard_links_release_assets_and_identifies_startup_failures(self):
        await self.login()
        reference = "a" * 32
        response = await self.client.get("/", scheme="https", headers={"X-Request-ID": reference})
        html = await response.get_data(as_text=True)
        for script in ("utils", "search", "library", "websocket", "objects", "action", "transformer"):
            self.assertIn(f'src="/static/js/{script}.min.js?v=dev"', html)
        self.assertIn('href="/static/css/dashboard-style.css?v=dev"', html)
        self.assertIn('<span class="desc">dev</span>', html)
        self.assertIn("DASHBOARD_START_FAILED", html)
        self.assertIn(reference, html)

    async def test_release_is_shown_only_in_user_settings_and_matches_assets(self):
        await self.login()
        with patch.dict(main.app.jinja_env.globals, {"asset_version": "1.1.9-beta.1"}):
            for language, label in (("pl", "Wersja aplikacji"), ("en", "App version")):
                await self.client.get(f"/language/{language}", scheme="https")
                response = await self.client.get("/", scheme="https")
                html = await response.get_data(as_text=True)
                self.assertNotIn('class="dashboard-version"', html)
                settings = html.split('id="user-settings-page"', 1)[1].split('class="section footer"', 1)[0]
                self.assertIn(f'<h3 class="title">{label}</h3>', settings)
                self.assertIn('<span class="desc">1.1.9-beta.1</span>', settings)
                self.assertEqual(html.count(">1.1.9-beta.1<"), 1)
                self.assertIn('href="/static/css/dashboard-style.css?v=1.1.9-beta.1"', html)

    async def test_startup_error_is_private_and_reported_once_per_page(self):
        await self.login()
        reference = "b" * 32
        await self.client.get("/", scheme="https", headers={"X-Request-ID": reference})
        report = {"Origin": ORIGIN, "X-Vocard-Reference": reference}
        async def send(client, headers):
            return (await client.post("/startup-error", headers=headers, scheme="https")).status_code
        self.assertEqual(await send(main.app.test_client(), report), 403)
        self.assertEqual(await send(self.client, {**report, "Origin": "https://example.net"}), 403)
        self.assertEqual(await send(self.client, {**report, "X-Vocard-Reference": "c" * 32}), 403)
        with self.assertLogs("dashboard", "WARNING") as events:
            self.assertEqual(await send(self.client, report), 204)
        self.assertIn(f"DASHBOARD_START_FAILED reference={reference}", events.output[0])
        self.assertNotIn(USER_ID, events.output[0])
        self.assertEqual(await send(self.client, report), 403)

    async def test_ipc_readiness_tracks_only_the_configured_bot_across_reconnections(self):
        self.assertEqual((await self.client.get("/internal/ready")).status_code, 503)
        wrong_bot = "523456789012345678"
        with patch.object(main.SETTINGS, "client_id", int(BOT_ID)):
            for bot_id, expected_status in ((wrong_bot, 503), (BOT_ID, 200), (BOT_ID, 200)):
                headers = {"Authorization": BOT_PASSWORD, "User-Id": bot_id, "Client-Version": "v2.7.2"}
                async with self.client.websocket("/ws_bot", headers=headers):
                    async with asyncio.timeout(1):
                        while BotPool.get(bot_id) is None:
                            await asyncio.sleep(0.001)
                    self.assertEqual((await self.client.get("/internal/ready")).status_code, expected_status)
                async with asyncio.timeout(1):
                    while BotPool.get(bot_id) is not None:
                        await asyncio.sleep(0.001)
                self.assertEqual((await self.client.get("/internal/ready")).status_code, 503)
        self.assertEqual(self.discord_calls, [])

    async def test_signing_out_closes_the_active_socket(self):
        await self.login()
        html = await (await self.client.get("/", scheme="https")).get_data(as_text=True)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html)[1]
        async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
            async with asyncio.timeout(1):
                while not browser.accepted:
                    await asyncio.sleep(0.001)
            await self.client.post("/logout", scheme="https", form={"csrf_token": csrf})
            with self.assertRaises(WebsocketDisconnectError):
                await asyncio.wait_for(browser.receive(), timeout=1)

    async def test_second_tab_replaces_the_first_with_a_distinct_close_code(self):
        await self.login()
        headers = {"Origin": ORIGIN}
        async with self.client.websocket("/ws_user", headers=headers) as first:
            async with asyncio.timeout(1):
                while not first.accepted:
                    await asyncio.sleep(0.001)
            async with self.client.websocket("/ws_user", headers=headers) as second:
                with self.assertRaises(WebsocketDisconnectError) as closed:
                    await asyncio.wait_for(first.receive(), timeout=1)
                self.assertEqual(closed.exception.args, (4001,))
                self.assertTrue(second.accepted)

    async def test_dashboard_rechecks_membership_on_an_open_socket(self):
        with patch.object(main, "MEMBERSHIP_TTL", 0.1):
            await self.login()
            async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
                async with asyncio.timeout(1):
                    while not browser.accepted:
                        await asyncio.sleep(0.001)
                self.guilds.pop(0)
                with self.assertRaises(WebsocketDisconnectError):
                    await asyncio.wait_for(browser.receive(), timeout=1)
        response = await self.client.get("/", scheme="https")
        self.assertTrue(response.location.endswith("/login"))

    async def test_logged_in_user_websocket_requires_the_configured_origin(self):
        await self.login()
        with self.assertRaises(WebsocketResponseError) as rejected:
            async with self.client.websocket("/ws_user") as socket:
                await asyncio.wait_for(socket.receive(), timeout=1)
        self.assertEqual(rejected.exception.response.status_code, 403)

    async def test_bot_websocket_requires_complete_private_ipc_headers(self):
        with self.assertRaises(WebsocketResponseError) as rejected:
            async with self.client.websocket("/ws_bot", headers={"Authorization": BOT_PASSWORD,
                                                                 "User-Id": BOT_ID}) as socket:
                await asyncio.wait_for(socket.receive(), timeout=1)
        self.assertEqual(rejected.exception.response.status_code, 403)

    async def test_no_ipc_reply_reports_a_correlated_timeout_without_discord_details(self):
        await self.login()
        with patch("objects.BOT_INIT_TIMEOUT", .04):
            async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
                failure = await asyncio.wait_for(browser.receive_json(), timeout=1)
                self.assertEqual(failure["op"], "botUnavailable")
                self.assertEqual(failure["code"], "IPC_INIT_TIMEOUT")
                self.assertRegex(failure["reference"], r"^[a-f0-9]{32}$")
                self.assertNotIn(USER_ID, json.dumps(failure))

    async def test_missing_bot_retries_and_delivers_initialization_failure_to_waiting_user(self):
        await self.login()
        bot_headers = {"Authorization": BOT_PASSWORD, "User-Id": BOT_ID, "Client-Version": "v2.7.2"}
        async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
            async with asyncio.timeout(1):
                while not browser.accepted:
                    await asyncio.sleep(.001)
            async with self.client.websocket("/ws_bot", headers=bot_headers) as bot:
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {"op": "initBot", "userId": USER_ID})
                failure = {"op": "botUnavailable", "userId": USER_ID, "code": "IPC_MEMBER_UNAVAILABLE",
                           "reference": "a" * 32}
                await bot.send_json(failure)
                self.assertEqual(await asyncio.wait_for(browser.receive_json(), timeout=1), failure)
                self.assertIsNone(UserPool.get(user_id=USER_ID).bot)
                await browser.send_json({"op": "updateSelectedBot", "botId": BOT_ID})
                self.assertEqual(await asyncio.wait_for(browser.receive_json(), timeout=1), {"op": "botNotFound"})
                self.assertIsNone(UserPool.get(user_id=USER_ID).bot)
                await bot.send_json({"op": "initBot", "userId": USER_ID, "botId": BOT_ID})
                self.assertEqual((await asyncio.wait_for(browser.receive_json(), timeout=1))["op"], "initBot")
                self.assertEqual((await asyncio.wait_for(bot.receive_json(), timeout=1))["op"], "initUser")
                self.assertEqual((await asyncio.wait_for(bot.receive_json(), timeout=1))["op"], "initPlayer")

    async def test_radio_editor_is_private_and_bound_to_the_current_request(self):
        self.guilds[0]["permissions"] = "8"
        await self.login()
        headers = {"Authorization": BOT_PASSWORD, "User-Id": BOT_ID, "Client-Version": "v2.7.2"}
        async with self.client.websocket("/ws_bot", headers=headers) as bot:
            async with asyncio.timeout(2):
                while not bot.accepted:
                    await asyncio.sleep(.001)
                async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
                    await bot.receive_json()
                    await bot.send_json({"op": "initBot", "userId": USER_ID, "botId": BOT_ID})
                    await browser.receive_json()
                    await bot.receive_json()
                    await bot.receive_json()
                    user = UserPool.get(user_id=USER_ID)
                    user.allowed_guild["permissions"] = "32"
                    self.assertTrue(user.can_manage_guild)
                    self.assertFalse(user.can_manage_radio)
                    await user.send_to_bot({"op": "getRadioConfig", "requestId": 2})
                    self.assertIsNone(user.radio_request)
                    user.allowed_guild["permissions"] = "8"
                    await browser.send_json({"op": "setRadioConfig", "userId": OTHER_GUILD, "requestId": 5,
                                             "stations": [], "revision": "abc", "extra": True})
                    edit = await bot.receive_json()
                    token = edit.pop("requestId")
                    self.assertRegex(token, "^[0-9a-f]{32}$")
                    self.assertEqual(edit, {"op": "setRadioConfig", "userId": USER_ID, "guildId": GUILD_ID,
                                            "stations": [], "revision": "abc"})
                    private = {"op": "radioConfig", "stations": [], "requestId": token}
                    await bot.send_json({**private, "guildId": GUILD_ID})
                    await bot.send_json({**private, "userId": USER_ID, "requestId": "stale"})
                    await bot.send_json({**private, "userId": USER_ID})
                    self.assertEqual(await browser.receive_json(), {**private, "userId": USER_ID, "requestId": 5})
                    await bot.send_json({**private, "userId": USER_ID})
                    await bot.send_json({"op": "radioStations", "guildId": GUILD_ID,
                                         "radioStations": [], "stations": [{"name": "private"}]})
                    self.assertEqual(await browser.receive_json(), {"op": "radioStations", "radioStations": []})

    async def test_valid_bot_and_browser_exchange_normal_ipc_messages(self):
        await self.login()
        bot_headers = {"Authorization": BOT_PASSWORD, "User-Id": BOT_ID, "Client-Version": "v2.7.2"}
        async with self.client.websocket("/ws_bot", headers=bot_headers) as bot:
            async with asyncio.timeout(1):
                while not bot.accepted:
                    await asyncio.sleep(0.001)
            async with self.client.websocket("/ws_user", headers={"Origin": ORIGIN}) as browser:
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {"op": "initBot", "userId": USER_ID})
                await bot.send_json({"op": "initBot", "userId": USER_ID, "botId": BOT_ID})
                self.assertEqual((await asyncio.wait_for(browser.receive_json(), timeout=1))["botId"], BOT_ID)
                await browser.send_json({"op": "updateSelectedBot", "botId": BOT_ID})
                profile = await asyncio.wait_for(bot.receive_json(), timeout=1)
                self.assertEqual(profile["userId"], USER_ID)
                self.assertEqual(profile["op"], "initUser")
                self.assertRegex(profile["requestId"], r"^boot_[0-9a-f]{32}$")
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {"op": "initPlayer", "userId": USER_ID})
                await bot.send_json({**profile, "requestId": "boot_" + "0" * 32, "data": {"history": ["stale"]}})
                await bot.send_json({**profile, "data": {"history": []}})
                self.assertEqual(await asyncio.wait_for(browser.receive_json(), timeout=1),
                                 {"op": "initUser", "userId": USER_ID, "data": {"history": []}})
                await browser.send_json({"op": "initUser", "userId": "someone-else", "requestId": 12})
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {"op": "initUser", "requestId": 12, "userId": USER_ID})
                search = {
                    "op": "getTracks", "callback": "search-result-tracks", "query": "Bogurodzica",
                    "source": "both", "requestId": 1,
                }
                await browser.send_json(search)
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {**search, "userId": USER_ID})
                results = {
                    "op": "getTracks", "callback": "search-result-tracks", "requestId": 1,
                    "tracks": ["test-track"], "errors": {"spotify": "SEARCH_SPOTIFY_UNCONFIGURED"},
                    "userId": USER_ID,
                }
                await bot.send_json(results)
                self.assertEqual(await asyncio.wait_for(browser.receive_json(), timeout=1), results)
                await browser.send_json({"op": "getMutualGuilds"})
                message = await asyncio.wait_for(bot.receive_json(), timeout=1)
                self.assertEqual(message["op"], "getMutualGuilds")
                self.assertEqual(message["guilds"], {
                    GUILD_ID: {"name": "Test server", "avatar": None, "banner": None},
                })
                await bot.send_json({
                    "op": "updatePlaylist", "userId": USER_ID, "status": "created",
                    "msg": "You have created 'Radio' playlist.",
                    "msgId": "You have created '{0}' playlist.", "msgArgs": ["Radio"],
                })
                translated = await asyncio.wait_for(browser.receive_json(), timeout=1)
                self.assertIn("Radio", translated["msg"])
                self.assertIn("playlistę", translated["msg"])
                await browser.send_json({"op": "getSettings", "guildId": int(GUILD_ID)})
                self.assertEqual(await asyncio.wait_for(bot.receive_json(), timeout=1),
                                 {"op": "getSettings", "userId": USER_ID, "guildId": GUILD_ID})


if __name__ == "__main__":
    unittest.main()
