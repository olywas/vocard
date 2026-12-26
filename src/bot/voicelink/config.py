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

import asyncio
import os
from update import __version__

from pathlib import Path
from dotenv import load_dotenv
from typing import (
    Dict,
    List,
    Any,
    Union,
    Optional
)

from .enums import SearchType
from .radio_catalogue import IMPORT_FILE, custom_station_id, radio_url_key, read_import

load_dotenv()

class Config:
    _instance: Optional['Config'] = None
    WORKING_DIR: Path = Path(__file__).resolve().parent.parent
    LAST_SESSION_FILE_DIR: str = WORKING_DIR / "last-session.json"

    def __new__(cls, settings: Dict[str, Any] = None) -> 'Config':
        """
        Singleton pattern to ensure only one instance of Config exists.
        If settings are provided, creates a new instance that replaces the old one.

        Args:
            settings (Dict[str, Any], optional): A dictionary containing configuration settings. Defaults to None.
                                               If provided, creates a new instance that replaces the old one.
        """
        if settings is not None:
            instance = super(Config, cls).__new__(cls)
            instance.__init__(settings)
            cls._instance = instance
            return instance

        if cls._instance is None:
            cls._instance = super(Config, cls).__new__(cls)

        return cls._instance

    def __init__(self, settings: Dict[str, Any] = None) -> None:
        """
        Initialize configuration settings.

        Args:
            settings (Dict[str, Any], optional): A dictionary containing configuration settings.
                                               If None, uses empty dict with default values.
        """
        if hasattr(self, 'initialized'):
            return

        settings = settings or {}

        guild_id = os.getenv("VOCARD_GUILD_ID", "").strip()
        if not (guild_id.isascii() and guild_id.isdecimal() and len(guild_id) <= 20 and 0 < int(guild_id) < 1 << 64):
            raise ValueError("BOT_CONFIG_INVALID_GUILD: set VOCARD_GUILD_ID to the Discord server ID.")
        self.guild_id = int(guild_id)
        self.base_radio_urls = frozenset(
            url.strip() for url in os.getenv("VOCARD_RADIO_URLS", "").split(",") if url.strip()
        )
        self.radio_import_enabled = os.getenv("VOCARD_RADIO_DEFAULTS") == "1"
        self.radio_import_path = IMPORT_FILE
        self.radio_import_lock = asyncio.Lock()
        self.replace_radio_import(*read_import(self.radio_import_path))

        self.token: str = settings.get("token") or os.getenv("TOKEN")
        self.client_id: int = int(settings.get("client_id", 0)) or int(os.getenv("CLIENT_ID"))
        self.genius_token: str = settings.get("genius_token") or os.getenv("GENIUS_TOKEN")
        self.mongodb_url: str = settings.get("mongodb_url") or os.getenv("MONGODB_URL")
        self.mongodb_name: str = settings.get("mongodb_name") or os.getenv("MONGODB_NAME")

        self.invite_link: str = "https://discord.gg/wRCgB7vBQv"
        self.nodes: Dict[str, Dict[str, Union[str, int, bool]]] = settings.get("nodes", {})
        self.max_queue: int = settings.get("default_max_queue", 1000)
        self.search_platform: SearchType = SearchType.from_platform(settings.get("default_search_platform", "youtube")) or SearchType.YOUTUBE
        self.bot_prefix: str = settings.get("prefix", "")
        self.activity: List[Dict[str, str]] = settings.get("activity", [{"listen": "/help"}])
        self.logging: Dict[Union[str, Dict[str, Union[str, bool]]]] = settings.get("logging", {})
        self.embed_color: str = int(settings.get("embed_color", "0xb3b3b3"), 16)
        self.bot_access_user: List[int] = settings.get("bot_access_user", [])
        self.sources_settings: Dict[Dict[str, str]] = settings.get("sources_settings", {})
        self.cooldowns_settings: Dict[str, List[int]] = settings.get("cooldowns", {})
        self.aliases_settings: Dict[str, List[str]] = settings.get("aliases", {})
        self.controller: Dict[str, Dict[str, Any]] = settings.get("default_controller", {})
        self.voice_status_template: str = settings.get("default_voice_status_template", "")
        self.lyrics_platform: str = settings.get("lyrics_platform", "A_ZLyrics").lower()
        self.ipc_client: Dict[str, Union[str, bool, int]] = settings.get("ipc_client", {})
        self.playlist_settings: Dict[str, Union[str, int]] = settings.get("playlist_settings", {})
        self.timer_settings: Dict[str, int] = settings.get("timer_settings", {})
        self.version: str = __version__

        if (audio_password := os.getenv("VOCARD_AUDIO")) and "DEFAULT" in self.nodes:
            self.nodes = {**self.nodes, "DEFAULT": {**self.nodes["DEFAULT"], "password": audio_password}}
        if ipc_password := os.getenv("VOCARD_IPC"):
            self.ipc_client = {**self.ipc_client, "password": ipc_password}
        if ipc_host := os.getenv("VOCARD_IPC_HOST", "").strip():
            self.ipc_client = {**self.ipc_client, "host": ipc_host}
        if ipc_port := os.getenv("VOCARD_IPC_PORT", "").strip():
            if not (ipc_port.isascii() and ipc_port.isdecimal() and len(ipc_port) <= 5 and 0 < int(ipc_port) <= 65535):
                raise ValueError("BOT_CONFIG_INVALID_IPC_PORT: set VOCARD_IPC_PORT to a port from 1 to 65535.")
            self.ipc_client = {**self.ipc_client, "port": int(ipc_port)}

        self.initialized = True

    def replace_radio_import(self, stations, revision):
        managed = {}
        if self.radio_import_enabled:
            known = {radio_url_key(url) for url in self.base_radio_urls}
            managed = {custom_station_id(key): row["url"] for key, row in stations.items() if key not in known}
        self.named_radio_stations = stations
        self.radio_import_revision = revision
        self.managed_radio_urls = frozenset(managed.values())
        self.radio_routes = managed
        self.radio_urls = self.base_radio_urls | self.managed_radio_urls

    @classmethod
    def get_source_config(cls, source: str, type: str) -> Union[str, None]:
        """
        Get source configuration for a specific source and type.

        Args:
            source (str): The source identifier (e.g., 'youtube', 'spotify').
                            Case-insensitive and spaces are removed.
            type (str): The type of configuration to retrieve (e.g., 'emoji', 'color').

        Returns:
            Union[str, None]: The configuration value for the specified source and type.
                            Returns None if either the source or type doesn't exist.

        Example:
            >>> Config().get_source("youtube", "emoji")
            "🎵"
        """
        if not isinstance(source, str) or not isinstance(type, str):
            return None

        normalized_source: str = source.lower().strip().replace(" ", "")
        source_settings: dict[str, str] = cls._instance.sources_settings.get(
            normalized_source,
            cls._instance.sources_settings.get("others", {})
        )

        return source_settings.get(type)

    @classmethod
    def get_playlist_config(cls) -> tuple[int, int, str]:
        config = cls._instance.playlist_settings
        return config.get("max_playlists", 5), config.get("max_tracks_per_playlist", 500), config.get("default_playlist_name", "Favourite")
