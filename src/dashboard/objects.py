import asyncio
import json
import os
import secrets
from time import monotonic

from utils import DEFAULT_LANGUAGE, LOGGER, localize_bot_message

USER_OPERATIONS = frozenset({
    "addTracks", "backTo", "clearQueue", "getLyrics", "getMutualGuilds",
    "getPlaylist", "getRecommendation", "getSettings", "getTracks", "initPlayer", "initUser",
    "moveTrack", "removeTrack", "repeatTrack", "searchAndPlay", "shuffleTrack", "skipTo",
    "getRadioConfig", "setRadioConfig",
    "toggleAutoplay", "updateFilter", "updatePause", "updatePlaylist", "updatePosition",
    "updateSelectedBot", "updateSettings", "updateVolume", "updateScratch",
})
MANAGE_GUILD = 1 << 5
ADMINISTRATOR = 1 << 3
MAX_USER_MESSAGE_SIZE = 128 * 1024
MAX_BOT_MESSAGE_SIZE = 4 * 1024 * 1024
CONNECTION_REPLACED = 4001
BOT_INIT_TIMEOUT = 12


def is_snowflake(value):
    return isinstance(value, str) and 1 <= len(value) <= 20 and value.isascii() and value.isdecimal() and value[0] != "0"


async def receive_payload(socket, limit):
    raw = await socket.receive()
    if not isinstance(raw, str):
        await socket.close(1003, "Text JSON required")
        return None
    if len(raw.encode("utf-8")) > limit:
        await socket.close(1009, "Message too large")
        return None
    try:
        payload = json.loads(raw)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict) or not isinstance(payload.get("op"), str):
        await socket.close(1008, "Invalid dashboard message")
        return None
    return payload


class Asset:
    def __init__(self, user_id, key):
        self.key = key
        self.url = (f"https://cdn.discordapp.com/avatars/{user_id}/{key}.webp" if key
                    else f"https://cdn.discordapp.com/embed/avatars/{(int(user_id) >> 22) % 6}.png")


class User:
    def __init__(self, profile, *, access_token, allowed_guild, expires_at, membership_expires_at):
        self.id = profile["id"]
        self.name = profile.get("global_name") or profile.get("username")
        self.avatar = Asset(self.id, profile.get("avatar"))
        self.access_token = access_token
        self.allowed_guild = allowed_guild
        self.expires_at = expires_at
        self.membership_expires_at = membership_expires_at
        self.session_id = secrets.token_urlsafe(32)
        self.logout_token = secrets.token_urlsafe(32)
        self.access_lock = asyncio.Lock()
        self._connection_lock = asyncio.Lock()
        self._websocket = None
        self._language = DEFAULT_LANGUAGE
        self.bot = None
        self.guild = None
        self.init_deadline = None
        self.profile_request = None
        self.radio_request = None
        self.startup_reference = None

    @property
    def can_manage_guild(self):
        return self._has_permission(ADMINISTRATOR | MANAGE_GUILD)

    @property
    def can_manage_radio(self):
        return self._has_permission(ADMINISTRATOR)

    def _has_permission(self, mask):
        if self.allowed_guild.get("owner") is True:
            return True
        try:
            permissions = int(self.allowed_guild.get("permissions", 0))
        except (TypeError, ValueError):
            return False
        return permissions >= 0 and bool(permissions & mask)

    async def discover_bot(self):
        if self.bot is None and self.is_connected:
            self.init_deadline = monotonic() + BOT_INIT_TIMEOUT
            await BotPool.broadcast({"op": "initBot", "userId": self.id})

    async def assign_bot(self, bot):
        if self.bot is bot:
            return
        self.init_deadline = None
        if self.guild:
            await self.guild.remove_user(self)
        if self.bot:
            self.bot.users.pop(self.id, None)
        self.bot = bot
        self.radio_request = None
        bot.users[self.id] = self
        self.profile_request = "boot_" + secrets.token_hex(16)
        await bot.send({"op": "initUser", "userId": self.id, "requestId": self.profile_request})
        await bot.send({"op": "initPlayer", "userId": self.id})

    async def send_to_bot(self, payload):
        method = payload["op"]
        if method not in USER_OPERATIONS:
            return
        guild_id = self.allowed_guild["id"]
        if "guildId" in payload:
            requested_guild = payload["guildId"]
            if not isinstance(requested_guild, (str, int)) or str(requested_guild) != guild_id:
                return
            payload["guildId"] = guild_id
        if method == "updateSelectedBot":
            bot_id = payload.get("botId")
            if type(bot_id) is int:
                bot_id = str(bot_id)
            bot = BotPool.get(bot_id) if is_snowflake(bot_id) else None
            # Only a successful initBot reply can bind a browser session.
            if not bot or self.bot is not bot:
                return await self.send({"op": "botNotFound"})
            return
        if not self.bot:
            return

        payload["userId"] = self.id
        if method in {"getRadioConfig", "setRadioConfig"}:
            request_id = payload.get("requestId")
            if not self.can_manage_radio or type(request_id) is not int or not 0 < request_id < 1 << 53:
                return
            # A new tab can reuse a numeric request ID. Only the current request
            # on this connection may receive the private station editor payload.
            nonce = secrets.token_hex(16)
            outbound = {"op": method, "userId": self.id, "guildId": guild_id, "requestId": nonce}
            if method == "setRadioConfig":
                stations, revision = payload.get("stations"), payload.get("revision")
                if (not isinstance(stations, list) or len(stations) > 100 or
                        not isinstance(revision, str) or not 1 <= len(revision) <= 128):
                    return
                outbound.update(stations=stations, revision=revision)
            self.radio_request = (nonce, request_id)
            return await self.bot.send(outbound)
        if method == "initUser":
            # A history retry can only target the authenticated profile.
            request_id = payload.get("requestId")
            if type(request_id) is not int or not 0 < request_id < 1 << 31:
                return
            return await self.bot.send({"op": method, "userId": self.id, "requestId": request_id})
        if method == "getMutualGuilds":
            guild = self.allowed_guild
            payload["guilds"] = {}
            if self.can_manage_guild:
                icon, banner = guild.get("icon"), guild.get("banner")
                payload["guilds"][guild_id] = {
                    "avatar": f"https://cdn.discordapp.com/icons/{guild_id}/{icon}.webp" if icon else None,
                    "banner": f"https://cdn.discordapp.com/banners/{guild_id}/{banner}.webp?size=480&quality=lossless" if banner else None,
                    "name": guild["name"],
                }
        elif method in {"getSettings", "updateSettings"}:
            payload["guildId"] = guild_id
        if self.guild:
            await self.guild.send_to_bot(payload)
        else:
            await self.bot.send(payload)

    async def send(self, payload):
        if (socket := self._websocket) is not None and self.access_token and monotonic() < self.expires_at:
            await socket.send_json(localize_bot_message(payload, self._language))

    async def connect(self, socket, has_access, language):
        async with self._connection_lock:
            await self._disconnect(close_code=CONNECTION_REPLACED)
            self._language = language
            self._websocket = socket
        try:
            await self.discover_bot()
            while self._websocket is socket:
                if not await has_access(self):
                    if self._websocket is socket:
                        await socket.close(1008, "Dashboard session expired")
                    break
                deadline = min(self.expires_at, self.membership_expires_at)
                if self.init_deadline is not None:
                    deadline = min(deadline, self.init_deadline)
                timeout = max(0, deadline - monotonic())
                try:
                    async with asyncio.timeout(timeout):
                        payload = await receive_payload(socket, MAX_USER_MESSAGE_SIZE)
                except TimeoutError:
                    if (self._websocket is socket and self.bot is None
                            and self.init_deadline is not None and monotonic() >= self.init_deadline):
                        self.init_deadline = None
                        reference = secrets.token_hex(16)
                        LOGGER.warning("dashboard IPC_INIT_TIMEOUT reference=%s version=%s stage=initBot connected=%s",
                                       reference, os.getenv("VOCARD_RELEASE", "dev"), bool(BotPool._bots))
                        await self.send({"op": "botUnavailable", "code": "IPC_INIT_TIMEOUT", "reference": reference})
                    continue
                if payload is None or self._websocket is not socket:
                    break
                if not await has_access(self):
                    if self._websocket is socket:
                        await socket.close(1008, "Dashboard session expired")
                    break
                if payload["op"] == "heartbeat":
                    if self.init_deadline is None:
                        await self.discover_bot()
                elif self._websocket is socket:
                    await self.send_to_bot(payload)
        finally:
            async with self._connection_lock:
                if self._websocket is socket:
                    await self._disconnect(close_code=None)

    async def disconnect(self):
        async with self._connection_lock:
            await self._disconnect()

    async def _disconnect(self, close_code=1000):
        self.radio_request = None
        socket, self._websocket = self._websocket, None
        if self.bot:
            self.bot.users.pop(self.id, None)
        self.bot = None
        if self.guild:
            await self.guild.remove_user(self)
        if socket and close_code is not None:
            await socket.close(close_code)

    @property
    def is_connected(self):
        return self._websocket is not None


class Guild:
    def __init__(self, bot, guild_id):
        self.bot = bot
        self.id = guild_id
        self._users = {}

    async def add_user(self, user, init_player=True):
        if not user.guild and user.is_connected and user.bot is self.bot:
            user.guild = self
            self._users[user.id] = user
            if init_player:
                await self.send_to_bot({"op": "initPlayer", "userId": user.id})

    async def remove_user(self, user):
        if self._users.get(user.id) is user:
            user.guild = None
            del self._users[user.id]
            await user.send({"op": "playerClose"})
            if not self._users:
                await self.send_to_bot({"op": "closeConnection", "userId": user.id})

    async def remove_all_users(self):
        users = list(self._users.values())
        self._users.clear()
        for user in users:
            user.guild = None
        for user in users:
            await user.send({"op": "playerClose"})

    async def broadcast(self, payload):
        skip_users = payload.get("skip_users", [])
        if not isinstance(skip_users, list):
            return
        for user_id, user in list(self._users.items()):
            if user_id not in skip_users and user.guild is self:
                await user.send(payload)

    async def send_to_bot(self, data):
        await self.bot.send({**data, "guildId": self.id})


class Bot:
    def __init__(self, bot_id, socket, guild_id):
        self.id = bot_id
        self.socket = socket
        self.guild = Guild(self, guild_id)
        self.users = {}

    async def send(self, payload):
        if (socket := self.socket) is not None:
            await socket.send_json(payload)

    async def listen(self, socket):
        while self.socket is socket:
            data = await receive_payload(socket, MAX_BOT_MESSAGE_SIZE)
            if data is None or self.socket is not socket:
                break
            method = data["op"]
            guild_id = data.get("guildId")
            if "guildId" in data and guild_id != self.guild.id:
                continue

            if method == "radioConfig":
                target = data.get("userId")
                user = self.users.get(target) if is_snowflake(target) else None
                if (user and user.bot is self and user.can_manage_radio and user.radio_request
                        and monotonic() < user.membership_expires_at
                        and user.radio_request[0] == data.get("requestId")):
                    data["requestId"] = user.radio_request[1]
                    user.radio_request = None
                    await user.send(data)
                continue
            if method == "radioStations":
                # The catalogue is visible even to people outside the voice channel.
                if guild_id and isinstance(data.get("radioStations"), list):
                    public = {"op": method, "radioStations": data["radioStations"]}
                    for user in list(self.users.values()):
                        if user.bot is self and monotonic() < user.membership_expires_at:
                            await user.send(public)
                continue

            if guild_id:
                if method == "updateGuild":
                    info = data.get("user")
                    user = self.users.get(info["userId"]) if isinstance(info, dict) and is_snowflake(info.get("userId")) else None
                    if user:
                        if data.get("isJoined"):
                            await self.guild.add_user(user)
                        else:
                            await self.guild.remove_user(user)
                elif method == "createPlayer":
                    member_ids = data.get("memberIds", [])
                    if isinstance(member_ids, list):
                        for member_id in member_ids:
                            if is_snowflake(member_id) and (user := self.users.get(member_id)):
                                await self.guild.add_user(user)
                    continue
                elif method == "initPlayer":
                    user_id = data.get("userId")
                    if is_snowflake(user_id) and (user := self.users.get(user_id)):
                        await self.guild.add_user(user, init_player=False)
                elif method == "playerClose":
                    await self.guild.remove_all_users()

            if is_snowflake(user_id := data.get("userId")):
                if method in ("initBot", "botUnavailable"):
                    user = UserPool.get(user_id=user_id)
                    if (not user or not user.is_connected or user.allowed_guild["id"] != self.guild.id
                            or monotonic() >= min(user.expires_at, user.membership_expires_at)):
                        continue
                    if method == "initBot":
                        if data.get("botId") != self.id:
                            continue
                        await user.assign_bot(self)
                    elif user.bot is None:
                        user.init_deadline = None
                    else:
                        continue
                else:
                    user = self.users.get(user_id)
                if user:
                    if method == "initUser" and isinstance(data.get("requestId"), str):
                        # The previous tab may have disconnected during its profile lookup.
                        if data.pop("requestId") != user.profile_request:
                            continue
                        user.profile_request = None
                    await user.send(data)
            elif "userId" not in data and guild_id:
                await self.guild.broadcast(data)

    async def disconnect(self, close=True):
        socket, self.socket = self.socket, None
        if not socket:
            return
        users = list(self.users.values())
        self.users.clear()
        for user in users:
            if user.bot is self:
                user.bot = None
        await self.guild.remove_all_users()
        for user in users:
            if user.bot is None:
                await user.send({"op": "closeConnection"})
        if close:
            await socket.close(1000)


class BotPool:
    _bots = {}

    @classmethod
    async def create(cls, bot_id, socket, guild_id):
        previous = cls._bots.get(bot_id)
        bot = Bot(bot_id, socket, guild_id)
        cls._bots[bot_id] = bot
        try:
            if previous:
                await previous.disconnect()
            # A browser can finish OAuth before the Discord gateway is ready.
            for user in list(UserPool._users.values()):
                if user.allowed_guild["id"] == guild_id and monotonic() < min(user.expires_at, user.membership_expires_at):
                    await user.discover_bot()
            await bot.listen(socket)
        finally:
            if cls._bots.get(bot_id) is bot:
                del cls._bots[bot_id]
            await bot.disconnect(close=False)

    @classmethod
    def get(cls, bot_id):
        return cls._bots.get(bot_id)

    @classmethod
    async def broadcast(cls, payload):
        for bot in list(cls._bots.values()):
            await bot.send(payload)


class UserPool:
    _users = {}
    _sessions = {}

    @classmethod
    def add(cls, profile, **session_info):
        user = User(profile, **session_info)
        cls._users[user.id] = user
        cls._sessions[user.session_id] = user
        return user

    @classmethod
    def get(cls, *, user_id=None, session_id=None):
        if user_id is not None:
            return cls._users.get(user_id)
        return cls._sessions.get(session_id)

    @classmethod
    def remove(cls, user):
        if cls._users.get(user.id) is user:
            del cls._users[user.id]
        cls._sessions.pop(user.session_id, None)
        user.access_token = None

    @classmethod
    def expired(cls, now):
        return [user for user in cls._sessions.values() if now >= user.expires_at]


class Settings:
    def __init__(self, settings_file="settings.json"):
        try:
            with open(settings_file, encoding="utf-8") as file:
                settings = json.load(file)
        except FileNotFoundError:
            settings = {}

        self.host = os.getenv("HOST") or settings.get("host") or "0.0.0.0"
        self.port = os.getenv("PORT") or settings.get("port") or 5000
        self.password = os.getenv("PASSWORD") or settings.get("password")
        self.client_id = os.getenv("CLIENT_ID") or settings.get("client_id")
        self.client_secret_id = os.getenv("CLIENT_SECRET_ID") or settings.get("client_secret_id")
        self.secret_key = os.getenv("SECRET_KEY") or settings.get("secret_key")
        self.redirect_url = os.getenv("REDIRECT_URL") or settings.get("redirect_url")
        self.guild_id = os.getenv("VOCARD_GUILD_ID") or settings.get("guild_id")
        self.logging = settings.get("logging") or {}
