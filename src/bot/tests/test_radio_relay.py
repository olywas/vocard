import asyncio
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import ClientSession, web

from voicelink import Config, Node, Track
from voicelink.radio import playback_id
from voicelink.radio_relay import MAX_STREAMS, PROBE_LIMIT, PublicResolver, RadioRelay, _probe_mp3


STATION_URL = "https://audio.broadcaster.org/live"
LOCAL_URL = "http://127.0.0.1:61000/opaque/station"
FRAME = bytes.fromhex("fffb9064") + bytes(413)  # MPEG 1 layer III, 128 kbps, 44.1 kHz.


def address(ip):
    return socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443)


class Body:
    def __init__(self, value):
        self._reader = asyncio.StreamReader()
        self._reader.feed_data(value)
        self._reader.feed_eof()

    async def read(self, length):
        return await self._reader.read(length)

    async def iter_chunked(self, length):
        while chunk := await self.read(length):
            yield chunk


class RadioRelayTests(unittest.IsolatedAsyncioTestCase):
    async def test_relay_listens_on_private_loopback_with_bounded_client_buffers(self):
        relay = RadioRelay()
        runner = SimpleNamespace(setup=AsyncMock(), cleanup=AsyncMock(), addresses=[("127.0.0.1", 61000)])
        site = SimpleNamespace(start=AsyncMock())
        session = SimpleNamespace(close=AsyncMock())
        with (
            patch("voicelink.radio_relay.aiohttp.TCPConnector") as connector,
            patch("voicelink.radio_relay.aiohttp.ClientSession", return_value=session) as client,
            patch("voicelink.radio_relay.web.AppRunner", return_value=runner),
            patch("voicelink.radio_relay.web.TCPSite", return_value=site) as site_factory,
        ):
            endpoint = await relay.endpoint("custom-station")
        self.assertRegex(endpoint, r"^http://127\.0\.0\.1:61000/[A-Za-z0-9_-]+/custom-station$")
        site_factory.assert_called_once_with(runner, "127.0.0.1", 0)
        self.assertIsInstance(connector.call_args.kwargs["resolver"], PublicResolver)
        self.assertEqual(connector.call_args.kwargs["limit"], MAX_STREAMS)
        self.assertIs(client.call_args.kwargs["trust_env"], False)
        self.assertLess(client.call_args.kwargs["read_bufsize"], PROBE_LIMIT)
        await relay.close()
        runner.cleanup.assert_awaited_once()
        session.close.assert_awaited_once()

    async def test_loopback_relay_serves_verified_bytes_from_a_simulated_station(self):
        relay = RadioRelay()
        self.addAsyncCleanup(relay.close)
        expected = FRAME * 3

        async def broadcaster(_request):
            return web.Response(body=expected, content_type="audio/mpeg")

        app = web.Application()
        app.router.add_get("/live", broadcaster)
        upstream = web.AppRunner(app)
        await upstream.setup()
        self.addAsyncCleanup(upstream.cleanup)
        await web.TCPSite(upstream, "127.0.0.1", 0).start()
        fake_url = f"http://127.0.0.1:{upstream.addresses[0][1]}/live"

        async with ClientSession() as simulated_network:
            async def fetch(url, **kwargs):
                self.assertEqual(url, STATION_URL)
                self.assertIs(kwargs["allow_redirects"], False)
                return await simulated_network.get(fake_url, **kwargs)

            endpoint = await relay.endpoint("custom-test")
            with (
                patch.object(relay._client, "get", side_effect=fetch) as outgoing,
                patch.object(Config(), "radio_routes", {"custom-test": STATION_URL}),
            ):
                async with simulated_network.get(endpoint) as response:
                    self.assertEqual(response.status, 200)
                    self.assertEqual(response.content_type, "audio/mpeg")
                    self.assertEqual(await response.read(), expected)
                async with simulated_network.get(endpoint + "-deleted") as response:
                    self.assertEqual(response.status, 404)
                self.assertEqual(outgoing.call_count, 1)

    async def test_resolver_pins_public_addresses_and_rejects_mixed_answers(self):
        loop = asyncio.get_running_loop()
        with patch.object(loop, "getaddrinfo", new=AsyncMock(return_value=[address("8.8.8.8")])) as lookup:
            records = await PublicResolver().resolve("audio.broadcaster.org", 443)
            self.assertEqual(records[0]["host"], "8.8.8.8")
            self.assertEqual(records[0]["hostname"], "audio.broadcaster.org")
            for private in ("127.0.0.1", "169.254.169.254", "10.10.0.4", "100.72.33.1", "224.0.0.250", "::ffff:8.8.8.8"):
                with self.subTest(private=private):
                    lookup.return_value = [address("8.8.8.8"), address(private)]
                    with self.assertRaisesRegex(OSError, "RADIO_PUBLIC_DNS_REQUIRED"):
                        await PublicResolver().resolve("audio.broadcaster.org", 443)

    async def test_probe_requires_two_mp3_frames_and_limits_initial_reads(self):
        fixture = b"trailing audio frame" + FRAME * 2
        self.assertEqual(await _probe_mp3(Body(fixture)), fixture)
        with self.assertRaises(web.HTTPBadGateway):
            await _probe_mp3(Body(FRAME))
        with self.assertRaises(web.HTTPBadGateway):
            await _probe_mp3(Body(b"#EXTM3U\nhttps://audio.broadcaster.org/live" + FRAME * 2))
        oversized = Mock(read=AsyncMock(side_effect=lambda size: bytes(size)))
        with self.assertRaises(web.HTTPBadGateway):
            await _probe_mp3(oversized)
        self.assertEqual(sum(call.args[0] for call in oversized.read.await_args_list), PROBE_LIMIT)

    async def test_relay_does_not_follow_redirects_or_forward_a_playlist(self):
        relay = RadioRelay()
        request = SimpleNamespace(match_info={"station": "custom"}, transport=Mock())
        content = Mock(read=AsyncMock(return_value=b""))
        config = Config()
        for status, mime, body in (
            (302, "audio/mpeg", content),
            (200, "application/vnd.apple.mpegurl", content),
            (200, "audio/mpeg", Body(b"#EXTM3U\nhttps://audio.broadcaster.org/live")),
        ):
            with self.subTest(status=status, mime=mime), patch.object(config, "radio_routes", {"custom": STATION_URL}):
                upstream = SimpleNamespace(status=status, content_type=mime, headers={}, content=body, close=Mock())
                relay._client = SimpleNamespace(get=AsyncMock(return_value=upstream))
                with self.assertLogs("vocard.radio", level="WARNING"), self.assertRaises(web.HTTPBadGateway):
                    await relay._stream(request)
                self.assertEqual(relay._client.get.await_args.args, (STATION_URL,))
                self.assertIs(relay._client.get.await_args.kwargs["allow_redirects"], False)
                upstream.close.assert_called_once()
                self.assertEqual(relay._active, 0)
        content.read.assert_not_awaited()

    async def test_relay_caps_requests_and_streams_only_verified_mp3(self):
        relay = RadioRelay()
        request = SimpleNamespace(match_info={"station": "custom"}, transport=Mock())
        upstream = SimpleNamespace(status=200, content_type="audio/mpeg", headers={},
                                   content=Body(FRAME * 2), close=Mock())
        relay._client = SimpleNamespace(get=AsyncMock(return_value=upstream))
        forward = SimpleNamespace(prepare=AsyncMock(), write=AsyncMock())
        with patch.object(Config(), "radio_routes", {"custom": STATION_URL}):
            relay._active = MAX_STREAMS
            with self.assertRaises(web.HTTPServiceUnavailable):
                await relay._stream(request)
            relay._client.get.assert_not_awaited()
            relay._active = 0
            with patch("voicelink.radio_relay.web.StreamResponse", return_value=forward):
                self.assertIs(await relay._stream(request), forward)
            forward.write.assert_awaited_once_with(FRAME * 2)
            upstream.close.assert_called_once()
            self.assertEqual(relay._active, 0)

    async def test_managed_station_search_and_play_keep_the_public_url_out_of_lavalink(self):
        node = SimpleNamespace(_rest_uri="http://127.0.0.1:2333", send=AsyncMock())
        requester = SimpleNamespace(id=1)
        with (
            patch.object(Config(), "managed_radio_urls", {STATION_URL}),
            patch.object(Config(), "radio_urls", {STATION_URL}),
            patch("voicelink.radio.relay.endpoint", new=AsyncMock(return_value=LOCAL_URL)) as endpoint,
        ):
            tracks = await Node.get_tracks(node, STATION_URL, requester=requester)
            node.send.assert_not_awaited()
            self.assertEqual(Track.decode(tracks[0].track_id)["uri"], STATION_URL)
            encoded = await playback_id(node, tracks[0])
            self.assertEqual(Track.decode(encoded)["uri"], LOCAL_URL)
            endpoint.assert_awaited_once()
            node._rest_uri = "http://other.node:2333"
            with self.assertRaisesRegex(ValueError, "RADIO_STREAM_UNAVAILABLE"):
                await playback_id(node, tracks[0])
            self.assertEqual(endpoint.await_count, 1)
