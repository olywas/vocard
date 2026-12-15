import asyncio
import os
import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

from voicelink import Config, IPCClient


class IpcConfigTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, Config, "_instance", Config._instance)
        self.enterContext(patch.dict(os.environ, {"VOCARD_GUILD_ID": "123456789012345678"}, clear=True))
        self.settings = {"client_id": 1, "ipc_client": {
            "host": "127.0.0.1", "port": 8000, "enable": True, "password": "local-test",
        }}

    def test_monolith_uses_settings_without_an_endpoint_override(self):
        config = Config(self.settings)
        self.assertEqual(config.ipc_client, self.settings["ipc_client"])

    def test_audio_uses_internal_service_and_preserves_authentication(self):
        with patch.dict(os.environ, {"VOCARD_IPC_HOST": "vocard-web", "VOCARD_IPC_PORT": "8002",
                                     "VOCARD_IPC": "split-test"}):
            config = Config(self.settings)
        self.assertEqual(config.ipc_client, {
            "host": "vocard-web", "port": 8002, "enable": True, "password": "split-test",
        })
        self.assertEqual(self.settings["ipc_client"]["host"], "127.0.0.1")

    def test_invalid_port_has_a_configuration_error(self):
        for value in ("0", "65536", "abc", "-1", "１２３"):
            with self.subTest(value=value), patch.dict(os.environ, {"VOCARD_IPC_PORT": value}):
                with self.assertRaisesRegex(ValueError, "BOT_CONFIG_INVALID_IPC_PORT"):
                    Config(self.settings)


class IpcReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_audio_can_start_before_web_and_reconnect_to_its_new_address(self):
        self.addCleanup(setattr, Config, "_instance", Config._instance)
        with patch.dict(os.environ, {"VOCARD_GUILD_ID": "123456789012345678"}):
            Config({"client_id": 1})
        loop = asyncio.get_running_loop()
        getaddrinfo = loop.getaddrinfo
        target_address = None
        unavailable = asyncio.Event()
        connections = asyncio.Queue()
        messages = asyncio.Queue()

        async def resolve(host, port, *args, **kwargs):
            if host == "vocard-web":
                if target_address is None:
                    unavailable.set()
                    raise socket.gaierror(socket.EAI_NONAME, "service unavailable")
                host = target_address
            return await getaddrinfo(host, port, *args, **kwargs)

        async def serve_websocket(request):
            if request.headers.get("Authorization") != "local-test":
                raise web.HTTPForbidden()
            websocket = web.WebSocketResponse()
            await websocket.prepare(request)
            await connections.put(request.transport.get_extra_info("sockname")[0])
            async for message in websocket:
                await messages.put(message.json())
            return websocket

        async def start_web(address, port):
            app = web.Application()
            app.router.add_get("/ws_bot", serve_websocket)
            runner = web.AppRunner(app, shutdown_timeout=0.1)
            await runner.setup()
            listener = socket.create_server((address, port))
            self.addCleanup(listener.close)
            self.addAsyncCleanup(runner.cleanup)
            await web.SockSite(runner, listener).start()
            return runner, listener.getsockname()[1]

        async def wait_for_connection(client, connected):
            async with asyncio.timeout(2):
                while client.is_connected != connected:
                    await asyncio.sleep(0.01)

        async def wait_to_retry(_):
            await asyncio.sleep(0.05)

        self.enterContext(patch.object(loop, "getaddrinfo", side_effect=resolve))
        # Retry while a cached address would still be valid.
        retry_clock = SimpleNamespace(**(vars(asyncio) | {"sleep": wait_to_retry}))
        self.enterContext(patch("voicelink.ipc.client.asyncio", retry_clock))

        bot_ready = asyncio.Event()
        bot_ready.set()
        bot = SimpleNamespace(user=SimpleNamespace(id=1), wait_until_ready=bot_ready.wait)
        first_address = "127.0.0.1"
        first, port = await start_web(first_address, 0)
        client = IPCClient(bot, host="vocard-web", port=port, password="local-test")
        self.addAsyncCleanup(client.disconnect)

        await asyncio.wait_for(client.connect(), timeout=0.5)
        await asyncio.wait_for(unavailable.wait(), timeout=2)
        self.assertFalse(client.is_connected)

        target_address = first_address
        self.assertEqual(await asyncio.wait_for(connections.get(), timeout=2), first_address)
        await wait_for_connection(client, True)
        await client.send({"generation": "initial"})
        self.assertEqual(await asyncio.wait_for(messages.get(), timeout=2), {"generation": "initial"})

        await first.cleanup()
        await wait_for_connection(client, False)
        await asyncio.wait_for(client.send({"generation": "offline"}), timeout=0.5)

        target_address = "127.0.0.2"
        await start_web(target_address, port)
        try:
            replacement_address = await asyncio.wait_for(connections.get(), timeout=2)
        except TimeoutError:
            self.fail("IPC did not reconnect after the service address changed")
        self.assertEqual(replacement_address, target_address)
        await wait_for_connection(client, True)
        await client.send({"generation": "replacement"})
        self.assertEqual(await asyncio.wait_for(messages.get(), timeout=2), {"generation": "replacement"})

        await client.disconnect()
        self.assertFalse(client.is_connected)
