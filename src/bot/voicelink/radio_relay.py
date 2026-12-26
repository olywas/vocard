"""Relay administrator-added MP3 stations to the local player through public IPs only."""
import asyncio
import ipaddress
import logging
import secrets
import socket
from uuid import uuid4

import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractResolver

from .config import Config
from .radio_catalogue import public_stream_host


MAX_STREAMS = 4
PROBE_LIMIT = 32 * 1024
CHUNK_SIZE = 16 * 1024
TIMEOUT = 8
MP3_TYPES = {"audio/mpeg", "audio/mp3", "audio/x-mpeg", "audio/x-mp3"}
BLOCKED_TRANSITION_PREFIXES = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48")))
LOG = logging.getLogger("vocard.radio")


def _public_ip(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and (
        ip.is_site_local or ip.scope_id or ip.ipv4_mapped or ip.sixtofour or ip.teredo
        or any(ip in prefix for prefix in BLOCKED_TRANSITION_PREFIXES)
    ):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        resolved = await asyncio.get_running_loop().getaddrinfo(host, port, family=family, type=socket.SOCK_STREAM)
        if not resolved or any(not _public_ip(address[0]) for _, _, _, _, address in resolved):
            raise OSError("RADIO_PUBLIC_DNS_REQUIRED")
        # Give the HTTP connector numeric addresses from this one lookup. TLS
        # continues to verify the original hostname.
        return [
            {
                "hostname": host, "host": address[0], "port": address[1],
                "family": address_family, "proto": protocol, "flags": socket.AI_NUMERICHOST,
            }
            for address_family, _, protocol, _, address in resolved
        ]

    async def close(self):
        pass


def _frame_length(header):
    if len(header) < 4 or header[0] != 0xff or header[1] & 0xe0 != 0xe0:
        return 0
    version = (header[1] >> 3) & 3
    layer = (header[1] >> 1) & 3
    bitrate = header[2] >> 4
    sample_rate = (header[2] >> 2) & 3
    if version == 1 or layer != 1 or bitrate in (0, 15) or sample_rate == 3:
        return 0
    if version == 3:
        kbps = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)[bitrate]
        rate = (44100, 48000, 32000)[sample_rate]
        factor = 144000
    else:
        kbps = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)[bitrate]
        rate = (44100, 48000, 32000)[sample_rate] // (2 if version == 2 else 4)
        factor = 72000
    return factor * kbps // rate + ((header[2] >> 1) & 1)


def _looks_like_mp3(data):
    start = 0
    if data.startswith(b"ID3"):
        if len(data) < 10 or any(byte & 0x80 for byte in data[6:10]):
            return False
        for byte in data[6:10]:
            start = (start << 7) + byte
        start += 10 + (10 if data[3] == 4 and data[5] & 0x10 else 0)

    # Live streams can start part-way through a frame. Require two MPEG
    # Layer III headers separated by the actual first frame's length.
    for offset in range(start, min(start + 2048, len(data) - 7)):
        if data[offset] != 0xff:
            continue
        length = _frame_length(data[offset:offset + 4])
        following = offset + length
        if (length and _frame_length(data[following:following + 4])
                and data[offset + 1] & 0x1e == data[following + 1] & 0x1e
                and data[offset + 2] & 0x0c == data[following + 2] & 0x0c):
            return True
    return False


async def _probe_mp3(content):
    data = bytearray()
    while len(data) < PROBE_LIMIT:
        chunk = await content.read(min(4096, PROBE_LIMIT - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        prefix = data[:32].removeprefix(b"\xef\xbb\xbf").lstrip().lower()
        if prefix.startswith((b"#ext", b"[playlist]", b"http://", b"https://", b"<!doctype", b"<html", b"<?xml", b"<asx")):
            break
        if _looks_like_mp3(data):
            return bytes(data)
    raise web.HTTPBadGateway()


class RadioRelay:
    def __init__(self):
        self._lock = asyncio.Lock()
        self._token = secrets.token_urlsafe(24)
        self._runner = self._client = self._base = None
        self._active = 0

    async def endpoint(self, station_id):
        async with self._lock:
            if self._runner is None:
                await self._start()
            return f"{self._base}/{self._token}/{station_id}"

    async def _start(self):
        client = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(
                resolver=PublicResolver(), use_dns_cache=False, force_close=True, limit=MAX_STREAMS,
            ),
            timeout=aiohttp.ClientTimeout(total=None, connect=TIMEOUT, sock_connect=TIMEOUT, sock_read=TIMEOUT),
            auto_decompress=False, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
            read_bufsize=CHUNK_SIZE, max_line_size=4096, max_field_size=4096, max_headers=48,
        )
        app = web.Application()
        app.router.add_get(f"/{self._token}/{{station}}", self._stream, allow_head=False)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=2)
        try:
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", 0).start()
        except BaseException:
            await runner.cleanup()
            await client.close()
            raise
        self._base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        self._client, self._runner = client, runner

    async def close(self):
        async with self._lock:
            if self._runner is not None:
                try:
                    await self._runner.cleanup()
                finally:
                    await self._client.close()
                    self._runner = self._client = self._base = None

    async def _stream(self, request):
        station_id = request.match_info["station"]
        url = Config().radio_routes.get(station_id)
        if not public_stream_host(url):
            raise web.HTTPNotFound()
        if self._active >= MAX_STREAMS:
            raise web.HTTPServiceUnavailable()

        self._active += 1
        outgoing = None
        upstream = None
        try:
            async with asyncio.timeout(TIMEOUT):
                upstream = await self._client.get(
                    url, allow_redirects=False, headers={"Accept": "audio/mpeg", "Accept-Encoding": "identity"},
                )
                if (upstream.status != 200 or upstream.content_type not in MP3_TYPES
                        or upstream.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    raise web.HTTPBadGateway()
                prefix = await _probe_mp3(upstream.content)

            outgoing = web.StreamResponse(headers={"Content-Type": "audio/mpeg", "Cache-Control": "no-store"})
            async with asyncio.timeout(TIMEOUT):
                await outgoing.prepare(request)
                await outgoing.write(prefix)
            async for chunk in upstream.content.iter_chunked(CHUNK_SIZE):
                async with asyncio.timeout(TIMEOUT):
                    await outgoing.write(chunk)
            return outgoing
        except (aiohttp.ClientError, OSError, TimeoutError, web.HTTPBadGateway) as error:
            LOG.warning("AUDIO_RADIO_RELAY_FAILED id=%s version=%s component=radio stage=stream error=%s",
                        uuid4().hex, Config().version, type(error).__name__)
            if outgoing is None:
                raise web.HTTPBadGateway() from None
            if request.transport is not None:
                request.transport.close()
            return outgoing
        finally:
            if upstream is not None:
                upstream.close()
            self._active -= 1


relay = RadioRelay()
