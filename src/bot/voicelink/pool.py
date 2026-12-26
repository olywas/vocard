"""MIT License

Copyright (c) 2023 - present Vocard Development

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import aiohttp
import logging

from discord import Client, Member
from discord.ext.commands import Bot
from time import monotonic, time
from typing import Dict, Optional, Union, List, Any, Sequence, TYPE_CHECKING
from urllib.parse import quote
from uuid import uuid4

from . import (
    __version__
)

from .enums import SearchType, NodeAlgorithm
from .exceptions import (
    NodeConnectionFailure,
    NodeCreationError,
    NodeException,
    NodeNotAvailable,
    NoNodesAvailable,
    TrackLoadError
)
from .objects import Playlist, Track
from .utils import ExponentialBackoff, NodeStats, NodeInfo, Ping
from .enums import RequestMethod
from .ratelimit import YTRatelimit, YTToken, STRATEGY
from .config import Config
from .audio_sources import remember_radio_track, search_identifier
from .panel_search import load_error_is_rate_limited
from .radio import station_for_url, station_track

if TYPE_CHECKING:
    from .player import Player

NODE_VERSION = "v4"
NODE_READY_TIMEOUT_SECONDS = 10
NODE_RESUME_TIMEOUT_SECONDS = 60
NODE_MAX_RETRY_DELAY_SECONDS = 10
AUDIO_STATS_LOG_INTERVAL_SECONDS = 55
AUDIO_PING_MAX_AGE_MS = 30_000
AUDIO_FRAME_DEFICIT_THRESHOLD = 5  # 100 ms total in a minute, not necessarily consecutive.
CROSSFADE_ROUTE = re.compile(r"vocard/sessions/[^/]+/players/[0-9]+/crossfade")


def sync_cadence(node: "Node") -> None:
    if (cadence := getattr(node, "_cadence", None)) is not None:
        cadence.set_active(any(p.is_playing and not p.is_paused for p in node.players.values()))


def _read_stat_count(value: Any, *, allow_negative: bool = False) -> int | None:
    if type(value) is int and (value >= 0 or allow_negative):
        return value
    return None


def _format_stat_load(value: Any) -> str:
    if type(value) in (float, int) and 0 <= value <= 1:
        return f"{value:.3f}"
    return "unknown"


class Node:
    """The base class for a node.
       This node object represents a Lavalink node.
    """

    def __init__(
        self,
        *,
        pool,
        bot: Bot,
        host: str,
        port: int,
        password: str,
        identifier: str,
        secure: bool = False,
        heartbeat: int = 30,
        yt_ratelimit: dict = None,
        session: Optional[aiohttp.ClientSession] = None,
        resume_key: Optional[str] = None,
        logger: Optional[logging.Logger] = None
    ):
        self._bot: Bot = bot
        self._host: str = host
        self._port: int = port
        self._pool: NodePool = pool
        self._password: str = password
        self._identifier: str = identifier
        self._heartbeat: int = heartbeat
        self._secure: bool = secure
        self._logger: Optional[logging.Logger] = logger
        self._stats: Optional[NodeStats] = None
        self._last_audio_stats_log: float | None = None

        self._websocket_uri: str = f"{'wss' if self._secure else 'ws'}://{self._host}:{self._port}/" + NODE_VERSION + "/websocket"
        self._rest_uri: str = f"{'https' if self._secure else 'http'}://{self._host}:{self._port}"

        self._session: aiohttp.ClientSession = session or aiohttp.ClientSession()
        self._websocket: aiohttp.ClientWebSocketResponse = None
        self._task: asyncio.Task = None

        self.resume_key: str = resume_key or str(os.urandom(8).hex())
        self._session_id: str = None
        self._scratch_enabled = False
        self._crossfade_enabled = False
        self._live_dsp_enabled = False
        self._available = False
        self._closing = False
        self._connection_lock = asyncio.Lock()

        self._headers: Dict[str, str] = {
            "Authorization": self._password,
            "User-Id": str(bot.user.id),
            "Client-Name": f"Voicelink/{__version__}",
        }

        self._players: Dict[int, Player] = {}
        self._cadence = None
        self._audio_sample_task = None
        if sys.platform == "linux" and (release := os.getenv("VOCARD_RELEASE")):
            from audio_cadence import AudioCadence
            self._cadence = AudioCadence(release)
        self._info: Optional[NodeInfo] = None

        self.yt_ratelimit: Optional[YTRatelimit] = STRATEGY.get(yt_ratelimit.get("strategy"))(self, yt_ratelimit) if yt_ratelimit and yt_ratelimit.get("tokens") else None

        self._bot.add_listener(self._update_handler, "on_socket_response")

    def __repr__(self):
        return (
            f"<Voicelink.node ws_uri={self._websocket_uri} rest_uri={self._rest_uri} "
            f"player_count={len(self._players)}>"
        )

    def get_player(self, guild_id: int) -> Optional[Player]:
        """Takes a guild ID as a parameter. Returns a voicelink Player object."""
        return self._players.get(guild_id, None)

    @property
    def is_connected(self) -> bool:
        """"Property which returns whether this node is connected or not"""
        return self._available and self._websocket is not None and not self._websocket.closed


    @property
    def stats(self) -> NodeStats:
        """Property which returns the node stats."""
        return self._stats

    @property
    def players(self) -> Dict[int, Player]:
        """Property which returns a dict containing the guild ID and the player object."""
        return self._players

    @property
    def bot(self) -> Bot:
        """Property which returns the discord.py client linked to this node"""
        return self._bot

    @property
    def player_count(self) -> int:
        """Property which returns how many players are connected to this node"""
        return len(self.players)

    @property
    def pool(self) -> NodePool:
        """Property which returns the pool this node is apart of"""
        return self._pool

    @property
    def latency(self) -> float:
        """Property which returns the latency of the node"""
        return Ping(self._host, port=self._port).get_ping()

    async def _update_handler(self, data: dict) -> None:
        await self._bot.wait_until_ready()

        if not data:
            return

        if data["t"] == "VOICE_SERVER_UPDATE":
            guild_id = int(data["d"]["guild_id"])
            try:
                player = self._players[guild_id]
                await player.on_voice_server_update(data["d"])
            except KeyError:
                return

        elif data["t"] == "VOICE_STATE_UPDATE":
            if int(data["d"]["user_id"]) != self._bot.user.id:
                return

            guild_id = int(data["d"]["guild_id"])
            try:
                player = self._players[guild_id]
                await player.on_voice_state_update(data["d"])
            except KeyError:
                return

    async def _listen(self, replay: Sequence[dict] = ()) -> None:
        version = os.getenv("VOCARD_RELEASE", "dev")
        incident = None
        resumed = False
        while not self._closing:
            payloads = asyncio.Queue()
            reader = asyncio.create_task(self._read_websocket(self._websocket, payloads))
            try:
                if incident is not None and not resumed:
                    await self.reconnect(incident)
                for payload in replay:
                    await self._receive_payload(payload)
                if incident is not None:
                    await self._continue_pending_players(incident)
                while (payload := await payloads.get()) is not None:
                    await self._receive_payload(payload)
                reason = await reader
            finally:
                if not reader.done():
                    reader.cancel()
                    await asyncio.gather(reader, return_exceptions=True)

            if self._closing:
                return

            incident = uuid4().hex
            self._logger.warning("AUDIO_NODE_DISCONNECTED id=%s version=%s component=lavalink reason=%s",
                                 incident, version, reason)
            await self._websocket.close()
            backoff = ExponentialBackoff()
            attempt = 0
            while not self._closing:
                await asyncio.sleep(min(NODE_MAX_RETRY_DELAY_SECONDS, backoff.delay()))
                attempt += 1
                try:
                    resumed, replay = await self._open_websocket()
                except Exception as error:
                    self._logger.warning("AUDIO_NODE_RETRY_FAILED id=%s version=%s component=lavalink attempt=%s error=%s status=%s",
                                         incident, version, attempt, type(error).__name__, getattr(error, "status", None))
                    continue

                self._logger.info("AUDIO_NODE_RECOVERED id=%s version=%s component=lavalink attempt=%s resumed=%s",
                                  incident, version, attempt, resumed)
                break

    async def _read_websocket(self, websocket, payloads: asyncio.Queue) -> str:
        # A player event can wait for an in-flight REST PATCH that emits another event.
        try:
            while True:
                message = await websocket.receive()
                if message.type != aiohttp.WSMsgType.TEXT:
                    return message.type.name
                payload = message.json()
                if isinstance(payload, dict):
                    payloads.put_nowait(payload)
        except Exception as error:
            return type(error).__name__
        finally:
            self._available = False
            self._live_dsp_enabled = False
            payloads.put_nowait(None)

    async def _receive_payload(self, payload: dict) -> None:
        try:
            await self._handle_payload(payload)
        except Exception as error:
            self._logger.warning("AUDIO_NODE_EVENT_FAILED id=%s version=%s component=lavalink error=%s",
                                 uuid4().hex, os.getenv("VOCARD_RELEASE", "dev"), type(error).__name__)

    async def _continue_pending_players(self, incident: str) -> None:
        for player in self.players.copy().values():
            try:
                if getattr(player, "_pending_voice", False):
                    await player._dispatch_voice_update()
                if player.current is None and getattr(player, "_pending_next", False):
                    await player.do_next()
            except Exception as error:
                self._logger.warning("AUDIO_PLAYER_PENDING_FAILED id=%s version=%s component=player error=%s",
                                     incident, os.getenv("VOCARD_RELEASE", "dev"), type(error).__name__)

    async def _handle_payload(self, data: dict) -> None:
        if not isinstance(data, dict):
            return
        op = data.get("op", None)
        if not op:
            return

        if op == "stats":
            self._handle_stats(data)
            return

        if "guildId" in data:
            if not (player := self._players.get(int(data["guildId"]))):
                return

        if op == "event":
            await player._dispatch_event(data)
        elif op == "playerUpdate":
            await player._update_state(data)
            sync_cadence(self)

    def _handle_stats(self, data: dict) -> None:
        memory = data.get("memory")
        cpu = data.get("cpu")
        stats = {
            **data,
            "memory": memory if isinstance(memory, dict) else {},
            "cpu": cpu if isinstance(cpu, dict) else {},
        }
        self._stats = NodeStats(stats)
        if self._logger is None or not _read_stat_count(self._stats.players_active):
            return

        active_players = [player for player in self._players.values() if player.is_playing and not player.is_paused]
        if not active_players:
            return

        now = monotonic()
        if self._last_audio_stats_log is not None and now - self._last_audio_stats_log < AUDIO_STATS_LOG_INTERVAL_SECONDS:
            return
        self._last_audio_stats_log = now

        frames = data.get("frameStats")
        if not isinstance(frames, dict):
            frames = {}
        sent = _read_stat_count(frames.get("sent"))
        nulled = _read_stat_count(frames.get("nulled"))
        deficit = _read_stat_count(frames.get("deficit"), allow_negative=True)

        # Player.ping is rounded in seconds and cannot represent missing samples.
        now_ms = time() * 1_000
        discord_ping_ms = max((
            ping for player in active_players
            if 0 <= now_ms - player._last_ping_update <= AUDIO_PING_MAX_AGE_MS
            if (ping := _read_stat_count(player._ping)) is not None
        ), default=None)
        peak = max((value for player in active_players
                    if (value := _read_stat_count(getattr(player, "_peak_ping", None))) is not None), default=None)
        for player in self._players.values():
            player._peak_ping = None
        values = (
            sent, nulled, deficit, _format_stat_load(self._stats.cpu_process_load),
            _format_stat_load(self._stats.cpu_system_load), discord_ping_ms, peak,
        )
        message = (
            "version=%s component=lavalink stage=audio sent=%s nulled=%s deficit=%s "
            "jvm_load=%s system_load=%s discord_ping_ms=%s ping_max_ms=%s"
        )
        fields = (os.getenv("VOCARD_RELEASE", "dev"),) + tuple("unknown" if value is None else value for value in values)
        if (nulled is not None and nulled > 0) or (deficit is not None and deficit >= AUDIO_FRAME_DEFICIT_THRESHOLD):
            self._logger.warning("AUDIO_FRAME_GAP id=%s " + message, uuid4().hex, *fields)
        else:
            self._logger.info("AUDIO_PLAYBACK_STATS " + message, *fields)

    async def send(self, method: RequestMethod, query: str, data: Union[dict, str] = {}, *, during_handshake=False) -> dict:
        if not self._available and not during_handshake:
            raise NodeNotAvailable(f"The node '{self._identifier}' is unavailable.")
        uri: str = f"{self._rest_uri}/{NODE_VERSION}/{query}"
        async with self._session.request(
            method=method.value,
            url=uri,
            headers={"Authorization": self._password},
            json=data
        ) as resp:
            if resp.status >= 300:
                reference = engine_code = None
                if CROSSFADE_ROUTE.fullmatch(query.partition("?")[0]):
                    from audio_report import CROSSFADE_CODES, normalize_incident
                    reference = normalize_incident(resp.headers.get("X-Vocard-Incident", ""))
                    header = resp.headers.get("X-Vocard-Error", "")
                    if header in CROSSFADE_CODES:
                        engine_code = header
                elif resp.status == 503 and query.endswith("/scratch"):
                    from audio_report import INCIDENT
                    header = resp.headers.get("X-Vocard-Incident", "")
                    if INCIDENT.fullmatch(header):
                        reference = header
                raise NodeException("Getting errors from Lavalink REST api", status=resp.status,
                                    reference=reference, engine_code=engine_code)

            if resp.status in (202, 204):
                return {}
            if method == RequestMethod.DELETE:
                return await resp.json(content_type=None)

            return await resp.json()

    async def _audio_capabilities(self) -> dict:
        if not any(plugin.name == "vocard-prefetch" for plugin in getattr(self._info, "plugins", ()) or ()):
            return {}
        try:
            async with asyncio.timeout(0.5):
                reply = await self.send(RequestMethod.GET, "vocard/capabilities", during_handshake=True)
            return reply if isinstance(reply, dict) else {}
        except (NodeException, aiohttp.ClientError, TimeoutError, ValueError) as error:
            self._logger.warning("DJ_SCRATCH_UNAVAILABLE id=%s version=%s component=lavalink stage=prepare reason=%s",
                                 uuid4().hex, os.getenv("VOCARD_RELEASE", "dev"), type(error).__name__)
            return {}

    async def _open_websocket(self) -> tuple[bool, list[dict]]:
        headers = self._headers.copy()
        if self._session_id:
            headers["Session-Id"] = self._session_id

        websocket = None
        replay = []
        try:
            async with asyncio.timeout(NODE_READY_TIMEOUT_SECONDS):
                websocket = await self._session.ws_connect(
                    self._websocket_uri, headers=headers, heartbeat=self._heartbeat
                )
                while True:
                    message = await websocket.receive()
                    if message.type != aiohttp.WSMsgType.TEXT:
                        raise NodeConnectionFailure("Lavalink disconnected before ready.")
                    payload = message.json()
                    if isinstance(payload, dict) and payload.get("op") == "ready":
                        break
                    replay.append(payload)

                session_id = payload.get("sessionId")
                if not isinstance(session_id, str) or not session_id:
                    raise NodeConnectionFailure("Lavalink did not return a session ID.")
                resumed = payload.get("resumed") is True and session_id == self._session_id
                if not resumed:
                    await self.send(RequestMethod.PATCH, f"sessions/{session_id}", {
                        "resuming": True, "timeout": NODE_RESUME_TIMEOUT_SECONDS,
                    }, during_handshake=True)
                if self._info is None:
                    self._info = NodeInfo(await self.send(RequestMethod.GET, "info", during_handshake=True))
                capabilities = await self._audio_capabilities()
                self._scratch_enabled = capabilities.get("scratch") is True
                self._crossfade_enabled = capabilities.get("crossfade") is True
                self._live_dsp_enabled = capabilities.get("liveDsp") is True
        except (Exception, asyncio.CancelledError):
            if websocket is not None:
                await websocket.close()
            raise

        self._websocket = websocket
        self._session_id = session_id
        self._available = True
        return resumed, replay

    async def connect(self) -> Node:
        """Starts the Lavalink connection and waits for its session to be usable."""
        async with self._connection_lock:
            if self._task is not None and not self._task.done():
                return self
            self._closing = False
            try:
                _, replay = await self._open_websocket()
            except (aiohttp.ClientError, TimeoutError) as error:
                raise NodeConnectionFailure(f"Could not open Lavalink session: {type(error).__name__}.") from error
            self._task = self._bot.loop.create_task(self._listen(replay))
            if self._cadence is not None and (
                self._audio_sample_task is None or self._audio_sample_task.done()
            ) and (self._pool is None or not any(
                node._audio_sample_task is not None and not node._audio_sample_task.done()
                for node in self._pool._nodes.values()
            )):
                from audio_sampler import run_audio_sampler
                self._audio_sample_task = asyncio.create_task(run_audio_sampler(self, AUDIO_PING_MAX_AGE_MS))
            self._logger.info("Node [%s] is connected!", self._identifier)
            return self

    async def disconnect(self, remove_from_pool: bool = False) -> None:
        """Disconnects a connected Lavalink node and removes it from the node pool.
           This also destroys any players connected to the node.
        """
        async with self._connection_lock:
            self._closing = True
            if self._audio_sample_task is not None:
                self._audio_sample_task.cancel()
            try:
                for player in self.players.copy().values():
                    await player.teardown()
            finally:
                if self._cadence is not None:
                    self._cadence.set_active(False)
                if self._audio_sample_task is not None:
                    await asyncio.gather(self._audio_sample_task, return_exceptions=True)
                    self._audio_sample_task = None
                if self._task is not None:
                    self._task.cancel()
                    await asyncio.gather(self._task, return_exceptions=True)
                if self._websocket is not None:
                    await self._websocket.close()
                if remove_from_pool:
                    self._pool._nodes.pop(self._identifier, None)
                self._available = False
                self._live_dsp_enabled = False
                self._session_id = None

        self._logger.info(f"Node [{self._identifier}] is disconnected!")

    async def reconnect(self, incident: str | None = None) -> None:
        """Rebuilds players when Lavalink had to create a new control session."""
        for player in self.players.copy().values():
            try:
                async with asyncio.timeout(NODE_READY_TIMEOUT_SECONDS + 5):
                    if player._voice_state:
                        await player._dispatch_voice_update(force=True)
                    if player.current is not None:
                        async with player._next_lock:
                            track = player.current
                            if track is not None:
                                end = track.end_time or track.length
                                start = 0 if track.is_stream else min(player._last_position, max(0, end - 1))
                                await player.play(track=track, start=start, restore_state=True)
            except Exception as error:
                self._logger.warning("AUDIO_PLAYER_RECOVERY_FAILED id=%s version=%s component=player error=%s",
                                     incident or uuid4().hex, os.getenv("VOCARD_RELEASE", "dev"), type(error).__name__)
                await player.teardown()

    async def build_track(
        self,
        identifier: str,
        requester: Member = None
    ) -> Track:
        """
        Builds a track using a valid track identifier

        You can also pass in a discord.py Context object to get a
        Context object on the track it builds.
        """

        data = await self.send(RequestMethod.GET, f"decodetrack?encodedTrack={identifier}")
        return Track(track_id=identifier, info=data, requester=requester)

    async def get_tracks(
        self,
        query: str,
        *,
        requester: Member,
        search_type: SearchType = None
    ) -> Union[List[Track], Playlist]:
        """
        Fetches tracks from the node's REST api to parse into Lavalink.

        You can also pass in a discord.py Context object to get a
        Context object on any track you search.
        """
        if not search_type:
            search_type = Config().search_platform

        query = search_identifier(query, search_type)
        if query in Config().managed_radio_urls and (station := station_for_url(query)):
            track_id = station_track(station)
            return [Track(track_id=track_id, info=Track.decode(track_id), requester=requester)]

        response: dict[str, Any] = await self.send(RequestMethod.GET, f"loadtracks?identifier={quote(query)}")
        data = response.get("data")
        load_type = response.get("loadType")

        if not load_type:
            raise TrackLoadError("There was an error while trying to load this track.")

        elif load_type == "empty":
            return None

        elif load_type == "error":
            details = data if isinstance(data, dict) else {}
            message = details.get("message", "There was an error while trying to load this track.")
            severity = details.get("severity", "unknown")
            status = 429 if load_error_is_rate_limited(details) else None
            raise TrackLoadError(f"{message} [{severity}]", status=status)

        elif load_type in ("playlist", "recommendations"):
            result = Playlist(playlist_info=data["info"], tracks=data["tracks"], requester=requester)

        elif load_type == "search":
            result = [Track(track_id=track["encoded"], info=track["info"], requester=requester) for track in data]

        elif load_type == "track":
            result = [Track(track_id=data["encoded"], info=data["info"], requester=requester)]
        else:
            return None

        if query in Config().radio_urls:
            for track in result.tracks if isinstance(result, Playlist) else result:
                remember_radio_track(query, track.info, track.track_id)
        return result

    async def update_refresh_yt_access_token(self, token: YTToken) -> dict:
        if not self._available:
            raise NodeNotAvailable(f"The node '{self._identifier}' is unavailable.")

        uri: str = f"{self._rest_uri}/youtube"
        async with self._session.request(
            method="POST",
            url=uri,
            headers={"Authorization": self._password},
            json={"refreshToken": token.token}
        ) as resp:
            if resp.status >= 300:
                raise NodeException(f"Getting errors from Lavalink REST api")

class NodePool:
    """The base class for the node pool.
       This holds all the nodes that are to be used by the bot.
    """

    _nodes: Dict[str, Node] = {}

    def __repr__(self):
        return f"<Voicelink.NodePool node_count={self.node_count}>"

    @property
    def nodes(self) -> Dict[str, Node]:
        """Property which returns a dict with the node identifier and the Node object."""
        return self._nodes

    @property
    def node_count(self) -> Optional[Node]:
        return len(self._nodes.values())

    @classmethod
    def get_best_node(cls, *, algorithm: NodeAlgorithm) -> Node:
        """Fetches the best node based on an NodeAlgorithm.
         This option is preferred if you want to choose the best node
         from a multi-node setup using either the node's latency
         or the node's voice region.
         Use NodeAlgorithm.BY_PING if you want to get the best node
         based on the node's latency.
         Use NodeAlgorithm.by_region if you want to get the best node
         based on the node's voice region. This method will only work
         if you set a voice region when you create a node.
         Use NodeAlgorithm.BY_PLAYERS if you want to get the best node
         based on how players it has. This method will return a node with
         the least amount of players
        """
        available_nodes = [node for node in cls._nodes.values() if node._available]

        if not available_nodes:
            raise NoNodesAvailable("There are no nodes available.")

        if algorithm == NodeAlgorithm.BY_PING:
            tested_nodes = {node: node.latency for node in available_nodes}
            return min(tested_nodes, key=tested_nodes.get)

        elif algorithm == NodeAlgorithm.BY_PLAYERS:
            tested_nodes = {node: len(node.players.keys()) for node in available_nodes}
            return min(tested_nodes, key=tested_nodes.get)

    @classmethod
    def get_node(cls, *, identifier: str = None) -> Node:
        """Fetches a node from the node pool using it's identifier.
           If no identifier is provided, it will choose a node at random.
        """

        available_nodes = { node
            for _, node in cls._nodes.items() if node.is_connected
        }

        if identifier:
            available_nodes = { node for node in available_nodes if node._identifier == identifier }

        if not available_nodes:
            raise NoNodesAvailable("There are no nodes available.")

        nodes = {node: len(node.players.keys()) for node in available_nodes}
        return min(nodes, key=nodes.get)

    @classmethod
    async def create_node(
        cls,
        *,
        bot: Client,
        host: str,
        port: str,
        password: str,
        identifier: str,
        secure: bool = False,
        heartbeat: int = 30,
        yt_ratelimit: dict = None,
        session: Optional[aiohttp.ClientSession] = None,
        resume_key: Optional[str] = None,
        logger: Optional[logging.Logger] = None
    ) -> Node:
        """Creates a Node object to be then added into the node pool.
        """
        if identifier in cls._nodes.keys():
            raise NodeCreationError(f"A node with identifier '{identifier}' already exists.")

        if not logger:
            logger = logging.getLogger("vocard")

        node = Node(
            pool=cls, bot=bot, host=host, port=port, password=password,
            identifier=identifier, secure=secure, heartbeat=heartbeat, yt_ratelimit=yt_ratelimit,
            session=session, resume_key=resume_key, logger=logger
        )

        await node.connect()
        cls._nodes[node._identifier] = node
        return node
