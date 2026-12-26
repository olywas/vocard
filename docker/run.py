"""Container startup, process supervision and local readiness for Vocard."""

import errno
import fcntl
import http.client
import json
import os
import re
import secrets
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


CONFIG = Path("/config")
LOOPBACK = "127.0.0.1"
COMMON_SETTINGS = ("VOCARD_DOMAIN", "VOCARD_CLIENT_ID", "VOCARD_GUILD_ID")
ROLE_SECRETS = {
    "all": ("VOCARD_TOKEN", "VOCARD_CLIENT_SECRET"),
    "audio": ("VOCARD_TOKEN",),
    "audio-compact": ("VOCARD_TOKEN",),
    "web": ("VOCARD_CLIENT_SECRET",),
    "web-compact": ("VOCARD_CLIENT_SECRET",),
}
AUDIO_ROLES = ("audio", "audio-compact")
WEB_ROLES = ("web", "web-compact")
RELEASE = "1.5.0"
PRIVATE_MODES = (0o600, 0o700)
SPOTIFY = ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET")
RADIO = "VOCARD_RADIO_URLS"
RADIO_DEFAULTS = "VOCARD_RADIO_DEFAULTS"
STATIONS_FILE = Path(__file__).resolve().parents[1] / "bot" / "voicelink" / "stations.json"
if not STATIONS_FILE.is_file():  # Source checkout
    STATIONS_FILE = Path(__file__).resolve().parents[1] / "src" / "bot" / "voicelink" / "stations.json"
DEFAULT_RADIO = ",".join(station["url"] for station in json.loads(STATIONS_FILE.read_text("utf-8")))
SECRET_NAMES = ("mongo_admin", "mongo_app", "audio", "ipc", "session")
WEB_SECRET_NAMES = ("ipc", "session")
WEB_LINK = Path("/run/vocard-link/web.json")
WEB_LINK_POLL_SECONDS = 2
WEB_LINK_WAIT_SECONDS = 120
NGINX_IPC_TEMPLATE = Path("/etc/nginx/vocard-ipc/nginx-ipc.conf")
NGINX_IPC_INCLUDE = Path("/tmp/vocard-nginx/nginx-ipc.conf")
CIPHER_PATH = "/tmp/yt-server"
LAVALINK_PAUSE_LOG = Path("/tmp/vocard-jvm/pauses.log")
SHUTDOWN_GRACE_SECONDS = 30


class RuntimeFailure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class StopRequested(Exception):
    pass


def report_failure(error):
    incident = secrets.token_hex(6)
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if isinstance(error, RuntimeFailure):
        code, detail = error.code, str(error)
    else:
        code, detail = "RUNTIME_UNEXPECTED", f"Unexpected {type(error).__name__}. Check the image and configuration."
    print(f"{timestamp} vocard runtime {code} reference={incident} release={RELEASE} {detail}", file=sys.stderr, flush=True)


def runtime_role(environ):
    role = (environ.get("VOCARD_ROLE") or "all").strip()
    if role not in ROLE_SECRETS:
        raise RuntimeFailure("RUNTIME_ROLE_INVALID", f"Set VOCARD_ROLE to one of: {', '.join(ROLE_SECRETS)}.")
    return role


def read_config_settings(config):
    from dotenv import dotenv_values

    try:
        with (config / "vocard.env").open(encoding="utf-8-sig") as stream:
            return dotenv_values(stream=stream, interpolate=False)
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError) as error:
        raise RuntimeFailure("RUNTIME_CONFIG_READ", "Check access and encoding of /config/vocard.env.") from error


def load_settings(config, environ):
    role = runtime_role(environ)
    web = role in WEB_ROLES
    required = COMMON_SETTINGS + ROLE_SECRETS[role]
    optional = () if web else (*SPOTIFY, RADIO)
    file_values = {} if web else read_config_settings(config)

    values = {"VOCARD_ROLE": role}
    for key in (*required, *optional):
        value = environ.get(key) or ""
        if not value.strip():
            value = file_values.get(key) or ""
        values[key] = value if value.strip() else ""

    if missing := [key for key in required if not values[key]]:
        location = "in the app" if web else "in the app or /config/vocard.env"
        raise RuntimeFailure("RUNTIME_CONFIG_REQUIRED", f"Set {', '.join(missing)} {location}.")
    if bool(values.get(SPOTIFY[0])) != bool(values.get(SPOTIFY[1])):
        raise RuntimeFailure("RUNTIME_CONFIG_SPOTIFY_PAIR", "Set both Spotify fields or leave both empty.")

    invalid = []
    domain = values["VOCARD_DOMAIN"]
    host, _, port = domain.partition(":")
    dns_label = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    if (len(host) > 253 or not all(re.fullmatch(dns_label, label) for label in host.split("."))
            or (":" in domain and not (re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535))):
        invalid.append("VOCARD_DOMAIN")
    for key in ("VOCARD_CLIENT_ID", "VOCARD_GUILD_ID"):
        value = values[key]
        if not re.fullmatch(r"[1-9][0-9]{16,19}", value) or int(value) >= 2**64:
            invalid.append(key)
    for key in (*ROLE_SECRETS[role], *SPOTIFY):
        value = values.get(key, "")
        if len(value) > 4096 or any(not 33 <= ord(char) <= 126 for char in value):
            invalid.append(key)
    if not web:
        values[RADIO_DEFAULTS] = "0" if values[RADIO] else "1"
        radio_urls = [url.strip() for url in (values[RADIO] or DEFAULT_RADIO).split(",")]
        if not all(valid_radio_url(url) for url in radio_urls):
            invalid.append(RADIO)
        values[RADIO] = ",".join(radio_urls)
    if invalid:
        raise RuntimeFailure("RUNTIME_CONFIG_INVALID", f"Check the documented format of {', '.join(invalid)}.")
    return values


def valid_radio_url(value):
    try:
        url = urlsplit(value)
        return (url.scheme in ("http", "https") and bool(url.hostname) and url.username is None
                and url.password is None and not url.fragment and (url.port is None or url.port > 0)
                and not any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value))
    except ValueError:
        return False


@contextmanager
def lock_config(config):
    try:
        descriptor = os.open(config / ".runtime.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise RuntimeFailure("RUNTIME_CONFIG_UNWRITABLE", "Give UID 568 write access to /config.") from error
    with os.fdopen(descriptor, "rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeFailure("RUNTIME_CONFIG_IN_USE", "Use a separate /config for each running instance.") from error
        yield


def require_private_secrets_file(descriptor):
    info = os.fstat(descriptor)
    uid = os.geteuid()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != uid
            or stat.S_IMODE(info.st_mode) not in PRIVATE_MODES):
        raise RuntimeFailure(
            "RUNTIME_SECRETS_PERMISSIONS",
            f"Use a regular secrets file owned by UID {uid} with mode 0600 or 0700. "
            "Check the permissions reported by the /config filesystem.",
        )


def load_secrets(config, *, create=False, compact=False):
    path = config / ".runtime-secrets.json"
    try:
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            db = config / "db"
            if not create or (db.exists() and any(db.iterdir())):
                raise RuntimeFailure("RUNTIME_SECRETS_MISSING", "Restore /config/.runtime-secrets.json from its matching backup.")
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=config) as file:
                if compact and is_private_directory(config.lstat()):
                    restrict_empty_file(file.fileno())
                require_private_secrets_file(file.fileno())
                values = {name: secrets.token_hex(32) for name in SECRET_NAMES}
                json.dump(values, file)
                file.flush()
                os.fsync(file.fileno())
                os.link(file.name, path)
                directory = os.open(config, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            return values

        with os.fdopen(descriptor, encoding="utf-8") as file:
            require_private_secrets_file(file.fileno())
            values = json.loads(file.read(4096))
    except OSError as error:
        raise RuntimeFailure("RUNTIME_SECRETS_IO", "Check access to /config and its secrets file.") from error
    except ValueError:
        values = None

    if not valid_secrets(values, SECRET_NAMES):
        raise RuntimeFailure("RUNTIME_SECRETS_INVALID", "Restore /config/.runtime-secrets.json from its matching backup.")
    return values


def valid_secrets(values, names):
    return (isinstance(values, dict) and set(values) == set(names)
            and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in values.values()))


def is_private_directory(info):
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def can_tighten_link(info, *, directory=False, fresh_private=False):
    """Only restrict access to our own objects. Never take ownership or add permissions."""
    expected = 0o700 if directory else 0o600
    mode = stat.S_IMODE(info.st_mode)
    safe_type = stat.S_ISDIR(info.st_mode) if directory else (
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    return (safe_type and info.st_uid == os.geteuid()
            and mode & expected == expected and not mode & (0o7000 if fresh_private else 0o7022))


def restrict_empty_file(fd):
    # Only for a newly created temporary file inside a verified private directory.
    # The caller must check the actual mode again before writing any secrets.
    info = os.fstat(fd)
    if (stat.S_IMODE(info.st_mode) != 0o600 and info.st_size == 0
            and can_tighten_link(info, fresh_private=True)):
        os.fchmod(fd, 0o600)


def require_link_directory(path, *, create=False, report_dir=False):
    created = False
    if create:
        try:
            path.mkdir(mode=0o700)
            created = True
        except FileExistsError:
            pass
    info = path.lstat()
    # Existing top-level binds must already be private. Only touch a new directory
    # or a known report directory inside an already verified private exchange.
    fresh_private = created and (report_dir or is_private_directory(path.parent.lstat()))
    if ((created or report_dir) and stat.S_IMODE(info.st_mode) != 0o700
            and can_tighten_link(info, directory=True, fresh_private=fresh_private)):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                opened = os.fstat(fd)
                if os.path.samestat(info, opened) and can_tighten_link(
                        opened, directory=True, fresh_private=fresh_private):
                    os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
        except OSError as error:
            raise RuntimeFailure("RUNTIME_LINK_PERMISSIONS",
                                 f"Cannot set {path} to 0700 (errno {error.errno}). Check the volume ACL.") from error
        info = path.lstat()
    if not is_private_directory(info):
        raise RuntimeFailure("RUNTIME_LINK_PERMISSIONS",
                             f"Use a {path} directory owned by UID 568 with mode 0700. "
                             f"Found UID {info.st_uid}, mode {stat.S_IMODE(info.st_mode):04o}.")


def require_link_file(info, path, *, compact=False):
    allowed = PRIVATE_MODES if compact else (0o600,)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) not in allowed or (compact and info.st_nlink != 1)):
        raise RuntimeFailure("RUNTIME_LINK_PERMISSIONS",
                             f"Use a regular {path} file owned by UID 568 with mode "
                             f"{'0600 or 0700 and one link' if compact else '0600'}. "
                             f"Found UID {info.st_uid}, mode {stat.S_IMODE(info.st_mode):04o}, links {info.st_nlink}.")


def secure_pending_link(fd, link, *, compact):
    info = os.fstat(fd)
    if not compact:
        return require_link_file(info, link)
    try:
        restrict_empty_file(fd)
        info = os.fstat(fd)
        require_link_file(info, link, compact=True)
    except (OSError, RuntimeFailure) as error:
        raise RuntimeFailure(
            "RUNTIME_LINK_TEMP_PERMISSIONS",
            f"Cannot secure the new temporary file in {link.parent} before publishing {link.name}. "
            f"Found UID {info.st_uid}, mode {stat.S_IMODE(info.st_mode):04o}, links {info.st_nlink}. "
            "Check inherited permissions on the web directory. Required UID 568 and mode 0600 or 0700."
        ) from error


def publish_web_link(passwords, link, *, compact=False):
    pending = None
    try:
        require_link_directory(link.parent, create=compact)
        if compact:
            try:
                # Never read or chmod an old key. Replace only a safe, single-owner
                # file with a freshly secured copy derived from private audio data.
                previous = link.lstat()
                if not can_tighten_link(previous):
                    require_link_file(previous, link, compact=True)
            except FileNotFoundError:
                pass
            for name in ("audio", "jvm"):
                require_link_directory(link.parent / name, create=True, report_dir=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=link.parent, delete=False) as file:
            pending = Path(file.name)
            secure_pending_link(file.fileno(), link, compact=compact)
            json.dump({name: passwords[name] for name in WEB_SECRET_NAMES}, file)
            file.flush()
            os.fsync(file.fileno())
        pending.replace(link)
        pending = None
        directory = os.open(link.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as error:
        raise RuntimeFailure("RUNTIME_LINK_PUBLISH", f"Give UID 568 write access to {link.parent} in audio.") from error
    finally:
        if pending is not None:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                report_failure(RuntimeFailure("RUNTIME_LINK_CLEANUP", f"Check write access in {link.parent} and remove its temporary file."))


def read_web_link(link, *, compact=False, wait_for_audio=False):
    try:
        require_link_directory(link.parent)
        descriptor = os.open(link, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as file:
            info = os.fstat(file.fileno())
            if compact and wait_for_audio and stat.S_IMODE(info.st_mode) not in PRIVATE_MODES and can_tighten_link(info):
                return None  # The writer can replace this file. Never read its contents.
            require_link_file(info, link, compact=compact)
            content = file.read(4097)
        values = json.loads(content) if len(content) <= 4096 else None
    except FileNotFoundError:
        return None
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.ELOOP):
            raise RuntimeFailure("RUNTIME_LINK_PERMISSIONS",
                                 f"Check ownership, permissions and the regular file at {link}.") from error
        raise RuntimeFailure("RUNTIME_LINK_READ", f"Check the shared {link.parent} mount in web.") from error
    except (ValueError, RecursionError):
        values = None

    if not valid_secrets(values, WEB_SECRET_NAMES):
        raise RuntimeFailure("RUNTIME_LINK_INVALID", f"Check the shared volume and restart audio to republish {link}.")
    return values


def child_environments(values, passwords):
    role = values["VOCARD_ROLE"]
    common = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TZ") if key in os.environ}
    common.update(HOME="/tmp", TMPDIR="/tmp")
    python = common | {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "VOCARD_RELEASE": RELEASE}
    if role in ("audio-compact", "web-compact"):
        python["VOCARD_ROLE"] = role
    discord_ids = {"CLIENT_ID": values["VOCARD_CLIENT_ID"], "VOCARD_GUILD_ID": values["VOCARD_GUILD_ID"]}
    env = {}
    if role not in AUDIO_ROLES:
        env["dashboard"] = python | discord_ids | {
            "HOST": LOOPBACK,
            "PORT": "8000",
            "PYTHONPATH": "/opt/dashboard-deps",
            "CLIENT_SECRET_ID": values["VOCARD_CLIENT_SECRET"],
            "SECRET_KEY": passwords["session"],
            "PASSWORD": passwords["ipc"],
            "REDIRECT_URL": f"https://{values['VOCARD_DOMAIN']}/callback",
        }
        env["nginx"] = common
    if role not in WEB_ROLES:
        spotify = {key: values[key] for key in SPOTIFY}
        env["mongo"] = common
        env["cipher"] = common | {"HOST": LOOPBACK, "PORT": "8001", "XDG_CACHE_HOME": "/tmp/.cache"}
        env["lavalink"] = common | {"LAVALINK_SERVER_PASSWORD": passwords["audio"], "VOCARD_RELEASE": RELEASE} | spotify
        env["bot"] = python | discord_ids | spotify | {
            "PYTHONPATH": "/opt/bot-deps",
            "TOKEN": values["VOCARD_TOKEN"],
            "VOCARD_DOMAIN": values["VOCARD_DOMAIN"],
            RADIO: values[RADIO],
            RADIO_DEFAULTS: values[RADIO_DEFAULTS],
            "VOCARD_AUDIO": passwords["audio"],
            "VOCARD_IPC": passwords["ipc"],
            "HAS_SPOTIFY_ID": "1" if values[SPOTIFY[0]] else "",
            "HAS_SPOTIFY_SECRET": "1" if values[SPOTIFY[1]] else "",
            "MONGODB_URL": f"mongodb://vocard:{passwords['mongo_app']}@{LOOPBACK}:27017/vocard?authSource=vocard",
        }
        if role in AUDIO_ROLES:
            env["bot"].update(VOCARD_IPC_HOST="vocard-web", VOCARD_IPC_PORT="8002")
        if role == "audio-compact":
            env["lavalink"]["VOCARD_ROLE"] = role
    return env


class Supervisor:
    def __init__(self):
        self.processes = {}
        self.stopping = False

    def request_stop(self, _signum, _frame):
        self.stopping = True

    def check(self, task=None):
        if self.stopping:
            raise StopRequested
        for name, process in self.processes.items():
            if name != task and (status := process.poll()) is not None:
                raise RuntimeFailure(f"RUNTIME_{name.upper()}_EXITED", f"{name} exited with status {status}. Check its logs.")

    def start(self, name, args, *, env, cwd="/tmp"):
        self.check()
        # nice execs in place. Web workers inherit the lower priority without
        # changing the audio processes, requesting privileges or capping idle CPU.
        if name in ("dashboard", "nginx"):
            args = ["/usr/bin/nice", "-n", "5", *args]
        try:
            process = subprocess.Popen(args, env=env, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL)
        except OSError as error:
            raise RuntimeFailure(f"RUNTIME_{name.upper()}_START", f"Could not start {name}. Check the image and file access.") from error
        self.processes[name] = process
        return process

    def wait_ready(self, name, probe, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.check()
            if probe():
                self.check()
                print(f"vocard runtime: {name} ready", flush=True)
                return
            time.sleep(0.25)
        raise RuntimeFailure(f"RUNTIME_{name.upper()}_TIMEOUT", f"{name} did not become ready. Check its logs and resources.")

    def wait_task(self, name, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.check(task=name)
            if (status := self.processes[name].poll()) is not None:
                if status:
                    raise RuntimeFailure(f"RUNTIME_{name.upper()}_EXITED", f"{name} failed. Check its logs.")
                del self.processes[name]
                return
            time.sleep(0.25)
        raise RuntimeFailure(f"RUNTIME_{name.upper()}_TIMEOUT", f"{name} timed out. Check network and storage access.")

    def close(self):
        processes = list(reversed(self.processes.items()))
        for _, process in processes:
            signal_group(process, signal.SIGTERM)
        deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
        while time.monotonic() < deadline:
            for _, process in processes:
                process.poll()
            if not any(signal_group(process, 0) for _, process in processes):
                break
            time.sleep(0.1)
        forced = [name for name, process in processes if signal_group(process, signal.SIGKILL)]
        if forced:
            report_failure(RuntimeFailure("RUNTIME_STOP_FORCED", f"Forced shutdown of {', '.join(forced)} after the grace period."))
        deadline = time.monotonic() + 2
        for _, process in processes:
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        self.processes.clear()


def signal_group(process, signum):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        return False
    return True


def mongo_client(**auth):
    from pymongo import MongoClient

    return MongoClient(LOOPBACK, 27017, directConnection=True, serverSelectionTimeoutMS=800, timeoutMS=3000, **auth)


def mongo_ready(password=None):
    from pymongo.errors import PyMongoError

    auth = {"username": "vocard", "password": password, "authSource": "vocard"} if password else {}
    try:
        with mongo_client(**auth) as client:
            if password:
                client.vocard.command("listCollections", nameOnly=True)
            else:
                client.admin.command("ping")
        return True
    except PyMongoError:
        return False


def initialize_mongo(passwords):
    from pymongo.errors import OperationFailure, PyMongoError

    auth = {"username": "vocardadmin", "password": passwords["mongo_admin"], "authSource": "admin"}
    try:
        with mongo_client(**auth) as admin:
            try:
                admin.admin.command("ping")
            except OperationFailure as error:
                if error.code != 18:
                    raise
                # The localhost exception permits the first admin user only.
                with mongo_client() as local:
                    local.admin.command("createUser", "vocardadmin", pwd=passwords["mongo_admin"], roles=["root"])
        # A failed SCRAM handshake can leave the previous client's server marked unavailable.
        with mongo_client(**auth) as admin:
            if not admin.vocard.command("usersInfo", "vocard")["users"]:
                admin.vocard.command("createUser", "vocard", pwd=passwords["mongo_app"], roles=["readWrite"])
    except PyMongoError as error:
        raise RuntimeFailure("RUNTIME_MONGO_AUTH", "Check that /config/db and the secrets file are from the same instance.") from error


def tcp_ready(port):
    try:
        with socket.create_connection((LOOPBACK, port), timeout=1):
            return True
    except OSError:
        return False


def http_ready(port, path, headers=None):
    connection = http.client.HTTPConnection(LOOPBACK, port, timeout=1)
    try:
        connection.request("GET", path, headers=headers or {})
        return connection.getresponse().status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def lavalink_ready(password):
    return http_ready(2333, "/version", {"Authorization": password})


def health(role="all"):
    probes = []
    if role not in WEB_ROLES:
        passwords = load_secrets(CONFIG)
        probes.extend((
            ("mongo", lambda: mongo_ready(passwords["mongo_app"])),
            ("cipher", lambda: tcp_ready(8001)),
            ("lavalink", lambda: lavalink_ready(passwords["audio"])),
        ))
    if role not in AUDIO_ROLES:
        probes.extend((
            ("dashboard", lambda: http_ready(8000, "/health")),
            ("nginx", lambda: http_ready(8080, "/health")),
            ("bot_ipc", lambda: http_ready(8000, "/internal/ready")),
        ))
    for name, probe in probes:
        if not probe():
            raise RuntimeFailure(f"RUNTIME_HEALTH_{name.upper()}", f"{name} is not ready. Check the container logs.")


def lavalink_pause_logging(path=None):
    path = path or LAVALINK_PAUSE_LOG
    uid = os.geteuid()
    try:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != uid or stat.S_IMODE(directory.st_mode) != 0o700:
            raise PermissionError
        for log in (path, path.with_suffix(".log.0")):
            try:
                info = log.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != uid or info.st_nlink != 1:
                raise PermissionError
        # JVM log startup rotates an existing file. Probe write access without touching the log history.
        with tempfile.NamedTemporaryFile(dir=path.parent) as probe:
            probe.write(b"\n")
            probe.flush()
    except OSError:
        report_failure(RuntimeFailure(
            "RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE",
            f"Lavalink will start without JVM pause logs. Check ownership and write access in {path.parent}.",
        ))
        return []
    return ["-Xlog:async", f"-Xlog:gc=info,safepoint=info:file={path}:utctime,tags:filecount=1,filesize=512K"]


def prepare_nginx(role):
    try:
        if role in WEB_ROLES:
            NGINX_IPC_INCLUDE.parent.mkdir(mode=0o700, exist_ok=True)
            NGINX_IPC_INCLUDE.write_bytes(NGINX_IPC_TEMPLATE.read_bytes())
        else:
            NGINX_IPC_INCLUDE.unlink(missing_ok=True)
    except OSError as error:
        raise RuntimeFailure("RUNTIME_NGINX_IPC_CONFIG",
                             "Check the image and write access to /tmp/vocard-nginx.") from error


def start_dashboard(supervisor, env):
    dashboard = supervisor.start("dashboard", [sys.executable, "main.py"], env=env, cwd="/opt/dashboard")
    supervisor.wait_ready("dashboard", lambda: http_ready(8000, "/health"), 60)
    return dashboard


def start_nginx(supervisor, env):
    supervisor.start("nginx", ["nginx", "-g", "daemon off;"], env=env)
    supervisor.wait_ready("nginx", lambda: http_ready(8080, "/health"), 20)


def wait_web_link(supervisor, link, *, compact=False):
    deadline = time.monotonic() + WEB_LINK_WAIT_SECONDS
    supervisor.check()
    if (passwords := read_web_link(link, compact=compact, wait_for_audio=True)) is not None:
        return passwords
    print(f"vocard runtime: waiting for audio to publish the keys at {link}", flush=True)
    while (remaining := deadline - time.monotonic()) > 0:
        time.sleep(min(0.25, remaining))
        supervisor.check()
        if (passwords := read_web_link(link, compact=compact, wait_for_audio=True)) is not None:
            return passwords
    # Preserve the specific permissions error if audio never corrected the file.
    if compact and (passwords := read_web_link(link, compact=True)) is not None:
        return passwords
    raise RuntimeFailure("RUNTIME_LINK_TIMEOUT",
                         f"{link} was unavailable for {WEB_LINK_WAIT_SECONDS} seconds. "
                         f"Check that audio is running and both services share the directory mounted at {link.parent}.")


def serve_web(supervisor, values):
    role = values["VOCARD_ROLE"]
    compact = role == "web-compact"
    link = CONFIG / "web.json" if compact else WEB_LINK
    passwords = wait_web_link(supervisor, link, compact=compact)
    prepare_nginx(role)
    while True:
        env = child_environments(values, passwords)
        start_dashboard(supervisor, env["dashboard"])
        start_nginx(supervisor, env["nginx"])

        next_check = time.monotonic() + WEB_LINK_POLL_SECONDS
        while True:
            supervisor.check()
            if time.monotonic() >= next_check:
                replacement = read_web_link(link, compact=compact)
                if replacement != passwords:
                    if replacement is None:
                        print("vocard runtime: shared credentials missing, stopping web services", flush=True)
                    else:
                        print("vocard runtime: shared credentials changed, restarting web services", flush=True)
                    supervisor.close()
                    break
                next_check = time.monotonic() + WEB_LINK_POLL_SECONDS
            time.sleep(0.25)
        passwords = wait_web_link(supervisor, link, compact=compact)


def serve(supervisor, values):
    role = values["VOCARD_ROLE"]
    compact = role == "audio-compact"
    link = CONFIG / "web" / "web.json" if compact else WEB_LINK
    pause_log = link.parent / "jvm" / "pauses.log" if compact else LAVALINK_PAUSE_LOG
    passwords = load_secrets(CONFIG, create=True, compact=compact)
    if role in AUDIO_ROLES:
        publish_web_link(passwords, link, compact=compact)
    else:
        prepare_nginx(role)
    db = CONFIG / "db"
    try:
        db.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise RuntimeFailure("RUNTIME_MONGO_DIRECTORY", "Give UID 568 write access to /config/db.") from error
    env = child_environments(values, passwords)

    mongo = supervisor.start("mongo", ["mongod", "--dbpath", str(db), "--bind_ip", LOOPBACK, "--auth",
                                      "--noscripting", "--wiredTigerCacheSizeGB", "0.5"], env=env["mongo"])
    supervisor.wait_ready("mongo", mongo_ready, 90)
    initialize_mongo(passwords)
    supervisor.wait_ready("mongo_auth", lambda: mongo_ready(passwords["mongo_app"]), 15)

    supervisor.start("cipher_install", [sys.executable, __file__, "install-cipher"],
                     env=env["cipher"] | {"PYTHONDONTWRITEBYTECODE": "1"})
    supervisor.wait_task("cipher_install", 240)
    cipher = supervisor.start("cipher", [CIPHER_PATH], env=env["cipher"])
    supervisor.wait_ready("cipher", lambda: tcp_ready(8001), 60)
    lavalink = supervisor.start("lavalink", ["java", "-Xmx1G", *lavalink_pause_logging(pause_log), "-jar", "Lavalink.jar"],
                               env=env["lavalink"], cwd="/opt/Lavalink")
    # Private to this process tree. Sample only our children, without scanning /proc.
    metrics = {"VOCARD_MONGO_PID": str(mongo.pid), "VOCARD_CIPHER_PID": str(cipher.pid),
               "VOCARD_LAVALINK_PID": str(lavalink.pid)}
    if role == "all":
        dashboard = start_dashboard(supervisor, env["dashboard"])
        metrics["VOCARD_DASHBOARD_PID"] = str(dashboard.pid)
    supervisor.wait_ready("lavalink", lambda: lavalink_ready(passwords["audio"]), 180)
    supervisor.start("bot", [sys.executable, "main.py"], env=env["bot"] | metrics, cwd="/opt/bot")
    if role == "all":
        start_nginx(supervisor, env["nginx"])
    while True:
        supervisor.check()
        time.sleep(0.25)


def main(args):
    try:
        if args == ["health"]:
            health(runtime_role(os.environ))
            return 0
        if args == ["install-cipher"]:
            from cipher import install

            try:
                install()
            except Exception as error:
                raise RuntimeFailure("RUNTIME_CIPHER_INSTALL", "Check GHCR access and write permissions under /config/cache and /tmp.") from error
            return 0
        if args:
            raise RuntimeFailure("RUNTIME_USAGE", "Use run.py or run.py health.")
        supervisor = Supervisor()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, supervisor.request_stop)
        values = load_settings(CONFIG, os.environ)
        web = values["VOCARD_ROLE"] in WEB_ROLES
        with nullcontext() if web else lock_config(CONFIG):
            try:
                launch = serve_web if web else serve
                launch(supervisor, values)
            finally:
                supervisor.close()
    except StopRequested:
        print("vocard runtime: stopped", flush=True)
        return 0
    except Exception as error:
        report_failure(error)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
