from __future__ import annotations

import asyncio
import logging
import os
import time, re
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass
from inspect import signature
from hashlib import sha256
from math import ceil
from struct import error as StructError
from time import monotonic
from uuid import uuid4

from typing import List, Dict, Union, Optional, TYPE_CHECKING

from discord import Forbidden, Guild, HTTPException, Member, NotFound
from discord.ext import commands
from pymongo.errors import DocumentTooLarge
from voicelink import Player, Track, Playlist, NodePool, LoopType, Filters, Config, MongoDBHandler, LangHandler, LYRICS_PLATFORMS, VoicelinkException
from voicelink.audio_sources import validate_track_source
from voicelink.exceptions import NodeException, NodeNotAvailable, NoNodesAvailable, QueueChanged, VoiceAccessError
from voicelink.enums import RequestMethod
from voicelink.filters import MAX_EFFECT_FADE_MS
from voicelink.dj_transition import TransitionSaveError, valid_transition
from voicelink.panel_search import empty_artist_reply, panel_search
from voicelink.poland_chart import PolandChart
from voicelink.queue import FairQueue
from voicelink.radio import catalogue
from voicelink.radio_catalogue import RadioConfigError, read_import, write_import
from voicelink.radio_display import radio_state
from voicelink.player import check_voice_permissions
from voicelink.spotify_playlist import SpotifyImportError, SpotifyPlaylist, load_spotify_playlist, profile_name, spotify_playlist_id
from voicelink.utils import TempCtx
from .home_recommendations import HomeRecommendations

if TYPE_CHECKING:
    from .client import IPCClient

IPC_CAPACITY = 500
IPC_CREDITS_PER_SECOND = 5
SCRATCH_COUNTER: OrderedDict[int, tuple[float, float]] = OrderedDict()
RATELIMIT_COUNTER: OrderedDict[int, tuple[float, float]] = OrderedDict()
# Let mixes retain the full per-listener burst without spending playback credits.
RECOMMENDATION_RATELIMIT_COUNTER: OrderedDict[int, tuple[float, float]] = OrderedDict()
HOME_OPERATION_TIMEOUT = 5
CHART_OPERATION_TIMEOUT = 8
INBOX_LOOKUP_TIMEOUT = 1
MAX_ENCODED_TRACK_LENGTH = 32_768
SPOTIFY_PREVIEW_LIMIT = 1000
SPOTIFY_PREVIEW_TTL = 600
MAX_SPOTIFY_PREVIEWS = 16
SPOTIFY_SAVED_TRACK_LIMIT = 500
PLAYLIST_NAME_LENGTH = 20
RADIO_CONFIG_OPS = frozenset({"getRadioConfig", "setRadioConfig"})
IPC_LOGGER = logging.getLogger("vocard.ipc_client")
VOICE_MESSAGES = {
    "noChannel": (
        "IPC_VOICE_CHANNEL_REQUIRED: join a voice channel in Discord and try again. "
        "If you are already in a private channel, ask an administrator to check the bot's channel permissions. Reference {0}."
    ),
    "wrongChannel": "IPC_VOICE_CHANNEL_REQUIRED: join the bot's voice channel in Discord and try again. Reference {0}.",
    "noPermission": (
        "IPC_VOICE_PERMISSION_DENIED: ask an administrator to allow the bot to View Channel, Connect and Speak "
        "in this voice channel. Reference {0}."
    ),
    "memberPermission": (
        "IPC_VOICE_MEMBER_ACCESS_DENIED: ask an administrator to check your View Channel and Connect permissions "
        "for this voice channel. Reference {0}."
    ),
}
SCOPES = {
    "prefix": str,
    "lang": str,
    "queue_type": str,
    "dj": int,
    "controller": bool,
    "controller_msg": bool,
    "24/7": bool,
    "disabled_vote": bool,
    "duplicate_track": bool,
    "silent_msg": bool,
    "default_controller": dict,
    "stage_announce_template": str
}
PANEL_EFFECT_ALTERNATIVES = {"nightcore": ("vaporwave",), "vaporwave": ("nightcore",),
                             "rotation": ("8d",), "8d": ("rotation",)}


@dataclass(frozen=True)
class SpotifyPreview:
    preview_id: str
    spotify_id: str
    name: str
    tracks: list[str]
    skipped: int
    expires: float
    credits: dict[str, str]


_spotify_previews: OrderedDict[int, SpotifyPreview] = OrderedDict()


def _spotify_link_id(playlist: Dict) -> str | None:
    return spotify_playlist_id(playlist.get("uri")) if playlist.get("type") == "link" else None


class SystemMethod:
    def __init__(self, function: callable, *, credit: int = 1):
        self.function: callable = function
        self.params: List[str] = ["bot", "data"]
        self.credit: int = credit

class PlayerMethod(SystemMethod):
    def __init__(self, function, *, credit: int = 1, auto_connect: bool = False):
        super().__init__(function, credit=credit)
        self.params: List[str] = ["player", "member", "data"]
        self.auto_connect: bool = auto_connect

def require_permission(only_admin: bool = False):
    def decorator(func) -> callable:
        async def wrapper(player: Player, member: Member, dict: Dict) -> Optional[Dict]:
            if only_admin and not member.guild_permissions.manage_guild:
                return error_msg("Only the admins may use this function!", user_id=member.id)
            if not player.is_privileged(member):
                return error_msg("Only the DJ or admins may use this function!", user_id=member.id)
            return await func(player, member, dict)
        return wrapper
    return decorator

def ipc_message(msgid: str, *args) -> Dict:
    return {"msg": msgid.format(*args), "msgId": msgid, "msgArgs": list(args)}


def error_msg(msg: str, *args, user_id: int = None, guild_id: int = None, level: str = "info") -> Dict:
    payload = {"op": "errorMsg", "level": level, **(ipc_message(msg, *args) if args else {"msg": msg})}
    if user_id:
        payload["userId"] = str(user_id)
    if guild_id:
        payload["guildId"] = str(guild_id)

    return payload

async def connect_channel(member: Member, bot: commands.Bot, channel) -> Player:
    settings = await MongoDBHandler.get_settings(channel.guild.id)
    voice = member.voice
    if voice is None or voice.channel != channel:
        raise VoiceAccessError("noChannel")
    try:
        return await channel.connect(cls=Player(bot, channel, TempCtx(member, channel), settings))
    except Forbidden:
        raise VoiceAccessError("noPermission") from None

async def initBot(bot: commands.Bot, data: Dict) -> Dict:
    return {
        "op": "initBot",
        "userId": str(data["userId"]),
        "botName": bot.user.display_name,
        "radioStations": catalogue(),
        "botAvatar": bot.user.display_avatar.url,
        "botId": str(bot.user.id)
    }

async def initUser(bot: commands.Bot, data: Dict) -> Dict:
    user = await MongoDBHandler.get_user(int(data["userId"]))
    inbox = user.get("inbox")
    senders = {}
    try:
        async with asyncio.timeout(INBOX_LOOKUP_TIMEOUT):
            for mail in inbox if isinstance(inbox, list) else []:
                sender_id = mail.get("sender") if isinstance(mail, dict) else None
                if not isinstance(sender_id, int) or isinstance(sender_id, bool) or not 0 < sender_id < 1 << 64:
                    continue
                if sender_id in senders:
                    continue
                try:
                    sender = bot.get_user(sender_id) or await bot.fetch_user(sender_id)
                except (HTTPException, OSError):
                    continue
                if sender:
                    senders[sender_id] = {
                        "avatarUrl": sender.display_avatar.url, "name": sender.display_name, "id": str(sender.id),
                    }
    except TimeoutError:
        pass

    if inbox:
        # A playlist edit or a removed invitation may have arrived during the Discord lookup.
        user = await MongoDBHandler.get_user(int(data["userId"]))
        inbox = user.get("inbox")
    history = user.get("history")
    playlist = user.get("playlist")
    inbox_entries = [
        {**mail, "sender": senders[mail["sender"]]}
        for mail in (inbox if isinstance(inbox, list) else [])
        if isinstance(mail, dict) and isinstance(mail.get("sender"), int) and not isinstance(mail["sender"], bool)
        and mail["sender"] in senders
    ]
    if isinstance(playlist, dict):
        playlist = {
            key: {field: value for field, value in entry.items() if field != "tracks"}
            if isinstance(entry, dict) and _spotify_link_id(entry) else entry
            for key, entry in playlist.items()
        }
    return {**panel_reply(data), "data": {
        "history": [entry for entry in history[-25:] if _decode_panel_track(entry)] if isinstance(history, list) else [],
        "inbox": inbox_entries,
        "playlist": playlist if isinstance(playlist, dict) else {},
    }}

async def initPlayer(player: Player, member: Member, data: Dict) -> Dict:
    player._ipc_connection = True
    available_filters = []
    for name, filter_cls in Filters.get_available_filters().items():
        filter = filter_cls()
        available_filters.append({"tag": name, "scope": filter.scope, "payload": filter.payload})

    return {
        "op": "initPlayer",
        "guildId": str(player.guild.id),
        "userId": str(data.get("userId")),
        "users": [{
            "userId": str(member.id),
            "avatarUrl": member.display_avatar.url,
            "name": member.name
        } for member in player.channel.members ],
        "tracks": [track.queue_payload for track in player.queue._queue],
        "repeatMode": player.queue.repeat.lower(),
        "channelName": player.channel.name,
        "currentQueuePosition": player.queue._position + (0 if player.is_playing else 1),
        "currentPosition": 0 or player.position if player.is_playing else 0,
        "currentEndMs": getattr(player, "_playback_end_ms", None) or 0,
        "playbackId": getattr(player, "_playback_id", None),
        "isPlaying": player.is_playing,
        "isPaused": player.is_paused,
        "isDj": player.is_privileged(member, check_user_join=False),
        "vinyl": getattr(getattr(player, "node", None), "_scratch_enabled", False) is True,
        "autoplay": player.settings.get("autoplay", False),
        "volume": player.volume,
        **player.filter_state(),
        **radio_state(player),
        "availableFilters": available_filters
    }

async def closeConnection(bot: commands.Bot, data: Dict) -> None:
    guild_id = int(data.get("guildId"))
    guild = bot.get_guild(guild_id)
    player: Player = guild.voice_client
    if player:
        player._ipc_connection = False

def _decode_panel_track(track_id) -> Optional[Dict]:
    if not isinstance(track_id, str) or not 0 < len(track_id) <= MAX_ENCODED_TRACK_LENGTH:
        return None
    try:
        return Track.decode(track_id)
    except (ValueError, StructError, IndexError):
        return None


_home_recommendations = HomeRecommendations()


async def getRecommendation(bot: commands.Bot, data: Dict) -> Dict:
    track_id = data.get("trackId")
    if not (track_data := _decode_panel_track(track_id)):
        return panel_error(data, "IPC_RECOMMENDATION_TRACK_INVALID", "decode_track")
    node = NodePool.get_node()
    if not node or not node._available:
        raise NodeNotAvailable

    async def load_tracks():
        track = Track(track_id=track_id, info=track_data, requester=bot.user)
        tracks = await track.get_recommendations(node)
        return tuple(result.track_id for result in tracks) if tracks else ()

    if data.get("callback") == "main-page":
        tracks = await _home_recommendations.load(node, track_id, load_tracks, timeout=HOME_OPERATION_TIMEOUT)
    else:
        tracks = await load_tracks()
    return {**panel_reply(data), "tracks": list(tracks)}

async def skipTo(player: Player, member: Member, data: Dict) -> None:
    if not player.is_privileged(member):
        if player.current and member == player.current.requester:
            pass

        elif member in player.skip_votes:
            return error_msg("You have voted!", user_id=member.id)

        else:
            player.skip_votes.add(member)
            if len(player.skip_votes) < (required := player.required()):
                return error_msg("{0} has voted to skip the song. [{1}/{2}]", str(member), len(player.skip_votes), required, guild_id=player.guild.id)

    index = data.get("index", 1)
    if player.queue._repeat.mode == LoopType.TRACK:
        await player.set_repeat(LoopType.OFF)
    await player.stop(action="skip", index=index if index > 1 else None)

async def backTo(player: Player, member: Member, data: Dict) -> None:
    if not player.is_privileged(member):
        if player.current and member == player.current.requester:
            pass

        elif member in player.skip_votes:
            return error_msg("You have voted!", user_id=member.id)

        else:
            player.skip_votes.add(member)
            if len(player.skip_votes) < (required := player.required()):
                return error_msg("{0} has voted to skip to the previous song. [{1}/{2}]", str(member), len(player.skip_votes), required, guild_id=player.guild.id)

    index = data.get("index", 1)
    if not player.is_playing:
        player.queue.backto(index)
        await player.do_next()
    else:
        await player.stop(action="back", index=index)

@require_permission()
async def moveTrack(player: Player, member: Member, data: Dict) -> None:
    index = data.get("index")
    new_index = data.get("newIndex")
    if index == new_index:
        return

    await player.move_track(index, new_index, member)

async def addTracks(player: Player, member: Member, data: Dict) -> None:
    _type = data.get("type", "addToQueue")
    if _type in {"forcePlay", "addNext"} and not player.is_privileged(member):
        return error_msg("Only the DJ or admins may use this function!", user_id=member.id)

    tracks = []
    for track_id in data.get("tracks", []):
        info = Track.decode(track_id)
        validate_track_source(info, track_id)
        tracks.append(Track(track_id=track_id, info=info, requester=member))
    if not tracks:
        if _type == "forcePlay":
            return error_msg(player.get_msg("player.errors.noTrackFound"), user_id=member.id, level="error")
        return

    if _type == "addToQueue":
        await player.add_track(tracks)

    elif _type == "forcePlay":
        position = await player.add_track(tracks, at_front=True)
        if position is None:
            return error_msg(player.get_msg("queue.errors.duplicateTrack"), user_id=member.id, level="error")
        if player.is_playing:
            if tracks[0].source == "http" and player.queue._repeat.mode == LoopType.TRACK:
                await player.set_repeat(LoopType.OFF, member)
            return await player.stop(action="force_play")

    elif _type == "addNext":
        await player.add_track(tracks, at_front=True)

    if not player.is_playing:
        await player.do_next()

async def _load_encoded_tracks(query: str) -> Optional[List[str]]:
    tracks = await NodePool.get_node().get_tracks(query=query, requester=None)
    if not tracks:
        return None
    return [track.track_id for track in (tracks.tracks if isinstance(tracks, Playlist) else tracks)]


async def _get_legacy_tracks(data: Dict) -> Optional[Dict]:
    query = data.get("query", None)

    if query:
        payload = {"op": "getTracks", "userId": data.get("userId"), "callback": data.get("callback")}
        tracks = await _load_encoded_tracks(query)
        if tracks is not None:
            payload["tracks"] = tracks
        return payload


poland_chart = PolandChart()


async def getTracks(bot: commands.Bot, data: Dict, *, send_partial=None) -> Optional[Dict]:
    callback = data.get("callback")
    if callback == "poland-top-tracks":
        try:
            tracks = await poland_chart.load(_load_encoded_tracks)
        except TimeoutError:
            return panel_error(data, "CHART_LOAD_TIMEOUT", "playlist_timeout")
        except Exception as error:
            return panel_error(data, "CHART_LOAD_UNAVAILABLE", type(error).__name__)
        if not tracks:
            return panel_error(data, "CHART_LOAD_EMPTY", "empty_playlist")
        return {**panel_reply(data), "tracks": tracks}
    if callback == "current-artist" or (callback == "search-result-tracks" and "source" in data):
        async def load(query: str) -> List[str]:
            return await _load_encoded_tracks(query) or []

        spotify_enabled = os.getenv("HAS_SPOTIFY_ID") == "1" and os.getenv("HAS_SPOTIFY_SECRET") == "1"
        return await panel_search(data, load, spotify_enabled, send_partial=send_partial)
    return await _get_legacy_tracks(data)


async def searchAndPlay(player: Player, member: Member, data: Dict) -> None:
    payload = await _get_legacy_tracks(data)
    if payload:
        return await addTracks(player, member, {**payload, "type": data.get("type", "addToQueue")})

async def shuffleTrack(player: Player, member: Member, data: Dict) -> None:
    if not player.is_privileged(member):
        if member in player.shuffle_votes:
            return error_msg("You have voted!", user_id=member.id)

        player.shuffle_votes.add(member)
        if len(player.shuffle_votes) < (required := player.required()):
            return error_msg("{0} has voted to shuffle the queue. [{1}/{2}]", str(member), len(player.skip_votes), required, guild_id=player.guild.id)

    await player.shuffle(data.get("type", "queue"), member)

@require_permission()
async def repeatTrack(player: Player, member: Member, data: Dict) -> None:
    await player.set_repeat(requester=member)

@require_permission()
async def removeTrack(player: Player, member: Member, data: Dict) -> Optional[Dict]:
    index, index2 = data.get("index"), data.get("index2")
    if "trackId" not in data:
        await player.remove_track(index, index2, requester=member)
        return None

    track_id = data["trackId"]
    reason = "queue_changed"
    try:
        if not isinstance(track_id, str) or not 0 < len(track_id) <= MAX_ENCODED_TRACK_LENGTH:
            reason = "invalid_expected_track"
            raise QueueChanged()
        await player.remove_track(index, index2, requester=member, expected_track_id=track_id)
    except QueueChanged:
        code = "IPC_QUEUE_REMOVE_CHANGED"
        reference = panel_error(data, code, reason)["error"]["reference"]
        return {**error_msg(
            "The queue changed before the track could be removed. Check the refreshed list and try again. ({0} · {1})",
            code, reference, user_id=member.id, level="error",
        ), "code": code, "reference": reference}
    return None

@require_permission()
async def clearQueue(player: Player, member: Member, data: Dict) -> None:
    queue_type = data.get("queueType", "").lower()
    await player.clear_queue(queue_type, member)

@require_permission(only_admin=True)
async def updateVolume(player: Player, member: Member, data: Dict) -> None:
    value = str(data.get("volume", ""))
    if not (value.isascii() and value.isdecimal() and len(value) <= 3 and int(value) <= 150):
        return error_msg(
            "IPC_VOLUME_INVALID_VALUE: choose a whole number between 0 and 150.",
            user_id=member.id, level="error",
        )
    volume = int(value)
    await player.set_volume(volume=volume, requester=member)
    await MongoDBHandler.update_settings(player.guild.id, {"$set": {"volume": volume}})

async def updatePause(player: Player, member: Member, data: Dict) -> None:
    pause = data.get("pause", True)
    if not player.is_privileged(member):
        if pause:
            if member in player.pause_votes:
                return error_msg("You have voted!", user_id=member.id)

            player.pause_votes.add(member)
            if len(player.pause_votes) < (required := player.required()):
                return error_msg("{0} has voted to pause the song. [{1}/{2}]", str(member), len(player.pause_votes), required, guild_id=player.guild.id)

        else:
            if member in player.resume_votes:
                return error_msg("You have voted!", user_id=member.id)

            player.resume_votes.add(member)
            if len(player.resume_votes) < (required := player.required()):
                return error_msg("{0} has voted to resume the song. [{1}/{2}]", str(member), len(player.resume_votes), required, guild_id=player.guild.id)

    await player.set_pause(pause, member)

@require_permission()
async def updatePosition(player: Player, member: Member, data: Dict) -> None:
    await player.seek(data.get("position"), member, playback_id=data.get("playbackId"))

async def toggleAutoplay(player: Player, member: Member, data: Dict) -> Dict:
    if not player.is_privileged(member):
        return error_msg("Only the DJ or admins can enable or disable autoplay mode!", user_id=member.id)

    check = data.get("status", False)
    player.settings['autoplay'] = check

    if not player.is_playing:
        await player.do_next()

    return {
        "op": "toggleAutoplay",
        "status": check,
        "guildId": str(player.guild.id),
        "requesterId": str(member.id)
    }

DJ_ERRORS = {
    "DJ_PERMISSION_DENIED":
        "DJ_PERMISSION_DENIED ({0}): only the DJ or server admins can change these audio settings.",
    "DJ_SCRATCH_BUSY":
        "DJ_SCRATCH_BUSY ({0}) · Another record is being scratched. Try again in a moment.",
    "DJ_SCRATCH_RENDER_FAILED":
        "DJ_SCRATCH_RENDER_FAILED ({0}) · Scratch audio failed. Wait five seconds and try again.",
    "DJ_SCRATCH_UNAVAILABLE":
        "DJ_SCRATCH_UNAVAILABLE ({0}): scratch is unavailable. Play a seekable song and try again.",
    "DJ_MIXER_INVALID":
        "DJ_MIXER_INVALID ({0}): check the equalizer, tempo and pitch values and try again.",
    "DJ_TRANSITION_INVALID":
        "DJ_TRANSITION_INVALID ({0}): choose a transition duration between 1 and 12 seconds.",
    "DJ_TRANSITION_SAVE_FAILED":
        "DJ_TRANSITION_SAVE_FAILED ({0}): could not confirm the database save. Check the transition settings and try again.",
    "DJ_TRANSITION_UNAVAILABLE":
        "DJ_TRANSITION_UNAVAILABLE ({0}): play a song and queue another finite track before starting a transition.",
    "DJ_TRANSITION_ACTIVE":
        "DJ_TRANSITION_ACTIVE ({0}): wait for the current transition to finish.",
    "DJ_CONTROL_FAILED":
        "DJ_CONTROL_FAILED ({0}): the audio setting could not be applied. Try again and share this reference if it persists.",
}


def _dj_error(code, reason, member, reply, *, operation="updateFilter", reference=None):
    reference = reference or uuid4().hex
    IPC_LOGGER.warning(code + " id=%s version=%s component=ipc stage=audio op=%s reason=%s",
                       reference, os.getenv("VOCARD_RELEASE", "dev"), operation, reason)
    return {**error_msg(DJ_ERRORS[code], reference, user_id=member.id, level="error"), **reply}


def _dj_number(value, minimum, maximum):
    return type(value) in (int, float) and minimum <= value <= maximum


async def updateScratch(player: Player, member: Member, data: Dict) -> Optional[Dict]:
    """Apply the newest hand motion without waiting for a decoder or taking the playback lock."""
    def unavailable(reason):
        return _dj_error("DJ_SCRATCH_UNAVAILABLE", reason, member, {}, operation="updateScratch")

    if not player.is_privileged(member):
        return _dj_error("DJ_PERMISSION_DENIED", "dj_required", member, {}, operation="updateScratch")
    rate, release, token = data.get("rate"), data.get("release"), data.get("playbackId")
    if type(release) is not bool or not _dj_number(rate, -3, 3):
        return unavailable("invalid_motion")
    if not token or token != player._playback_id:
        return unavailable("playback_changed")
    track = player.current
    node = player.node
    if getattr(node, "_scratch_enabled", False) is not True:
        return unavailable("scratch_disabled")
    if not (track and track.is_seekable and not track.is_stream and player.is_playing
            and node._available and node._session_id):
        return unavailable("track_unavailable")
    if not release and (player.is_paused or not player.volume or player._dj_transition.phase is not None):
        return unavailable("inactive")
    route = f"vocard/sessions/{node._session_id}/players/{player.guild.id}/scratch"
    try:
        async with asyncio.timeout(0.12):
            await node.send(method=RequestMethod.POST, query=route, data={
                "playbackId": token, "rate": 0 if release else rate, "release": release,
            })
    except NodeException as error:
        if error.status == 429:
            return _dj_error("DJ_SCRATCH_BUSY", "scratch_busy", member, {}, operation="updateScratch")
        if error.status == 503 and error.reference:
            return _dj_error("DJ_SCRATCH_RENDER_FAILED", "scratch_render", member, {},
                             operation="updateScratch", reference=error.reference)
        reason = {403: "scratch_local_required", 404: "scratch_missing",
                  409: "scratch_not_ready"}.get(error.status, "NodeException")
        return unavailable(reason)
    except Exception as error:
        return unavailable(type(error).__name__)


async def updateFilter(player: Player, member: Member, data: Dict) -> Optional[Dict]:
    action = data.get("type", "add")
    reply = {"requestId": request_id} if _valid_panel_request_id(request_id := data.get("requestId")) else {}
    if not player.is_privileged(member):
        return _dj_error("DJ_PERMISSION_DENIED", "dj_required", member, reply)

    fade_ms = None
    if action in ("add", "remove", "resetEffects") and "fadeMs" in data:
        fade_ms = data["fadeMs"]
        if type(fade_ms) is not int or not 0 <= fade_ms <= MAX_EFFECT_FADE_MS:
            return _dj_error("DJ_CONTROL_FAILED", "effect_fade_invalid", member, reply)

    try:
        if action == "mixer":
            values = {key: data[key] for key in ("equalizer", "speed", "pitch") if key in data}
            mixer_fades = {key: data[f"{key}FadeMs"] for key in ("speed", "pitch") if f"{key}FadeMs" in data}
            bands = values.get("equalizer", [])
            if (not values
                    or ("equalizer" in values and (type(bands) is not list or len(bands) != 15
                        or not all(_dj_number(gain, -0.25, 1) for gain in bands)))
                    or any(not _dj_number(values[key], 0.5, 2) for key in ("speed", "pitch") if key in values)):
                return _dj_error("DJ_MIXER_INVALID", "mixer_values", member, reply)
            if any(key not in values or type(value) is not int or not 0 <= value <= MAX_EFFECT_FADE_MS
                   for key, value in mixer_fades.items()):
                return _dj_error("DJ_MIXER_INVALID", "mixer_fade_duration", member, reply)
            await player.set_mixer(values, member, reply, mixer_fades=mixer_fades or None)
        elif action == "transition":
            enabled, duration = data.get("enabled"), data.get("duration")
            if not valid_transition(enabled, duration):
                return _dj_error("DJ_TRANSITION_INVALID", "transition_values", member, reply)
            try:
                await player._dj_transition.configure(enabled, duration, member, reply)
            except TransitionSaveError as error:
                return _dj_error("DJ_TRANSITION_SAVE_FAILED", type(error.__cause__).__name__ if error.__cause__ else "no_ack", member, reply)
        elif action == "transitionNow":
            if reason := await player._dj_transition.start(member, reply, playback_id=data.get("playbackId")):
                return _dj_error(f"DJ_TRANSITION_{reason.upper()}", reason, member, reply)
        elif action in ("reset", "resetEffects"):
            await player.reset_filter(requester=member, reset_mixer=action == "reset", reply=reply, fade_ms=fade_ms)
        elif action == "add":
            tag = data.get("tag")
            factory = Filters.get_available_filters().get(tag) if isinstance(tag, str) else None
            if factory is None:
                return _dj_error("DJ_CONTROL_FAILED", "effect_tag", member, reply)
            payload = data.get("payload", {})
            effect = factory()
            if payload:
                aliases = {
                    "monoLevel": "mono_level", "filterBand": "filter_band", "filterWidth": "filter_width",
                    "rotationHz": "rotation_hertz", "sinOffset": "sin_offset", "sinScale": "sin_scale",
                    "cosOffset": "cos_offset", "cosScale": "cos_scale", "tanOffset": "tan_offset",
                    "tanScale": "tan_scale",
                }
                key = next(iter(effect.payload))
                requested = payload.get(key) if isinstance(payload, dict) else None
                if (not isinstance(requested, dict) or set(payload) != {key}
                        or any(name not in effect.scope or not _dj_number(value, *effect.scope[name])
                               or aliases.get(name, name) not in signature(factory).parameters
                               for name, value in requested.items())):
                    return _dj_error("DJ_CONTROL_FAILED", "effect_values", member, reply)
                effect = factory(**{aliases.get(name, name): value for name, value in requested.items()})
            elif tag == "distortion" and "fadeMs" in data and payload == {}:
                # LavaDSP multiplies the trigonometric terms. The cosine and tangent terms below equal one.
                effect = factory(sin_scale=0.99, cos_scale=0, tan_offset=1, tan_scale=0)
            await player.add_filter(filter=effect, requester=member, replace=True, reply=reply, fade_ms=fade_ms,
                                    replace_tags=PANEL_EFFECT_ALTERNATIVES.get(tag, ()),
                                    panel_effect=fade_ms is not None)
        elif action == "remove" and isinstance(tag := data.get("tag"), str):
            await player.remove_filter(filter_tag=tag, requester=member, reply=reply, fade_ms=fade_ms)
        else:
            return _dj_error("DJ_CONTROL_FAILED", "operation", member, reply)
    except Exception as error:
        return _dj_error("DJ_CONTROL_FAILED", type(error).__name__, member, reply)


async def _loadPlaylist(playlist: Dict) -> Optional[List[Track]]:
    if playlist.get("type") == "link":
        if spotify_id := _spotify_link_id(playlist):
            if isinstance(playlist.get("tracks"), list):
                return playlist["tracks"]
            from voicelink.spotify_sync import check_track_size
            remote = await load_spotify_playlist(f"https://open.spotify.com/playlist/{spotify_id}", limit=SPOTIFY_PREVIEW_LIMIT)
            tracks = remote.tracks
            playlist.update(remote.owner_fields())
            check_track_size(tracks)
            return tracks
        tracks: List[Track]= await NodePool.get_node().get_tracks(playlist.get("uri"), requester=None)
        if tracks:
            return [track.track_id for track in (tracks.tracks if isinstance(tracks, Playlist) else tracks)]
    else:
        return playlist.get("tracks", [])

def _assign_playlist_id(existed: list) -> str:
    for i in range(200, 210):
        if str(i) not in existed:
            return str(i)

async def _getPlaylist(user_id: int, playlist_id: str) -> Dict:
    playlists = await MongoDBHandler.get_user(user_id, d_type="playlist")
    playlist = playlists.get(playlist_id)
    if not playlist:
        return

    if playlist["type"] == "share":
        target_user = await MongoDBHandler.get_user(playlist["user"], d_type="playlist")
        target_playlist = target_user.get(playlist["referId"])
        if target_playlist and user_id in target_playlist.get("perms", {}).get("read", []):
            playlist["tracks"] = await _loadPlaylist(target_playlist)
            if "syncedAt" in target_playlist:
                playlist["syncedAt"] = target_playlist["syncedAt"]
        else:
            playlist.pop("tracks", None)
    else:
        playlist["tracks"] = await _loadPlaylist(playlist)

    return playlist

async def getPlaylist(bot: commands.Bot, data: Dict) -> Dict:
    user_id = int(data.get("userId"))
    playlist_id = str(data.get("playlistId"))

    payload = {"op": "loadPlaylist", "playlistId": playlist_id, "userId": str(user_id)}
    try:
        playlist = await _getPlaylist(user_id, playlist_id)
    except SpotifyImportError as error:
        return spotify_error(data, error.code, "playlist_load")
    payload["tracks"] = (playlist or {}).get("tracks") or []
    if playlist and _spotify_link_id(playlist):
        for field in ("spotifyOwnerName", "spotifyOwnerUrl", "importedByName"):
            if field in playlist:
                payload[field] = playlist[field]
    if playlist and type(playlist.get("syncedAt")) is int:
        payload["syncedAt"] = playlist["syncedAt"]
    elif playlist and playlist.get("type") in ("link", "share"):
        payload["tracksVersion"] = _tracks_version(payload["tracks"])

    return payload

async def updatePlaylist(bot: commands.Bot, data: Dict) -> Dict:
    user_id = int(data.get("userId"))
    playlist_id = str(data.get("playlistId"))
    _type = data.get("type")

    if not playlist_id and not _type == "createPlaylist":
        return error_msg("Unable to process this request without a playlist ID.", user_id=user_id, level="error")

    max_p, max_t, _ = Config().get_playlist_config()
    if _type == "createPlaylist":
        name, playlist_url = data.get("playlistName"), data.get("playlistUrl")
        if not name:
            return {
                "op": "updatePlaylist",
                "status": "error",
                "msg": f"You must enter name for this field!",
                "field": "playlistName",
                "userId": str(user_id)
            }

        user = await MongoDBHandler.get_user(user_id, force_refresh=True)
        snapshot = user.get("playlist")
        playlist = snapshot or {}
        if len(list(playlist.keys())) >= max_p:
            return {
                "op": "updatePlaylist",
                "status": "error",
                **ipc_message("You cannot create more than '{0}' playlists!", max_p),
                "field": "playlistName",
                "userId": str(user_id)
            }

        for playlist_data in playlist.values():
            if playlist_data['name'].lower() == name.lower():
                return {
                    "op": "updatePlaylist",
                    "status": "error",
                    **ipc_message("Playlist '{0}' already exists.", name),
                    "field": "playlistName",
                    "userId": str(user_id)
                }

        if playlist_url:
            tracks = await NodePool.get_node().get_tracks(playlist_url, requester=None)
            if not isinstance(tracks, Playlist):
                return {
                    "op": "updatePlaylist",
                    "status": "error",
                    "msg": f"Please enter a valid link or public playlist link.",
                    "field": "playlistUrl",
                    "userId": str(user_id)
                }

        assigned_playlist_id = _assign_playlist_id(list(playlist.keys()))
        data = {'uri': playlist_url, 'perms': {'read': []}, 'name': name, 'type': 'link'} if playlist_url else {'tracks': [], 'perms': {'read': [], 'write': [], 'remove': []}, 'name': name, 'type': 'playlist'}
        if not assigned_playlist_id or not await MongoDBHandler.compare_and_set_playlist(
            user_id, snapshot, assigned_playlist_id, data,
        ):
            return error_msg("The playlists changed. Try creating the playlist again.", user_id=user_id, level="error")
        return {
            "op": "updatePlaylist",
            "status": "created",
            "playlistId": assigned_playlist_id,
            **ipc_message("You have created '{0}' playlist.", name),
            "userId": str(user_id),
            "data": data
        }

    elif _type == "removePlaylist":
        playlists = await MongoDBHandler.get_user(user_id, d_type="playlist")
        playlist = playlists.get(playlist_id)
        if playlist:
            if playlist['type'] == 'share':
                await MongoDBHandler.update_user(playlist['user'], {"$pull": {f"playlist.{playlist['referId']}.perms.read": user_id}})

            await MongoDBHandler.update_user(user_id, {"$unset": {f"playlist.{playlist_id}": 1}})

        return {
            "op": "updatePlaylist",
            "status": "deleted",
            "playlistId": playlist_id,
            **ipc_message("You have removed playlist '{0}'", playlist['name']),
            "userId": str(user_id)
        }

    elif _type == "renamePlaylist":
        name = data.get("name")
        if not name:
            return {
                "op": "updatePlaylist",
                "status": "error",
                "msg": f"You must enter name for this field!",
                "field": "playlistName",
                "userId": str(user_id)
            }

        playlist = await MongoDBHandler.get_user(user_id, d_type="playlist")
        for data in playlist.values():
            if data['name'].lower() == name.lower():
                return {
                    "op": "updatePlaylist",
                    "status": "error",
                    **ipc_message("Playlist '{0}' already exists.", data['name']),
                    "field": "playlistName",
                    "userId": str(user_id)
                }

        await MongoDBHandler.update_user(user_id, {"$set": {f'playlist.{playlist_id}.name': name}})
        return {
            "op": "updatePlaylist",
            "status": "renamed",
            "name": name,
            "playlistId": playlist_id,
            **ipc_message("You have renamed the playlist to '{0}'.", name),
            "field": "playlistName",
            "userId": str(user_id)
        }

    elif _type == "addTrack":
        track_id = data.get("trackId")
        if not track_id:
            return error_msg("No track ID could be located.", user_id=user_id, level='error')

        playlists = await MongoDBHandler.get_user(user_id, d_type="playlist")
        playlist = playlists.get(playlist_id)
        if not playlist:
            return error_msg("Playlist not found!", user_id=user_id, level="error")
        if playlist['type'] in ['share', 'link']:
            return error_msg("You cannot add songs to a linked playlist through Vocard.", user_id=user_id, level='error')

        if len(playlist['tracks']) >= max_t:
            return error_msg("You have reached the limit! You can only add {0} songs to your playlist.", max_t, user_id=user_id)

        decoded_track = Track(track_id=track_id, info=Track.decode(track_id), requester=None)
        if decoded_track.is_stream:
            return error_msg("You are not allowed to add streaming videos to your playlist.", user_id=user_id)

        await MongoDBHandler.update_user(user_id, {"$push": {f'playlist.{playlist_id}.tracks': track_id}})
        return {
            "op": "updatePlaylist",
            "status": "addTrack",
            "playlistId": playlist_id,
            "trackId": track_id,
            **ipc_message("Added {0} into '{1}' playlist.", decoded_track.title, playlist['name']),
            "userId": str(user_id)
        }

    elif _type == "removeTrack":
        track_id, track_position = data.get("trackId"), data.get("trackPosition", 0)
        if not track_id:
            return error_msg("No track ID could be located.", user_id=user_id, level='error')

        playlists = await MongoDBHandler.get_user(user_id, d_type="playlist")
        playlist = playlists.get(playlist_id)
        if not playlist:
            return error_msg("Playlist not found!", user_id=user_id, level='error')

        if playlist['type'] in ['share', 'link']:
            return error_msg("You cannot remove songs from a linked playlist through Vocard.", user_id=user_id, level='error')

        if not 0 <= track_position < len(playlist['tracks']):
            return error_msg("Cannot find the position from your playlist.", user_id=user_id, level="error")

        if playlist['tracks'][track_position] != track_id:
            return error_msg("Something wrong while removing the track from your playlist.", user_id=user_id, level='error')

        await MongoDBHandler.update_user(user_id, {"$pull": {f'playlist.{playlist_id}.tracks': playlist['tracks'][track_position]}})

        decoded_track = Track.decode(playlist['tracks'][track_position])
        return {
            "op": "updatePlaylist",
            "status": "removeTrack",
            "playlistId": playlist_id,
            "trackPosition": track_position,
            "trackId": track_id,
            **ipc_message("Removed '{0}' from '{1}' playlist.", decoded_track['title'], playlist['name']),
            "userId": str(user_id)
        }

    elif _type == "updateInbox":
        user = await MongoDBHandler.get_user(user_id, force_refresh=True)
        is_accept = data.get("accept", False)
        snapshot = user.get("playlist")
        playlists = snapshot or {}

        if is_accept and (len(playlists) >= max_p or not (assigned_playlist_id := _assign_playlist_id(playlists))):
            return error_msg("You cannot create more than '{0}' playlists!", max_p, user_id=user_id, level="error")

        sender_id, _, refer_id = data.get("referId", "").partition("-")
        inbox = user.get("inbox", [])

        payload = {"op": "updatePlaylist", "status": "updateInbox", "userId": str(user_id), "accept": is_accept, "senderId": sender_id, "referId": refer_id}
        for index, mail in enumerate(inbox):
            if not (str(mail.get("sender")) == sender_id and mail.get("referId") == refer_id):
                continue

            remaining = inbox[:index] + inbox[index + 1:]
            entries = {}
            if is_accept:
                share_playlists = await MongoDBHandler.get_user(mail["sender"], d_type="playlist")
                share_playlist = share_playlists.get(refer_id)
                if not share_playlist:
                    return error_msg("The shared playlist couldn’t be found. It’s possible that the user has already deleted it.", user_id=user_id)

                playlist_name = f"Share{time.strftime('%M%S', time.gmtime(int(mail['time'])))}"
                entries[assigned_playlist_id] = {
                    'user': mail['sender'], 'referId': refer_id, 'name': playlist_name, 'type': 'share',
                }
                payload.update({
                    "playlistId": assigned_playlist_id,
                    **ipc_message("You have created '{0}' playlist.", playlist_name),
                    "data": {**share_playlist, "name": playlist_name, "type": "share"},
                })

            if not await MongoDBHandler.compare_and_set_playlist_entries(
                user_id, snapshot, entries, inbox_change=(inbox, remaining),
            ):
                return error_msg("The playlists or invitations changed. Reopen the inbox and try again.", user_id=user_id, level="error")
            if is_accept:
                await MongoDBHandler.update_user(mail["sender"], {"$push": {f"playlist.{refer_id}.perms.read": user_id}})
            return payload

async def getMutualGuilds(guild: Guild, data: Dict) -> Dict:
    return {
        "op": "getMutualGuilds",
        "mutualGuilds": {
            str(guild.id): {
                "name": guild.name,
                "avatar": guild.icon.url if guild.icon else None,
                "banner": guild.banner.url if guild.banner else None,
                "memberCount": guild.member_count,
            }
        },
        "inviteGuilds": {},
        "userId": str(data["userId"]),
    }

async def getSettings(bot: commands.Bot, data: Dict) -> Dict:
    user_id = int(data.get("userId"))
    guild_id  = int(data.get("guildId"))

    guild = bot.get_guild(guild_id)
    if not guild:
        return error_msg("Vocard don't have access to requested guild.", user_id=user_id, level="error")

    member = await get_ipc_member(guild, user_id)
    if not member:
        return error_msg("You are not in the requested guild.", user_id=user_id, level="error")

    if not member.guild_permissions.manage_guild:
        return error_msg("You don't have permission to access the settings.", user_id=user_id, level='error')

    settings = await MongoDBHandler.get_settings(guild_id)
    if "dj" in settings:
        role = guild.get_role(settings["dj"])
        if role:
            settings["dj"] = role.name

    return {
        "op": "getSettings",
        "settings": settings,
        "options": {
            "languages": list(LangHandler.get_all_languages()),
            "queueModes": ["Queue", "FairQueue"],
            "roles": [role.name for role in guild.roles]
        },
        "guild": {
            "avatar": guild.icon.url if guild.icon else None,
            "name": guild.name,
            "id": str(guild_id)
        },
        "userId": str(user_id)
    }

async def getLyrics(bot: commands.Bot, data: Dict) -> Dict:
    title, artist, platform = data.get("title", ""), data.get("artist", ""), data.get("platform", "")
    if not platform or platform not in LYRICS_PLATFORMS:
        platform = Config().lyrics_platform

    lyrics_platform = LYRICS_PLATFORMS.get(platform)
    if lyrics_platform:
        lyrics: dict[str, str] = await lyrics_platform().get_lyrics(title, artist)
        return {
            "op": "getLyrics",
            "userId": data.get("userId"),
            "title": title,
            "artist": artist,
            "platform": platform,
            "lyrics": {_: re.findall(r'.*\n(?:.*\n){,22}', v or "") for _, v in lyrics.items()} if lyrics else {},
            "callback": data.get("callback")
        }

async def updateSettings(bot: commands.Bot, data: Dict) -> None:
    user_id = int(data.get("userId"))
    guild_id  = int(data.get("guildId"))

    guild = bot.get_guild(guild_id)
    if not guild:
        return error_msg("Vocard don't have access to required guild.", user_id=user_id, level="error")

    member = await get_ipc_member(guild, user_id)
    if not member:
        return error_msg("You are not in the required guild.", user_id=user_id, level="error")

    if not member.guild_permissions.manage_guild:
        return error_msg("You don't have permission to change the settings.", user_id=user_id, level='error')

    data = data.get("settings", {})
    if "dj" in data:
        for role in guild.roles:
            if role.name.lower() == data["dj"]:
                data["dj"] = role.id
                break

    for key, value in data.copy().items():
        if key not in SCOPES or not isinstance(value, SCOPES[key]):
            del data[key]

    await MongoDBHandler.update_settings(guild.id, {"$set": data})

def _radio_config_error(data, code):
    error = panel_error(data, code, "radio_config")["error"]
    return {**panel_reply(data), "op": "radioConfig", "error": error}


async def _commit_radio_import(config, stations, revision):
    saved = await asyncio.to_thread(write_import, config.radio_import_path, stations, revision)
    config.replace_radio_import(*saved)


async def radioConfig(guild: Guild, member: Member, data: Dict) -> Dict:
    if member.id != getattr(guild, "owner_id", None) and not member.guild_permissions.administrator:
        return _radio_config_error(data, "RADIO_CONFIG_FORBIDDEN")

    config = Config()
    async with config.radio_import_lock:
        if data["op"] == "getRadioConfig":
            config.replace_radio_import(*await asyncio.to_thread(read_import, config.radio_import_path))
        else:
            if not config.radio_import_enabled:
                return _radio_config_error(data, "RADIO_CONFIG_OVERRIDE")
            revision = data.get("revision")
            if config.radio_import_revision is None or revision != config.radio_import_revision:
                return _radio_config_error(data, "RADIO_CONFIG_CONFLICT")
            commit = asyncio.create_task(_commit_radio_import(config, data.get("stations"), revision))
            try:
                await asyncio.shield(commit)
            except asyncio.CancelledError:
                # A disconnected dashboard must not leave the saved file and active catalogue out of sync.
                await commit
                raise
            except RadioConfigError as error:
                return _radio_config_error(data, error.code)

        return {
            **panel_reply(data), "op": "radioConfig", "error": None,
            "override": not config.radio_import_enabled,
            "editable": config.radio_import_enabled and config.radio_import_revision is not None,
            "revision": config.radio_import_revision,
            "stations": list(config.named_radio_stations.values()),
            "radioStations": catalogue(),
        }


METHODS: Dict[str, Union[SystemMethod, PlayerMethod]] = {
    "initBot": SystemMethod(initBot, credit=0),
    "initUser": SystemMethod(initUser, credit=2),
    "getPlaylist": SystemMethod(getPlaylist),
    "updatePlaylist": SystemMethod(updatePlaylist, credit=2),
    "getMutualGuilds": SystemMethod(getMutualGuilds),
    "getSettings": SystemMethod(getSettings),
    "getRadioConfig": SystemMethod(radioConfig),
    "setRadioConfig": SystemMethod(radioConfig, credit=2),
    "getLyrics": SystemMethod(getLyrics),
    "updateSettings": SystemMethod(updateSettings),
    "getRecommendation": SystemMethod(getRecommendation, credit=5),
    "closeConnection": SystemMethod(closeConnection, credit=0),
    "getTracks": SystemMethod(getTracks, credit=5),
    "initPlayer": PlayerMethod(initPlayer),
    "skipTo": PlayerMethod(skipTo),
    "backTo": PlayerMethod(backTo),
    "moveTrack": PlayerMethod(moveTrack),
    "addTracks": PlayerMethod(addTracks, auto_connect=True),
    "shuffleTrack": PlayerMethod(shuffleTrack, credit=3),
    "repeatTrack": PlayerMethod(repeatTrack),
    "removeTrack": PlayerMethod(removeTrack),
    "clearQueue": PlayerMethod(clearQueue),
    "updateVolume": PlayerMethod(updateVolume, credit=2),
    "updatePause": PlayerMethod(updatePause),
    "updatePosition": PlayerMethod(updatePosition),
    "updateScratch": PlayerMethod(updateScratch, credit=0),
    "toggleAutoplay": PlayerMethod(toggleAutoplay),
    "updateFilter": PlayerMethod(updateFilter),
    "searchAndPlay": PlayerMethod(searchAndPlay, credit=5, auto_connect=True)
}

async def get_ipc_member(guild, user_id: int, *, allow_missing: bool = True) -> Member | None:
    if member := guild.get_member(user_id):
        return member
    try:
        return await guild.fetch_member(user_id)
    except NotFound:
        if not allow_missing:
            raise
        return None


def ipc_user_id(data: Dict) -> Optional[int]:
    user_id = str(data.get("userId", ""))
    if not (user_id.isascii() and user_id.isdecimal() and len(user_id) <= 20):
        return None
    user_id = int(user_id)
    if not 0 < user_id < 1 << 64:
        return None
    if "guildId" in data and str(data["guildId"]) != str(Config().guild_id):
        return None
    return user_id


def panel_read_kind(data: Dict) -> str | None:
    op = data.get("op")
    if op in ("initUser", "getRecommendation"):
        return op
    if op == "getTracks" and data.get("callback") == "poland-top-tracks":
        return "poland-top-tracks"
    return None


def _valid_panel_callback(op: str, value) -> bool:
    if op == "getRecommendation":
        return isinstance(value, str) and (value == "main-page" or re.fullmatch(r"track-page-[0-9]{1,10}", value) is not None)
    return op == "getTracks" and value == "poland-top-tracks"


def _valid_panel_request_id(value) -> bool:
    return ((type(value) is int and 0 < value < 1 << 31)
            or (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) is not None))


def panel_reply(data: Dict) -> Dict:
    payload = {"op": data["op"], "userId": str(data["userId"])}
    if _valid_panel_request_id(request_id := data.get("requestId")):
        payload["requestId"] = request_id
    if _valid_panel_callback(data["op"], callback := data.get("callback")):
        payload["callback"] = callback
    return payload


def panel_error(data: Dict, code: str, reason: str, *, logger=None, retry_after_ms: int = 0) -> Dict:
    reference = uuid4().hex
    (logger or IPC_LOGGER).warning(
        "%s id=%s version=%s component=ipc op=%s reason=%s", code, reference, os.getenv("VOCARD_RELEASE", "dev"), data["op"], reason,
    )
    payload = {**panel_reply(data), "error": {"code": code, "reference": reference}}
    if retry_after_ms:
        payload["error"]["retryAfterMs"] = retry_after_ms
    if data["op"] != "initUser":
        payload["tracks"] = []
    return payload


def panel_search_limit(data: Dict, reason: str, logger) -> Dict:
    code = "IPC_REQUEST_RATE_LIMITED"
    reply = panel_error(data, code, reason, logger=logger)
    reply.update(callback="search-result-tracks", errors={"query": code},
                 errorIds={"query": reply["error"]["reference"]})
    return reply


def spotify_request_kind(data: Dict) -> str | None:
    op, kind = data.get("op"), data.get("type")
    if op == "updatePlaylist":
        if kind in ("previewSpotify", "importSpotify", "syncSpotify"):
            return kind
        if kind == "createPlaylist" and spotify_playlist_id(data.get("playlistUrl")):
            return "createPlaylist"
    elif op == "addTracks" and kind in ("importSpotify", "queuePlaylist"):
        return kind
    elif op == "getPlaylist":
        # A legacy Spotify link without a local copy may require a remote read.
        return "getPlaylist"
    return None


def spotify_request_id(data: Dict) -> int | None:
    value = data.get("requestId")
    if type(value) is int and 0 < value < 1 << 53:
        return value
    return None


def _playlist_id(data: Dict) -> str | None:
    value = data.get("playlistId")
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value) else None


def _spotify_reply(data: Dict, status: str) -> Dict:
    reply = {"op": "updatePlaylist", "status": status, "userId": str(int(data["userId"]))}
    if request_id := spotify_request_id(data):
        reply["requestId"] = request_id
    return reply


def spotify_error(data: Dict, code: str, reason: str) -> Dict:
    error = panel_error(data, code, reason)["error"]
    reply = {**_spotify_reply(data, "spotifyError"), **error}
    if (playlist_id := _playlist_id(data)) or (playlist_id := data.get("playlistId")) in ("new", "queue"):
        reply["playlistId"] = playlist_id
    return reply


def _safe_playlist_name(raw: str) -> str:
    clean = (
        " " if char.isspace() else char
        for char in unicodedata.normalize("NFC", raw)
        if char.isspace() or (not unicodedata.category(char).startswith("C") and char not in '<>"\'')
    )
    return " ".join("".join(clean).split())[:PLAYLIST_NAME_LENGTH].rstrip()


def _spotify_credits(member: Member, remote: SpotifyPlaylist) -> dict[str, str]:
    credits = remote.owner_fields()
    nickname = profile_name(getattr(member, "display_name", None)) or profile_name(getattr(member, "name", None))
    if nickname:
        credits["importedByName"] = nickname
    return credits


async def _preview_spotify(user_id: int, member: Member, data: Dict) -> Dict:
    from voicelink.spotify_sync import check_track_size

    query = data.get("query")
    if not isinstance(query, str) or len(query) > 2048 or not (spotify_id := spotify_playlist_id(query)):
        raise SpotifyImportError("INVALID")
    remote = await load_spotify_playlist(query, limit=SPOTIFY_PREVIEW_LIMIT)
    name, tracks, skipped = remote.name, remote.tracks, remote.skipped
    if not tracks:
        raise SpotifyImportError("EMPTY")
    if len(tracks) > SPOTIFY_PREVIEW_LIMIT:
        raise SpotifyImportError("TOO_LARGE")
    check_track_size(tracks)
    safe_name = _safe_playlist_name(name) or "Spotify"
    now = monotonic()
    while _spotify_previews and next(iter(_spotify_previews.values())).expires <= now:
        _spotify_previews.popitem(last=False)
    preview = SpotifyPreview(uuid4().hex, spotify_id, safe_name, tracks, skipped, now + SPOTIFY_PREVIEW_TTL,
                             _spotify_credits(member, remote))
    _spotify_previews[user_id] = preview
    _spotify_previews.move_to_end(user_id)
    if len(_spotify_previews) > MAX_SPOTIFY_PREVIEWS:
        _spotify_previews.popitem(last=False)
    return {
        **_spotify_reply(data, "spotifyPreview"), "previewId": preview.preview_id,
        "name": safe_name, "tracks": tracks, "skipped": skipped, **preview.credits,
    }


def _read_spotify_preview(user_id: int, data: Dict) -> SpotifyPreview:
    preview_id = data.get("previewId")
    if not isinstance(preview_id, str) or not re.fullmatch(r"[0-9a-f]{32}", preview_id):
        raise SpotifyImportError("INVALID")
    preview = _spotify_previews.get(user_id)
    if not preview or preview.expires <= monotonic() or preview.preview_id != preview_id:
        raise SpotifyImportError("EXPIRED")
    return preview


async def _save_spotify_playlist(user_id: int, spotify_id: str, name: str, tracks: list[str], *,
                                 credits: dict[str, str], check_name: bool) -> tuple[str, Dict]:
    max_playlists, max_tracks, _ = Config().get_playlist_config()
    if len(tracks) > min(max_tracks, SPOTIFY_SAVED_TRACK_LIMIT):
        raise SpotifyImportError("TOO_LARGE")
    user = await MongoDBHandler.get_user(user_id, force_refresh=True)
    snapshot = user.get("playlist")
    if "playlist" in user and not isinstance(snapshot, dict):
        raise SpotifyImportError("DESTINATION")
    playlists = snapshot or {}
    # The player controller addresses Favourites by its fixed ID.
    if len(playlists) >= max_playlists or not (playlist_id := _assign_playlist_id([*playlists, "200"])):
        raise SpotifyImportError("MAX_PLAYLISTS")
    names = {
        entry["name"].casefold()
        for entry in playlists.values() if isinstance(entry, dict) and isinstance(entry.get("name"), str)
    }
    if check_name and name.casefold() in names:
        raise SpotifyImportError("CONFLICT")
    if name.casefold() in names:
        base_name = name
        for number in range(2, len(names) + 2):
            suffix = f" ({number})"
            name = base_name[:PLAYLIST_NAME_LENGTH - len(suffix)].rstrip() + suffix
            if name.casefold() not in names:
                break
    playlist = {
        **credits, "type": "link", "name": name, "perms": {"read": []}, "spotifyId": spotify_id,
        "uri": f"https://open.spotify.com/playlist/{spotify_id}", "syncedAt": int(time.time()), "tracks": tracks,
    }
    if not await MongoDBHandler.compare_and_set_playlist(user_id, snapshot, playlist_id, playlist):
        raise SpotifyImportError("CONFLICT")
    return playlist_id, playlist


def _selected_tracks(data: Dict, tracks: list[str]) -> list[str]:
    if "indices" not in data:
        return tracks
    indices = data["indices"]
    if not isinstance(indices, list) or not 0 < len(indices) <= len(tracks):
        raise SpotifyImportError("INVALID")
    if any(type(index) is not int or not 0 <= index < len(tracks) for index in indices):
        raise SpotifyImportError("INVALID")
    if len(set(indices)) != len(indices):
        raise SpotifyImportError("INVALID")
    return [tracks[index] for index in sorted(indices)]


def _tracks_version(tracks: list[str]) -> str:
    digest = sha256()
    for track in tracks:
        digest.update(track.encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _spotify_queue_channel(guild, member):
    channel = member.voice.channel if member.voice else None
    player = guild.voice_client
    if channel is None or (player is not None and player.channel != channel):
        raise VoiceAccessError("noChannel" if channel is None else "wrongChannel")
    check_voice_permissions(channel, member)
    return channel


async def _queue_spotify_tracks(bot, guild, member, encoded: list[str], data: Dict, channel) -> tuple[int, int]:
    if _spotify_queue_channel(guild, member) != channel:
        raise VoiceAccessError("wrongChannel")
    player = guild.voice_client
    tracks = []
    for track_id in encoded:
        info = _decode_panel_track(track_id)
        if not info:
            raise SpotifyImportError("FAILED")
        validate_track_source(info, track_id)
        tracks.append(Track(track_id=track_id, info=info, requester=member))
    if not tracks:
        raise SpotifyImportError("EMPTY")
    if player is None:
        player = await connect_channel(member, bot, channel)
        if not member.voice or member.voice.channel != channel:
            raise VoiceAccessError("wrongChannel")
        check_voice_permissions(channel, member)
    queue = player.queue
    # Player.add_track omits repeated URIs within a batch. When duplicates are
    # disabled it also checks the current queue, including its played entries.
    seen = set() if queue._allow_duplicate else {track.uri for track in queue._queue}
    filtered = []
    for track in tracks:
        if track.uri not in seen:
            filtered.append(track)
            seen.add(track.uri)
    if not filtered:
        raise SpotifyImportError("EMPTY")
    occupied = len(queue._queue) if isinstance(queue, FairQueue) else queue.count
    if len(filtered) > queue._size - occupied:
        raise SpotifyImportError("TOO_LARGE")
    # The capacity check and insertion execute without yielding to another
    # queue action. Player.add_track only awaits after inserting the batch.
    await player.add_track(filtered)
    if not player.is_playing:
        try:
            await player.do_next()
        except Exception as error:
            # The batch was queued successfully. Report playback separately.
            spotify_error(data, "SPOTIFY_IMPORT_FAILED", f"playback_{type(error).__name__}")
    return len(filtered), len(tracks) - len(filtered)


async def _run_spotify_request(bot, guild, member, user_id: int, data: Dict, kind: str) -> Dict:
    from voicelink.spotify_sync import check_track_size, sync_playlist

    if kind == "createPlaylist":
        name = data.get("playlistName")
        if not isinstance(name, str) or not (name := _safe_playlist_name(name)):
            raise SpotifyImportError("INVALID")
        query = data["playlistUrl"]
        remote = await load_spotify_playlist(query, limit=min(Config().get_playlist_config()[1], SPOTIFY_SAVED_TRACK_LIMIT))
        tracks = remote.tracks
        if not tracks:
            raise SpotifyImportError("EMPTY")
        check_track_size(tracks)
        playlist_id, playlist = await _save_spotify_playlist(
            user_id, spotify_playlist_id(query), name, tracks, credits=_spotify_credits(member, remote), check_name=True,
        )
        return {
            **_spotify_reply(data, "created"), "playlistId": playlist_id, "data": playlist,
            **ipc_message("You have created '{0}' playlist.", playlist["name"]),
        }
    if kind == "previewSpotify":
        return await _preview_spotify(user_id, member, data)
    if kind == "syncSpotify":
        if not (playlist_id := _playlist_id(data)):
            raise SpotifyImportError("DESTINATION")
        playlist, skipped = await sync_playlist(user_id, playlist_id)
        return {
            **_spotify_reply(data, "spotifyImported"), "playlistId": playlist_id, "data": playlist,
            "count": len(playlist["tracks"]), "skipped": skipped,
        }
    if kind == "queuePlaylist":
        if not (playlist_id := _playlist_id(data)):
            raise SpotifyImportError("DESTINATION")
        channel = _spotify_queue_channel(guild, member)
        playlist = await _getPlaylist(user_id, playlist_id)
        if not playlist or not isinstance(playlist.get("tracks"), list):
            raise SpotifyImportError("DESTINATION")
        if "syncedAt" in data and (
            type(data["syncedAt"]) is not int or data["syncedAt"] != playlist.get("syncedAt")
        ):
            raise SpotifyImportError("CHANGED")
        if "tracksVersion" in data and data["tracksVersion"] != _tracks_version(playlist["tracks"]):
            raise SpotifyImportError("CHANGED")
        count, skipped = await _queue_spotify_tracks(bot, guild, member, _selected_tracks(data, playlist["tracks"]), data, channel)
        return {**_spotify_reply(data, "spotifyImported"), "playlistId": "queue", "count": count, "skipped": skipped}

    to_queue = data["op"] == "addTracks"
    if data.get("playlistId") != ("queue" if to_queue else "new"):
        raise SpotifyImportError("DESTINATION")
    preview = _read_spotify_preview(user_id, data)
    if to_queue:
        channel = _spotify_queue_channel(guild, member)
        count, skipped = await _queue_spotify_tracks(bot, guild, member, _selected_tracks(data, preview.tracks), data, channel)
        response = {
            "playlistId": "queue", "count": count,
            "skipped": skipped + (preview.skipped if "indices" not in data else 0),
        }
    else:
        if "indices" in data:
            raise SpotifyImportError("INVALID")
        playlist_id, playlist = await _save_spotify_playlist(
            user_id, preview.spotify_id, preview.name, preview.tracks, credits=preview.credits, check_name=False,
        )
        response = {"playlistId": playlist_id, "data": playlist, "count": len(preview.tracks), "skipped": preview.skipped}
    if _spotify_previews.get(user_id) is preview:
        _spotify_previews.pop(user_id)
    return {**_spotify_reply(data, "spotifyImported"), **response}


async def _get_ipc_guild(bot: commands.Bot, guild_id: int, *, allow_rest: bool) -> Guild | None:
    guild = bot.get_guild(guild_id)
    if guild is None and allow_rest:
        # A REST response establishes membership without assuming voice state.
        guild = await bot.fetch_guild(guild_id, with_counts=False)
        if guild is not None and guild.id != guild_id:
            return None
    return guild


async def _load_panel_read(ipc_client: IPCClient, bot: commands.Bot, data: Dict, method: SystemMethod,
                           kind: str, guild_id: int, user_id: int) -> Dict:
    if kind == "getRecommendation" and not _valid_panel_callback(kind, data.get("callback")):
        return panel_error(data, "IPC_REQUEST_INVALID", "callback", logger=ipc_client._logger)
    if "requestId" in data and not _valid_panel_request_id(data["requestId"]):
        return panel_error(data, "IPC_REQUEST_INVALID", "request_id", logger=ipc_client._logger)

    code = "IPC_GUILD_UNAVAILABLE"
    timeout = CHART_OPERATION_TIMEOUT if kind == "poland-top-tracks" else HOME_OPERATION_TIMEOUT
    try:
        async with asyncio.timeout(timeout):
            guild = await _get_ipc_guild(bot, guild_id, allow_rest=True)
            if guild is None:
                return panel_error(data, code, "guild_missing", logger=ipc_client._logger)
            code = "IPC_MEMBER_UNAVAILABLE"
            member = await get_ipc_member(guild, user_id)
            if member is None or member.bot:
                reason = "member_missing" if member is None else "member_is_bot"
                return panel_error(data, code, reason, logger=ipc_client._logger)
            code = {
                "initUser": "IPC_HISTORY_FAILED",
                "getRecommendation": "IPC_RECOMMENDATION_FAILED",
                "poland-top-tracks": "IPC_REQUEST_FAILED",
            }[kind]
            return await method.function(bot, {**data, "guildId": str(guild_id)})
    except TimeoutError:
        return panel_error(data, "IPC_REQUEST_TIMEOUT", code, logger=ipc_client._logger)
    except Exception as error:
        if kind == "getRecommendation" and isinstance(error, (NodeNotAvailable, NoNodesAvailable)):
            code = "IPC_RECOMMENDATION_NODE_UNAVAILABLE"
        return panel_error(data, code, type(error).__name__, logger=ipc_client._logger)


def _can_lookup_current_artist(guild, member, query) -> bool:
    player = guild.voice_client
    current = player.current if player else None
    channel = member.voice.channel if member.voice else None
    return bool(
        current and channel and player.channel == channel and current.source == "spotify"
        and query in (current.uri, f"https://open.spotify.com/track/{current.identifier}")
    )


def _log_unavailable(ipc_client: IPCClient, op: str, code: str, reason: str) -> str:
    reference = uuid4().hex
    ipc_client._logger.warning(
        "%s id=%s version=%s op=%s reason=%s", code, reference, Config().version, op, reason,
    )
    return reference


async def _send_bot_unavailable(ipc_client: IPCClient, user_id: int, code: str, reason: str) -> None:
    reference = _log_unavailable(ipc_client, "initBot", code, reason)
    await ipc_client.send({"op": "botUnavailable", "userId": str(user_id), "code": code, "reference": reference})


async def _send_guild_unavailable(ipc_client: IPCClient, user_id: int, op: str, reason: str) -> None:
    reference = _log_unavailable(ipc_client, op, "IPC_GUILD_UNAVAILABLE", reason)
    await ipc_client.send(error_msg(
        "IPC_GUILD_UNAVAILABLE ({0}): the Discord server is unavailable. Try again in a moment.",
        reference, user_id=user_id, level="error",
    ))


def _panel_retry_after_ms(user_id: int, cost: int, *, now: float, recommendation: bool = False) -> int:
    """Spend the credits, or return the wait until this listener can try again."""
    if not cost:
        return 0
    counter = RECOMMENDATION_RATELIMIT_COUNTER if recommendation else RATELIMIT_COUNTER
    refill_time = IPC_CAPACITY / IPC_CREDITS_PER_SECOND
    while counter and now - next(iter(counter.values()))[0] >= refill_time:
        counter.popitem(last=False)
    last, remaining = counter.get(user_id, (now, IPC_CAPACITY))
    available = min(IPC_CAPACITY, remaining + max(0.0, now - last) * IPC_CREDITS_PER_SECOND)
    if available < cost:
        return ceil((cost - available) * 1000 / IPC_CREDITS_PER_SECOND)
    counter[user_id] = (now, available - cost)
    counter.move_to_end(user_id)
    return 0


def _take_scratch_tick(user_id, now):
    # Independent of the search and playback budgets. Allow 25 Hz motion plus releases.
    while SCRATCH_COUNTER and now - next(iter(SCRATCH_COUNTER.values()))[0] >= 1:
        SCRATCH_COUNTER.popitem(last=False)
    last, tokens = SCRATCH_COUNTER.get(user_id, (now, 6))
    available = min(6, tokens + max(0, now - last) * 30)
    if available < 1:
        return False
    SCRATCH_COUNTER[user_id] = (now, available - 1)
    SCRATCH_COUNTER.move_to_end(user_id)
    return True


async def process_methods(ipc_client: IPCClient, bot: commands.Bot, data: Dict) -> None:
    if not isinstance(data, dict):
        return
    op = data.get("op")
    method = METHODS.get(op) if isinstance(op, str) else None
    if not method or (user_id := ipc_user_id(data)) is None:
        return

    if op == "updateScratch" and not _take_scratch_tick(user_id, monotonic()):
        return  # Drop stale motion instead of queueing commands. The renderer releases on silence.
    guild_id = Config().guild_id
    callback = data.get("callback")
    discovering = op == "initBot"
    editing_radio = op in RADIO_CONFIG_OPS
    if editing_radio and not _valid_panel_request_id(data.get("requestId")):
        return
    is_artist_lookup = op == "getTracks" and callback == "current-artist"
    is_search = op == "getTracks" and callback == "search-result-tracks"
    spotify_kind = spotify_request_kind(data)
    if spotify_kind not in (None, "createPlaylist", "getPlaylist") and not spotify_request_id(data):
        return await ipc_client.send(spotify_error(data, "SPOTIFY_IMPORT_INVALID", "request_id"))
    read_kind = panel_read_kind(data)
    needs_guild_feedback = op in ("getMutualGuilds", "getSettings", "updateSettings") or (
        isinstance(method, PlayerMethod) and op != "initPlayer"
    )
    is_recommendation = op == "getRecommendation"
    if not is_artist_lookup and (retry_after_ms := _panel_retry_after_ms(
        user_id, method.credit, now=monotonic(), recommendation=is_recommendation,
    )):
        code = "IPC_REQUEST_RATE_LIMITED"
        if spotify_kind:
            return await ipc_client.send(spotify_error(data, code, "credit_limit"))
        if editing_radio:
            return await ipc_client.send(_radio_config_error(data, code))
        if is_search:
            return await ipc_client.send(panel_search_limit(data, "credit_limit", ipc_client._logger))
        reply = panel_error(
            data, code, "recommendation_credit_limit" if is_recommendation else "credit_limit",
            logger=ipc_client._logger, retry_after_ms=retry_after_ms if is_recommendation or op == "initUser" else 0,
        )
        if read_kind:
            return await ipc_client.send(reply)
        return await ipc_client.send({"op": "rateLimited", "userId": str(user_id), **reply["error"]})

    if read_kind:
        response = await _load_panel_read(ipc_client, bot, data, method, read_kind, guild_id, user_id)
        return await ipc_client.send(response)

    unavailable_code = "IPC_GUILD_UNAVAILABLE"
    try:
        guild = await _get_ipc_guild(bot, guild_id, allow_rest=op in ("initBot", "getMutualGuilds") or is_search)
        if guild is None:
            if discovering:
                await _send_bot_unavailable(ipc_client, user_id, unavailable_code, "guild_missing")
            elif spotify_kind:
                await ipc_client.send(spotify_error(data, "SPOTIFY_IMPORT_UNAVAILABLE", "guild_missing"))
            elif editing_radio:
                await ipc_client.send(_radio_config_error(data, "RADIO_CONFIG_FORBIDDEN"))
            elif needs_guild_feedback:
                await _send_guild_unavailable(ipc_client, user_id, op, "guild_missing")
            return

        unavailable_code = "IPC_MEMBER_UNAVAILABLE"
        # Do not issue REST lookups at hand-motion frequency. The active voice member must be cached.
        member = (guild.get_member(user_id) if op == "updateScratch"
                  else await get_ipc_member(guild, user_id, allow_missing=not discovering))
        if member is None or member.bot:
            if discovering:
                reason = "member_missing" if member is None else "member_is_bot"
                await _send_bot_unavailable(ipc_client, user_id, unavailable_code, reason)
            elif spotify_kind:
                await ipc_client.send(spotify_error(data, "SPOTIFY_IMPORT_DESTINATION", "member_unavailable"))
            elif editing_radio:
                await ipc_client.send(_radio_config_error(data, "RADIO_CONFIG_FORBIDDEN"))
            return

        unavailable_code = "IPC_INIT_FAILED"
        data = {**data, "guildId": str(guild_id)}
        if spotify_kind and spotify_kind != "getPlaylist":
            response = await _run_spotify_request(bot, guild, member, user_id, data, spotify_kind)
        elif is_artist_lookup and not _can_lookup_current_artist(guild, member, data.get("query")):
            response = empty_artist_reply(data)
        elif is_search and "source" in data:
            response = await method.function(bot, data, send_partial=ipc_client.send)
        elif op == "getMutualGuilds":
            response = await method.function(guild, data)
        elif editing_radio:
            response = await method.function(guild, member, data)
        elif isinstance(method, PlayerMethod):
            voice = member.voice
            channel = voice.channel if voice else None
            player = guild.voice_client
            player_channel = player.channel if player is not None else None
            if op == "initPlayer" and (channel is None or player_channel is None):
                return
            if channel is None:
                raise VoiceAccessError("noChannel")
            if player is not None and player_channel != channel:
                raise VoiceAccessError("wrongChannel")
            if method.auto_connect:
                check_voice_permissions(channel, member)
            if not player:
                if not method.auto_connect:
                    return
                player = await connect_channel(member, bot, channel)
            response = await method.function(player, member, data)
        else:
            response = await method.function(bot, data)

        if response:
            await ipc_client.send(response)
            if op == "setRadioConfig" and response["error"] is None:
                await ipc_client.send({
                    "op": "radioStations", "guildId": str(guild_id), "radioStations": response["radioStations"],
                })

    except Exception as error:
        if editing_radio:
            code = "RADIO_CONFIG_FORBIDDEN" if isinstance(error, (Forbidden, NotFound)) else "RADIO_CONFIG_FAILED"
            return await ipc_client.send(_radio_config_error(data, code))
        if spotify_kind:
            if isinstance(error, SpotifyImportError):
                code, reason = error.code, spotify_kind
            elif isinstance(error, VoiceAccessError):
                code, reason = "SPOTIFY_IMPORT_DESTINATION", error.reason
            elif isinstance(error, (Forbidden, NotFound)):
                code, reason = "SPOTIFY_IMPORT_DESTINATION", unavailable_code
            elif isinstance(error, (NodeNotAvailable, NoNodesAvailable)):
                code, reason = "SPOTIFY_IMPORT_UNAVAILABLE", "playback_node_unavailable"
            elif isinstance(error, TimeoutError):
                code, reason = "SPOTIFY_IMPORT_TIMEOUT", spotify_kind
            elif isinstance(error, DocumentTooLarge):
                code, reason = "SPOTIFY_IMPORT_TOO_LARGE", "document_size"
            else:
                code, reason = "SPOTIFY_IMPORT_FAILED", f"{spotify_kind}_{type(error).__name__}"
            return await ipc_client.send(spotify_error(data, code, reason))
        if discovering:
            code = unavailable_code if isinstance(error, (Forbidden, NotFound)) else "IPC_INIT_FAILED"
            return await _send_bot_unavailable(ipc_client, user_id, code, type(error).__name__)
        if needs_guild_feedback and unavailable_code == "IPC_GUILD_UNAVAILABLE" and isinstance(error, (Forbidden, NotFound)):
            return await _send_guild_unavailable(ipc_client, user_id, op, type(error).__name__)
        if isinstance(error, VoiceAccessError):
            reference = _log_unavailable(ipc_client, op, error.code, error.reason)
            return await ipc_client.send(error_msg(VOICE_MESSAGES[error.reason], reference, user_id=user_id, level="error"))
        if isinstance(error, VoicelinkException):
            if is_artist_lookup:
                return await ipc_client.send(empty_artist_reply(data))
            return await ipc_client.send(error_msg(str(error), user_id=user_id, level="error"))
        if is_artist_lookup:
            ipc_client._logger.debug("IPC_ARTIST_LOOKUP_FAILED version=%s error=%s", Config().version, type(error).__name__)
            return await ipc_client.send(empty_artist_reply(data))
        incident_id = uuid4().hex
        ipc_client._logger.error(
            "IPC_REQUEST_FAILED id=%s version=%s op=%s error=%s",
            incident_id, Config().version, op, type(error).__name__,
        )
        await ipc_client.send(error_msg(
            "IPC_REQUEST_FAILED ({0}): the panel action failed. Try again and share this code if it persists.", incident_id,
            user_id=user_id, level="error",
        ))
