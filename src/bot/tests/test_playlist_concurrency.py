import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import test_history_storage
import test_spotify_import
from cogs.playlist import Playlists
from test_spotify_import import PLAYLIST, QUERY, TRACK_A, USER_ID
from voicelink import MongoDBHandler, Playlist
from voicelink.ipc.methods import process_methods

OWNER_ID = USER_ID + 1
ONLINE = {
    "type": "link", "name": "Spotify", "uri": QUERY, "spotifyId": "a" * 22,
    "syncedAt": 100, "tracks": [TRACK_A], "perms": {"read": []},
}
INVITE = {"sender": OWNER_ID, "referId": "200", "time": 100, "type": "invite"}
SENDER = {"_id": OWNER_ID, "playlist": {"200": {**PLAYLIST, "tracks": [TRACK_A]}}}


@unittest.skipUnless(test_history_storage.shutil.which("mongod"), "requires MongoDB")
class PlaylistConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(test_history_storage.HistoryStorageTests.setUpClass.__func__)
    asyncSetUp = test_history_storage.HistoryStorageTests.asyncSetUp
    setUp = test_spotify_import.SpotifyImportTests.setUp

    async def insert_user(self, inbox=None):
        await self.users.insert_one({
            "_id": USER_ID, "playlist": {"200": {**PLAYLIST, "tracks": []}}, "inbox": inbox or [],
        })

    async def insert_online_playlist(self):
        await self.users.update_one({"_id": USER_ID}, {"$set": {"playlist.201": ONLINE}})

    async def test_discord_create_cannot_replace_a_concurrently_allocated_id(self):
        await self.insert_user()

        async def load(*args, **kwargs):
            await self.insert_online_playlist()
            return Playlist(playlist_info={"name": "Tracks"}, tracks=[])

        ctx = SimpleNamespace(author=self.member)
        with (
            patch("cogs.playlist.voicelink.NodePool.get_node", return_value=SimpleNamespace(get_tracks=load)),
            patch("cogs.playlist.send_localized_message", new=AsyncMock()),
        ):
            await Playlists.create.callback(None, ctx, "Manual", "https://example.com/playlist")
        stored = await self.users.find_one({"_id": USER_ID})
        self.assertEqual(stored["playlist"]["201"], ONLINE)

    async def test_discord_file_import_cannot_replace_a_concurrently_allocated_id(self):
        await self.insert_user()

        async def read():
            await self.insert_online_playlist()
            return f"Saved\n{TRACK_A}".encode()

        with patch("cogs.playlist.send_localized_message", new=AsyncMock()):
            await Playlists._import.callback(None, SimpleNamespace(author=self.member), "Manual", SimpleNamespace(read=read))
        stored = await self.users.find_one({"_id": USER_ID})
        self.assertEqual(stored["playlist"]["201"], ONLINE)

    async def test_discord_inbox_conflict_keeps_invitation_and_spotify_link(self):
        await self.insert_user([INVITE])
        await self.users.insert_one(SENDER)

        class View:
            def __init__(self, member, inbox):
                self.inbox = inbox
                self.new_playlist = []

            def build_embed(self):
                return None

            async def wait(view):
                await self.insert_online_playlist()
                view.new_playlist = [view.inbox.pop()]

        with (
            patch("cogs.playlist.InboxView", View),
            patch("cogs.playlist.dispatch_message", new=AsyncMock()),
            patch("cogs.playlist.send_localized_message", new=AsyncMock()),
        ):
            await Playlists.inbox.callback(None, SimpleNamespace(author=self.member))
        stored = await self.users.find_one({"_id": USER_ID})
        self.assertEqual(stored["playlist"]["201"], ONLINE)
        self.assertEqual(stored["inbox"], [INVITE])
        self.assertEqual((await self.users.find_one({"_id": OWNER_ID}))["playlist"]["200"]["perms"]["read"], [])

    async def test_panel_inbox_conflict_keeps_invitation_and_spotify_link(self):
        await self.insert_user([INVITE])
        await self.users.insert_one(SENDER)
        get_user = MongoDBHandler.get_user

        async def read(user_id, **kwargs):
            if user_id == OWNER_ID:
                await self.insert_online_playlist()
            return await get_user(user_id, **kwargs)

        with patch.object(MongoDBHandler, "get_user", side_effect=read):
            await self.accept_from_panel()
        stored = await self.users.find_one({"_id": USER_ID})
        self.assertEqual(stored["playlist"]["201"], ONLINE)
        self.assertEqual(stored["inbox"], [INVITE])
        self.assertEqual((await self.users.find_one({"_id": OWNER_ID}))["playlist"]["200"]["perms"]["read"], [])

    async def test_panel_inbox_success_saves_shared_playlist_and_preserves_permission(self):
        await self.insert_user([INVITE])
        await self.users.insert_one(SENDER)

        reply = await self.accept_from_panel()
        self.assertEqual((reply["op"], reply["status"], reply["data"]["tracks"]), ("updatePlaylist", "updateInbox", [TRACK_A]))
        stored = await self.users.find_one({"_id": USER_ID})
        self.assertEqual(stored["playlist"]["201"]["user"], OWNER_ID)
        self.assertEqual(stored["inbox"], [])
        self.assertEqual((await self.users.find_one({"_id": OWNER_ID}))["playlist"]["200"]["perms"]["read"], [USER_ID])

    async def accept_from_panel(self):
        await process_methods(self.ipc, self.bot, {
            "op": "updatePlaylist", "type": "updateInbox", "userId": str(USER_ID),
            "accept": True, "referId": f"{OWNER_ID}-200",
        })
        return self.ipc.send.await_args.args[0]
