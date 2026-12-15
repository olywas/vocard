import asyncio
import logging
from collections import OrderedDict
from contextlib import suppress
from time import monotonic

import aiohttp
from discord.ext import commands

from voicelink.config import Config
from voicelink.panel_search import empty_artist_reply
from .methods import (
    ipc_user_id, panel_error, panel_read_kind, panel_reply, panel_search_limit, process_methods,
    spotify_error, spotify_request_id, spotify_request_kind,
)


MAX_PANEL_SEARCHES = 4
MAX_ARTIST_LOOKUPS = 2
MAX_HOME_READS = 4
MAX_PROFILE_READS = 4
MAX_SPOTIFY_REQUESTS = 4
MAX_COMPLETED_SPOTIFY_REQUESTS = 512
SPOTIFY_REQUEST_RETENTION = 600
MAX_PENDING_SCRATCH = 8
SCRATCH_MOTION_MAX_AGE = 0.12


class _ScratchMailbox:
    """Keep one latest motion and one pending release per listener, with one request in flight."""

    def __init__(self, dispatch):
        self._dispatch = dispatch
        self._motion = {}
        self._releases = {}
        self._worker = None
        self._active = None

    def submit(self, user_id, payload):
        if payload.get("release") is True:
            self._motion.pop(user_id, None)
            pending = self._releases
        else:
            pending = self._motion
        if user_id not in pending and len(pending) >= MAX_PENDING_SCRATCH:
            return
        pending[user_id] = (monotonic(), payload)
        if self._worker is None:
            self._worker = asyncio.create_task(self._drain())

    def discard(self, user_id):
        self._motion.pop(user_id, None)
        self._releases.pop(user_id, None)
        if self._active and self._active[0] == user_id:
            self._active[1].cancel()

    async def close(self):
        if self._worker is not None:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)

    async def _drain(self):
        while pending := self._releases or self._motion:
            user_id = next(iter(pending))
            queued, payload = pending.pop(user_id)
            if pending is self._motion and monotonic() - queued >= SCRATCH_MOTION_MAX_AGE:
                continue
            request = asyncio.create_task(self._dispatch(payload))
            self._active = (user_id, request)
            try:
                await request
            except asyncio.CancelledError:
                # A browser closing cancels only its request. The bot socket stops the worker.
                if asyncio.current_task().cancelling():
                    raise
            finally:
                self._active = None
        self._worker = None


class IPCClient:
    def __init__(
        self,
        bot: commands.Bot,
        host: str = "localhost",
        port: int = 0,
        password: str = "",
        heartbeat: int = 30,
        secure: bool = False,
        **kwargs,
    ) -> None:
        self._bot = bot
        self._heartbeat = heartbeat
        self._is_connected = False
        self._logger = logging.getLogger("vocard.ipc_client")
        self._websocket_url = f"{'wss' if secure else 'ws'}://{host}:{port}/ws_bot"
        self._websocket: aiohttp.ClientWebSocketResponse | None = None
        self._task: asyncio.Task | None = None
        self._spotify_requests = {}
        self._completed_spotify_requests = OrderedDict()
        self._headers = {
            "Authorization": password,
            "User-Id": str(bot.user.id),
            "Client-Version": Config().version,
        }

    async def _listen(self) -> None:
        searches = {}
        artist_lookups = set()
        home_reads = {}
        profile_reads = {}
        scratch = _ScratchMailbox(self._run_background_request)
        try:
            while True:
                message = await self._websocket.receive()
                if message.type in (
                    aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR,
                ):
                    return
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    payload = message.json()
                except ValueError:
                    self._logger.warning("IPC_MESSAGE_INVALID_JSON version=%s", Config().version)
                    continue
                if isinstance(payload, dict):
                    op = payload.get("op")
                    if op == "updateScratch":
                        if (user_id := ipc_user_id(payload)) is not None:
                            scratch.submit(user_id, payload)
                        continue
                    callback = payload.get("callback")
                    if (spotify_kind := spotify_request_kind(payload)) and (user_id := ipc_user_id(payload)) is not None:
                        await self._start_spotify_request(payload, user_id, spotify_kind)
                        continue
                    if (kind := panel_read_kind(payload)) and (user_id := ipc_user_id(payload)) is not None:
                        if kind == "initUser":
                            profile_reads = {key: task for key, task in profile_reads.items() if not task.done()}
                            reads, limit = profile_reads, MAX_PROFILE_READS
                        else:
                            home_reads = {key: task for key, task in home_reads.items() if not task.done()}
                            reads, limit = home_reads, MAX_HOME_READS
                        key = (user_id, kind, panel_reply(payload).get("callback"))
                        if kind == "initUser" and str(payload.get("requestId", "")).startswith("boot_"):
                            # A new socket supersedes the old tab for this listener only.
                            stale = [home_reads.pop(k) for k in list(home_reads) if k[0] == user_id]
                            if key in reads:
                                stale.append(reads.pop(key))
                            if user_id in searches:
                                stale.append(searches.pop(user_id))
                            for task in stale:
                                task.cancel()
                            if stale:
                                await asyncio.gather(*stale, return_exceptions=True)
                        if key in reads or len(reads) >= limit:
                            await self.send(panel_error(payload, "IPC_REQUEST_BUSY", "pending_reads", logger=self._logger))
                        else:
                            reads[key] = asyncio.create_task(self._run_background_request(payload))
                        continue
                    if op == "getTracks" and callback == "current-artist" and ipc_user_id(payload) is not None:
                        artist_lookups = {task for task in artist_lookups if not task.done()}
                        if len(artist_lookups) >= MAX_ARTIST_LOOKUPS:
                            await self.send(empty_artist_reply(payload))
                        else:
                            artist_lookups.add(asyncio.create_task(self._run_background_request(payload)))
                        continue
                    is_panel_search = op == "getTracks" and callback == "search-result-tracks" and "source" in payload
                    user_id = ipc_user_id(payload) if is_panel_search or op == "closeConnection" else None
                    if user_id is not None:
                        if op == "closeConnection":
                            scratch.discard(user_id)
                        searches = {uid: task for uid, task in searches.items() if not task.done()}
                        if previous := searches.pop(user_id, None):
                            previous.cancel()
                            await asyncio.gather(previous, return_exceptions=True)
                        if is_panel_search:
                            if len(searches) >= MAX_PANEL_SEARCHES:
                                await self.send(panel_search_limit(payload, "pending_searches", self._logger))
                            else:
                                searches[user_id] = asyncio.create_task(self._run_background_request(payload))
                            continue
                await process_methods(self, self._bot, payload)
        finally:
            self._is_connected = False
            tasks = (*searches.values(), *artist_lookups, *home_reads.values(), *profile_reads.values())
            for task in tasks:
                task.cancel()
            await scratch.close()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_background_request(self, payload: dict) -> None:
        try:
            await process_methods(self, self._bot, payload)
        except Exception as error:
            self._logger.error("IPC_BACKGROUND_TASK_FAILED version=%s op=%s error=%s", Config().version, payload["op"], type(error).__name__)

    async def _start_spotify_request(self, payload: dict, user_id: int, kind: str) -> None:
        request_id = spotify_request_id(payload)
        if request_id is None and kind not in ("createPlaylist", "getPlaylist"):
            await self.send(spotify_error(payload, "SPOTIFY_IMPORT_INVALID", "request_id"))
            return
        # A slow linked playlist must not block opening another list or saving.
        key = (user_id, str(payload.get("playlistId")) if kind == "getPlaylist" else None)
        previous = self._spotify_requests.get(key)
        now = monotonic()
        completed = self._completed_spotify_requests
        while completed and next(iter(completed.values())) <= now:
            completed.popitem(last=False)
        if request_id is not None and ((user_id, request_id) in completed or (previous and previous[0] == request_id)):
            return
        if previous or len(self._spotify_requests) >= MAX_SPOTIFY_REQUESTS:
            await self.send(spotify_error(payload, "SPOTIFY_IMPORT_BUSY", "pending_spotify_request"))
            return
        # A confirmed operation may already have reached MongoDB or the queue
        # when the socket closes. Let it finish across reconnects.
        task = asyncio.create_task(self._finish_spotify_request(payload, key, request_id))
        self._spotify_requests[key] = (request_id, task)

    async def _finish_spotify_request(self, payload: dict, key: tuple[int, str | None], request_id: int | None) -> None:
        try:
            await self._run_background_request(payload)
        finally:
            self._spotify_requests.pop(key, None)
            if request_id is not None:
                completed = self._completed_spotify_requests
                completed[(key[0], request_id)] = monotonic() + SPOTIFY_REQUEST_RETENTION
                if len(completed) > MAX_COMPLETED_SPOTIFY_REQUESTS:
                    completed.popitem(last=False)

    async def send(self, data: dict) -> None:
        websocket = self._websocket
        if not self._is_connected or websocket is None or websocket.closed:
            return
        try:
            await websocket.send_json(data)
        except (aiohttp.ClientConnectionError, OSError) as error:
            if websocket is self._websocket:
                self._is_connected = False
            self._logger.warning("IPC_SEND_DISCONNECTED version=%s error=%s", Config().version, type(error).__name__)
            await websocket.close()

    async def _run(self) -> None:
        await self._bot.wait_until_ready()
        # The web service may return at a different address after recreation.
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(use_dns_cache=False)) as session:
            while True:
                try:
                    self._websocket = await asyncio.wait_for(
                        session.ws_connect(self._websocket_url, headers=self._headers, heartbeat=self._heartbeat),
                        timeout=10,
                    )
                    self._is_connected = True
                    self._logger.info("Connected to dashboard.")
                    await self._listen()
                except (aiohttp.ClientError, OSError, TimeoutError) as error:
                    self._logger.warning("IPC_CONNECTION_FAILED version=%s error=%s", Config().version, type(error).__name__)
                finally:
                    self._is_connected = False
                    if self._websocket:
                        await self._websocket.close()
                        self._websocket = None
                await asyncio.sleep(10)

    async def connect(self) -> None:
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def disconnect(self) -> None:
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._spotify_requests:
            await asyncio.gather(*(task for _, task in self._spotify_requests.values()), return_exceptions=True)

    @property
    def is_connected(self) -> bool:
        return bool(self._is_connected and self._websocket and not self._websocket.closed)
