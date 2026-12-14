import asyncio
import json
import os
import re
import secrets
from threading import Lock
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import urlencode, urlsplit

from babel import Locale
from dotenv import load_dotenv
from hypercorn import Config
from hypercorn.asyncio import serve
from quart import Quart, Response, jsonify, redirect, render_template, request, session, url_for, websocket
from quart_babel import Babel, gettext as _

from audio_live import read_samples
from audio_report import JVM_DIR as JVM_REPORT_DIR, REPORT_DIR as AUDIO_REPORT_DIR, VERSION, read_pauses, read_report
from objects import BotPool, Settings, User, UserPool, is_snowflake
from utils import (
    DEFAULT_LANGUAGE, DISCORD_API_BASE_URL, LANGUAGE_COOKIE, LANGUAGES, LOGGER, ROOT_DIR,
    check_version, compile_scss, get_locale, get_messages, preferred_language, process_js_files, requests_api, setup_logging,
)

OAUTH_STATE_TTL = 600
MAX_PENDING_LOGINS = 2048
SESSION_TTL = 3600
MEMBERSHIP_TTL = 300
AUDIO_REPORT_TTL = 5
AUDIO_REPORT_TIMEOUT = 3
LIVE_BATCH_TTL = 1
LIVE_ACCESS_SECONDS = 30
# View Channel, Send Messages, Embed Links, Read Message History, Connect, Speak.
BOT_PERMISSIONS = (1 << 10) | (1 << 11) | (1 << 14) | (1 << 16) | (1 << 20) | (1 << 21)

load_dotenv()
SETTINGS = Settings()
pending_logins: dict[str, float] = {}
_pause_warning_lock = Lock()
_pause_warning = None

app = Quart(__name__)
app.jinja_env.globals["asset_version"] = os.getenv("VOCARD_RELEASE") or "dev"
app.config.update(
    SECRET_KEY=SETTINGS.secret_key,
    SESSION_COOKIE_NAME="__Host-vocard_session",
    SESSION_COOKIE_PATH="/",
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_REFRESH_EACH_REQUEST=False,
    PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_TTL),
)
Babel(app, default_locale=DEFAULT_LANGUAGE, locale_selector=get_locale)


def error_response(code: str, message: str, status: int):
    reference = secrets.token_hex(8)
    LOGGER.warning("dashboard %s reference=%s", code, reference)
    return (
        f"{message}\n\n{_('Error code')}: {code}\n{_('Reference')}: {reference}\n",
        status,
        {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"},
    )


def matching_nonce(actual, expected):
    return isinstance(actual, str) and actual.isascii() and isinstance(expected, str) and secrets.compare_digest(actual, expected)


def public_origin():
    url = urlsplit(SETTINGS.redirect_url or "")
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.path != "/callback" or url.query or url.fragment):
        raise ValueError("REDIRECT_URL must be the public HTTPS address ending in /callback")
    host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    port = f":{url.port}" if url.port not in (443, None) else ""
    return f"https://{host}{port}"


@app.before_serving
async def setup():
    if not all((SETTINGS.client_id, SETTINGS.client_secret_id, SETTINGS.secret_key, SETTINGS.password)):
        raise ValueError("CLIENT_ID, CLIENT_SECRET_ID, SECRET_KEY and PASSWORD are required")
    if not is_snowflake(SETTINGS.guild_id):
        raise ValueError("VOCARD_GUILD_ID must contain the configured Discord server ID")
    public_origin()

    lang_codes = sorted(lang for lang in os.listdir(os.path.join(ROOT_DIR, "translations"))
                        if os.path.isdir(os.path.join(ROOT_DIR, "translations", lang)) and not lang.startswith("."))
    for lang in lang_codes:
        LANGUAGES[lang] = {"name": Locale.parse(lang).get_display_name(lang).capitalize()}

    process_js_files()
    compile_scss()


@app.after_request
async def response_headers(response):
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    if request.endpoint in {"home", "login", "callback", "logout", "set_language", "audio_diagnostics"}:
        response.headers["Cache-Control"] = "no-store"
    return response


async def discord_guild(access_token: str):
    guilds = await requests_api(
        f"{DISCORD_API_BASE_URL}/users/@me/guilds",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if not isinstance(guilds, list):
        return None, False
    guild = next((guild for guild in guilds if isinstance(guild, dict)
                  and guild.get("id") == SETTINGS.guild_id), None)
    return guild, True


class GuildAccessUnavailable(Exception):
    pass


async def has_access(user: User, *, refresh: bool = False) -> bool:
    async with user.access_lock:
        now = monotonic()
        if UserPool.get(session_id=user.session_id) is not user or now >= user.expires_at:
            UserPool.remove(user)
            return False
        if not refresh and now < user.membership_expires_at:
            return True

        guild, confirmed = await discord_guild(user.access_token)
        if refresh and not confirmed:
            raise GuildAccessUnavailable
        if guild is None or UserPool.get(session_id=user.session_id) is not user or monotonic() >= user.expires_at:
            UserPool.remove(user)
            return False
        user.allowed_guild = guild
        user.membership_expires_at = now + MEMBERSHIP_TTL
        return True


def _pause_rows(version, *, tail_bytes=None):
    global _pause_warning
    runtime_version = app.jinja_env.globals["asset_version"]
    if runtime_version != "dev" and VERSION.fullmatch(runtime_version):
        version = runtime_version
    try:
        return [json.loads(line) for line in read_pauses(JVM_REPORT_DIR, version=version, tail_bytes=tail_bytes)]
    except OSError as error:
        # JVM logging is optional. Report one incident per minute without
        # withholding unrelated bot measurements or falling back to raw logs.
        with _pause_warning_lock:
            now = monotonic()
            if _pause_warning is None or now >= _pause_warning[0]:
                code = "AUDIO_JVM_REPORT_UNAVAILABLE"
                problem = _audio_problem(code, 503, "read_pauses", type(error).__name__)
                _pause_warning = now + 60, {
                    "event": code, "id": problem["reference"], "component": "jvm", "stage": "read_pauses",
                    "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    "version": app.jinja_env.globals["asset_version"],
                }
            return [_pause_warning[1]]


def _read_audio_snapshot():
    recent = []
    events = [json.loads(line) for line in read_report(AUDIO_REPORT_DIR)]
    version = next((row["version"] for row in reversed(events) if "version" in row), None)
    events.extend(_pause_rows(version))
    events.extend(read_samples(AUDIO_REPORT_DIR))
    events.sort(key=lambda row: row["time"])

    generated = datetime.now(timezone.utc)
    cutoff = generated - timedelta(hours=1)
    lines = []
    for row in events:
        try:
            when = datetime.fromisoformat(row["time"])
        except ValueError:
            continue
        if cutoff <= when <= generated:
            recent.append(row)
        lines.append(json.dumps(row, separators=(",", ":")) + "\n")
    overview = json.dumps({"events": recent, "generated_at": generated.isoformat()}, separators=(",", ":"))
    return overview, "".join(lines)


class _AudioRead:
    """Share one scan across authorized requests and release it even when the last tab closes."""

    def __init__(self):
        self.task = None
        self.expires = 0

    def _release(self, task):
        if self.task is task:
            self.task = None

    def _finished(self, task):
        if task.cancelled() or task.exception() is not None:
            self._release(task)
        elif self.task is task:
            asyncio.get_running_loop().call_later(max(0, self.expires - monotonic()), self._release, task)

    async def get(self, read, ttl):
        now = monotonic()
        task = self.task
        if task is None or (task.done() and
                            (task.cancelled() or task.exception() is not None or now >= self.expires)):
            self.expires = now + ttl
            task = self.task = asyncio.create_task(asyncio.to_thread(read))
            task.add_done_callback(self._finished)
        async with asyncio.timeout(AUDIO_REPORT_TIMEOUT):
            return await asyncio.shield(task)


_audio_report = _AudioRead()
_live_read = _AudioRead()


async def _audio_snapshot():
    return await _audio_report.get(_read_audio_snapshot, AUDIO_REPORT_TTL)


def _audio_problem(code, status, stage, cause):
    reference = secrets.token_hex(16)
    # Expected access denials can be triggered without a session.
    if status >= 500:
        LOGGER.warning("dashboard %s reference=%s version=%s component=audio_report stage=%s cause=%s",
                       code, reference, app.jinja_env.globals["asset_version"], stage, cause)
    return {"code": code, "reference": reference}


def _audio_error(code, status, stage, cause):
    return jsonify(_audio_problem(code, status, stage, cause)), status


def _live_batch():
    # Bound per-second work independently of the size of the hourly report.
    rows = [json.loads(line) for line in read_report(AUDIO_REPORT_DIR, tail_bytes=16384)]
    version = next((row["version"] for row in reversed(rows) if "version" in row), None)
    rows.extend(_pause_rows(version, tail_bytes=16384))
    rows.extend(read_samples(AUDIO_REPORT_DIR, seconds=15))
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=15)
    return now, [row for row in rows if cutoff <= datetime.fromisoformat(row["time"]) <= now]


async def _shared_live_batch():
    return await _live_read.get(_live_batch, LIVE_BATCH_TTL)


def _problem_event(code, status, stage, cause):
    problem = _audio_problem(code, status, stage, cause)
    return f"event: problem\ndata: {json.dumps(dict(status=status, **problem))}\n\n".encode()


async def _audio_stream(user):
    # The first short replay overlaps the cached snapshot. Later ticks send deltas.
    checked = monotonic()
    previous = set()
    while True:
        started = monotonic()
        if started - checked >= LIVE_ACCESS_SECONDS:
            try:
                async with asyncio.timeout(10):
                    allowed = await has_access(user, refresh=True)
            except (GuildAccessUnavailable, TimeoutError) as error:
                yield _problem_event("AUDIO_REPORT_ACCESS_UNAVAILABLE", 503, "access", type(error).__name__)
                return
            if not allowed or not user.can_manage_guild:
                yield _problem_event("AUDIO_REPORT_ACCESS_DENIED", 403, "access", "insufficient_permissions")
                return
            checked = monotonic()
        try:
            generated, rows = await _shared_live_batch()
        except (OSError, ValueError, RecursionError) as error:
            yield _problem_event("AUDIO_REPORT_READ_FAILED", 503, "read", type(error).__name__)
            return
        if UserPool.get(session_id=user.session_id) is not user or monotonic() >= user.expires_at:
            yield _problem_event("AUDIO_REPORT_SIGN_IN_REQUIRED", 401, "access", "session_changed")
            return
        if not user.can_manage_guild:
            yield _problem_event("AUDIO_REPORT_ACCESS_DENIED", 403, "access", "insufficient_permissions")
            return
        current = {json.dumps(row, sort_keys=True): row for row in rows}
        fresh = [row for key, row in current.items() if key not in previous]
        previous = set(current)
        payload = {"events": sorted(fresh, key=lambda row: row["time"]), "generated_at": generated.isoformat()}
        yield f"data: {json.dumps(payload, separators=(',', ':'))}\n\n".encode()
        await asyncio.sleep(max(0.1, 1 - (monotonic() - started)))


@app.route("/api/audio-report", methods=["GET"])
@app.route("/api/audio-report/live", methods=["GET"])
@app.route("/api/audio-report/download", methods=["GET"], defaults={"download": True})
async def audio_diagnostics(download=False):
    user = UserPool.get(session_id=session.get("session_id"))
    if user is None:
        return _audio_error("AUDIO_REPORT_SIGN_IN_REQUIRED", 401, "access", "no_session")
    try:
        async with asyncio.timeout(10):
            allowed = await has_access(user, refresh=True)
    except (GuildAccessUnavailable, TimeoutError) as error:
        return _audio_error("AUDIO_REPORT_ACCESS_UNAVAILABLE", 503, "access", type(error).__name__)
    if not allowed or not user.can_manage_guild:
        return _audio_error("AUDIO_REPORT_ACCESS_DENIED", 403, "access", "insufficient_permissions")

    if request.path.endswith("/live"):
        response = Response(_audio_stream(user), content_type="text/event-stream; charset=utf-8",
                            headers={"X-Accel-Buffering": "no"})
        response.timeout = None
        return response

    try:
        overview, attachment = await _audio_snapshot()
    except (OSError, ValueError, RecursionError) as error:
        return _audio_error("AUDIO_REPORT_READ_FAILED", 503, "read", type(error).__name__)

    # A logout or another access check can finish while the snapshot is being read.
    if (UserPool.get(session_id=user.session_id) is not user or monotonic() >= user.expires_at
            or not user.can_manage_guild):
        return _audio_error("AUDIO_REPORT_ACCESS_DENIED", 403, "access", "session_changed")

    if download:
        response = Response(attachment, content_type="application/x-ndjson; charset=utf-8")
        response.headers["Content-Disposition"] = 'attachment; filename="vocard-audio-report.jsonl"'
        return response
    return Response(overview, content_type="application/json")


@app.route("/health", methods=["GET"])
async def health():
    return jsonify({"status": "ok"}), 200


@app.route("/internal/ready", methods=["GET"])
async def ipc_ready():
    if BotPool.get(str(SETTINGS.client_id)) is None:
        return jsonify({"status": "waiting_for_bot"}), 503
    return jsonify({"status": "ready"}), 200


@app.route("/", methods=["GET"])
async def home():
    user = UserPool.get(session_id=session.get("session_id"))
    if user is None or not await has_access(user):
        return redirect(url_for("login"))
    nonce = secrets.token_urlsafe(24)
    install_url = None
    if user.can_manage_guild:
        params = urlencode({
            "client_id": SETTINGS.client_id, "scope": "bot applications.commands",
            "integration_type": 0, "permissions": BOT_PERMISSIONS,
            "guild_id": SETTINGS.guild_id, "disable_guild_select": "true",
        })
        install_url = f"https://discord.com/oauth2/authorize?{params}"
    reference = request.headers.get("X-Request-ID", "")
    if not re.fullmatch(r"[a-f0-9]{32}", reference):
        reference = secrets.token_hex(16)
    user.startup_reference = reference
    body = await render_template("index.html", user=user, languages=LANGUAGES, language=get_locale(),
                                 csp_nonce=nonce, install_url=install_url, dashboard_reference=reference)
    response = Response(body, content_type="text/html; charset=utf-8")
    response.headers["Content-Security-Policy"] = (
        f"script-src 'nonce-{nonce}' 'strict-dynamic'; object-src 'none'; "
        "base-uri 'none'; frame-ancestors 'none'; script-src-attr 'none'; form-action 'self'"
    )
    return response


@app.route("/startup-error", methods=["POST"])
async def startup_error():
    # Accept only our own page reference, once, without client-provided log text.
    user = UserPool.get(session_id=session.get("session_id"))
    reference = request.headers.get("X-Vocard-Reference")
    if (user is None or monotonic() >= min(user.expires_at, user.membership_expires_at)
            or request.headers.getlist("Origin") != [public_origin()]
            or not matching_nonce(reference, user.startup_reference)):
        return "", 403
    user.startup_reference = None
    LOGGER.warning("dashboard DASHBOARD_START_FAILED reference=%s version=%s stage=browser_ready timeout=15",
                   reference, app.jinja_env.globals["asset_version"])
    return "", 204


@app.route("/login", methods=["GET"])
async def login():
    now = monotonic()
    for key, expires_at in list(pending_logins.items()):
        if expires_at <= now:
            del pending_logins[key]
    pending_logins.pop(session.get("oauth_state"), None)
    if len(pending_logins) >= MAX_PENDING_LOGINS:
        return error_response("OAUTH_LOGIN_BUSY", _("Sign-in is busy. Please try again later."), 503)

    state = secrets.token_urlsafe(32)
    pending_logins[state] = now + OAUTH_STATE_TTL
    session["oauth_state"] = state
    # Discord can reuse the existing grant. Explicit logout always requires consent.
    interactive = session.get("interactive_login", False)
    params = {
        "client_id": SETTINGS.client_id,
        "response_type": "code",
        "redirect_uri": SETTINGS.redirect_url,
        "scope": "identify guilds",
        "prompt": "consent" if interactive else "none",
        "state": state,
    }
    return redirect(f"https://discord.com/oauth2/authorize?{urlencode(params)}")


@app.route("/callback")
async def callback():
    state = request.args.get("state")
    expected = session.get("oauth_state")
    if not matching_nonce(state, expected) or pending_logins.pop(expected, 0) <= monotonic():
        return error_response("OAUTH_CALLBACK_STATE_INVALID", _("Sign-in has expired. Start again at /login."), 400)
    session.pop("oauth_state", None)

    if (request.args.get("error") in {"consent_required", "login_required", "interaction_required"}
            and not session.get("interactive_login")
            and request.args.get("iss", "https://discord.com") == "https://discord.com"):
        session["interactive_login"] = True
        return redirect(url_for("login"))

    code = request.args.get("code")
    if not code or request.args.get("error") or request.args.get("iss", "https://discord.com") != "https://discord.com":
        return error_response("OAUTH_CALLBACK_INCOMPLETE", _("Sign-in was not completed. Start again at /login."), 400)

    token_data = await requests_api(f"{DISCORD_API_BASE_URL}/oauth2/token", "POST", data={
        "client_id": SETTINGS.client_id,
        "client_secret": SETTINGS.client_secret_id,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": SETTINGS.redirect_url,
    })
    if not isinstance(token_data, dict):
        return error_response("OAUTH_TOKEN_UNAVAILABLE", _("Discord sign-in failed. Start again at /login."), 502)
    access_token = token_data.get("access_token")
    expires_in = token_data.get("expires_in")
    if not (isinstance(access_token, str) and access_token and type(expires_in) is int and expires_in > 0):
        return error_response("OAUTH_TOKEN_INVALID", _("Discord sign-in failed. Start again at /login."), 502)

    issued_at = monotonic()
    guild, guilds_available = await discord_guild(access_token)
    if not guilds_available:
        return error_response("OAUTH_GUILD_CHECK_UNAVAILABLE", _("Could not check your Discord server. Try /login later."), 502)
    if guild is None:
        return error_response("OAUTH_GUILD_MEMBERSHIP_REQUIRED", _("Sign in as a member of the configured Discord server."), 403)

    profile = await requests_api(f"{DISCORD_API_BASE_URL}/users/@me", headers={"Authorization": f"Bearer {access_token}"})
    if not isinstance(profile, dict) or not is_snowflake(profile.get("id")):
        return error_response("OAUTH_PROFILE_UNAVAILABLE", _("Could not read your Discord profile. Try /login later."), 502)

    previous_users = {
        UserPool.get(session_id=session.get("session_id")),
        UserPool.get(user_id=profile["id"]),
    } - {None}
    for previous in previous_users:
        UserPool.remove(previous)
    user = UserPool.add(
        profile, access_token=access_token, allowed_guild=guild,
        expires_at=issued_at + min(expires_in, SESSION_TTL),
        membership_expires_at=issued_at + MEMBERSHIP_TTL,
    )
    session.clear()
    session.permanent = True
    session["session_id"] = user.session_id
    for previous in previous_users:
        await previous.disconnect()
    for expired in UserPool.expired(issued_at):
        UserPool.remove(expired)
        await expired.disconnect()

    return redirect(url_for("home"))


@app.route("/logout", methods=["POST"])
async def logout():
    user = UserPool.get(session_id=session.get("session_id"))
    if user:
        form = await request.form
        if not matching_nonce(form.get("csrf_token"), user.logout_token):
            return error_response("OAUTH_LOGOUT_STATE_INVALID", _("Could not sign out. Reload the panel and try again."), 403)
        UserPool.remove(user)
        await user.disconnect()
    session.clear()
    session["interactive_login"] = True
    return redirect(url_for("home"))


@app.route("/language/<language>")
async def set_language(language):
    response = redirect(url_for("home"))
    if language in LANGUAGES:
        response.set_cookie(LANGUAGE_COOKIE, language, max_age=timedelta(days=365),
                            secure=True, httponly=True, samesite="Lax")
    return response


@app.errorhandler(404)
async def not_found(error):
    return redirect(url_for("home"))


@app.websocket("/ws_bot")
async def ws_bot():
    headers = websocket.headers
    password = headers.get("Authorization")
    bot_id = headers.get("User-Id")
    if (headers.getlist("Origin") or not SETTINGS.password or not matching_nonce(password, SETTINGS.password)
            or not is_snowflake(bot_id) or not check_version(headers.get("Client-Version"))):
        return "IPC connection refused", 403
    await websocket.accept()
    await BotPool.create(bot_id, websocket._get_current_object(), SETTINGS.guild_id)


@app.websocket("/ws_user")
async def ws_user():
    user = UserPool.get(session_id=session.get("session_id"))
    if websocket.headers.getlist("Origin") != [public_origin()] or user is None or not await has_access(user):
        return get_messages(preferred_language(websocket.cookies)).gettext("Dashboard session required"), 403
    await websocket.accept()
    await user.connect(websocket._get_current_object(), has_access, preferred_language(websocket.cookies))


if __name__ == "__main__":
    setup_logging(SETTINGS.logging)
    config = Config()
    config.bind = [f"{SETTINGS.host}:{SETTINGS.port}"]
    config.websocket_max_message_size = 4 * 1024 * 1024
    asyncio.run(serve(app, config))
