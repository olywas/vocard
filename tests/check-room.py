"""Exercise the actual production panel, IPC and queue with a Discord fixture."""
import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import sys
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import aiohttp
from voicelink import NodePool, Player, Track


HOST = "radio.example.org"
BASE = "http://127.0.0.1:8080"
BOT = "123456789012345678"
GUILD = "123456789012345679"
LISTENERS = {"test-only": "323456789012345678", "test-other": "423456789012345678"}
REPORT_ID = "1234567890124abc8def0123456789ab"


async def receive(ws, op):
    data = await ws.receive_json(timeout=14)
    assert data.get("op") == op, (op, data.get("op"))
    return data


async def check_assets(client, headers, html):
    head = html.split("</head>", 1)[0]
    resources = re.findall(r'<(?:script|link)\b[^>]+(?:src|href)="([^"]+)"[^>]*>', head)
    assert resources and all(path.startswith("/static/") for path in resources), "Non-local dashboard dependency"
    assets = [path for path in resources if path.split("?")[0].endswith((".js", ".css"))]
    assert len(assets) >= 15 and all("?v=" in path for path in assets)
    for path in assets:
        async with client.get(BASE + path, headers=headers, allow_redirects=False) as response:
            assert response.status == 200 and response.content_type in (
                "text/javascript", "application/javascript", "text/css"), path
            assert response.headers["Cache-Control"] == "max-age=604800", path
            assert response.headers["X-Frame-Options"] == "DENY"
            assert "Set-Cookie" not in response.headers
            data = await response.read()
            assert data
            if path == assets[0]:
                conditional = {**headers, "If-None-Match": response.headers["ETag"]}
                async with client.get(BASE + path, headers=conditional) as cached:
                    assert cached.status == 304 and not await cached.read()
                async with client.get(BASE + path.split("?")[0], headers=headers) as plain:
                    assert plain.status == 200 and plain.headers["Cache-Control"] == "no-cache"
            if "/vendor/" in path and path.split("?")[0].endswith(".js"):
                tag = next(t for t in re.findall(r"<script[^>]+>", head) if path in t)
                algorithm, digest = re.search(r'integrity="(sha\d+)-([^"]+)"', tag).groups()
                assert base64.b64encode(hashlib.new(algorithm, data).digest()).decode() == digest

    for path in ("/static/.env", "/static/missing.js", "/main.py"):
        async with client.get(BASE + path, headers=headers, allow_redirects=False) as response:
            assert response.status == 404, path


async def session_headers(client, code):
    headers = {"Host": HOST}
    async with client.get(BASE + "/login", headers=headers, allow_redirects=False) as response:
        assert response.status == 302
        state = parse_qs(urlsplit(response.headers["Location"]).query)["state"][0]
        headers["Cookie"] = "__Host-vocard_session=" + response.cookies["__Host-vocard_session"].value
    async with client.get(BASE + "/callback", params={"state": state, "code": code},
                          headers=headers, allow_redirects=False) as response:
        assert response.status == 302, response.status
        headers["Cookie"] = "__Host-vocard_session=" + response.cookies["__Host-vocard_session"].value
    return headers


async def check_audio_reports(client, expected_event=None):
    manager = await session_headers(client, "test-manager")
    async with client.get(BASE + "/", headers=manager, allow_redirects=False) as response:
        assert response.status == 200
        assert "no-store" in response.headers.get("Cache-Control", "")
        html = await response.text()
        assert 'id="audio-diagnostics"' in html and "chart.umd.min.js" in html
        await check_assets(client, manager, html)
    listener = await session_headers(client, "test-only")
    overview = "/api/audio-report"
    download = overview + "/download"
    live = overview + "/live"
    for path in (overview, download, live):
        for headers, status, code in (
            ({"Host": HOST}, 401, "AUDIO_REPORT_SIGN_IN_REQUIRED"),
            (listener, 403, "AUDIO_REPORT_ACCESS_DENIED"),
        ):
            async with client.get(BASE + path, headers=headers, allow_redirects=False) as response:
                assert response.status == status
                assert response.headers["Cache-Control"] == "no-store"
                error = await response.json()
                assert error["code"] == code and re.fullmatch(r"[a-f0-9]{32}", error["reference"])
    async with client.get(BASE + overview, headers=manager, allow_redirects=False) as response:
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
        report = await response.json()
        assert isinstance(report["events"], list) and report["generated_at"].endswith("+00:00")
        if expected_event:
            version = re.search(r'<body\b[^>]*\sdata-version="([^"\s]+)"', html)
            assert version, "Missing dashboard release version"
            web_release = version.group(1)
            assert any(row.get("id") == expected_event and row["event"] == "AUDIO_CONTROL"
                       and row.get("version") == web_release for row in report["events"]), web_release
    async with client.get(BASE + live, headers=manager, allow_redirects=False) as response:
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.content_type == "text/event-stream"
        timestamps = []
        for _ in range(2):
            line = await asyncio.wait_for(response.content.readline(), timeout=4)
            assert line.startswith(b"data: ")
            tick = json.loads(line[6:])
            assert isinstance(tick["events"], list)
            timestamps.append(tick["generated_at"])
            assert await asyncio.wait_for(response.content.readline(), timeout=4) == b"\n"
        assert timestamps[1] > timestamps[0]
        print("OK: 2 SSE ticks through nginx", flush=True)
    async with client.get(BASE + download, headers=manager, allow_redirects=False) as response:
        assert response.status == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.headers["Content-Disposition"] == 'attachment; filename="vocard-audio-report.jsonl"'
        events = [json.loads(line) for line in (await response.text()).splitlines()]
        assert all({"event", "time"} <= event.keys() for event in events)
        if expected_event:
            assert any(event.get("id") == expected_event for event in events)


async def login(client, stack, code, expected_queue=()):
    headers = await session_headers(client, code)
    async with client.get(BASE + "/", headers=headers, allow_redirects=False) as response:
        html = await response.text()
        assert response.status == 200 and '<html lang="pl">' in html
        assert 'id="search-source"' not in html and 'id="search-query"' in html and "search.min.js" in html
        assert 'id="dj-page"' in html and "dj-console.min.js" in html and "dj-layout.min.js" in html
    if code == "test-only":
        await check_assets(client, headers, html)
    async with client.get(BASE + "/static/css/dashboard-style.css", headers=headers, allow_redirects=False) as response:
        assert response.status == 200 and "#bot-not-found" in await response.text()
    ws = await stack.enter_async_context(client.ws_connect(BASE + "/ws_user", headers=headers, origin="https://" + HOST))
    bot = await receive(ws, "initBot")
    assert bot["botId"] == BOT
    stations = {row["id"]: row["trackId"] for row in bot["radioStations"]}
    assert {"rmf-fm", "radio-zet", "radio-357", "fip"} <= stations.keys()
    await ws.send_json({"op": "updateSelectedBot", "botId": BOT})
    # Profile lookup runs independently, so either reply may arrive first.
    initial = [await ws.receive_json(timeout=14) for _ in range(2)]
    replies = {item["op"]: item for item in initial}
    assert set(replies) == {"initUser", "initPlayer"}, list(replies)
    assert replies["initUser"]["userId"] == LISTENERS[code]
    assert replies["initUser"]["data"]["history"] == []
    state = replies["initPlayer"]
    assert state["guildId"] == GUILD
    assert [(row["trackId"], row["requesterId"]) for row in state["tracks"]] == list(expected_queue)
    assert state["mixer"] == {"equalizer": [0] * 15, "speed": 1, "pitch": 1}
    assert state["transition"] == {"enabled": False, "duration": 4, "active": False, "crossfade": True}
    assert state["isDj"] == (code == "test-only")
    return ws, stations


async def check_dj(sockets):
    """Only the DJ can change filters. Both sessions see the same confirmed mix."""
    dj, listener = sockets
    await listener.send_json({"op": "updateFilter", "type": "mixer", "pitch": 1.5})
    await receive(listener, "errorMsg")
    levels = [0.12, 0.08] + [0] * 13
    for sequence, (action, fields) in enumerate([
        ("mixer", {"equalizer": levels, "speed": 1.05}),
        ("transition", {"enabled": True, "duration": 5.37}),
        ("resetEffects", {}),
        ("transition", {"enabled": False, "duration": 4}),
        ("reset", {}),
    ], start=1):
        request_id = f"dj-room-{sequence}"
        await dj.send_json({"op": "updateFilter", "type": action, "requestId": request_id, **fields})
        for observer in sockets:
            data = await receive(observer, "updateFilter")
            assert data["requestId"] == request_id and data["requesterId"] == LISTENERS["test-only"]
            assert data["mixer"]["equalizer"] == (levels if action != "reset" else [0] * 15)
            assert data["mixer"]["speed"] == (1.05 if action != "reset" else 1)
            assert data["mixer"]["pitch"] == 1
            if action == "transition":
                assert data["transition"] == {**fields, "active": False, "crossfade": True}
    print("OK: DJ permissions, request IDs, mixer and transitions in both sessions")


async def search(ws, query):
    await ws.send_json({"op": "getTracks", "callback": "search-result-tracks", "source": "both",
                        "query": query, "requestId": 1})
    data = await receive(ws, "getTracks")
    assert data["requestId"] == 1 and data["tracks"], data.get("errors", {})
    assert data["errors"] == {"spotify": "SEARCH_SPOTIFY_UNCONFIGURED"}
    return data["tracks"][0]


def create_player(bot):
    channel = SimpleNamespace(name="Test", members=[])
    for user_id in LISTENERS.values():
        channel.members.append(SimpleNamespace(
            id=int(user_id), name="Listener-" + user_id[0], display_name="DJ " + user_id[0], bot=False, display_avatar=SimpleNamespace(url=""),
            voice=SimpleNamespace(channel=channel), guild_permissions=SimpleNamespace(manage_guild=False)))
    members = {member.id: member for member in channel.members}
    guild = channel.guild = SimpleNamespace(id=int(GUILD), name="Test", get_member=members.get)
    guild.me = bot.user
    channel.permissions_for = lambda _: SimpleNamespace(view_channel=True, connect=True, speak=True)
    bot.get_guild = lambda guild_id: guild if guild_id == guild.id else None
    ctx = SimpleNamespace(author=channel.members[0])
    player = guild.voice_client = Player(bot, channel, ctx, {})

    # Keep the real queue, replacing only the start of actual voice playback.
    async def start_silently():
        player._is_connected = True
        player._current = player.queue.get()

    player.do_next = start_silently
    return player


async def check_radio(player, sockets, station):
    # Deterministic broadcaster data, real player, IPC, nginx and two listeners.
    # Delay the response so that trackUpdate always precedes the song metadata.
    ready = asyncio.Event()
    song = {"artist": "Mela", "title": "Głos"}

    async def lookup(session, row):
        await ready.wait()
        assert row["id"] == "rmf-fm"
        return song

    with patch("voicelink.radio_display.now_playing", lookup):
        player.queue.get()  # second search result
        track = player.queue.get()
        assert track.track_id == station
        player._set_playback(track, "live-radio", 0, 0)
        await player._send_track_update()
        for ws in sockets:
            initial = await receive(ws, "trackUpdate")
            assert initial["radioStationId"] == "rmf-fm" and initial["radioNow"] is None
        ready.set()
        expected = dict(song, stationId="rmf-fm", station="RMF FM")
        for ws in sockets:
            data = await receive(ws, "radioMetadata")
            assert data["playbackId"] == "live-radio" and data["guildId"] == GUILD
            assert data["radioNow"] == expected and data["radioRecent"] == [expected]
        await sockets[1].send_json({"op": "initPlayer"})
        state = await receive(sockets[1], "initPlayer")
        assert state["radioNow"] == expected and state["radioStationId"] == "rmf-fm"
        await player._radio_display.ended(player)
        for ws in sockets:
            cleared = await receive(ws, "radioMetadata")
            assert cleared["radioNow"] is None and cleared["radioRecent"] == [expected]
        print("OK: live radio title, history, refresh and stop on two sockets.")


async def check_prefetch_plugin(client, node):
    endpoint = f"{node._rest_uri}/v4/vocard/sessions/{node._session_id}/players/{GUILD}/prepare"
    async with client.post(endpoint, json={}) as response:
        assert response.status in (401, 403)
    async with client.post(endpoint, headers={"Authorization": node._password}, json={}) as response:
        assert response.status == 404
        assert (await response.json())["code"] == "PREFETCH_PLAYER_UNAVAILABLE"


async def check_spotify(bot, sockets):
    """Use actual panel sockets, Mongo and queue. Replace only Spotify HTTP responses."""
    from voicelink import MongoDBHandler, spotify_playlist, spotify_sync

    playlist_id = "1234567890123456789012"
    url = f"https://open.spotify.com/playlist/{playlist_id}"
    size = 403

    async def fixture(_session, _method, endpoint, **kwargs):
        if endpoint == spotify_playlist.TOKEN_URL:
            return {"access_token": "fixture-only"}
        if endpoint.endswith(playlist_id):
            assert "owner" in kwargs["params"]["fields"]
            return {"name": "Muzyka 🎧", "snapshot_id": str(size), "items": {"total": size},
                    "owner": {"id": "studio", "display_name": f"Studio {size}",
                              "external_urls": {"spotify": "https://open.spotify.com/user/studio"}}}
        assert endpoint.endswith(f"/{playlist_id}/items")
        offset = kwargs["params"]["offset"]
        end = min(offset + kwargs["params"]["limit"], size)
        entries = [{"item": {
            "id": f"{i:022d}", "name": f"Piosenka {i} 🎧", "type": "track", "duration_ms": 200000,
            "artists": [{"name": "Testowy wykonawca z pełną nazwą zespołu i orkiestrą symfoniczną"}],
            "album": {"images": [{"url": "https://i.scdn.co/image/" + "a" * 40}]},
        }} for i in range(offset, end)]
        return {"items": entries, "offset": offset, "total": size,
                "next": f"{endpoint}?offset={end}" if end < size else None}

    first, second = sockets
    async def request(ws, kind, number, **fields):
        await ws.send_json({"op": "updatePlaylist", "type": kind, "requestId": number, **fields})
        reply = await receive(ws, "updatePlaylist")
        assert reply.get("requestId") == number, (kind, reply.get("status"), reply.get("code"))
        return reply

    with patch.dict(os.environ, SPOTIFY_CLIENT_ID="fixture", SPOTIFY_CLIENT_SECRET="fixture"), \
            patch.object(spotify_playlist, "_request_json", fixture):
        preview = await request(first, "previewSpotify", 101, query=url)
        assert preview["status"] == "spotifyPreview" and len(preview["tracks"]) == size
        assert preview["spotifyOwnerName"] == "Studio 403" and preview["importedByName"] == "DJ 3"
        assert sum(map(len, preview["tracks"])) > 128 * 1024
        wrong = await request(second, "importSpotify", 102, previewId=preview["previewId"], playlistId="new")
        assert wrong.get("code") == "SPOTIFY_IMPORT_EXPIRED"
        saved = await request(first, "importSpotify", 103, previewId=preview["previewId"], playlistId="new")
        assert saved["status"] == "spotifyImported" and saved["data"]["tracks"] == preview["tracks"]
        assert saved["data"]["spotifyOwnerUrl"] == "https://open.spotify.com/user/studio"
        assert saved["data"]["spotifyOwnerName"] == "Studio 403" and saved["data"]["importedByName"] == "DJ 3"
        local_id = saved["playlistId"]
        size += 1
        updated = await request(first, "syncSpotify", 104, playlistId=local_id)
        assert updated["data"]["spotifyOwnerName"] == "Studio 404" and updated["data"]["importedByName"] == "DJ 3"
        assert updated.get("count") == size, (updated.get("status"), updated.get("code"))
        assert updated["data"]["tracks"][:-1] == preview["tracks"]
        uid = int(LISTENERS["test-only"])
        size += 1
        await MongoDBHandler._users_db.update_one({"_id": uid}, {"$set": {f"playlist.{local_id}.syncedAt": 1}})
        await spotify_sync.sync_due_playlists(bot)
        refreshed = await receive(first, "updatePlaylist")
        assert refreshed["status"] == "spotifySynced" and refreshed["count"] == size
        assert refreshed["data"]["spotifyOwnerName"] == "Studio 405" and refreshed["data"]["importedByName"] == "DJ 3"
        await first.send_json({"op": "addTracks", "type": "queuePlaylist", "requestId": 105,
                               "playlistId": local_id, "syncedAt": refreshed["data"]["syncedAt"],
                               "indices": [size - 1, 0]})
        expected = [preview["tracks"][0], refreshed["data"]["tracks"][-1]]
        for socket in sockets:
            assert (await receive(socket, "addTrack"))["tracks"] == expected
        queued = await receive(first, "updatePlaylist")
        assert queued["status"] == "spotifyImported" and queued["count"] == 2
        created = await request(second, "createPlaylist", 106, playlistName="Online", playlistUrl=url)
        assert created["status"] == "created" and created["data"]["tracks"] == refreshed["data"]["tracks"]
        assert created["data"]["spotifyOwnerName"] == "Studio 405" and created["data"]["importedByName"] == "DJ 4"
        print("OK: playlist preview, owner and importer, isolation, save, manual and daily sync, online form, selected tracks on 2 sockets.")


async def setup_fixture_bot(bot, config):
    assert str(config.guild_id) == GUILD and str(config.client_id) == BOT
    assert os.environ["TOKEN"] == "fixture-no-discord" and os.environ["VOCARD_DOMAIN"] == HOST
    bot._connection.user = SimpleNamespace(id=config.client_id, display_name="Test", display_avatar=SimpleNamespace(url=""))
    bot.change_presence = AsyncMock()
    bot.tree.sync = AsyncMock(return_value=[])
    bot.wait_until_ready = AsyncMock()
    await bot.setup_hook()


async def run():
    import original as main

    async with main.bot as bot, AsyncExitStack() as stack:
        await setup_fixture_bot(bot, main.bot_config)
        for _ in range(60):
            if bot.ipc_client.is_connected and NodePool._nodes.get("DEFAULT") and NodePool._nodes["DEFAULT"].is_connected:
                break
            await asyncio.sleep(.2)
        assert bot.ipc_client.is_connected and NodePool.get_node().is_connected
        player = create_player(bot)
        client = await stack.enter_async_context(aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()))
        await check_prefetch_plugin(client, NodePool.get_node())
        await check_audio_reports(client)
        sessions = [await login(client, stack, code) for code in LISTENERS]
        sockets = [ws for ws, _ in sessions]
        assert sessions[0][1] == sessions[1][1]
        await check_dj(sockets)
        first, second = await asyncio.gather(
            search(sockets[0], "Daft Punk One More Time"),
            search(sockets[1], "The Weeknd Blinding Lights"),
        )
        assert first != second
        for ws, uid in zip(sockets, LISTENERS.values()):
            await ws.send_json({"op": "initUser", "requestId": 2})
            profile = await receive(ws, "initUser")
            assert profile["userId"] == uid and profile["requestId"] == 2 and profile["data"]["history"] == []
            await ws.send_json({"op": "getTracks", "callback": "poland-top-tracks", "requestId": 3})
            chart = await receive(ws, "getTracks")
            assert chart["callback"] == "poland-top-tracks" and chart["requestId"] == 3
            assert 0 < len(chart["tracks"]) <= 50, chart.get("error", {}).get("code")
        await sockets[0].send_json({"op": "getRecommendation", "trackId": first,
                                    "callback": "main-page", "requestId": 4})
        recommendations = await receive(sockets[0], "getRecommendation")
        assert recommendations["requestId"] == 4 and recommendations["callback"] == "main-page"
        assert isinstance(recommendations["tracks"], list)
        print("Chart size", len(chart["tracks"]), "recommendations", len(recommendations["tracks"]),
              recommendations.get("error", {}).get("code", "OK"))
        for ws, uid, track in zip(sockets, LISTENERS.values(), (first, second)):
            await ws.send_json({"op": "addTracks", "tracks": [track], "type": "addToQueue"})
            for observer in sockets:
                event = await receive(observer, "addTrack")
                assert event["tracks"] == [track] and event["requesterId"] == uid
        assert player.current.track_id == first and player.queue._position == 1
        for observer in sockets:
            await observer.send_json({"op": "initPlayer"})
            state = await receive(observer, "initPlayer")
            assert state["currentQueuePosition"] == 1
            assert [(row["trackId"], row["requesterId"]) for row in state["tracks"]] == list(
                zip((first, second), LISTENERS.values()))
        station = sessions[1][1]["rmf-fm"]
        await sockets[1].send_json({"op": "addTracks", "tracks": [station], "type": "addToQueue"})
        for observer in sockets:
            event = await receive(observer, "addTrack")
            assert event["tracks"] == [station] and event["requesterId"] == LISTENERS["test-other"]
        assert player.current.track_id == first and player.queue._position == 1
        queued = player.queue._queue[-1]
        assert queued.track_id == station and queued.is_stream and queued.title == "RMF FM"
        await check_spotify(bot, sockets)
        await check_radio(player, sockets, station)
        print("OK: 2 sessions, nginx, audio report access, Discord fixture, WebSocket, IPC, actual searches, chart, home, radio, queue and requesters.")
        # Let the external runner check the listener addresses and restart behavior.
        await asyncio.sleep(240)


async def run_split_bot():
    import original as main

    assert (os.environ["VOCARD_IPC_HOST"], os.environ["VOCARD_IPC_PORT"]) == ("vocard-web", "8002")
    async with main.bot as bot:
        await setup_fixture_bot(bot, main.bot_config)
        async with asyncio.timeout(30):
            while not (NodePool._nodes.get("DEFAULT") and NodePool._nodes["DEFAULT"].is_connected):
                await asyncio.sleep(.2)
        create_player(bot)
        logging.getLogger("vocard").warning("AUDIO_CONTROL id=%s component=audio action=play version=%s",
                                            REPORT_ID, os.environ["VOCARD_RELEASE"])
        print("OK: split audio fixture ready", flush=True)
        await asyncio.Event().wait()


def split_tracks():
    return tuple(Track.encode({"title": f"Fixture {number}", "author": "Test", "length": 60_000,
                               "identifier": f"fixture000{number}", "isStream": False, "position": 0,
                               "uri": f"https://www.youtube.com/watch?v=fixture000{number}",
                               "artworkUrl": None, "isrc": None, "sourceName": "youtube"})
                 for number in range(1, 4))


async def run_split_probe(phase):
    global BASE
    BASE = "http://vocard-web:8080"
    ipc = "http://vocard-web:8002"
    tracks = split_tracks()
    expected = list(zip(tracks, LISTENERS.values()))
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),
                                     timeout=aiohttp.ClientTimeout(total=18)) as client, AsyncExitStack() as stack:
        for path in ("/", "/health", "/ws_user", "/internal/ready"):
            async with client.get(ipc + path, allow_redirects=False) as response:
                assert response.status == 404, (path, response.status)
        async with client.get(BASE + "/ws_bot", allow_redirects=False) as response:
            assert response.status == 404
        try:
            async with client.ws_connect(ipc + "/ws_bot"):
                raise AssertionError("IPC accepted a WebSocket without authorization")
        except aiohttp.WSServerHandshakeError as error:
            assert error.status == 403

        await check_audio_reports(client, REPORT_ID)
        previous = expected if phase == "after" else []
        sessions = [await login(client, stack, code, previous) for code in LISTENERS]
        sockets = [ws for ws, _ in sessions]
        additions = list(zip(sockets, expected)) if phase == "before" else [(sockets[0], (tracks[2], expected[0][1]))]
        for owner, (track, requester) in additions:
            await owner.send_json({"op": "addTracks", "tracks": [track], "type": "addToQueue"})
            for observer in sockets:
                event = await receive(observer, "addTrack")
                assert event["tracks"] == [track] and event["requesterId"] == requester
        if phase == "after":
            expected.append((tracks[2], expected[0][1]))
        for observer in sockets:
            await observer.send_json({"op": "initPlayer"})
            state = await receive(observer, "initPlayer")
            assert state["currentQueuePosition"] == 1 and state["isPlaying"]
            assert [(row["trackId"], row["requesterId"]) for row in state["tracks"]] == expected
        print(f"OK: split {phase}, 2 sessions, IPC, queue with {len(expected)} tracks and audio report", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] in (["before"], ["after"]):
        asyncio.run(run_split_probe(sys.argv[1]))
    elif os.getenv("VOCARD_IPC_HOST") == "vocard-web":
        asyncio.run(run_split_bot())
    else:
        asyncio.run(run())
