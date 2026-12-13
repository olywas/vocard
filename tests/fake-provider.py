"""Zastępuje tylko zewnętrzne odpowiedzi Discorda w odizolowanym teście."""
import original as main

assert main.SETTINGS.redirect_url == 'https://radio.example.org/callback'

USERS = {
    "test-only": ("fixture-oauth-only", "323456789012345678"),
    "test-other": ("fixture-oauth-other", "423456789012345678"),
    "test-manager": ("fixture-oauth-manager", "523456789012345678"),
}


async def fixture(url, method="GET", data=None, headers=None):
    if url.endswith("/oauth2/token") and method == "POST":
        assert data["redirect_uri"] == main.SETTINGS.redirect_url
        return {"access_token": USERS[data["code"]][0], "expires_in": 3600}
    user_id = next(uid for token, uid in USERS.values() if headers == {"Authorization": "Bearer " + token})
    if url.endswith("/users/@me"):
        return {"id": user_id, "global_name": "Test Listener",
                "username": "listener", "avatar": None}
    if url.endswith("/users/@me/guilds"):
        permissions = "32" if user_id == USERS["test-manager"][1] else "0"
        return [{"id": main.SETTINGS.guild_id, "permissions": permissions, "name": "Test",
                 "owner": False, "icon": None, "banner": None}]
    raise AssertionError("Unexpected call")

main.requests_api=fixture
config=main.Config()
config.bind=["127.0.0.1:8000"]
main.asyncio.run(main.serve(main.app,config))
