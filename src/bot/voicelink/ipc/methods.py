from __future__ import annotations

import asyncio
import logging
import os
import time, re
from struct import error as StructError
from uuid import uuid4

from typing import List, Dict, Union, Optional, TYPE_CHECKING

from discord import Forbidden, Guild, HTTPException, Member, NotFound
from discord.ext import commands
from voicelink import Player, Track, Playlist, NodePool, LoopType, Filters, Config, MongoDBHandler, LangHandler, LYRICS_PLATFORMS, VoicelinkException
from voicelink.audio_sources import validate_track_source
from voicelink.exceptions import NodeNotAvailable, NoNodesAvailable, VoiceAccessError
from voicelink.panel_search import empty_artist_reply, panel_search
from voicelink.poland_chart import PolandChart
from voicelink.radio import catalogue
from voicelink.player import check_voice_permissions
from voicelink.utils import TempCtx

if TYPE_CHECKING:
    from .client import IPCClient

RATELIMIT_COUNTER: Dict[int, Dict[str, float]] = {}
HOME_OPERATION_TIMEOUT = 5
CHART_OPERATION_TIMEOUT = 8
INBOX_LOOKUP_TIMEOUT = 1
MAX_ENCODED_TRACK_LENGTH = 32_768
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
        "tracks": [ {"trackId": track.track_id, "requesterId": str(track.requester.id)} for track in player.queue._queue ],
        "repeatMode": player.queue.repeat.lower(),
        "channelName": player.channel.name,
        "currentQueuePosition": player.queue._position + (0 if player.is_playing else 1),
        "currentPosition": 0 or player.position if player.is_playing else 0,
        "isPlaying": player.is_playing,
        "isPaused": player.is_paused,
        "isDj": player.is_privileged(member, check_user_join=False),
        "autoplay": player.settings.get("autoplay", False),
        "volume": player.volume,
        "filters": [{"tag": filter.tag, "scope": filter.scope, "payload": filter.payload} for filter in player.filters.get_filters()],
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


async def getRecommendation(bot: commands.Bot, data: Dict) -> Dict:
    track_id = data.get("trackId")
    if not (track_data := _decode_panel_track(track_id)):
        return panel_error(data, "IPC_RECOMMENDATION_TRACK_INVALID", "decode_track")
    node = NodePool.get_node()
    if not node or not node._available:
        raise NodeNotAvailable
    track = Track(track_id=track_id, info=track_data, requester=bot.user)
    tracks = await track.get_recommendations(node)
    return {**panel_reply(data), "tracks": [result.track_id for result in tracks] if tracks else []}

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
    if index > 1:
        player.queue.skipto(index)

    if player.queue._repeat.mode == LoopType.TRACK:
        await player.set_repeat(LoopType.OFF)
    await player.stop(action="skip")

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
        player.queue.backto(index + 1)
        await player.stop(action="back")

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
async def removeTrack(player: Player, member: Member, data: Dict) -> None:
    index, index2 = data.get("index"), data.get("index2")
    await player.remove_track(index, index2, requester=member)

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
    position = data.get("position");
    await player.seek(position, member);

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

@require_permission()
async def updateFilter(player: Player, member: Member, data: Dict) -> None:
    updateType = data.get("type", "add")
    filter_tag = data.get("tag")

    if updateType == "add":
        available_filters = Filters.get_available_filters()
        filter_cls = available_filters.get(filter_tag)
        if not filter_cls:
            return

        payload = {}
        if "payload" in data:
            payload = data.get("payload").get(list(data.get("payload").keys()[0]), {})
        if player.filters.has_filter(filter_tag=filter_tag):
            player.filters.remove_filter(filter_tag=filter_tag)
        await player.add_filter(filter=filter_cls(**payload), requester=member)

    elif updateType == "remove":
        await player.remove_filter(filter_tag=filter_tag, requester=member)

    else:
        await player.reset_filter(requester=member)

async def _loadPlaylist(playlist: Dict) -> Optional[List[Track]]:
    if playlist.get("type") == "link":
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
    else:
        playlist["tracks"] = await _loadPlaylist(playlist)

    return playlist

async def getPlaylist(bot: commands.Bot, data: Dict) -> Dict:
    user_id = int(data.get("userId"))
    playlist_id = str(data.get("playlistId"))

    payload = {"op": "loadPlaylist", "playlistId": playlist_id, "userId": str(user_id)}
    playlist = await _getPlaylist(user_id, playlist_id)
    payload["tracks"] = playlist["tracks"] if playlist else []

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

        playlist = await MongoDBHandler.get_user(user_id, d_type="playlist")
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
        await MongoDBHandler.update_user(user_id, {"$set": {f"playlist.{assigned_playlist_id}": data}})
        return {
            "op": "updatePlaylist",
            "status": "created",
            "playlistId": assigned_playlist_id,
            **ipc_message("You have created '{0}' playlist.", name),
            "userId": str(user_id),
            "data": data
        }

    elif _type == "removePlaylist":
        playlist = await _getPlaylist(user_id, playlist_id)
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

        playlist = await _getPlaylist(user_id, playlist_id)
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

        playlist = await _getPlaylist(user_id, playlist_id)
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
        user = await MongoDBHandler.get_user(user_id)
        is_accept = data.get("accept", False)

        if is_accept and len(list(user.get("playlist").keys())) >= max_p:
            return error_msg("You cannot create more than '{0}' playlists!", max_p, user_id=user_id, level="error")

        info = data.get("referId", "").split("-")
        sender_id, refer_id = info[0], info[1]
        inbox = user.get("inbox")

        payload = {"op": "updatePlaylist", "status": "updateInbox", "userId": str(user_id), "accept": is_accept, "senderId": sender_id, "referId": refer_id}
        for index, mail in enumerate(inbox.copy()):
            if not (str(mail.get("sender")) == sender_id and mail.get("referId") == refer_id):
                continue

            del inbox[index]
            if is_accept:
                share_playlists = await MongoDBHandler.get_user(mail["sender"], d_type="playlist")
                if refer_id not in share_playlists:
                    return error_msg("The shared playlist couldn’t be found. It’s possible that the user has already deleted it.", user_id=user_id)

                assigned_playlist_id = _assign_playlist_id(list(user.get("playlist", []).keys()))
                playlist_name = f"Share{time.strftime('%M%S', time.gmtime(int(mail['time'])))}"
                share_playlist = share_playlists.get(refer_id)
                share_playlist.update({
                    "name": playlist_name,
                    "type": "share"
                })
                await MongoDBHandler.update_user(mail['sender'], {"$push": {f"playlist.{mail['referId']}.perms.read": user_id}})
                await MongoDBHandler.update_user(user_id, {"$set": {
                    f'playlist.{assigned_playlist_id}': {
                        'user': mail['sender'], 'referId': mail['referId'],
                        'name': playlist_name,
                        'type': 'share'
                    },
                    "inbox": inbox
                }})

                payload.update({
                    "playlistId": assigned_playlist_id,
                    **ipc_message("You have created '{0}' playlist.", playlist_name),
                    "data": share_playlist,
                })

            await MongoDBHandler.update_user(user_id, {"$set": {"inbox": inbox}})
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

METHODS: Dict[str, Union[SystemMethod, PlayerMethod]] = {
    "initBot": SystemMethod(initBot, credit=0),
    "initUser": SystemMethod(initUser, credit=2),
    "getPlaylist": SystemMethod(getPlaylist),
    "updatePlaylist": SystemMethod(updatePlaylist, credit=2),
    "getMutualGuilds": SystemMethod(getMutualGuilds),
    "getSettings": SystemMethod(getSettings),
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


def panel_error(data: Dict, code: str, reason: str, *, logger=None) -> Dict:
    reference = uuid4().hex
    (logger or IPC_LOGGER).warning(
        "%s id=%s version=%s component=ipc op=%s reason=%s", code, reference, os.getenv("VOCARD_RELEASE", "dev"), data["op"], reason,
    )
    payload = {**panel_reply(data), "error": {"code": code, "reference": reference}}
    if data["op"] != "initUser":
        payload["tracks"] = []
    return payload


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


async def process_methods(ipc_client: IPCClient, bot: commands.Bot, data: Dict) -> None:
    if not isinstance(data, dict):
        return
    op = data.get("op")
    method = METHODS.get(op) if isinstance(op, str) else None
    if not method or (user_id := ipc_user_id(data)) is None:
        return

    guild_id = Config().guild_id
    callback = data.get("callback")
    discovering = op == "initBot"
    is_artist_lookup = op == "getTracks" and callback == "current-artist"
    is_search = op == "getTracks" and callback == "search-result-tracks"
    read_kind = panel_read_kind(data)
    needs_guild_feedback = op in ("getMutualGuilds", "getSettings", "updateSettings") or (
        isinstance(method, PlayerMethod) and op != "initPlayer"
    )
    if not is_artist_lookup:
        now = time.monotonic()
        limit = RATELIMIT_COUNTER.get(user_id)
        if not limit or now - limit["time"] >= 300:
            limit = RATELIMIT_COUNTER[user_id] = {"time": now, "count": 0}
        if limit["count"] + method.credit > 100:
            if read_kind:
                return await ipc_client.send(panel_error(data, "IPC_REQUEST_RATE_LIMITED", "credit_limit", logger=ipc_client._logger))
            return await ipc_client.send({"op": "rateLimited", "userId": str(user_id)})
        limit["count"] += method.credit

    if read_kind:
        response = await _load_panel_read(ipc_client, bot, data, method, read_kind, guild_id, user_id)
        return await ipc_client.send(response)

    unavailable_code = "IPC_GUILD_UNAVAILABLE"
    try:
        guild = await _get_ipc_guild(bot, guild_id, allow_rest=op in ("initBot", "getMutualGuilds") or is_search)
        if guild is None:
            if discovering:
                await _send_bot_unavailable(ipc_client, user_id, unavailable_code, "guild_missing")
            elif needs_guild_feedback:
                await _send_guild_unavailable(ipc_client, user_id, op, "guild_missing")
            return

        unavailable_code = "IPC_MEMBER_UNAVAILABLE"
        member = await get_ipc_member(guild, user_id, allow_missing=not discovering)
        if member is None or member.bot:
            if discovering:
                reason = "member_missing" if member is None else "member_is_bot"
                await _send_bot_unavailable(ipc_client, user_id, unavailable_code, reason)
            return

        unavailable_code = "IPC_INIT_FAILED"
        data = {**data, "guildId": str(guild_id)}
        if is_artist_lookup and not _can_lookup_current_artist(guild, member, data.get("query")):
            response = empty_artist_reply(data)
        elif is_search and "source" in data:
            response = await method.function(bot, data, send_partial=ipc_client.send)
        elif op == "getMutualGuilds":
            response = await method.function(guild, data)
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

    except Exception as error:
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
