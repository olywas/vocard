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

import time, logging, asyncio
import os

from math import ceil
from random import shuffle, choice
from time import monotonic
from typing import Any, Dict, List, Optional, Union, Tuple, TYPE_CHECKING
from uuid import uuid4

from aiohttp import ClientError

from discord import (
    Client,
    Guild,
    VoiceChannel,
    VoiceProtocol,
    Member,
    Message,
    PartialMessage,
    Interaction,
    Locale,
    errors,
    ChannelType
)

from discord.ext import commands

from . import events
from .config import Config
from .pool import Node, NodePool, sync_cadence
from .objects import Track, Playlist
from .filters import (EFFECT_FADE_RANGES, TIMESCALE_DEFAULTS, EffectFade, Filter, Filters, effect_filter_payload,
                      supports_effect_fade)
from .dj_transition import DjTransition
from .enums import SearchType, LoopType, RequestMethod, TrackRecType
from .events import VoicelinkEvent, TrackEndEvent, TrackStartEvent, TrackExceptionEvent
from .exceptions import VoiceAccessError, VoicelinkException, TrackInvalidPosition, FilterTagAlreadyInUse, DuplicateTrack, NodeNotAvailable, NodeException
from .placeholders import PlayerPlaceholder
from .queue import Queue, QUEUE_TYPES
from .mongodb import MongoDBHandler
from .language import LangHandler
from .views import InteractiveController
from .utils import format_ms, dispatch_message
from .audio_sources import validate_track_source
from .radio import playback_id, STATIONS
from .radio_display import RadioDisplay, radio_state

RELEASE = os.getenv("VOCARD_RELEASE", "dev")
EMPTY_VOICE_CHANNEL_TIMEOUT = 60
EMPTY_VOICE_CHANNEL_RETRY = 10
VOICE_PING_WARNING_MS = 250
EARLY_END_MARGIN_MS = 10_000
SOURCE_FAILURE_END_WINDOW = 15.0
SOURCE_CONTROL_GRACE = 2.0
FAILURE_ADVANCE_INTERVAL = 5.0
AUTOPLAY_PREPARE_WINDOW_MS = 20_000
AUTOPLAY_PREPARE_TIMEOUT = 5.0
AUTOPLAY_PREPARE_TTL = 30.0
AUTOPLAY_PREPARE_LIMIT = 20
AUTOPLAY_FALLBACK_TIMEOUT = 15.0
AUDIO_REPORT_SOURCES = ("http", "youtube", "youtubemusic", "spotify", "soundcloud")
TRACK_EXCEPTION_CAUSES = {
    "java.net.SocketTimeoutException": "timeout",
    "java.net.http.HttpTimeoutException": "timeout",
    "java.util.concurrent.TimeoutException": "timeout",
    "java.net.ConnectException": "network",
    "java.net.SocketException": "network",
    "java.net.UnknownHostException": "network",
    "javax.net.ssl.SSLException": "tls",
    "javax.net.ssl.SSLHandshakeException": "tls",
    "java.io.EOFException": "end_of_stream",
    "java.io.IOException": "io",
    "java.lang.InterruptedException": "interrupted",
}
CONTENT_UNAVAILABLE = "This content isn’t available."

if TYPE_CHECKING:
    from .ipc import IPCClient


def _is_live_radio(track):
    return bool(track and track.source == "http" and track.is_stream)


def _audio_control_session(node: Node) -> tuple[Node, str] | None:
    session_id = getattr(node, "_session_id", None)
    return (node, session_id) if session_id else None


def check_voice_permissions(channel: VoiceChannel, member: Member) -> None:
    if channel is None:
        raise VoiceAccessError("noChannel")
    if channel.guild.id != Config().guild_id:
        raise VoiceAccessError("memberPermission")
    permissions = channel.permissions_for(member)
    if not (permissions.view_channel and permissions.connect):
        raise VoiceAccessError("memberPermission")
    bot_member = channel.guild.me
    if bot_member is None:
        raise VoiceAccessError("noPermission")
    permissions = channel.permissions_for(bot_member)
    if not (permissions.view_channel and permissions.connect and permissions.speak):
        raise VoiceAccessError("noPermission")


async def _localized_voice_failure(ctx: Union[commands.Context, Interaction], failure: VoiceAccessError) -> VoicelinkException:
    interaction = ctx if isinstance(ctx, Interaction) else ctx.interaction
    key = f"voice.connection.{failure.reason}"
    if interaction is not None and interaction.locale is Locale.polish:
        message = LangHandler._get_lang("PL", key)
    else:
        message = await LangHandler.get_lang(ctx.guild.id, key)
        if message == "Not found!":
            message = LangHandler._get_lang("EN", key)
    reference = uuid4().hex
    logging.getLogger("vocard.voice").warning(
        "%s id=%s version=%s reason=%s", failure.code, reference, Config().version, failure.reason,
    )
    return VoicelinkException(f"{message} [{failure.code} · {reference}]")


async def ensure_command_voice_access(ctx: Union[commands.Context, Interaction], channel: VoiceChannel) -> None:
    member = ctx.user if isinstance(ctx, Interaction) else ctx.author
    try:
        check_voice_permissions(channel, member)
    except VoiceAccessError as failure:
        raise await _localized_voice_failure(ctx, failure) from None


async def connect_channel(ctx: Union[commands.Context, Interaction], channel: VoiceChannel = None):
    member = ctx.user if isinstance(ctx, Interaction) else ctx.author
    voice = member.voice
    target = channel if channel is not None else voice.channel if voice else None
    await ensure_command_voice_access(ctx, target)
    settings = await MongoDBHandler.get_settings(target.guild.id)
    if channel is None and (member.voice is None or member.voice.channel != target):
        raise await _localized_voice_failure(ctx, VoiceAccessError("noChannel"))
    try:
        player: Player = await target.connect(
            cls=Player(ctx.client if isinstance(ctx, Interaction) else ctx.bot, target, ctx, settings)
        )
    except errors.Forbidden:
        raise await _localized_voice_failure(ctx, VoiceAccessError("noPermission")) from None

    return player

class Player(VoiceProtocol):
    """The base player class for Voicelink.
       In order to initiate a player, you must pass it in as a cls when you connect to a channel.
       i.e: ```py
       await ctx.author.voice.channel.connect(cls=voicelink.Player)
       ```
    """

    def __call__(self, client: Client, channel: VoiceChannel):
        self.client: Client = client
        self.channel: VoiceChannel = channel

        return self

    def __init__(
        self,
        client: Optional[Client] = None,
        channel: Optional[VoiceChannel] = None,
        ctx: Union[commands.Context, Interaction] = None,
        settings: dict[str, Any] = None
    ):
        self.client: Client = client
        self._bot: Client = client
        self._ipc_client: IPCClient = self._bot.ipc_client
        self._ipc_connection: bool = False

        self.context = ctx
        self.dj: Member = ctx.user if isinstance(ctx, Interaction) else ctx.author
        self.channel: VoiceChannel = channel
        self._guild = channel.guild if channel else None

        self.settings: dict = settings
        self.joinTime: float = round(time.time())
        self._volume: int = self.settings.get('volume', 100)
        self.queue: Queue = QUEUE_TYPES.get(self.settings.get("queue_type", "queue").lower())(
            self.settings.get("max_queue", Config().max_queue),
            self.settings.get("duplicate_track", True), self.get_msg
        )

        self._node = NodePool.get_node()
        self._current: Optional[Track] = None
        self._next_lock = asyncio.Lock()
        self._play_lock = asyncio.Lock()
        self._playback_id: Optional[str] = None
        self._playback_end_ms: Optional[int] = None
        self._source_recovery_candidate = None
        self._source_recovery_used_playback = None
        self._source_recovery_control = None
        self._crossfade_confirmation = None
        self._recommendation_attempt: Optional[str] = None
        self._recommendation_task: Optional[asyncio.Task] = None
        self._prepared_recommendations: Optional[Tuple[float, List[Track]]] = None
        self._prefetch_key = None
        self._prefetch_job: Optional[asyncio.Task] = None
        self._pending_next = False
        self._voice_lock = asyncio.Lock()
        self._last_voice = None
        self._pending_voice = False
        self._filters: Filters = Filters()
        self._filters_applied_to: tuple[Node, str] | None = None
        self._volume_applied_to: tuple[Node, str] | None = None
        self._active_effect_fade: EffectFade | None = None
        self._last_tuning_refresh: tuple[str, float] | None = None
        self._restore_filters_on_play = False
        self._tempo = 1.0
        self._dj_transition = DjTransition(self)
        self._radio_display = RadioDisplay()
        self._paused: bool = False
        self._is_connected: bool = False
        self._ping: float = 0.0
        self._peak_ping: Optional[int] = None
        self._last_ping_update: float = 0
        self._track_failed = False
        self._retry_after = 0.0

        self._last_position: float = 0
        self._last_update: float = 0
        self._ending_track: Optional[Track] = None

        self._voice_state: dict = {}

        self.controller: Union[Message, PartialMessage] = None
        self._updating: bool = False

        self.pause_votes = set()
        self.resume_votes = set()
        self.skip_votes = set()
        self.previous_votes = set()
        self.shuffle_votes = set()
        self.stop_votes = set()

        self._ph = PlayerPlaceholder(client, self)
        self._logger: Optional[logging.Logger] = self._node._logger
        self._inactive_cleanup_task: Optional[asyncio.Task[None]] = None
        self._empty_channel_task: Optional[asyncio.Task[None]] = None
        self._tearing_down = False

    def __repr__(self):
        return (
            f"<Voicelink.player bot={self.bot} guildId={self.guild.id} "
            f"is_connected={self.is_connected} is_playing={self.is_playing}>"
        )

    @property
    def position(self) -> float:
        """Property which returns the player's position in a track in milliseconds"""
        if not self.is_playing or not self._current:
            return 0

        elapsed = 0
        if not self.is_paused and self._last_update:
            elapsed = max(0, time.time() * 1000 - self._last_update)
        return min(self._last_position + elapsed * getattr(self, "_tempo", 1), self._current.length)

    @property
    def is_playing(self) -> bool:
        """Property which returns whether or not the player is actively playing a track."""
        return self._is_connected and self._current is not None

    @property
    def is_connected(self) -> bool:
        """Property which returns whether or not the player is connected"""
        return self._is_connected

    @property
    def is_paused(self) -> bool:
        """Property which returns whether or not the player has a track which is paused or not."""
        return self._is_connected and self._paused

    @property
    def current(self) -> Optional[Track]:
        """Property which returns the currently playing track"""
        return self._current

    @property
    def node(self) -> Node:
        """Property which returns the node the player is connected to"""
        return self._node

    @property
    def guild(self) -> Guild:
        """Property which returns the guild associated with the player"""
        return self._guild

    @property
    def volume(self) -> int:
        """Property which returns the players current volume"""
        return self._volume

    @property
    def filters(self) -> Filters:
        """Property which returns the helper class for interacting with filters"""
        return self._filters

    @property
    def bot(self) -> Client:
        """Property which returns the bot associated with this player instance"""
        return self._bot

    @property
    def is_dead(self) -> bool:
        """Returns a bool representing whether the player is dead or not.
           A player is considered dead if it has been destroyed and removed from stored players.
        """
        return self.guild.id not in self._node._players

    @property
    def ping(self) -> float:
        """Calculates and returns the player's current ping in seconds."""
        return round(self._ping / 1000, 2)

    @property
    def autoplay(self) -> bool:
        """Indicates whether the player is set to autoplay."""
        return self.settings.get("autoplay", False)

    @property
    def data(self) -> dict:
        """Returns a dictionary containing the player's data."""
        return {
            "guild_id": self._guild.id,
            "channel_id": self.channel.id,
            "queue": {
                "tracks": [track.data for track in self.queue._queue],
                "position": self.queue._position,
                "repeat_mode": self.queue._repeat.current.name,
                "repeat_position": self.queue._repeat_position
            },
            "dj": self.dj.id,
            "is_paused": self.is_paused,
            "position": self.position,
            "autoplay": self.autoplay
        }

    @property
    def is_ipc_connected(self) -> bool:
        """Indicates whether the Inter-Process Communication (IPC) connection is active."""
        return self._ipc_client._is_connected and self._ipc_connection

    def get_msg(self, *keys) -> Union[list[str], str]:
        """Retrieves a localized message or list of messages based on the given keys
           for the guild associated with this player.
        """
        return LangHandler._get_lang(self.settings.get("lang"), *keys)

    def required(self, leave: bool = False):
        """
        Calculates the number of votes required for a specific action in the voice channel.

        If `leave` is True and the channel has three members, the requirement adjusts to 2 votes.
        """
        if self.settings.get('disabled_vote'):
            return 0

        required = ceil((len(self.channel.members) - 1) / 2.5)
        if leave:
            required += 1

        return required

    def is_user_join(self, user: Member):
        """Checks if a user is present in the voice channel or has 'Manage Server' permission."""
        if user not in self.channel.members:
            if not user.guild_permissions.manage_guild:
                return False
        return True

    def is_privileged(self, user: Member, check_user_join: bool = True) -> bool:
        """
        Determines if a user has privileged access.

        Privileged access is granted if the user is in the bot access list,
        has 'Manage Server' permission, or meets the DJ role criteria in the settings.
        Raises an exception if `check_user_join` is True and the user is not in the channel.
        """
        if user.id in Config().bot_access_user:
            return True

        manage_perm = user.guild_permissions.manage_guild
        if check_user_join and not self.is_user_join(user):
            raise VoicelinkException(self.get_msg('voice.connection.notInChannel').format(user.mention, self.channel.mention))

        if 'dj' in self.settings and self.settings['dj']:
            return manage_perm or (self.settings['dj'] in [role.id for role in user.roles])
        return manage_perm or (self.dj is not None and self.dj.id == user.id)

    def build_embed(self, current_track: Track = None):
        """Builds an embed based on the current track state."""
        controller = self.settings.get("default_controller", Config().controller).get("embeds", {})
        embed_form = controller.get("active" if current_track else "inactive", {})

        return PlayerPlaceholder.build_embed(embed_form, self._ph)

    async def send(self, method: RequestMethod, query: str = None, data: Union[Dict, str] = {}, *, log_volume=True) -> Dict:
        """Sends an HTTP request to the node with the given method, query, and data."""
        uri: str = f"sessions/{self._node._session_id}/players/{self._guild.id}" + (f"?{query}" if query else "")
        response = await self._node.send(method, query=uri, data=data)
        if method == RequestMethod.PATCH and "track" not in data:
            if "volume" in data and log_volume:
                self._logger.info("AUDIO_CONTROL version=%s component=player action=volume volume=%s", RELEASE, data["volume"])
            elif "filters" in data:
                # Count the target filters. The vocardFx envelope also exists on a fade to OFF.
                filters = data["filters"]
                effect = filters.get("pluginFilters", {}).get("vocardFx")
                count, duration = len(filters), 0
                if effect:
                    count += len(effect["to"]) - 1
                    if effect.get("fromMix") or effect["from"] != effect["to"]:
                        duration = effect["durationMs"]
                self._logger.info("AUDIO_CONTROL version=%s component=player playback=%s action=filter filters=%s duration_ms=%s",
                                  RELEASE, self._playback_id, count, duration)
            elif "position" in data:
                self._logger.info("AUDIO_CONTROL version=%s component=player playback=%s action=seek position_ms=%s",
                                  RELEASE, self._playback_id, data["position"])
        return response

    async def _send_playback_control(self, action, origin, data, *, query=None):
        paused = data.get("paused")
        control = (uuid4().hex, RELEASE, self._playback_id, action, origin, paused if type(paused) is bool else None)
        message = "AUDIO_CONTROL id=%s version=%s component=player playback=%s action=%s origin=%s paused=%s"
        self._logger.info(message + " outcome=requested", *control)
        try:
            response = await self.send(method=RequestMethod.PATCH, data=data, **({"query": query} if query else {}))
        except (Exception, asyncio.CancelledError) as error:
            self._logger.warning(message + " outcome=failed error=%s", *control, type(error).__name__)
            raise
        self._logger.info(message + " outcome=accepted", *control)
        return response

    async def _update_state(self, data: dict) -> None:
        """Updates the player's state based on the provided data."""
        state: dict = data.get("state")
        self._last_update = time.time() * 1000
        self._last_ping_update = self._last_update
        previous = self._is_connected
        self._is_connected = state.get("connected")
        # A disconnected player can report zero while we still need its resume point.
        if self._is_connected or state.get("position"):
            self._last_position = state.get("position", self._last_position)
        self._ping = state.get("ping")
        if self._current and previous != self._is_connected:
            self._logger.info("AUDIO_VOICE_STATE id=%s version=%s component=voice connected=%s",
                              uuid4().hex, RELEASE, self._is_connected)
        if self.is_playing and not self._paused and type(self._ping) is int and self._ping >= 0:
            if self._ping >= VOICE_PING_WARNING_MS > (self._peak_ping or 0):
                self._logger.warning("AUDIO_VOICE_PING id=%s version=%s component=voice discord_ping_ms=%s",
                                     uuid4().hex, RELEASE, self._ping)
            self._peak_ping = max(self._peak_ping or 0, self._ping)
        self._prepare_recommendations(state.get("position"))
        self._prepare_audio(state.get("position"))
        if transition := getattr(self, "_dj_transition", None):
            transition.schedule()
        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) update state with data {data}")

        if self.is_ipc_connected:
            await self.send_ws({
                "op": "playerUpdate",
                "lastUpdate": self._last_update,
                "isConnected": self._is_connected,
                "lastPosition": self._last_position
            })

    async def _dispatch_voice_update(self, *, force=False):
        """Dispatches a voice update to the node."""
        async with self._voice_lock:
            server = self._voice_state.get("event", {})
            session_id = self._voice_state.get("sessionId")
            if not (self.channel and session_id and server.get("token") and server.get("endpoint")):
                return
            voice = {"token": server["token"], "endpoint": server["endpoint"],
                     "sessionId": session_id, "channelId": str(self.channel.id)}
            # Discord also sends state updates for mute/deafen changes. Only
            # changed connection details need to be sent back to Lavalink.
            if not force and voice == self._last_voice:
                self._pending_voice = False
                return
            try:
                await self.send(method=RequestMethod.PATCH, data={"voice": voice})
            except NodeNotAvailable:
                # Discord can move us to a new endpoint during a control outage.
                self._pending_voice = True
                return
            self._last_voice = voice
            self._pending_voice = False

    async def on_voice_server_update(self, data: dict):
        """Handles a voice server update event."""
        self._voice_state["event"] = data
        await self._dispatch_voice_update()

    async def on_voice_state_update(self, data: dict):
        """Handles a voice state update event."""
        if not (channel_id := data.get("channel_id")):
            self._voice_state.clear()
            self._last_voice = None
            await self.teardown()
            return

        previous_channel_id = self._voice_state.get("channelId")
        self._voice_state["sessionId"] = data.get("session_id")
        self._voice_state["channelId"] = channel_id
        self.channel = self.guild.get_channel(int(channel_id))

        if previous_channel_id != channel_id:
            self._cancel_empty_channel_timer()
            self._update_empty_channel_timer()
            if previous_channel_id:
                if display := getattr(self, "_radio_display", None):
                    display.reset_channel_history()
                if transition := getattr(self, "_dj_transition", None):
                    async with self._play_lock:
                        await transition.cancel()
                self._ipc_connection = False
                await self.send_ws({"op": "playerClose"})
            if self.channel and self.guild.id == Config().guild_id:
                await self.send_ws({
                    "op": "createPlayer",
                    "memberIds": [str(member.id) for member in self.channel.members if not member.bot],
                })

        await self._dispatch_voice_update()

    async def _dispatch_event(self, data: dict):
        """Dispatches an event based on the type of event data received."""
        event_type = data.get("type")
        if event_type.startswith("Track"):
            user_data = (data.get("track") or {}).get("userData") or {}
            playback = user_data.get("playbackId")
            if pending := getattr(self, "_crossfade_confirmation", None):
                candidate, node, session, confirmed = pending
                if self._node is node and node._session_id == session:
                    if playback == candidate and event_type in ("TrackStartEvent", "TrackEndEvent"):
                        confirmed.set()
                    elif (playback == self._playback_id and event_type == "TrackEndEvent"
                            and data.get("reason") == "replaced"):
                        # Do not block the socket before it delivers the replacement's events.
                        return
            # A late end/error may belong to a previous play of the same URL.
            async with self._play_lock:
                if playback and playback != self._playback_id:
                    return
                if (self._playback_id and getattr(self, "_source_recovery_used_playback", None) == self._playback_id
                        and (playback != self._playback_id or user_data.get("sourceAttempt") != 1)):
                    return
                await self._handle_event(event_type, data)
        else:
            await self._handle_event(event_type, data)

    async def _handle_event(self, event_type, data):
        if event_type == "WebSocketClosedEvent":
            self._logger.warning("AUDIO_VOICE_STATE id=%s version=%s component=voice reason=closed code=%s",
                                 uuid4().hex, RELEASE, data.get("code"))
        event: VoicelinkEvent = getattr(events, event_type)(data, self)

        if isinstance(event, TrackEndEvent):
            transition = getattr(self, "_dj_transition", None)
            if transition and event.reason == "finished" and transition.defer_finished(data):
                return
            self._log_track_event(event.reason, data)
            if event.reason != "replaced":
                candidate = getattr(self, "_source_recovery_candidate", None)
                self._source_recovery_candidate = None
                if event.reason == "finished" and candidate and await self._recover_source_tail(data, candidate):
                    return
                self._track_failed = event.reason == "loadFailed" or (self._track_failed and event.reason == "finished")
                if transition:
                    await transition.ended(event.reason)
                task = self._recommendation_task
                self._invalidate_recommendations()
                if (event.reason == "finished" and not self._track_failed and self.autoplay
                        and self.queue.is_empty and self.queue._repeat.mode == LoopType.OFF
                        and self._recommendation_attempt == self._playback_id
                        and task and task.done() and not task.cancelled()):
                    self._prepared_recommendations = task.result()
                if display := getattr(self, "_radio_display", None):
                    await display.ended(self)
                self._current = None
                self._playback_id = None
                self._playback_end_ms = None
                sync_cadence(self._node)
        elif isinstance(event, events.TrackStuckEvent):
            self._source_recovery_candidate = None
            if transition := getattr(self, "_dj_transition", None):
                await transition.cancel()
            self._invalidate_recommendations()
            self._log_track_event("stuck", data)
        elif isinstance(event, TrackExceptionEvent):
            # The decoder can fail while buffered audio is still playing.
            # Wait for the matching end, even if Discord message delivery lags.
            self._track_failed = True
            self._source_recovery_candidate = self._source_failure_candidate(data, event.exception)
            if transition := getattr(self, "_dj_transition", None):
                await transition.cancel()
            self._invalidate_recommendations()
            self._log_track_event("exception", data, exception=event.exception)

        if isinstance(event, TrackExceptionEvent) and self._current and self._current.source == "http":
            await self._radio_failure(self._current, "stream")
        if isinstance(event, TrackExceptionEvent) and event.exception.get("message") == CONTENT_UNAVAILABLE:
            if self._node.yt_ratelimit:
                await self._node.yt_ratelimit.flag_active_token()

        event.dispatch(self._bot)

        if isinstance(event, TrackStartEvent):
            self._ending_track = self._current
            if transition := getattr(self, "_dj_transition", None):
                transition.started()

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) dispatched event {event_type}.")

    def _source_recovery_position(self, data):
        track = self._current
        playback = self._playback_id
        if (not track or not playback or not self.channel or not self.is_connected or self._paused
                or getattr(self, "_tearing_down", False) or self._source_recovery_used_playback == playback
                or track.source != "youtube" or track.is_stream or not track.is_seekable):
            return None
        reported = data.get("track") or {}
        info, user_data = reported.get("info"), reported.get("userData") or {}
        if (user_data.get("playbackId") != playback or not isinstance(info, dict)
                or info.get("sourceName") != "youtube" or info.get("identifier") != track.identifier
                or info.get("isStream") is not False or info.get("isSeekable") is not True):
            return None
        position, length = info.get("position"), info.get("length")
        if (type(length) is not int or length != track.length or not 0 < length < (1 << 63) - 1
                or type(position) is not int or position <= 0):
            return None
        expected_end = min(self._playback_end_ms or length, length)
        if expected_end - position >= EARLY_END_MARGIN_MS:
            return position, expected_end

    def _source_failure_candidate(self, data, exception):
        category = self._track_exception_category(exception)
        severity = exception.get("severity")
        if (severity == "common" or (category not in {"timeout", "network", "tls", "end_of_stream", "io"}
                and (category != "unknown" or severity != "suspicious"))):
            return None
        now = monotonic()
        if self._source_recovery_control:
            playback, applied_at = self._source_recovery_control
            if playback == self._playback_id and now - applied_at < SOURCE_CONTROL_GRACE:
                return None
        transition = getattr(self, "_dj_transition", None)
        if transition and transition.phase == "mix":
            return None
        session = _audio_control_session(self._node)
        if session and (source := self._source_recovery_position(data)):
            return self._playback_id, session, source[0], now, exception["reference"]

    def _interrupt_source_recovery(self):
        self._source_recovery_candidate = None
        self._source_recovery_control = self._playback_id, monotonic()

    async def _recover_source_tail(self, data, candidate):
        playback, session, failure_position, failed_at, reference = candidate
        source = self._source_recovery_position(data)
        if (not source or playback != self._playback_id or session != _audio_control_session(self._node)
                or not self._node._available or source[0] < failure_position
                or monotonic() - failed_at > SOURCE_FAILURE_END_WINDOW):
            return False
        position, expected_end = source
        node, session_id = session
        track, end_ms = self._current, self._playback_end_ms
        user_data = {"playbackId": playback, "sourceAttempt": 1}
        request = {"track": {"encoded": track.track_id, "userData": user_data}, "position": position}
        if end_ms:
            request["endTime"] = str(end_ms)
        transition = getattr(self, "_dj_transition", None)
        if transition and transition.needs_restore:
            request["volume"] = self.volume
        filters = steady_effects = None
        if self._restore_filters_on_play:
            filters = self.filters.get_all_payloads()
            steady_effects = self.filters.steady_effect_payload(filters)
            request["filters"] = steady_effects or filters

        response = None
        error_name = "no_ack"
        route = f"sessions/{session_id}/players/{self.guild.id}"
        self._source_recovery_used_playback = playback
        # A timeout can hide a successful PATCH. Only read state after that single attempt.
        for method, suffix, payload, timeout in (
            (RequestMethod.PATCH, "?noReplace=true", request, 1.5),
            (RequestMethod.GET, "", {}, 0.6),
        ):
            if session != _audio_control_session(self._node):
                break
            try:
                async with asyncio.timeout(timeout):
                    result = await node.send(method, route + suffix, payload)
            except (ClientError, OSError, NodeException, NodeNotAvailable, ValueError) as error:
                error_name = type(error).__name__
            else:
                remote = result.get("track") if isinstance(result, dict) else None
                if remote and remote.get("userData") == user_data:
                    response = result
                    break

        resumed = (response is not None and session == _audio_control_session(self._node)
                   and not getattr(self, "_tearing_down", False))
        self._logger.log(
            logging.INFO if resumed else logging.WARNING,
            "AUDIO_SOURCE_RECOVERY id=%s version=%s component=player playback=%s source=youtube "
            "position_ms=%s expected_end_ms=%s outcome=%s error=%s",
            reference, RELEASE, playback, position, expected_end, "resumed" if resumed else "failed",
            None if resumed else error_name,
        )
        if not resumed:
            return False

        self._recommendation_attempt = None
        self._set_playback(track, playback, position, end_ms)
        if filters is not None:
            self._restore_filters_on_play = False
            self._filters_applied_to = session
            if steady_effects and not self._effect_filter_acknowledged(response):
                self._filters_applied_to = None
                self._log_effect_filter_unavailable()
                try:
                    async with asyncio.timeout(0.6):
                        await node.send(RequestMethod.PATCH, route, {"filters": filters})
                    self._filters_applied_to = session
                except (ClientError, OSError, NodeException, NodeNotAvailable, ValueError) as error:
                    self._logger.warning("AUDIO_EFFECT_RESTORE_FAILED id=%s version=%s component=player error=%s",
                                         reference, RELEASE, type(error).__name__)
        if transition:
            if "volume" in request:
                self._volume_applied_to = session
                transition.played(request["volume"])
            else:
                transition.schedule()
        sync_cadence(self._node)
        await self._send_track_update(position=position)
        return True

    @staticmethod
    def _track_exception_category(exception):
        if exception.get("message") == CONTENT_UNAVAILABLE:
            return "source_unavailable"
        cause = exception.get("cause")
        cause_class = cause.partition(":")[0] if isinstance(cause, str) else ""
        return TRACK_EXCEPTION_CAUSES.get(cause_class, "unknown")

    def _log_track_event(self, reason, data, *, exception=None):
        track = data.get("track") or {}
        info = track.get("info") or {}
        if not isinstance(info, dict):
            info = {}
        position = info.get("position")
        duration = info.get("length")
        live = info.get("isStream")
        source = info.get("sourceName")
        threshold = data.get("thresholdMs")
        expected_end = early_end = severity = category = None
        if live is False and type(duration) is int and duration > 0:
            expected_end = min(self._playback_end_ms or duration, duration)
            if reason == "finished" and type(position) is int and position >= 0:
                # The event reports a source position. Allow for metadata and frame timing differences.
                early_end = expected_end - position >= EARLY_END_MARGIN_MS
        if exception is not None:
            severity = exception.get("severity")
            category = self._track_exception_category(exception)

        if reason not in ("finished", "stopped", "replaced", "loadFailed", "cleanup", "stuck", "exception"):
            reason = "unknown"
        level = logging.WARNING if early_end or reason in {"exception", "stuck", "loadFailed"} else logging.INFO
        reference = exception["reference"] if exception is not None else uuid4().hex
        self._logger.log(
            level, "AUDIO_TRACK_EVENT id=%s version=%s component=player playback=%s reason=%s source=%s live=%s "
            "position_ms=%s expected_end_ms=%s early_end=%s threshold_ms=%s severity=%s cause_category=%s",
            reference, RELEASE, self._playback_id, reason,
            source if source in AUDIO_REPORT_SOURCES else "other", live if type(live) is bool else None,
            position if type(position) is int else None, expected_end, early_end,
            threshold if type(threshold) is int else None,
            severity if severity in ("common", "suspicious", "fault") else None, category,
        )

    async def _radio_failure(self, track, stage):
        reference = uuid4().hex
        station = next((row["id"] for row in STATIONS.values() if row["url"] == track.identifier), "custom")
        self._logger.warning("RADIO_STREAM_UNAVAILABLE id=%s version=%s component=player stage=%s station=%s",
                             reference, Config().version, stage, station)
        if self.queue._repeat.mode != LoopType.OFF:
            await self.set_repeat(LoopType.OFF)
        if not self._ipc_client.is_connected:
            return
        msg = "RADIO_STREAM_UNAVAILABLE: the station is not responding. Try another station or retry later. Reference {0}."
        payload = {"op": "errorMsg", "level": "error", "msg": msg.format(reference),
                   "msgId": msg, "msgArgs": [reference]}
        if self.is_ipc_connected:
            await self.send_ws(payload)
        elif track.requester:
            # The first click can auto-connect before initPlayer subscribes the room.
            await self._ipc_client.send({**payload, "userId": str(track.requester.id)})

    async def do_next(self):
        """Only one caller may advance the queue while a stream is resolving."""
        async with self._next_lock:
            await self._start_next()

    def _clear_control_votes(self):
        self.pause_votes.clear()
        self.resume_votes.clear()
        self.skip_votes.clear()
        self.previous_votes.clear()
        self.shuffle_votes.clear()
        self.stop_votes.clear()

    def _record_track_history(self, track):
        if not track.requester.bot:
            self._bot.loop.create_task(MongoDBHandler.update_user(track.requester.id, {
                "$push": {"history": {"$each": [track.track_id], "$slice": -25}}
            }))

    async def _start_next(self):
        if self._current or self.is_playing or not self.channel or getattr(self, "_tearing_down", False):
            return
        self._pending_next = not self._node._available
        if self._pending_next:
            return

        if self._paused:
            self._paused = False

        if self._track_failed:
            self._track_failed = False
            if self.queue._repeat.mode != LoopType.OFF:
                await self.set_repeat(LoopType.OFF)
            # Advance immediately on the first failure. Limit a bad playlist
            # to one subsequent recovery attempt per interval.
            delay = self._retry_after - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
                if self._current or not self.channel:
                    return
                if not self._node._available:
                    self._pending_next = True
                    return
            self._retry_after = time.monotonic() + FAILURE_ADVANCE_INTERVAL

        if not self.guild.me.voice:
            await self.connect(timeout=0.0, reconnect=True)

        self._clear_control_votes()

        recommendation_attempted = False
        while True:
            before = self.queue._position
            track = self.queue.get()
            if not track:
                if self.autoplay and not recommendation_attempted:
                    recommendation_attempted = True
                    await self.get_recommendations()
                    if self._current or not self.channel:
                        return
                    if not self.queue.is_empty:
                        continue
                if self.queue.is_empty:
                    self._schedule_inactive_cleanup_timer()
                break

            try:
                await self.play(track, start=track.position)
            except Exception as e:
                if isinstance(e, NodeNotAvailable) or not self._node._available:
                    # Preserve the selected item until the session is restored.
                    self.queue._position = before
                    self._pending_next = True
                    return
                if track.source == "http":
                    await self._radio_failure(track, type(e).__name__)
                else:
                    if self.queue._repeat.mode != LoopType.OFF:
                        await self.set_repeat(LoopType.OFF)
                    self._logger.error(f"Something went wrong while playing music in {self.guild.name}({self.guild.id})", exc_info=e)
                    await asyncio.sleep(5)
                continue

            self._record_track_history(track)
            break

        await self._publish_track_update(track)

    async def _publish_track_update(self, track, *, transition_completed=False):
        # A short fade-in can finish while Discord is still updating the controller.
        try:
            if track is self._current:
                await self._send_track_update()
            if transition_completed:
                await self.send_filter_state("transitionNow")
        finally:
            await self.invoke_controller()
            await self.update_voice_status()

    async def _send_track_update(self, *, position=None):
        if not self.is_ipc_connected:
            return

        track = self._current
        if position is None:
            position = self._last_position if track is not None and not self.is_connected else self.position
        await self.send_ws({
            "op": "trackUpdate",
            "currentQueuePosition": self.queue._position if track else self.queue._position + 1,
            "trackId": track.track_id if track else None,
            "playbackId": self._playback_id if track else None,
            "isPaused": self._paused,
            "currentPosition": int(position),
            "currentEndMs": self._playback_end_ms or 0,
            **radio_state(self),
        })

    async def invoke_controller(self):
        """Sends or updates the music controller message in the designated channel."""
        if not self.settings.get('controller', True) or self._updating or not self.channel:
            return

        self._updating = True

        try:
            embed, view = self.build_embed(self.current), InteractiveController(self)
            if not self.controller:
                if request_channel_data := self.settings.get("music_request_channel"):
                    if channel := self.bot.get_channel(request_channel_data.get("text_channel_id")):
                        try:
                            self.controller = await channel.fetch_message(request_channel_data.get("controller_msg_id"))
                            await self.controller.edit(embed=embed, view=view)
                        except errors.NotFound:
                            self.controller = None

                # Send a new controller message if none exists
                if not self.controller:
                    self.controller = await dispatch_message(self.context, content=embed, view=view, delete_after=None, requires_fetch=True)

            elif not await self.is_position_fresh():
                try:
                    await self.controller.delete()
                except errors.NotFound:
                    self.controller = None

                self.controller = await dispatch_message(self.context, content=embed, view=view, delete_after=None, requires_fetch=True)

            else:
                await self.controller.edit(embed=embed, view=view)

        except errors.Forbidden:
            self._logger.warning(f"Missing permission to update the music controller on {self.guild.name}({self.guild.id})")

        except Exception as e:
            self._logger.error(f"Something went wrong while sending music controller to {self.guild.name}({self.guild.id})", exc_info=e)

        finally:
            self._updating = False

    async def is_position_fresh(self):
        """Checks if the current controller message is among the most recent messages."""
        try:
            async for message in self.context.channel.history(limit=5):
                if message.id == self.controller.id:
                    return True
        except:
            pass

        return False

    async def teardown(self, *, origin="automatic", empty_channel=None):
        """Cleans up the player and associated resources."""
        if getattr(self, "_tearing_down", False):
            return
        self._tearing_down = True
        try:
            message = ("AUDIO_CONTROL id=%s version=%s component=player playback=%s action=disconnect "
                       "origin=%s outcome=requested")
            if empty_channel is not None:
                message += " reason=empty_channel"
            self._logger.info(message, uuid4().hex, RELEASE, self._playback_id, origin)
            if empty_channel is None:
                self._cancel_empty_channel_timer()
                self._cancel_inactive_cleanup_timer()
                await self._teardown_resources()
                try:
                    await self.destroy()
                except Exception:
                    pass
            else:
                await self.destroy(empty_channel=empty_channel)
        finally:
            self._tearing_down = False

    async def _teardown_resources(self):
        self._recommendation_attempt = self._playback_id
        self._invalidate_recommendations()
        self._ipc_connection = False
        try:
            await self.send_ws({"op": "playerClose"})
            await MongoDBHandler.update_settings(self.guild.id, {"$set": {
                "last_active": (timeNow := round(time.time())),
                "played_time": round(self.settings.get("played_time", 0) + ((timeNow - self.joinTime) / 60), 2)
            }})
        except:
            pass

        try:
            await self.update_voice_status(remove_status=True)
            if self.controller:
                if self.controller.id == self.settings.get("music_request_channel", {}).get("controller_msg_id"):
                    await self.controller.edit(embed=self.build_embed(), view=None)
                else:
                    await self.controller.delete()
        except:
            pass

    async def get_tracks(
        self,
        query: str,
        *,
        requester: Member,
        search_type: SearchType = None
    ) -> Union[List[Track], Playlist]:
        """Fetches tracks from the node's REST api to parse into Lavalink.

        You can also pass in a discord.py Context object to get a
        Context object on any track you search.
        """
        if not search_type:
            search_type = Config().search_platform

        return await self._node.get_tracks(query, requester=requester, search_type=search_type)

    async def connect(self, *, timeout: float, reconnect: bool, self_deaf: bool = True, self_mute: bool = False):
        """Connects the player to a voice channel."""
        self._voice_state.pop("sessionId", None)
        self._last_voice = None
        self._voice_state.pop("event", None)
        players = self._node._players
        players[self.guild.id] = self
        try:
            await self.guild.change_voice_state(channel=self.channel, self_deaf=True, self_mute=self_mute)
        except (Exception, asyncio.CancelledError):
            if players.get(self.guild.id) is self:
                players.pop(self.guild.id)
            raise
        self._is_connected = True

        if self.channel:
            self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been connected to {self.channel.name}({self.channel.id}).")

    async def stop(self, *, action="stop", index=None):
        """Stops the currently playing track."""
        playback = self._playback_id
        async with self._play_lock:
            if self._playback_id != playback:
                return
            if index is not None:
                if action == "skip":
                    self.queue.skipto(index)
                elif action == "back":
                    self.queue.backto(index + 1)
            if transition := getattr(self, "_dj_transition", None):
                await transition.cancel()
            await self._stop_locked(action)

    async def _stop_locked(self, action, *, origin="user"):
        self._invalidate_recommendations()
        skip_query = None
        if action == "skip" and _is_live_radio(self._current) and not self.queue.is_empty:
            playback = self._playback_id
            track = self.queue._queue[self.queue._position]
            key = (playback, self._node._session_id, track.track_id, self.volume)
            if playback and key == self._prefetch_key and not (track.position or track.end_time):
                skip_query = f"vocardPrefetchSkip={playback}"
        await self._send_playback_control(action, origin, {"encodedTrack": None}, query=skip_query)
        self._current = None
        if display := getattr(self, "_radio_display", None):
            await display.ended(self)
        sync_cadence(self._node)

    async def disconnect(self, *, force: bool = False, empty_channel=None):
        """Disconnects the player from voice."""
        if empty_channel is not None:
            if not self._owns_empty_channel(empty_channel):
                return
            # Issue the single leave request before operations that can yield to another voice event.
            await self.guild.change_voice_state(channel=None)

        self._cancel_empty_channel_timer()
        self._cancel_inactive_cleanup_timer()
        try:
            if display := getattr(self, "_radio_display", None):
                display.stop()
            self._prefetch_key = None
            if self._prefetch_job:
                self._prefetch_job.cancel()
            self._recommendation_attempt = self._playback_id
            self._invalidate_recommendations()
            if empty_channel is not None:
                await self._teardown_resources()
            if transition := getattr(self, "_dj_transition", None):
                async with self._play_lock:
                    await transition.cancel(restore=False, notify=False)
                    transition.needs_restore = False
        finally:
            try:
                if empty_channel is None:
                    await self.guild.change_voice_state(channel=None)
            finally:
                try:
                    if getattr(self.guild, "voice_client", None) is self:
                        self.cleanup()
                finally:
                    self._is_connected = False
                    self.channel = None
                    sync_cadence(self._node)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been disconnected from a voice channel.")

    async def destroy(self, *, empty_channel=None):
        """Disconnects and destroys the player, and runs internal cleanup."""

        try:
            if empty_channel is None:
                await self.disconnect()
            else:
                await self.disconnect(empty_channel=empty_channel)
        finally:
            if self.channel is None and self._node._players.get(self.guild.id) is self:
                self._node._players.pop(self.guild.id)
                await self.send(method=RequestMethod.DELETE)

    async def play(
        self,
        track: Track,
        *,
        start: int = 0,
        end: int = 0,
        ignore_if_playing: bool = False,
        restore_state: bool = False,
    ) -> Track:
        """Plays a track."""
        if not self._node:
            return track

        validate_track_source(track.info, track.track_id, track._radio_approval)
        start_position = int(start or 0)
        encoded = await playback_id(self._node, track)
        playback = uuid4().hex
        data = {
            "track": {"encoded": encoded, "userData": {"playbackId": playback}},
            "position": start_position,
        }

        end_position = int(end or track.end_time or 0)
        if end_position:
            data["endTime"] = str(end_position)

        async with self._play_lock:
            transition = getattr(self, "_dj_transition", None)
            if ignore_if_playing and self._current:
                return self._current
            if restore_state:
                data["paused"] = self._paused
            steady_effects = None
            if restore_state or getattr(self, "_restore_filters_on_play", False):
                filters = self.filters.get_all_payloads()
                steady_effects = self.filters.steady_effect_payload(filters)
                data["filters"] = steady_effects or filters
            data["volume"] = await transition.volume_for_play(track, restore_state=restore_state) if transition else self.volume
            applied_to = _audio_control_session(self._node)
            self._volume_applied_to = None
            if "filters" in data:
                self._filters_applied_to = None
            try:
                result = await self.send(method=RequestMethod.PATCH, query=f"noReplace={ignore_if_playing}", data=data)
            except Exception:
                if transition:
                    transition.schedule()
                raise
            self._restore_filters_on_play = False
            self._set_playback(track, playback, start_position, end_position)
            self._volume_applied_to = applied_to
            if transition:
                transition.played(data["volume"])
            sync_cadence(self._node)
            if steady_effects and not self._effect_filter_acknowledged(result):
                self._log_effect_filter_unavailable()
                try:
                    await self.send(method=RequestMethod.PATCH, data={"filters": filters})
                    self._filters_applied_to = applied_to
                except (ClientError, OSError, NodeException, NodeNotAvailable, ValueError) as error:
                    self._logger.warning("AUDIO_EFFECT_RESTORE_FAILED id=%s version=%s component=player error=%s",
                                         uuid4().hex, RELEASE, type(error).__name__)
            elif "filters" in data:
                self._filters_applied_to = applied_to
        source = track.source if track.source in AUDIO_REPORT_SOURCES else "other"
        self._logger.info("AUDIO_PLAYBACK_START version=%s component=player playback=%s source=%s live=%s volume=%s restored=%s "
                          "transition_enabled=%s transition_ms=%s",
                          RELEASE, playback, source, track.is_stream, self.volume, restore_state,
                          transition.enabled if transition else None, round(transition.duration * 1000) if transition else None)
        if restore_state:
            await self._send_track_update(position=start_position)
        if self._node.yt_ratelimit:
            await self._node.yt_ratelimit.handle_request()

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) playing {track.title} from uri {track.uri} with a length of {track.length}")
        return self._current

    def _set_playback(self, track, playback, position, end_position):
        self._active_effect_fade = None
        self._invalidate_recommendations()
        self._current = track
        self._playback_id = playback
        self._playback_end_ms = end_position
        self._track_failed = False
        self._last_position, self._last_update = position, time.time() * 1000
        if display := getattr(self, "_radio_display", None):
            display.follow(self)

    async def _adopt_crossfade_locked(self, track, encoded, position, remote):
        """Change the Lavalink track and the local queue as one playback operation."""
        node, session, _ = remote
        playback = uuid4().hex
        data = {"track": {"encoded": encoded, "userData": {"playbackId": playback}}}
        route = f"sessions/{session}/players/{self.guild.id}"
        confirmed = asyncio.Event()
        self._crossfade_confirmation = (playback, node, session, confirmed)
        try:
            result = await self._confirm_crossfade_adoption(node, session, playback, route, data, confirmed)
        finally:
            self._crossfade_confirmation = None
        confirmed_position = (result.get("state") or {}).get("position")
        start = max(value for value in (0, position, confirmed_position) if type(value) is int)
        self.queue.get()
        self._set_playback(track, playback, start, 0)
        self._clear_control_votes()
        self._record_track_history(track)
        sync_cadence(self._node)
        source = track.source if track.source in AUDIO_REPORT_SOURCES else "other"
        self._logger.info("AUDIO_PLAYBACK_START version=%s component=player playback=%s source=%s live=%s volume=%s restored=%s",
                          RELEASE, playback, source, track.is_stream, self.volume, False)

    async def _confirm_crossfade_adoption(self, node, session, playback, route, data, confirmed):
        # A lost PATCH response does not imply a failed adoption. Never resend
        # the track, since that could restart a decoder already playing B.
        error = None
        for method in (RequestMethod.PATCH, RequestMethod.GET, RequestMethod.GET, RequestMethod.GET):
            if node is not self._node or session != node._session_id:
                break
            try:
                async with asyncio.timeout(1.5 if method == RequestMethod.PATCH else .5):
                    result = await node.send(method, route, data if method == RequestMethod.PATCH else {})
            except (ClientError, OSError, NodeException, NodeNotAvailable, ValueError, TimeoutError) as failure:
                error = failure
            else:
                remote_track = result.get("track") or {}
                if ((remote_track.get("userData") or {}).get("playbackId") == playback
                        and node is self._node and session == node._session_id):
                    return result
            if method == RequestMethod.GET:
                try:
                    async with asyncio.timeout(.1):
                        await confirmed.wait()
                except TimeoutError:
                    continue
                if node is self._node and session == node._session_id:
                    return {}
        raise VoicelinkException("Lavalink did not confirm crossfade adoption") from error

    def _validate_time(self, track: Track, start_time: int, end_time: int) -> None:
        """Validates the start and end times for a track."""
        if start_time or end_time:
            if not end_time:
                end_time = track.length

            if start_time >= end_time:
                raise VoicelinkException(self.get_msg("time.invalidStartTime"))

            track_length = track.length
            if not 0 <= start_time <= track_length:
                raise VoicelinkException(self.get_msg("time.invalidStartTime", format_ms(track_length)))
            if not 0 <= end_time <= track_length:
                raise VoicelinkException(self.get_msg("time.invalidEndTime", format_ms(track_length)))

            track.position = start_time
            track.end_time = end_time

    def _cancel_inactive_cleanup_timer(self) -> None:
        """Cancels the per-player inactivity cleanup timer (if any)."""
        task: Optional[asyncio.Task] = getattr(self, "_inactive_cleanup_task", None)
        if task and not task.done():
            task.cancel()
        self._inactive_cleanup_task = None

    def _schedule_inactive_cleanup_timer(self) -> None:
        """Schedules per-player cleanup after inactivity."""
        self._cancel_inactive_cleanup_timer()
        seconds = Config().timer_settings.get("inactive_player_cleanup", 600)
        self._inactive_cleanup_task = self.bot.loop.create_task(
            self._inactive_cleanup_timer_worker(seconds)
        )

    def _cancel_empty_channel_timer(self) -> None:
        task = getattr(self, "_empty_channel_task", None)
        self._empty_channel_task = None
        if task and task is not asyncio.current_task():
            task.cancel()

    def _update_empty_channel_timer(self, *, human_joined: bool = False) -> None:
        if getattr(self, "_tearing_down", False):
            return
        channel = self.channel
        if human_joined:
            self._cancel_empty_channel_timer()
        if channel is None or not self._channel_has_only_bots(channel):
            self._cancel_empty_channel_timer()
            return
        if not getattr(self, "_empty_channel_task", None) and self._owns_empty_channel(channel):
            self._empty_channel_task = self.bot.loop.create_task(self._empty_channel_timer_worker(channel))

    def _owns_empty_channel(self, channel) -> bool:
        return (self.channel == channel and getattr(self.guild, "voice_client", None) is self
                and self._node._players.get(self.guild.id) is self
                and (voice := self.guild.me.voice) is not None and voice.channel == channel
                and self._channel_has_only_bots(channel))

    @staticmethod
    def _channel_has_only_bots(channel) -> bool:
        members = channel.members
        # A Discord voice state can exist before its member is available in cache.
        return (all(member.bot for member in members)
                and {member.id for member in members}.issuperset(getattr(channel, "voice_states", ())))

    async def _empty_channel_timer_worker(self, channel) -> None:
        task = asyncio.current_task()
        delay = EMPTY_VOICE_CHANNEL_TIMEOUT
        try:
            while True:
                await asyncio.sleep(delay)
                if self._empty_channel_task is not task or not self._owns_empty_channel(channel):
                    return
                try:
                    await self.teardown(empty_channel=channel)
                    return
                except Exception as error:
                    self._logger.warning(
                        "AUDIO_CONTROL id=%s version=%s component=voice action=disconnect origin=automatic "
                        "outcome=failed stage=voice reason=empty_channel error=%s",
                        uuid4().hex, RELEASE, type(error).__name__,
                    )
                    if not self._owns_empty_channel(channel):
                        return
                    delay = EMPTY_VOICE_CHANNEL_RETRY
        finally:
            if self._empty_channel_task is task:
                self._empty_channel_task = None

    async def add_track(self, raw_tracks: Union[Track, List[Track]], *, start_time: int = 0, end_time: int = 0, at_front: bool = False, duplicate: bool = True) -> int:
        """Adds one or more tracks to the queue."""
        for track in raw_tracks if isinstance(raw_tracks, list) else [raw_tracks]:
            track._radio_approval = validate_track_source(track.info, track.track_id, track._radio_approval)

        tracks: List[Track] = []
        raw_tracks = raw_tracks[0] if isinstance(raw_tracks, List) and len(raw_tracks) == 1 else raw_tracks

        try:
            async with self._play_lock:
                radio_queue_was_empty = _is_live_radio(getattr(self, "_current", None)) and self.queue.is_empty
                duplicate_tracks = ([] if self.queue._allow_duplicate and duplicate
                                    else [track.uri for track in self.queue._queue])
                if (is_list := isinstance(raw_tracks, List)):
                    for track in raw_tracks:
                        if track.uri in duplicate_tracks:
                            continue

                        self._validate_time(track, start_time, end_time)
                        self.queue.put_at_front(track) if at_front else self.queue.put(track)
                        tracks.append(track)
                        duplicate_tracks.append(track.uri)
                else:
                    if raw_tracks.uri in duplicate_tracks:
                        raise DuplicateTrack(self.get_msg("queue.errors.duplicateTrack"))

                    self._validate_time(raw_tracks, start_time, end_time)
                    position = self.queue.put_at_front(raw_tracks) if at_front else self.queue.put(raw_tracks)
                    tracks.append(raw_tracks)

        finally:
            if tracks:
                self._invalidate_recommendations()
                if radio_queue_was_empty:
                    self._prepare_audio(None, radio_enqueue=True)
                if transition := getattr(self, "_dj_transition", None):
                    transition.schedule()
                if self.channel.members and len([m for m in self.channel.members if not m.bot]) > 0:
                    self._cancel_inactive_cleanup_timer()
                if self.is_ipc_connected:
                    payload = {"op": "addTrack", "tracks": [track.track_id for track in tracks],
                               "position": -1 if is_list else position}
                    bounds = [track.queue_bounds for track in tracks]
                    if any(bounds):
                        payload["trackBounds"] = bounds
                    await self.send_ws(payload, tracks[0].requester)

                self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been added {len(tracks)} tracks into the queue.")
                return len(tracks) if is_list else position

    def _wake_transition(self):
        if transition := getattr(self, "_dj_transition", None):
            transition.schedule()

    async def remove_track(self, index: int, index2: int = None, remove_target: Member = None,
                           requester: Member = None, *, expected_track_id: Optional[str] = None) -> Dict[int, Track]:
        """Removes one or more tracks from the queue."""
        async with self._play_lock:
            removed_tracks = self.queue.remove(index, index2, remove_target, expected_track_id=expected_track_id)
        if removed_tracks:
            self._invalidate_recommendations()
            self._wake_transition()
        if removed_tracks and self.is_ipc_connected:
            await self.send_ws({
                "op": "removeTrack",
                "indexes": list(removed_tracks.keys()),
                "firstTrackId": list(removed_tracks.values())[0].track_id
            }, requester=requester)

        return removed_tracks

    async def seek(self, position: float, requester: Member = None, *, playback_id: str | None = None) -> float:
        """Seeks to a position in milliseconds, ignoring requests for a previous playback."""
        track = self._current
        if playback_id is not None and (not track or playback_id != self._playback_id):
            return self.position
        if not track:
            raise VoicelinkException("Nothing is playing right now")

        async with self._play_lock:
            if self._current is not track or (playback_id is not None and playback_id != self._playback_id):
                return self.position
            if position < 0 or position > track.length:
                raise TrackInvalidPosition("Seek position must be between 0 and the track length")

            position = int(position)
            self._interrupt_source_recovery()
            transition = getattr(self, "_dj_transition", None)
            if transition and transition.remote:
                await transition.cancel()
                if self._current is not track:
                    return self.position
            await self.send(method=RequestMethod.PATCH, data={"position": position})
            self._interrupt_source_recovery()
            self._invalidate_recommendations()
            if self._current is not track:
                return self.position
            self._last_position, self._last_update = position, time.time() * 1000
            if transition:
                await transition.cancel()
                transition.attempted_playback = None
                transition.auto_targets.clear()
                transition.schedule()
        if self.is_ipc_connected:
            await self.send_ws({"op": "updatePosition", "position": position}, requester)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been seeking to {position}.")
        return position

    async def set_pause(self, pause: bool, requester: Member = None) -> bool:
        """Sets the pause state of the currently playing track."""

        async with self._play_lock:
            self._interrupt_source_recovery()
            transition = getattr(self, "_dj_transition", None)
            if pause and transition and transition.remote:
                await transition.cancel()
            response = await self._send_playback_control("pause", "user" if requester is not None else "automatic", {"paused": pause})
            self._interrupt_source_recovery()
            state = response.get("state") if isinstance(response, dict) else None
            confirmed_position = state.get("position") if isinstance(state, dict) else None
            position = confirmed_position if type(confirmed_position) is int and confirmed_position >= 0 else self.position
            self._last_position, self._last_update = position, time.time() * 1000
            was_paused = self._paused
            self._paused = pause
            if was_paused != pause and (display := getattr(self, "_radio_display", None)):
                if pause:
                    display.suspend()
                else:
                    display.follow(self, resume=True)
            if pause:
                self._invalidate_recommendations()
            if transition:
                if pause:
                    await transition.cancel()
                    transition.attempted_playback = None
                    transition.auto_targets.clear()
                transition.schedule()
        sync_cadence(self._node)
        self.pause_votes.clear() if pause else self.resume_votes.clear()

        if self.is_ipc_connected:
            await self.send_ws({"op": "updatePause", "pause": pause, "currentPosition": int(position)}, requester)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been {'paused' if pause else 'resumed'}.")
        return self._paused

    async def set_volume(self, volume: int, requester: Member = None) -> int:
        """Sets the volume of the player as an integer. Lavalink accepts values from 0 to 500."""
        async with self._play_lock:
            transition = getattr(self, "_dj_transition", None)
            applied = transition.effective_volume(volume) if transition else volume
            session = _audio_control_session(self._node)
            already_applied = (session is not None and session == self._volume_applied_to
                               and self._node._available and transition is not None and not transition.needs_restore
                               and transition.applied_volume == applied)
            if not already_applied:
                self._volume_applied_to = None
                await self.send(method=RequestMethod.PATCH, data={"volume": applied})
                self._volume_applied_to = session
            self._volume = volume
            if transition:
                transition.applied_volume = applied
                transition.needs_restore = applied != volume

        if self.is_ipc_connected:
            await self.send_ws({"op": "updateVolume", "volume": volume}, requester)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been update the volume to {volume}.")
        return self._volume

    async def shuffle(self, queue_type: str, requester: Member = None) -> None:
        """Shuffles the tracks in the specified queue or history."""
        async with self._play_lock:
            replacement = self.queue.tracks() if queue_type == "queue" else self.queue.history()
            if len(replacement) < 3:
                raise VoicelinkException(self.get_msg('player.controls.shuffle.error'))
            shuffle(replacement)
            self.queue.replace(queue_type, replacement)
            if queue_type == "queue":
                self._wake_transition()
        self.shuffle_votes.clear()
        if self.is_ipc_connected:
            await self.send_ws({
                "op": "shuffleTrack",
                "tracks": [track.queue_payload for track in replacement],
                "queue_type": queue_type
            }, requester)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been shuffled the queue.")

    async def swap_track(self, index1: int, index2: int, requester: Member = None) -> Tuple[Track, Track]:
        """Swaps two tracks in the queue at the specified indices."""
        async with self._play_lock:
            track1, track2 = self.queue.swap(index1, index2)
            self._wake_transition()
        if self.is_ipc_connected:
            await self.send_ws({
                "op": "swapTrack",
                "index1": {"index": index1, "trackId": track1.track_id},
                "index2": {"index": index2, "trackId": track2.track_id}
            }, requester)
        return track1, track2

    async def move_track(self, index: int, new_index: int, requester: Member = None) -> Optional[Track]:
        """Moves a track from its current position to a new position in the queue."""
        async with self._play_lock:
            moved_track = self.queue.move(index, new_index)
            self._wake_transition()

        if self.is_ipc_connected:
            await self.send_ws({"op": "moveTrack", "movedTrack": {"index": index, "trackId": moved_track.track_id}, "newIndex": new_index}, requester)

        return moved_track

    async def set_repeat(self, mode: LoopType = None, requester: Member = None) -> LoopType:
        """Sets the repeat mode for the queue."""
        async with self._play_lock:
            if not mode:
                mode = self.queue._repeat.next()
            if not isinstance(mode, LoopType):
                raise VoicelinkException("Invalid repeat mode.")
            self.queue._repeat.set_mode(mode)
        self._invalidate_recommendations()
        if transition := getattr(self, "_dj_transition", None):
            transition.schedule()

        if self.is_ipc_connected:
            await self.send_ws({"op": "repeatTrack", "repeatMode": mode.name.lower()}, requester)

        self._logger.debug(f"Player in {self.guild.name}({self.guild.id}) has been update the repeat mode to {mode.name.lower()}.")
        return mode

    def filter_state(self):
        transition = getattr(self, "_dj_transition", None)
        return {
            "filters": [{"tag": effect.tag, "scope": effect.scope, "payload": effect.payload}
                        for effect in self.filters.get_filters()],
            "mixer": self.filters.mixer,
            "playbackTempo": self._tempo,
            "transition": transition.state if transition else {"enabled": False, "duration": 4, "active": False,
                                                               "crossfade": False},
            "capabilities": {"crossfade": transition.crossfade if transition else False},
        }

    async def send_filter_state(self, action, requester=None, *, filter=None, reply=None):
        if not self.is_ipc_connected:
            return
        payload = {"op": "updateFilter", "type": action, **self.filter_state(), **(reply or {})}
        if filter is not None:
            payload["filter"] = filter
        await self.send_ws(payload, requester)

    def _effect_fade(self, previous, filters, playback, fade_ms, continue_fade, mixer_fades):
        now = monotonic()
        before = {name: value for name, value in previous.items() if name in EFFECT_FADE_RANGES}
        after = {name: value for name, value in filters.items() if name in EFFECT_FADE_RANGES}
        fixed_before = {name: value for name, value in before.items() if name != "timescale"}
        fixed_after = {name: value for name, value in after.items() if name != "timescale"}
        single_source = [(fixed_before, 1)]
        source_mix = single_source
        active = self._active_effect_fade
        previous_target = {**TIMESCALE_DEFAULTS, **before.get("timescale", {})}
        remaining_ms = 0
        remaining_axes = dict.fromkeys(TIMESCALE_DEFAULTS, 0)
        tuning = mixer_fades is not None
        independent = tuning
        if active and active.playback_id == playback:
            remaining_ms, current, mix, remaining_axes = active.at(now)
            independent = independent or active.timescale_durations is not None
            if remaining_ms or any(remaining_axes.values()):
                if current == TIMESCALE_DEFAULTS and "timescale" not in after:
                    before.pop("timescale", None)
                else:
                    before["timescale"] = current
                source_mix = mix
                if continue_fade:
                    fade_ms = remaining_ms
        if not (fade_ms or independent) or not (supports_effect_fade(before) and supports_effect_fade(after)):
            return None, None

        start = {**TIMESCALE_DEFAULTS, **before.get("timescale", {})}
        end = {**TIMESCALE_DEFAULTS, **after.get("timescale", {})}
        if not independent and start == end and source_mix == [(fixed_after, 1)]:
            return None, None
        durations = None
        if independent:
            fade_ms = remaining_ms if tuning else fade_ms or 0
            durations = {name: remaining_axes[name] if value == previous_target[name] else fade_ms
                         for name, value in end.items()}
            if tuning:
                durations.update(mixer_fades)
                if start["rate"] != end["rate"]:
                    durations["rate"] = max(mixer_fades.values())
        fx = {"durationMs": fade_ms, "from": before, "to": after}
        if durations is not None:
            fx.update(tuning=True, **{f"{name}DurationMs": duration for name, duration in durations.items()})
        if source_mix != single_source:
            fx["fromMix"] = [{"effects": effects, "weight": weight} for effects, weight in source_mix]
        return effect_filter_payload(filters, fx), EffectFade(
            playback, now, fade_ms, start, end, source_mix, fixed_after, durations)

    @staticmethod
    def _effect_filter_acknowledged(response):
        match response:
            case {"filters": {"pluginFilters": {"vocardFx": dict()}}}:
                return True
        return False

    def _log_effect_filter_unavailable(self):
        self._logger.warning("AUDIO_EFFECT_FADE_UNAVAILABLE id=%s version=%s component=player reason=plugin_missing",
                             uuid4().hex, RELEASE)

    async def _apply_filters(self, change, fast_apply, *, fade_ms=None, continue_fade=False, mixer_fades=None):
        async with self._play_lock:
            candidate = self._filters.copy()
            change(candidate)
            node, track, playback = self._node, self._current, self._playback_id
            previous_position = self.position
            session = _audio_control_session(node)
            previous = self._filters.get_all_payloads()
            filters = candidate.get_all_payloads()
            steady_effects = candidate.steady_effect_payload(filters)
            fade_payload = effect_fade = None
            active = getattr(self, "_active_effect_fade", None)
            preserve_tuning = fade_ms is not None and active and active.timescale_durations is not None
            # A paused player has no audible timeline for an effect transition.
            animate = ((fade_ms or continue_fade or mixer_fades is not None or preserve_tuning)
                       and fast_apply and playback and self.is_playing and not self.is_paused)
            unchanged = (session is not None and session == self._filters_applied_to and node._available
                         and previous == filters and steady_effects == self._filters.steady_effect_payload(previous))
            if unchanged and (active is None or (animate and fade_ms)):
                self._filters = candidate
                return
            if animate:
                fade_payload, effect_fade = self._effect_fade(
                    previous, filters, playback, fade_ms, continue_fade, mixer_fades)
            plugin_filters = fade_payload or steady_effects
            self._filters_applied_to = None
            result = await self.send(method=RequestMethod.PATCH, data={"filters": plugin_filters or filters})
            self._restore_filters_on_play = False
            self._active_effect_fade = None
            if plugin_filters is not None:
                if self._effect_filter_acknowledged(result):
                    self._active_effect_fade = effect_fade
                    self._restore_filters_on_play = effect_fade is not None
                else:
                    self._log_effect_filter_unavailable()
                    result = await self.send(method=RequestMethod.PATCH, data={"filters": filters})
            self._filters = candidate
            self._filters_applied_to = session
            timescale = filters.get("timescale", {})
            tempo = timescale.get("speed", 1) * timescale.get("rate", 1)
            if track is self._current and tempo != getattr(self, "_tempo", 1):
                state = result.get("state") if isinstance(result, dict) else None
                position = state.get("position") if isinstance(state, dict) else None
                self._last_position = position if type(position) is int and position >= 0 else previous_position
                self._last_update = time.time() * 1000
            self._tempo = tempo
            transition = getattr(self, "_dj_transition", None)
            if transition:
                transition.schedule()
            if (not fast_apply or (transition and transition.phase) or not playback or not self.is_playing
                    or node is not self._node or getattr(node, "_live_dsp_enabled", False) is True
                    or track is not self._current or playback != self._playback_id
                    or track.source == "http" or track.is_stream or not track.is_seekable):
                return

            # Lavalink applies position before filters in a combined PATCH.
            # Use its confirmed playhead for refreshing buffered audio.
            match result:
                case {"track": {"userData": {"playbackId": remote_id},
                                "info": {"isSeekable": True, "isStream": False, "length": length}},
                      "state": {"position": position}} if remote_id == playback:
                    if type(position) is not int or type(length) is not int or position < 0:
                        return
                case _:
                    return
            if position + 1000 >= min(length, track.end_time or length):
                return
            if effect_fade and effect_fade.timescale_durations is not None:
                now = monotonic()
                last = self._last_tuning_refresh
                if last and last[0] == playback and now - last[1] < 0.75:
                    return
                self._last_tuning_refresh = (playback, now)
            try:
                async with asyncio.timeout(1):
                    await self.send(method=RequestMethod.PATCH, data={"position": position})
            except (ClientError, OSError, NodeException, NodeNotAvailable, ValueError) as error:
                self._filters_applied_to = None
                self._logger.warning("AUDIO_FILTER_REFRESH_FAILED id=%s version=%s component=player error=%s",
                                     uuid4().hex, RELEASE, type(error).__name__)

    async def set_mixer(self, values, requester, reply, *, mixer_fades=None):
        await self._apply_filters(lambda filters: filters.set_mixer(values), fast_apply=True,
                                  continue_fade=values.keys() == {"equalizer"}, mixer_fades=mixer_fades)
        await self.send_filter_state("mixer", requester, reply=reply)

    async def add_filter(self, filter: Filter, requester: Member = None, fast_apply: bool = True,
                         *, replace=False, reply=None, fade_ms=None, replace_tags=(), panel_effect=False) -> Filters:
        def change(filters):
            tags_to_remove = (filter.tag, *replace_tags) if replace else replace_tags
            for tag in tags_to_remove:
                if filters.has_filter(filter_tag=tag):
                    filters.remove_filter(filter_tag=tag)
            filters.add_filter(filter=filter, panel_effect=panel_effect)

        try:
            await self._apply_filters(change, fast_apply, fade_ms=fade_ms)
        except FilterTagAlreadyInUse:
            raise FilterTagAlreadyInUse(self.get_msg("effects.tagInUse"))

        await self.send_filter_state("add", requester, reply=reply,
                                     filter={"tag": filter.tag, "scope": filter.scope, "payload": filter.payload})
        return self._filters

    async def clear_queue(self, queue_type: str, requester: Member = None) -> None:
        """Clears the queue or the history of tracks."""
        queue_type = queue_type.lower()
        async with self._play_lock:
            if queue_type == 'history':
                self.queue.history_clear(self.is_playing)
            elif queue_type == "queue":
                self.queue.clear()
                self._wake_transition()
        self._invalidate_recommendations()

        if self.is_ipc_connected:
            await self.send_ws({
                "op": "clearQueue",
                "queueType": queue_type
            }, requester)

    async def remove_filter(self, filter_tag: str, requester: Member = None, fast_apply: bool = True,
                            *, reply=None, fade_ms=None) -> Filters:
        await self._apply_filters(lambda filters: filters.remove_filter(filter_tag=filter_tag), fast_apply, fade_ms=fade_ms)
        await self.send_filter_state("remove", requester, filter={"tag": filter_tag}, reply=reply)
        return self._filters

    async def reset_filter(self, *, requester: Member = None, fast_apply: bool = True,
                           reset_mixer=True, reply=None, fade_ms=None) -> None:
        await self._apply_filters(lambda filters: filters.reset_filters(reset_mixer=reset_mixer), fast_apply, fade_ms=fade_ms)
        await self.send_filter_state("reset" if reset_mixer else "resetEffects", requester, reply=reply)

    async def change_node(self, identifier: str = None) -> None:
        """Changes the audio processing node for the guild.."""
        try:
            node = NodePool.get_node(identifier=identifier)
        except:
            return await self.teardown()

        self._invalidate_recommendations()
        if transition := getattr(self, "_dj_transition", None):
            async with self._play_lock:
                await transition.cancel()
        self._node._players.pop(self.guild.id)
        sync_cadence(self._node)
        self._node = node
        self._node._players[self.guild.id] = self

        await self._dispatch_voice_update(force=True)

        if self.current:
            await self.play(self.current, start=0 if self.current.is_stream else self.position, restore_state=True)

    def _next_for_preparation(self, position):
        current = self._current
        if (not self.is_playing or self._paused or self._track_failed or not self._node._available
                or not self._node._session_id or self.queue._repeat.mode != LoopType.OFF
                or self.filters.get_all_payloads()):
            return None
        radio = _is_live_radio(current)
        if not radio:
            if (current.is_stream or not current.is_seekable or type(current.length) not in (int, float)
                    or type(position) not in (int, float)):
                return None
            end = min(self._playback_end_ms or current.length, current.length)
            if not 800 <= end - position <= 12_000:
                return None
        if not self.queue.is_empty:
            track = self.queue._queue[self.queue._position]
        elif not radio:
            task = self._recommendation_task
            if (not self.autoplay or not task or not task.done() or task.cancelled()
                    or self._recommendation_attempt != self._playback_id):
                return None
            expires, tracks = task.result()
            if expires <= time.monotonic():
                return None
            track = next(iter(self._unique_recommendations(tracks)), None)
        else:
            return None
        if (not track or track.source not in ("youtube", "youtubemusic", "soundcloud", "spotify")
                or track.is_stream or not track.is_seekable or track.position or track.end_time):
            return None
        validate_track_source(track.info, track.track_id, track._radio_approval)
        return track.track_id

    def _prepare_audio(self, position, *, radio_enqueue=False):
        # A hint only. The queue is consumed exclusively by do_next. Lavalink
        # rechecks the encoded track and the live player settings at handoff.
        if not self._playback_id or self._play_lock.locked():
            return
        if _is_live_radio(self._current) != radio_enqueue:
            return
        if radio_enqueue and self._prefetch_key and self._prefetch_key[:2] == (self._playback_id, self._node._session_id):
            return
        transition = getattr(self, "_dj_transition", None)
        if transition and transition.crossfade and (transition.remote or (transition.enabled and not radio_enqueue)):
            return
        if self._prefetch_job and not self._prefetch_job.done():
            return
        try:
            encoded = self._next_for_preparation(position)
        except (ValueError, TypeError, VoicelinkException) as error:
            self._logger.warning("AUDIO_PREFETCH id=%s version=%s component=player stage=prepare outcome=failed error=%s",
                                 uuid4().hex, RELEASE, type(error).__name__)
            encoded = None
        previous = self._prefetch_key
        session = self._node._session_id
        key = (self._playback_id, session, encoded, self.volume) if encoded else None
        if key == previous:
            return
        self._prefetch_key = key
        cancel = previous is not None and previous[:2] == (self._playback_id, session)
        if (encoded or cancel) and self._node._available and session:
            self._prefetch_job = asyncio.create_task(self._send_preparation(
                self._node, session, self._playback_id, encoded, self.volume, cancel))

    async def _send_preparation(self, node, session, playback, encoded, volume, cancel):
        route = f"vocard/sessions/{session}/players/{self._guild.id}/prepare"
        stage = "cancel" if cancel else "prepare"
        try:
            async with asyncio.timeout(1.5):
                if cancel:
                    await node.send(method=RequestMethod.DELETE, query=route)
                if (not encoded or self._playback_id != playback or self._node is not node
                        or session != node._session_id):
                    return
                stage = "prepare"
                await node.send(method=RequestMethod.POST, query=route,
                                data={"encodedTrack": encoded, "volume": volume})
                self._logger.info("AUDIO_PREFETCH id=%s version=%s component=player stage=prepare "
                                  "playback=%s outcome=accepted", uuid4().hex, RELEASE, playback)
        except Exception as error:
            self._logger.warning("AUDIO_PREFETCH id=%s version=%s component=player stage=%s "
                                 "playback=%s outcome=failed error=%s status=%s",
                                 uuid4().hex, RELEASE, stage, playback, type(error).__name__,
                                 getattr(error, "status", None))

    async def _yield_preparation_to_crossfade(self, encoded):
        job = self._prefetch_job
        if job and not job.done():
            await asyncio.shield(job)
        key, self._prefetch_key = self._prefetch_key, None
        if (key and key[:2] == (self._playback_id, self._node._session_id)
                and key[2:] != (encoded, self.volume)):
            route = f"vocard/sessions/{self._node._session_id}/players/{self.guild.id}/prepare"
            async with asyncio.timeout(1.5):
                await self._node.send(RequestMethod.DELETE, route)

    def _invalidate_recommendations(self):
        task = self._recommendation_task
        if task and not task.done():
            task.cancel()
        self._recommendation_task = None
        self._prepared_recommendations = None

    def _prepare_recommendations(self, position):
        track, playback = self._current, self._playback_id
        if track is None or self._play_lock.locked():
            return
        if (not self.autoplay or not self.queue.is_empty or self.queue._repeat.mode != LoopType.OFF
                or not self.is_playing or self._paused or self._track_failed or not self._node._available):
            self._invalidate_recommendations()
            return
        if (not playback or self._recommendation_attempt == playback or track.is_stream
                or not track.is_seekable or type(track.length) not in (int, float)
                or type(position) not in (int, float)):
            return
        end = min(self._playback_end_ms or track.length, track.length)
        if not 0 < end - position <= AUTOPLAY_PREPARE_WINDOW_MS:
            return
        history = self.queue.history(incTrack=True)[-5:]
        if not history:
            return
        self._recommendation_attempt = playback
        seed = choice(history)
        if seed.is_stream or not TrackRecType.from_platform(seed.source):
            return
        self._recommendation_task = asyncio.create_task(self._fetch_prepared_recommendations(seed, self._node))

    async def _fetch_prepared_recommendations(self, seed, node):
        expires = time.monotonic() + AUTOPLAY_PREPARE_TTL
        tracks = await self._fetch_recommendations(seed, node, stage="prepare", timeout=AUTOPLAY_PREPARE_TIMEOUT)
        return expires, tracks[:AUTOPLAY_PREPARE_LIMIT]

    async def _fetch_recommendations(self, seed, node, *, stage, timeout):
        try:
            async with asyncio.timeout(timeout):
                tracks = await seed.get_recommendations(node)
                return tracks if isinstance(tracks, list) else []
        except Exception as error:
            self._logger.warning("AUDIO_AUTOPLAY_FETCH_FAILED id=%s version=%s component=player stage=%s error=%s",
                                 uuid4().hex, RELEASE, stage, type(error).__name__)
            return []

    def _unique_recommendations(self, tracks):
        uris = {track.uri for track in self.queue._queue}
        identifiers = {(track.source, track.identifier) for track in self.queue._queue}
        unique = []
        for track in tracks:
            identifier = (track.source, track.identifier)
            if track.uri in uris or identifier in identifiers:
                continue
            uris.add(track.uri)
            identifiers.add(identifier)
            unique.append(track)
        return unique

    async def _add_recommendations(self, tracks):
        unique = self._unique_recommendations(tracks)
        if not unique:
            return False
        try:
            return bool(await self.add_track(unique, duplicate=False))
        except (VoicelinkException, ValueError, TypeError) as error:
            self._logger.warning("AUDIO_AUTOPLAY_QUEUE_FAILED id=%s version=%s component=player stage=enqueue error=%s",
                                 uuid4().hex, RELEASE, type(error).__name__)
            return False

    async def get_recommendations(self, *, track: Optional[Track] = None) -> bool:
        """Adds recommendations at the end of playback, sharing the normal provider on a cache miss."""
        prepared, self._prepared_recommendations = self._prepared_recommendations, None
        if track is None and prepared and prepared[0] > time.monotonic():
            if await self._add_recommendations(prepared[1]):
                return True
        history = self.queue.history(incTrack=True)[-5:]
        if track is None and not history:
            return False
        node = self._node
        tracks = await self._fetch_recommendations(track or choice(history), node,
                                                  stage="fallback", timeout=AUTOPLAY_FALLBACK_TIMEOUT)
        if (not self.channel or not self.autoplay or self._current or self._node is not node
                or not node._available or not self.queue.is_empty):
            return False
        return await self._add_recommendations(tracks)

    async def update_voice_status(self, remove_status: bool = False) -> None:
        """Updates the voice status of the channel based on the specified template."""
        template = self.settings.get("stage_announce_template", Config().voice_status_template)
        if not template or not self.channel:
            return

        try:
            status = None
            if not remove_status:
                variables = {key: func() if callable(func) else func for key, func in self._ph.variables.items()}
                status = self._ph.replace(text=template, variables=variables)
            # if self.channel.status != status:
            if self.channel.type == ChannelType.voice:
                await self.channel.edit(status=status)

        except Exception as e:
            self._logger.error(
                f"Failed to update voice status in channel '{self.channel.name}' "
                f"({self.channel.id}) for guild '{self.channel.guild}' "
                f"({self.channel.guild.id})",
                exc_info=e
            )

    async def send_ws(self, payload, requester: Member = None):
        """Sends a WebSocket payload to the bot's IPC (Inter-Process Communication) system."""
        payload['guildId'] = str(self.guild.id)
        if requester:
            payload['requesterId'] = str(requester.id)
        await self._ipc_client.send(payload)

    async def _inactive_cleanup_timer_worker(self, seconds: int) -> None:
        try:
            await asyncio.sleep(seconds)
            if not self._guild or not self._node:
                return
            if self._node._players.get(self._guild.id) is not self:
                return

            members = self.channel.members if self.channel else []
            if not any(not member.bot for member in members) or self.is_playing or not self.queue.is_empty:
                return

            self._inactive_cleanup_task = None

            if self.settings.get("24/7", False):
                if not self.is_paused:
                    await self.set_pause(True)
            else:
                await self.teardown()
        except asyncio.CancelledError:
            return
        except Exception as e:
            # Logger is best-effort; timer cleanup should never crash the loop.
            try:
                guild_id = self._guild.id if self._guild else "unknown"
            except Exception:
                guild_id = "unknown"
            if self._logger:
                self._logger.error(
                    f"Inactive cleanup timer failed for guild {guild_id}",
                    exc_info=e
                )
