import importlib.util
import io
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch


RUNTIME_PATH = Path(__file__).resolve().parents[1] / "docker" / "run.py"
PUBLIC = {
    "VOCARD_DOMAIN": "music.example.test",
    "VOCARD_CLIENT_ID": "123456789012345678",
    "VOCARD_GUILD_ID": "123456789012345679",
    "VOCARD_TOKEN": "discord-test-token",
    "VOCARD_CLIENT_SECRET": "oauth-test-secret",
}
INTERNAL = {
    "mongo_admin": "root-secret",
    "mongo_app": "app-secret",
    "audio": "audio-secret",
    "ipc": "ipc-secret",
    "session": "session-secret",
}


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.assertTrue(RUNTIME_PATH.is_file(), "The container runtime is missing")
        spec = importlib.util.spec_from_file_location("vocard_runtime", RUNTIME_PATH)
        self.runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runtime)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name)

    def test_incomplete_configuration_lists_field_names_without_values(self):
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_settings(self.config, {"VOCARD_TOKEN": "secret-marker"})
        self.assertEqual(result.exception.code, "RUNTIME_CONFIG_REQUIRED")
        self.assertIn("VOCARD_GUILD_ID", str(result.exception))
        self.assertNotIn("secret-marker", str(result.exception))

    def test_bad_values_are_safe_to_report(self):
        cases = {
            "VOCARD_DOMAIN": "https://secret-marker.example/path",
            "VOCARD_CLIENT_ID": "secret-marker",
            "VOCARD_GUILD_ID": "secret-marker",
            "VOCARD_TOKEN": "secret-marker\n",
            "VOCARD_RADIO_URLS": "file:///secret-marker",
        }
        for field, invalid in cases.items():
            with self.subTest(field=field), self.assertRaises(self.runtime.RuntimeFailure) as result:
                self.runtime.load_settings(self.config, PUBLIC | {field: invalid})
            self.assertEqual(result.exception.code, "RUNTIME_CONFIG_INVALID")
            self.assertIn(field, str(result.exception))
            self.assertNotIn("secret-marker", str(result.exception))

    def test_private_dotenv_supplies_blank_environment_and_keeps_literals(self):
        (self.config / "vocard.env").write_text(
            "VOCARD_DOMAIN=old.example.test\nVOCARD_TOKEN='token-${PRIVATE_VALUE}'\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"PRIVATE_VALUE": "unrelated"}):
            values = self.runtime.load_settings(self.config, PUBLIC | {"VOCARD_TOKEN": " "})
        self.assertEqual(values["VOCARD_TOKEN"], "token-${PRIVATE_VALUE}")
        self.assertEqual(values["VOCARD_DOMAIN"], "music.example.test")
        self.assertIn("icecast.radiofrance.fr/fip-midfi.mp3", values["VOCARD_RADIO_URLS"])

    def test_default_radio_catalogue_and_private_override(self):
        settings = self.runtime.load_settings(self.config, PUBLIC)
        self.assertEqual(settings["VOCARD_RADIO_DEFAULTS"], "1")
        children = self.runtime.child_environments(settings, INTERNAL)
        self.assertEqual(children["bot"]["VOCARD_RADIO_DEFAULTS"], "1")
        self.assertTrue(all("VOCARD_RADIO_DEFAULTS" not in env for name, env in children.items() if name != "bot"))
        defaults = settings["VOCARD_RADIO_URLS"].split(",")
        self.assertGreaterEqual(len(defaults), 15)
        self.assertEqual(len(defaults), len(set(defaults)))
        self.assertIn("https://stream.rcs.revma.com/ypqt40u0x1zuv", defaults)
        custom = "https://radio.example/live"
        from_environ = self.runtime.load_settings(self.config, PUBLIC | {"VOCARD_RADIO_URLS": custom})
        self.assertEqual(from_environ["VOCARD_RADIO_URLS"], custom)
        self.assertEqual(from_environ["VOCARD_RADIO_DEFAULTS"], "0")
        (self.config / "vocard.env").write_text(f"VOCARD_RADIO_URLS={custom}", encoding="utf-8")
        from_file = self.runtime.load_settings(self.config, PUBLIC)
        self.assertEqual(from_file["VOCARD_RADIO_URLS"], custom)
        self.assertEqual(from_file["VOCARD_RADIO_DEFAULTS"], "0")

    def test_spotify_credentials_are_configured_as_a_pair(self):
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_settings(self.config, PUBLIC | {"SPOTIFY_CLIENT_ID": "spotify-key"})
        self.assertEqual(result.exception.code, "RUNTIME_CONFIG_SPOTIFY_PAIR")
        self.assertNotIn("spotify-key", str(result.exception))

    def test_children_receive_only_their_own_credentials(self):
        with patch.dict(os.environ, PUBLIC | {"PRIVATE_VARIABLE": "not-for-the-children"}):
            values = self.runtime.load_settings(self.config, PUBLIC | {
                "SPOTIFY_CLIENT_ID": "spotify-id", "SPOTIFY_CLIENT_SECRET": "spotify-secret",
            })
            env = self.runtime.child_environments(values, INTERNAL)
        self.assertEqual(env["bot"]["TOKEN"], "discord-test-token")
        latest = (RUNTIME_PATH.parents[1] / "CHANGELOG.md").read_text(encoding="utf-8").split("## ", 1)[1].split()[0]
        for component in ("dashboard", "bot", "lavalink"):
            self.assertEqual(env[component]["VOCARD_RELEASE"], latest)
        self.assertEqual(env["bot"]["HAS_SPOTIFY_SECRET"], "1")
        self.assertEqual(env["bot"]["PYTHONPATH"], "/opt/bot-deps")
        self.assertEqual(env["bot"]["MONGODB_URL"],
                         "mongodb://vocard:app-secret@127.0.0.1:27017/vocard?authSource=vocard")
        self.assertEqual(env["dashboard"]["CLIENT_SECRET_ID"], "oauth-test-secret")
        self.assertEqual(env["dashboard"]["REDIRECT_URL"], "https://music.example.test/callback")
        self.assertEqual(env["dashboard"]["PYTHONPATH"], "/opt/dashboard-deps")
        for name, child_env in env.items():
            with self.subTest(child=name):
                if name in ("bot", "lavalink"):
                    self.assertEqual(child_env["SPOTIFY_CLIENT_ID"], "spotify-id")
                    self.assertEqual(child_env["SPOTIFY_CLIENT_SECRET"], "spotify-secret")
                else:
                    self.assertNotIn("spotify-id", child_env.values())
                    self.assertNotIn("spotify-secret", child_env.values())
                self.assertNotIn("root-secret", "\n".join(child_env.values()))
                self.assertNotIn("PRIVATE_VARIABLE", child_env)
                for owner, value in (("bot", "discord-test-token"), ("dashboard", "oauth-test-secret")):
                    if name != owner:
                        self.assertNotIn(value, child_env.values())

    def test_web_reads_environment_without_consulting_audio_config(self):
        (self.config / "vocard.env").write_bytes(b"\xff")
        environ = PUBLIC | {"VOCARD_ROLE": "web", "SPOTIFY_CLIENT_ID": "unused"}
        values = self.runtime.load_settings(self.config, environ)
        self.assertNotIn("VOCARD_TOKEN", values)
        self.assertNotIn("SPOTIFY_CLIENT_ID", values)
        self.assertNotIn("VOCARD_RADIO_URLS", values)
        self.assertNotIn("VOCARD_RADIO_DEFAULTS", values)
        self.assertEqual(values["VOCARD_CLIENT_SECRET"], "oauth-test-secret")
        del environ["VOCARD_CLIENT_SECRET"]
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_settings(self.config, environ)
        self.assertEqual(result.exception.code, "RUNTIME_CONFIG_REQUIRED")
        self.assertIn("VOCARD_CLIENT_SECRET", str(result.exception))
        self.assertNotIn("/config", str(result.exception))

    def test_audio_uses_private_config_without_oauth_credentials(self):
        (self.config / "vocard.env").write_text("VOCARD_TOKEN=token-from-file\n", encoding="utf-8")
        environ = PUBLIC | {"VOCARD_ROLE": "audio", "VOCARD_TOKEN": ""}
        values = self.runtime.load_settings(self.config, environ)
        self.assertNotIn("VOCARD_CLIENT_SECRET", values)
        self.assertEqual(values["VOCARD_TOKEN"], "token-from-file")
        self.assertIn("icecast.radiofrance.fr/fip-midfi.mp3", values["VOCARD_RADIO_URLS"])

    def test_refuses_an_unknown_role(self):
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_settings(self.config, PUBLIC | {"VOCARD_ROLE": "unrecognized"})
        self.assertEqual(result.exception.code, "RUNTIME_ROLE_INVALID")
        self.assertNotIn("unrecognized", str(result.exception))

    def test_audio_health_needs_local_services_only(self):
        passwords = self.runtime.load_secrets(self.config, create=True)
        with (patch.dict(os.environ, {"VOCARD_ROLE": "audio"}),
              patch.object(self.runtime, "CONFIG", self.config),
              patch.object(self.runtime, "mongo_ready", side_effect=lambda password: password == passwords["mongo_app"]),
              patch.object(self.runtime, "tcp_ready", side_effect=lambda port: port == 8001),
              patch.object(self.runtime, "http_ready", side_effect=lambda port, path, headers=None:
                           (port, path, headers) == (2333, "/version", {"Authorization": passwords["audio"]}))):
            self.assertEqual(self.runtime.main(["health"]), 0)

    def test_web_health_needs_dashboard_nginx_and_bot_link_without_mongo(self):
        def ready(port, path, headers=None):
            return (port, path) in ((8000, "/health"), (8080, "/health"), (8000, "/internal/ready"))

        with (patch.dict(os.environ, {"VOCARD_ROLE": "web"}),
              patch.object(self.runtime, "CONFIG", self.config / "absent"),
              patch.object(self.runtime, "http_ready", side_effect=ready)):
            self.assertEqual(self.runtime.main(["health"]), 0)

    def test_audio_replaces_shared_credentials_after_lock_without_starting_web(self):
        link_directory = self.config / "link"
        link_directory.mkdir(mode=0o700)
        link = link_directory / "web.json"
        old = {"ipc": "a" * 64, "session": "b" * 64}
        link.write_text(json.dumps(old), encoding="utf-8")
        link.chmod(0o600)
        environ = PUBLIC | {"VOCARD_ROLE": "audio"}
        del environ["VOCARD_CLIENT_SECRET"]
        started = {}

        def start(name, _args, *, env, cwd="/tmp"):
            started[name] = env
            return Mock(pid=len(started))

        with (patch.dict(os.environ, environ, clear=True),
              patch.multiple(self.runtime, CONFIG=self.config, WEB_LINK=link),
              patch.object(self.runtime, "Supervisor") as supervisor_class,
              patch.object(self.runtime, "initialize_mongo"),
              patch.object(self.runtime, "lavalink_pause_logging", return_value=[]),
              redirect_stderr(io.StringIO()) as output):
            supervisor = supervisor_class.return_value
            supervisor.start.side_effect = start
            supervisor.check.side_effect = self.runtime.StopRequested
            with self.runtime.lock_config(self.config):
                self.assertEqual(self.runtime.main([]), 1)
                self.assertIn("RUNTIME_CONFIG_IN_USE", output.getvalue())
                self.assertEqual(json.loads(link.read_bytes()), old)
            with link.open("rb") as descriptor:
                self.assertEqual(self.runtime.main([]), 0)
                self.assertEqual(json.load(descriptor), old)

        passwords = self.runtime.load_secrets(self.config)
        self.assertEqual(json.loads(link.read_bytes()), {"ipc": passwords["ipc"], "session": passwords["session"]})
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
        self.assertEqual(list(started), ["mongo", "cipher_install", "cipher", "lavalink", "bot"])
        self.assertEqual(started["bot"]["VOCARD_IPC_HOST"], "vocard-web")
        self.assertEqual(started["bot"]["VOCARD_IPC_PORT"], "8002")
        self.assertNotIn("VOCARD_DASHBOARD_PID", started["bot"])

    def test_web_waits_for_keys_then_restarts_its_children_on_rotation(self):
        link = self.config / "web.json"
        template = self.config / "nginx-ipc.conf"
        template.write_text("# internal IPC configuration\n", encoding="utf-8")
        include = self.config / "nginx" / "nginx-ipc.conf"
        environ = PUBLIC | {"VOCARD_ROLE": "web"}
        del environ["VOCARD_TOKEN"]
        started = []
        clock = 0

        def start(name, _args, *, env, cwd="/tmp"):
            started.append((name, env))

        def publish(ipc, session):
            pending = link.with_suffix(".pending")
            pending.write_text(json.dumps({"ipc": ipc * 64, "session": session * 64}), encoding="utf-8")
            pending.chmod(0o600)
            pending.replace(link)

        def sleep(seconds):
            nonlocal clock
            clock += seconds
            if not link.exists():
                self.assertEqual(started, [])
                publish("a", "b")
            elif len(started) == 2:
                publish("c", "d")
            elif len(started) == 4:
                raise self.runtime.StopRequested

        with (patch.dict(os.environ, environ, clear=True),
              patch.multiple(self.runtime, CONFIG=self.config / "absent", WEB_LINK=link,
                             NGINX_IPC_TEMPLATE=template, NGINX_IPC_INCLUDE=include),
              patch.object(self.runtime, "Supervisor") as supervisor_class,
              patch.object(self.runtime.time, "monotonic", side_effect=lambda: clock),
              patch.object(self.runtime.time, "sleep", side_effect=sleep)):
            supervisor = supervisor_class.return_value
            supervisor.start.side_effect = start
            self.assertEqual(self.runtime.main([]), 0)
            self.assertEqual(supervisor.close.call_count, 2)

        self.assertEqual([name for name, _ in started], ["dashboard", "nginx", "dashboard", "nginx"])
        self.assertEqual(started[0][1]["PASSWORD"], "a" * 64)
        self.assertEqual(started[2][1]["PASSWORD"], "c" * 64)
        self.assertEqual(started[2][1]["SECRET_KEY"], "d" * 64)
        self.assertEqual(include.read_bytes(), template.read_bytes())

    def test_web_exits_after_waiting_120_seconds_for_missing_keys(self):
        link = self.config / "web.json"
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += seconds
            if clock > 120:
                raise self.runtime.StopRequested

        with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web"}, clear=True),
              patch.object(self.runtime, "WEB_LINK", link),
              patch.object(self.runtime.time, "monotonic", side_effect=lambda: clock),
              patch.object(self.runtime.time, "sleep", side_effect=sleep),
              redirect_stderr(io.StringIO()) as output):
            self.assertEqual(self.runtime.main([]), 1)
        self.assertEqual(clock, 120)
        self.assertIn("RUNTIME_LINK_TIMEOUT", output.getvalue())
        self.assertIn("120 seconds", output.getvalue())

    def test_web_keeps_same_keys_then_stops_and_recovers_after_link_disappears(self):
        link = self.config / "web.json"
        template = self.config / "nginx-ipc.conf"
        template.write_text("# internal IPC configuration\n", encoding="utf-8")
        include = self.config / "nginx" / "nginx-ipc.conf"
        clock = 0
        events = []
        snapshots = {}

        def publish(ipc, session):
            pending = link.with_suffix(".pending")
            pending.write_text(json.dumps({"ipc": ipc * 64, "session": session * 64}), encoding="utf-8")
            pending.chmod(0o600)
            pending.replace(link)

        def start(name, _args, *, env, cwd="/tmp"):
            events.append((name, env.get("PASSWORD")))

        def sleep(seconds):
            nonlocal clock
            clock += seconds
            if clock == 0.25:
                publish("a", "b")
            elif clock == 2.25:
                snapshots["same"] = events.copy()
                link.unlink()
            elif clock == 4.75:
                snapshots["missing"] = events.copy()
                publish("c", "d")
            elif clock == 7:
                snapshots["republished"] = events.copy()
                raise self.runtime.StopRequested

        publish("a", "b")
        with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web"}, clear=True),
              patch.multiple(self.runtime, WEB_LINK=link, NGINX_IPC_TEMPLATE=template, NGINX_IPC_INCLUDE=include),
              patch.object(self.runtime, "Supervisor") as supervisor_class,
              patch.object(self.runtime.time, "monotonic", side_effect=lambda: clock),
              patch.object(self.runtime.time, "sleep", side_effect=sleep)):
            supervisor = supervisor_class.return_value
            supervisor.start.side_effect = start
            supervisor.close.side_effect = lambda: events.append(("close", None))
            self.assertEqual(self.runtime.main([]), 0)

        first = [("dashboard", "a" * 64), ("nginx", None)]
        stopped = first + [("close", None)]
        self.assertEqual(snapshots["same"], first)
        self.assertEqual(snapshots["missing"], stopped)
        self.assertEqual(snapshots["republished"], stopped + [("dashboard", "c" * 64), ("nginx", None)])

    def test_web_refuses_shared_credentials_with_public_permissions(self):
        link = self.config / "web.json"
        link.write_text(json.dumps({"ipc": "a" * 64, "session": "b" * 64}), encoding="utf-8")
        link.chmod(0o644)
        with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web"}, clear=True),
              patch.multiple(self.runtime, CONFIG=self.config / "absent", WEB_LINK=link),
              redirect_stderr(io.StringIO()) as output):
            self.assertEqual(self.runtime.main([]), 1)
        self.assertIn("RUNTIME_LINK_PERMISSIONS", output.getvalue())
        self.assertNotIn("a" * 64, output.getvalue())

    def test_compact_audio_creates_private_exchange_and_starts_local_services(self):
        private_config = self.config / "vocard.env"
        private_config.write_text("VOCARD_TOKEN=token-from-file\n", encoding="utf-8")
        private_config.chmod(0o640)
        environ = PUBLIC | {"VOCARD_ROLE": " audio-compact ", "VOCARD_TOKEN": ""}
        started = {}

        def start(name, args, *, env, cwd="/tmp"):
            started[name] = (args, env)
            return Mock(pid=len(started))

        with (patch.dict(os.environ, environ, clear=True),
              patch.object(self.runtime, "CONFIG", self.config),
              patch.object(self.runtime, "Supervisor") as supervisor_class,
              patch.object(self.runtime, "initialize_mongo")):
            supervisor = supervisor_class.return_value
            supervisor.start.side_effect = start
            supervisor.check.side_effect = self.runtime.StopRequested
            self.assertEqual(self.runtime.main([]), 0)

        exchange = self.config / "web"
        for directory in (exchange, exchange / "audio", exchange / "jvm"):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(directory.stat().st_uid, os.geteuid())
        self.assertEqual({entry.name for entry in exchange.iterdir()}, {"audio", "jvm", "web.json"})
        link = exchange / "web.json"
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
        passwords = self.runtime.load_secrets(self.config)
        self.assertEqual(json.loads(link.read_bytes()), {"ipc": passwords["ipc"], "session": passwords["session"]})
        self.assertEqual(stat.S_IMODE(private_config.stat().st_mode), 0o640)
        self.assertEqual(list(started), ["mongo", "cipher_install", "cipher", "lavalink", "bot"])
        self.assertEqual(started["bot"][1]["TOKEN"], "token-from-file")
        self.assertEqual(started["bot"][1]["VOCARD_ROLE"], "audio-compact")
        self.assertEqual(started["bot"][1]["VOCARD_IPC_HOST"], "vocard-web")
        self.assertNotIn("oauth-test-secret", started["bot"][1].values())
        self.assertEqual(started["lavalink"][1]["VOCARD_ROLE"], "audio-compact")
        self.assertIn(f"-Xlog:gc=info,safepoint=info:file={exchange / 'jvm' / 'pauses.log'}:utctime,tags:filecount=1,filesize=512K",
                      started["lavalink"][0])

    def test_compact_publish_corrects_inherited_modes_before_writing_keys(self):
        exchange = self.config / "web"
        link = exchange / "web.json"
        passwords = {"ipc": "a" * 64, "session": "b" * 64}
        make_tempfile = tempfile.NamedTemporaryFile
        mkdir = Path.mkdir

        def inherited_file(*args, **kwargs):
            file = make_tempfile(*args, **kwargs)
            os.fchmod(file.fileno(), 0o700)
            return file

        def inherited_dir(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            path.chmod(0o750)

        with (patch.object(tempfile, "NamedTemporaryFile", inherited_file),
              patch.object(Path, "mkdir", inherited_dir)):
            self.runtime.publish_web_link(passwords, link, compact=True)
        for path in (exchange, exchange / "audio", exchange / "jvm"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
        self.assertEqual(self.runtime.read_web_link(link, compact=True), passwords)

    def test_fresh_compact_reports_and_empty_pending_file_can_inherit_write_bits(self):
        root = self.config / "web"
        root.mkdir(mode=0o700)
        link = root / "web.json"
        make_temp, mkdir = tempfile.NamedTemporaryFile, Path.mkdir

        def wide_file(*args, **kwargs):
            file = make_temp(*args, **kwargs)
            os.fchmod(file.fileno(), 0o660)
            return file

        def wide_reports(path, *args, **kwargs):
            mkdir(path, *args, **kwargs)
            path.chmod(0o770 if path.name == "audio" else 0o777)

        passwords = {"ipc": "c" * 64, "session": "d" * 64}
        with (patch.object(tempfile, "NamedTemporaryFile", wide_file),
              patch.object(Path, "mkdir", wide_reports)):
            self.runtime.publish_web_link(passwords, link, compact=True)
        for directory in (root, root / "audio", root / "jvm"):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
        self.assertEqual(self.runtime.read_web_link(link, compact=True), passwords)

    def test_compact_truenas_0770_becomes_owner_only_0700_and_web_reads_immediately(self):
        root = self.config / "web"
        root.mkdir(mode=0o700)
        link = root / "web.json"
        make_temp, chmod = tempfile.NamedTemporaryFile, os.fchmod
        secured = []

        def wide_file(*args, **kwargs):
            file = make_temp(*args, **kwargs)
            chmod(file.fileno(), 0o770)
            return file

        def nas_chmod(fd, mode):
            self.assertEqual(os.fstat(fd).st_size, 0)
            self.assertEqual(mode, 0o600)
            secured.append(mode)
            chmod(fd, 0o700)

        with (patch.object(tempfile, "NamedTemporaryFile", wide_file),
              patch.object(os, "fchmod", nas_chmod),
              patch.object(self.runtime.time, "sleep", side_effect=AssertionError("unexpected wait"))):
            passwords = self.runtime.load_secrets(self.config, create=True, compact=True)
            self.runtime.publish_web_link(passwords, link, compact=True)
            self.assertEqual(self.runtime.wait_web_link(Mock(), link, compact=True),
                             {name: passwords[name] for name in self.runtime.WEB_SECRET_NAMES})
            self.assertEqual(self.runtime.load_secrets(self.config, create=True, compact=True), passwords)
        self.assertEqual(secured, [0o600, 0o600])
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o700)
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.read_web_link(link)

    def test_compact_does_not_take_over_existing_group_writable_entries(self):
        root = self.config / "web"
        root.mkdir(mode=0o700)
        link = root / "web.json"
        report = root / "audio"
        report.mkdir()
        report.chmod(0o770)
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.publish_web_link(INTERNAL, link, compact=True)
        self.assertEqual(stat.S_IMODE(report.stat().st_mode), 0o770)
        self.assertFalse(link.exists())
        report.chmod(0o700)
        link.write_bytes(b"untouched")
        link.chmod(0o660)
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.publish_web_link(INTERNAL, link, compact=True)
        self.assertEqual(link.read_bytes(), b"untouched")
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o660)

    def test_legacy_rejects_an_insecure_new_exchange_file_with_original_code(self):
        make_temp = tempfile.NamedTemporaryFile

        def wrong_mode(*args, **kwargs):
            file = make_temp(*args, **kwargs)
            os.fchmod(file.fileno(), 0o700)
            return file

        with (patch.object(tempfile, "NamedTemporaryFile", wrong_mode),
              self.assertRaises(self.runtime.RuntimeFailure) as result):
            self.runtime.publish_web_link(INTERNAL, self.config / "web.json")
        self.assertEqual(result.exception.code, "RUNTIME_LINK_PERMISSIONS")
        self.assertEqual(list(self.config.iterdir()), [])

    def test_compact_republish_replaces_owned_link_and_fixes_only_report_directories(self):
        exchange = self.config / "web"
        exchange.mkdir(mode=0o700)
        link = exchange / "web.json"
        sibling = self.config / "unrelated"
        sibling.write_bytes(b"untouched")
        sibling.chmod(0o640)
        for name in ("audio", "jvm"):
            (exchange / name).mkdir(mode=0o700)
            (exchange / name).chmod(0o750)
        passwords = {"ipc": "a" * 64, "session": "b" * 64}
        for mode in (0o644, 0o700, 0o600):
            link.write_bytes(b"not valid keys")
            link.chmod(mode)
            previous = link.stat().st_ino
            self.runtime.publish_web_link(passwords, link, compact=True)
            self.assertNotEqual(link.stat().st_ino, previous)
            self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
            self.assertEqual(self.runtime.read_web_link(link, compact=True), passwords)
        for name in ("audio", "jvm"):
            self.assertEqual(stat.S_IMODE((exchange / name).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(sibling.stat().st_mode), 0o640)
        self.assertEqual(sibling.read_bytes(), b"untouched")

    def test_compact_publish_rejects_multiple_links_and_untrusted_writes(self):
        exchange = self.config / "web"
        exchange.mkdir(mode=0o700)
        link = exchange / "web.json"
        other = self.config / "other"
        other.write_bytes(b"private")
        other.chmod(0o700)
        os.link(other, link)
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.publish_web_link(INTERNAL, link, compact=True)
        self.assertTrue(link.samefile(other))
        self.assertEqual(stat.S_IMODE(other.stat().st_mode), 0o700)
        link.unlink()
        link.write_bytes(b"untouched")
        link.chmod(0o666)
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.publish_web_link(INTERNAL, link, compact=True)
        self.assertEqual(link.read_bytes(), b"untouched")
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o666)

    def test_compact_cannot_correct_temporary_mode_keeps_last_link_and_reports_stage(self):
        link = self.config / "web" / "web.json"
        self.runtime.publish_web_link(INTERNAL, link, compact=True)
        previous = link.read_bytes()
        make_tempfile, chmod = tempfile.NamedTemporaryFile, os.fchmod

        def inherited_file(*args, **kwargs):
            file = make_tempfile(*args, **kwargs)
            chmod(file.fileno(), 0o770)
            return file

        for failure in (PermissionError(1, "ACL"), None):
            with (patch.object(tempfile, "NamedTemporaryFile", inherited_file),
                  patch.object(os, "fchmod", side_effect=failure),
                  patch.object(self.runtime.json, "dump", wraps=json.dump) as dump,
                  self.assertRaises(self.runtime.RuntimeFailure) as result):
                self.runtime.publish_web_link(INTERNAL, link, compact=True)
            self.assertEqual(result.exception.code, "RUNTIME_LINK_TEMP_PERMISSIONS")
            self.assertIn("0770", str(result.exception))
            dump.assert_not_called()
            self.assertEqual(link.read_bytes(), previous)
            self.assertEqual({p.name for p in link.parent.iterdir()}, {"audio", "jvm", "web.json"})

    def test_compact_web_waits_for_replacement_without_loading_old_wide_file(self):
        link = self.config / "web.json"
        link.write_bytes(b"must never be used")
        link.chmod(0o644)
        passwords = {"ipc": "a" * 64, "session": "b" * 64}
        with self.assertRaises(self.runtime.RuntimeFailure):
            self.runtime.read_web_link(link, compact=True)

        def republish(_):
            self.runtime.publish_web_link(passwords, link, compact=True)

        with patch.object(self.runtime.time, "sleep", republish):
            self.assertEqual(self.runtime.wait_web_link(Mock(), link, compact=True), passwords)

    def test_compact_web_starts_from_exchange_without_audio_settings_or_writes(self):
        (self.config / "vocard.env").write_bytes(b"\xff")
        (self.config / "audio").mkdir(mode=0o700)
        (self.config / "jvm").mkdir(mode=0o700)
        link = self.config / "web.json"
        link.write_text(json.dumps({"ipc": "a" * 64, "session": "b" * 64}), encoding="utf-8")
        link.chmod(0o600)
        template = self.config.parent / f"{self.config.name}-nginx"
        self.addCleanup(template.unlink, missing_ok=True)
        template.write_text("# internal IPC configuration\n", encoding="utf-8")
        started = {}

        def start(name, _args, *, env, cwd="/tmp"):
            started[name] = env

        original_entries = sorted(self.config.iterdir())
        with (tempfile.TemporaryDirectory() as nginx,
              patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web-compact", "SPOTIFY_CLIENT_ID": "unused"}, clear=True),
              patch.multiple(self.runtime, CONFIG=self.config, NGINX_IPC_TEMPLATE=template,
                             NGINX_IPC_INCLUDE=Path(nginx) / "nginx-ipc.conf"),
              patch.object(self.runtime, "Supervisor") as supervisor_class):
            supervisor = supervisor_class.return_value
            supervisor.start.side_effect = start
            supervisor.check.side_effect = [None, self.runtime.StopRequested]
            self.assertEqual(self.runtime.main([]), 0)
            self.assertEqual((Path(nginx) / "nginx-ipc.conf").read_bytes(), template.read_bytes())

        self.assertEqual(sorted(self.config.iterdir()), original_entries)
        self.assertEqual(list(started), ["dashboard", "nginx"])
        self.assertEqual(started["dashboard"]["PASSWORD"], "a" * 64)
        self.assertEqual(started["dashboard"]["SECRET_KEY"], "b" * 64)
        self.assertEqual(started["dashboard"]["VOCARD_ROLE"], "web-compact")
        self.assertNotIn("discord-test-token", started["dashboard"].values())
        self.assertNotIn("unused", started["dashboard"].values())

    def test_compact_web_keeps_serving_if_the_jvm_report_directory_becomes_unavailable(self):
        jvm = self.config / "jvm"
        jvm.mkdir(mode=0o700)
        (self.config / "audio").mkdir(mode=0o700)
        link = self.config / "web.json"
        link.write_text(json.dumps({"ipc": "a" * 64, "session": "b" * 64}), encoding="utf-8")
        link.chmod(0o600)
        clock = 0

        def sleep(seconds):
            nonlocal clock
            clock += seconds
            if clock == 0.25:
                jvm.rmdir()
            elif clock == 2.25:
                jvm.mkdir(mode=0o755)
            elif clock == 4.25:
                raise self.runtime.StopRequested

        with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web-compact"}, clear=True),
              patch.object(self.runtime, "CONFIG", self.config),
              patch.object(self.runtime, "prepare_nginx"),
              patch.object(self.runtime, "Supervisor") as supervisor_class,
              patch.object(self.runtime.time, "monotonic", side_effect=lambda: clock),
              patch.object(self.runtime.time, "sleep", side_effect=sleep)):
            self.assertEqual(self.runtime.main([]), 0)
            supervisor = supervisor_class.return_value
            self.assertEqual([call.args[0] for call in supervisor.start.call_args_list], ["dashboard", "nginx"])
            supervisor.close.assert_called_once()

    def test_compact_audio_refuses_an_existing_public_or_linked_exchange(self):
        exchange = self.config / "web"
        outside = self.config / "unrelated"
        outside.mkdir(mode=0o700)
        for mode in ("public", "symlink"):
            with self.subTest(mode=mode):
                if mode == "public":
                    exchange.mkdir(mode=0o755)
                else:
                    exchange.symlink_to(outside, target_is_directory=True)
                with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "audio-compact"}, clear=True),
                      patch.object(self.runtime, "CONFIG", self.config),
                      redirect_stderr(io.StringIO()) as output):
                    self.assertEqual(self.runtime.main([]), 1)
                if mode == "public":
                    self.assertEqual(stat.S_IMODE(exchange.stat().st_mode), 0o755)
                    exchange.rmdir()
                else:
                    self.assertTrue(exchange.is_symlink())
                    self.assertEqual(list(outside.iterdir()), [])
                    exchange.unlink()
                self.assertIn("RUNTIME_LINK_PERMISSIONS", output.getvalue())
                self.assertIn(str(exchange), output.getvalue())

    def test_compact_audio_refuses_a_linked_report_directory_or_key_file(self):
        exchange = self.config / "web"
        exchange.mkdir(mode=0o700)
        outside_directory = self.config / "unrelated"
        outside_directory.mkdir(mode=0o700)
        outside_file = self.config / "unrelated.json"
        outside_file.write_text("untouched", encoding="utf-8")
        outside_file.chmod(0o600)
        for name, target in (("audio", outside_directory), ("jvm", outside_directory), ("web.json", outside_file)):
            with self.subTest(name=name):
                path = exchange / name
                if path.is_dir():
                    path.rmdir()
                path.symlink_to(target, target_is_directory=target.is_dir())
                with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "audio-compact"}, clear=True),
                      patch.object(self.runtime, "CONFIG", self.config),
                      redirect_stderr(io.StringIO()) as output):
                    self.assertEqual(self.runtime.main([]), 1)
                self.assertTrue(path.is_symlink())
                path.unlink()
                self.assertIn("RUNTIME_LINK_PERMISSIONS", output.getvalue())
                self.assertIn(str(path), output.getvalue())
        self.assertEqual(list(outside_directory.iterdir()), [])
        self.assertEqual(outside_file.read_text(encoding="utf-8"), "untouched")

    def test_compact_web_rejects_an_unsafe_key_without_reading_it(self):
        secret = self.config / "outside.json"
        secret.write_text(json.dumps({"ipc": "a" * 64, "session": "b" * 64}), encoding="utf-8")
        secret.chmod(0o600)
        link = self.config / "web.json"
        for link_type in ("symlink", "hardlink"):
            with self.subTest(link_type=link_type):
                if link_type == "symlink":
                    link.symlink_to(secret)
                else:
                    os.link(secret, link)
                with (patch.dict(os.environ, PUBLIC | {"VOCARD_ROLE": "web-compact"}, clear=True),
                      patch.object(self.runtime, "CONFIG", self.config),
                      redirect_stderr(io.StringIO()) as output):
                    self.assertEqual(self.runtime.main([]), 1)
                link.unlink()
                self.assertIn("RUNTIME_LINK_PERMISSIONS", output.getvalue())
                self.assertIn(str(link), output.getvalue())
                self.assertNotIn("a" * 64, output.getvalue())

    def test_compact_health_uses_the_same_probes_as_the_legacy_split(self):
        for role, audio in (("audio-compact", True), ("web-compact", False)):
            with (self.subTest(role=role), patch.dict(os.environ, {"VOCARD_ROLE": role}),
                  patch.object(self.runtime, "load_secrets", return_value=INTERNAL) as load_secrets,
                  patch.object(self.runtime, "mongo_ready", side_effect=lambda password: password == "app-secret"),
                  patch.object(self.runtime, "tcp_ready", side_effect=lambda port: port == 8001),
                  patch.object(self.runtime, "http_ready") as http_ready):
                expected = ([(2333, "/version")] if audio else
                            [(8000, "/health"), (8080, "/health"), (8000, "/internal/ready")])
                http_ready.side_effect = lambda port, path, headers=None: (port, path) in expected
                self.assertEqual(self.runtime.main(["health"]), 0)
                self.assertEqual(load_secrets.call_count, int(audio))
                self.assertEqual([call.args[:2] for call in http_ready.call_args_list], expected)

    def test_compact_reports_use_only_the_fixed_directories_for_each_role(self):
        report = RUNTIME_PATH.parents[1] / "src" / "bot" / "audio_report.py"
        for role, expected in ((" audio-compact ", ("/config/web/audio", "/config/web/jvm")),
                               ("web-compact", ("/config/audio", "/config/jvm")),
                               ("all", ("/tmp/vocard-audio", "/tmp/vocard-jvm"))):
            with (self.subTest(role=role),
                  patch.dict(os.environ, {"VOCARD_ROLE": role, "VOCARD_REPORT_DIR": "/untrusted"}, clear=True)):
                spec = importlib.util.spec_from_file_location("vocard_audio_report", report)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self.assertEqual((str(module.REPORT_DIR), str(module.JVM_DIR)), expected)


    def test_credentials_keep_identity_and_restrict_access(self):
        with self.runtime.lock_config(self.config):
            first = self.runtime.load_secrets(self.config, create=True)
        with self.runtime.lock_config(self.config):
            second = self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(first, second)
        self.assertEqual(len(set(first.values())), 5)
        self.assertTrue(all(len(value) == 64 for value in first.values()))
        self.assertEqual(stat.S_IMODE((self.config / ".runtime-secrets.json").stat().st_mode), 0o600)

    def test_restart_reuses_credentials_with_owner_only_execute_bit(self):
        first = self.runtime.load_secrets(self.config, create=True)
        path = self.config / ".runtime-secrets.json"
        path.chmod(0o700)
        original = path.read_bytes()
        (self.config / "db").mkdir()
        (self.config / "db" / "WiredTiger").touch()

        with self.runtime.lock_config(self.config):
            self.assertEqual(self.runtime.load_secrets(self.config, create=True), first)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)

    def test_health_reads_credentials_with_owner_only_execute_bit(self):
        passwords = self.runtime.load_secrets(self.config, create=True)
        (self.config / ".runtime-secrets.json").chmod(0o700)
        with (patch.object(self.runtime, "CONFIG", self.config),
              patch.object(self.runtime, "mongo_ready", return_value=True) as mongo_ready,
              patch.object(self.runtime, "tcp_ready", return_value=True),
              patch.object(self.runtime, "http_ready", return_value=True)):
            self.assertEqual(self.runtime.main(["health"]), 0)
        mongo_ready.assert_called_once_with(passwords["mongo_app"])

    def test_refuses_secrets_with_modes_outside_the_two_private_modes(self):
        path = self.config / ".runtime-secrets.json"
        data = b"invalid-secret-fixture"
        path.write_bytes(data)
        for mode in (0o770, 0o660, 0o644, 0o755, 0o400, 0o4600):
            with self.subTest(mode=oct(mode)):
                path.chmod(mode)
                with self.assertRaises(self.runtime.RuntimeFailure) as result:
                    self.runtime.load_secrets(self.config, create=True)
                self.assertEqual(result.exception.code, "RUNTIME_SECRETS_PERMISSIONS")
                self.assertNotIn(data.decode(), str(result.exception))
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)

    def test_refuses_secrets_owned_by_another_user(self):
        path = self.config / ".runtime-secrets.json"
        path.write_text("invalid-secret-fixture", encoding="utf-8")
        path.chmod(0o600)
        with (patch.object(os, "geteuid", return_value=path.stat().st_uid + 1),
              self.assertRaises(self.runtime.RuntimeFailure) as result):
            self.runtime.load_secrets(self.config)
        self.assertEqual(result.exception.code, "RUNTIME_SECRETS_PERMISSIONS")

    def test_checks_a_new_file_before_writing_credentials(self):
        make_tempfile = tempfile.NamedTemporaryFile
        set_mode = os.fchmod

        def wide_tempfile(*args, **kwargs):
            file = make_tempfile(*args, **kwargs)
            set_mode(file.fileno(), 0o770)
            return file

        with (patch.object(tempfile, "NamedTemporaryFile", side_effect=wide_tempfile),
              patch.object(os, "fchmod", wraps=set_mode) as chmod,
              patch.object(self.runtime.json, "dump", wraps=self.runtime.json.dump) as dump,
              self.assertRaises(self.runtime.RuntimeFailure) as result):
            self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(result.exception.code, "RUNTIME_SECRETS_PERMISSIONS")
        chmod.assert_not_called()
        dump.assert_not_called()
        self.assertEqual(list(self.config.iterdir()), [])

    def test_creates_credentials_when_filesystem_reports_0700(self):
        make_tempfile = tempfile.NamedTemporaryFile
        set_mode = os.fchmod

        def private_tempfile(*args, **kwargs):
            file = make_tempfile(*args, **kwargs)
            set_mode(file.fileno(), 0o700)
            return file

        with patch.object(tempfile, "NamedTemporaryFile", side_effect=private_tempfile):
            passwords = self.runtime.load_secrets(self.config, create=True)
        path = self.config / ".runtime-secrets.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        self.assertEqual(self.runtime.load_secrets(self.config), passwords)

    def test_refuses_symbolic_link_to_other_credentials(self):
        target = self.config / "other.json"
        target.write_text("invalid-secret-fixture", encoding="utf-8")
        target.chmod(0o600)
        path = self.config / ".runtime-secrets.json"
        path.symlink_to(target)
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(result.exception.code, "RUNTIME_SECRETS_IO")
        self.assertTrue(path.is_symlink())

    def test_health_rejects_fifo_without_waiting_for_a_writer(self):
        os.mkfifo(self.config / ".runtime-secrets.json", mode=0o600)
        script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import run
run.CONFIG = Path(sys.argv[2])
sys.exit(run.main(["health"]))
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(RUNTIME_PATH.parent), str(self.config)],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("RUNTIME_SECRETS_PERMISSIONS", result.stderr)

    def test_refuses_to_replace_missing_credentials_for_existing_database(self):
        (self.config / "db").mkdir()
        (self.config / "db" / "WiredTiger").touch()
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(result.exception.code, "RUNTIME_SECRETS_MISSING")
        self.assertFalse((self.config / ".runtime-secrets.json").exists())

    def lavalink_args(self, path):
        supervisor = Mock()
        supervisor.check.side_effect = self.runtime.StopRequested
        values = self.runtime.load_settings(self.config, PUBLIC)
        with (patch.object(self.runtime, "CONFIG", self.config),
              patch.object(self.runtime, "LAVALINK_PAUSE_LOG", path, create=True),
              patch.object(self.runtime, "load_secrets", return_value=INTERNAL),
              patch.object(self.runtime, "initialize_mongo"),
              self.assertRaises(self.runtime.StopRequested)):
            self.runtime.serve(supervisor, values)
        [args] = [call.args[1] for call in supervisor.start.call_args_list if call.args[0] == "lavalink"]
        return args

    def test_lavalink_starts_with_bounded_pause_logging(self):
        path = self.config / "vocard-jvm" / "pauses.log"
        self.assertEqual(self.lavalink_args(path), ["java", "-Xmx1G", "-Xlog:async",
                                                  f"-Xlog:gc=info,safepoint=info:file={path}:utctime,tags:"
                                                  "filecount=1,filesize=512K", "-jar", "Lavalink.jar"])
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(list(path.parent.iterdir()), [])

    def test_lavalink_starts_when_pause_log_directory_cannot_be_written(self):
        path = self.config / "vocard-jvm" / "pauses.log"
        output = io.StringIO()
        with (patch.object(tempfile, "NamedTemporaryFile", side_effect=PermissionError("private-detail")),
              redirect_stderr(output)):
            self.assertEqual(self.lavalink_args(path), ["java", "-Xmx1G", "-jar", "Lavalink.jar"])
        self.assertIn("RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE", output.getvalue())
        self.assertNotIn("private-detail", output.getvalue())

    def test_lavalink_pause_logging_refuses_links_in_each_output_path(self):
        target = self.config / "untouched"
        target.write_bytes(b"outside logging")
        for name in ("directory", "pauses.log", "pauses.log.0"):
            with self.subTest(name=name):
                path = self.config / name / "pauses.log"
                if name == "directory":
                    path.parent.symlink_to(self.config, target_is_directory=True)
                else:
                    path.parent.mkdir(mode=0o700)
                    (path.parent / name).symlink_to(target)
                with redirect_stderr(io.StringIO()) as output:
                    self.assertEqual(self.lavalink_args(path), ["java", "-Xmx1G", "-jar", "Lavalink.jar"])
                self.assertIn("RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE", output.getvalue())
        self.assertEqual(target.read_bytes(), b"outside logging")

    def test_lavalink_pause_logging_requires_a_private_directory_owned_by_the_runtime(self):
        directory = self.config / "vocard-jvm"
        directory.mkdir(mode=0o755)
        path = directory / "pauses.log"
        fallback = ["java", "-Xmx1G", "-jar", "Lavalink.jar"]
        with redirect_stderr(io.StringIO()) as output:
            self.assertEqual(self.lavalink_args(path), fallback)
        self.assertIn("RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE", output.getvalue())
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o755)
        directory.chmod(0o700)
        with patch.object(os, "geteuid", return_value=directory.stat().st_uid + 1), redirect_stderr(io.StringIO()) as output:
            self.assertEqual(self.lavalink_args(path), fallback)
        self.assertIn("RUNTIME_LAVALINK_PAUSE_LOG_UNAVAILABLE", output.getvalue())

    def test_health_fails_while_dashboard_has_no_ipc_connection(self):
        def healthy_http(port, path, headers=None):
            return (port, path) in ((2333, "/version"), (8000, "/health"), (8080, "/health"))

        with (patch.object(self.runtime, "load_secrets", return_value=INTERNAL),
              patch.object(self.runtime, "mongo_ready", return_value=True),
              patch.object(self.runtime, "tcp_ready", return_value=True),
              patch.object(self.runtime, "http_ready", side_effect=healthy_http)):
            with self.assertRaises(self.runtime.RuntimeFailure) as result:
                self.runtime.health()
        self.assertEqual(result.exception.code, "RUNTIME_HEALTH_BOT_IPC")

    def test_only_web_children_run_with_lower_cpu_priority(self):
        for name in ("nginx", "dashboard", "bot", "lavalink"):
            with self.subTest(name=name):
                supervisor = self.runtime.Supervisor()
                marker = self.config / name
                command = [sys.executable, "-c",
                           "import os,sys,pathlib; pathlib.Path(sys.argv[1]).write_text(str(os.nice(0)))",
                           str(marker)]
                process = supervisor.start(name, command, env={})
                self.assertEqual(process.wait(timeout=5), 0)
                offset = 5 if name in ("nginx", "dashboard") else 0
                self.assertEqual(int(marker.read_text()), min(19, os.nice(0) + offset))

    def test_reports_early_child_exit_even_if_its_exit_status_is_zero(self):
        supervisor = self.runtime.Supervisor()
        self.addCleanup(supervisor.close)
        process = supervisor.start("bot", [sys.executable, "-c", "pass"], env={})
        self.assertEqual(process.wait(timeout=3), 0)
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            supervisor.check()
        self.assertEqual(result.exception.code, "RUNTIME_BOT_EXITED")

    def test_completed_cipher_preparation_is_reaped_without_a_service_failure(self):
        supervisor = self.runtime.Supervisor()
        self.addCleanup(supervisor.close)
        process = supervisor.start("cipher_install", [sys.executable, "-c", "pass"], env={})
        supervisor.wait_task("cipher_install", timeout=3)
        self.assertEqual(process.returncode, 0)
        supervisor.check()

    def test_shutdown_delivers_sigterm_and_waits_for_child_cleanup(self):
        supervisor = self.runtime.Supervisor()
        self.addCleanup(supervisor.close)
        marker = self.config / "state"
        script = """
import signal
import sys
from pathlib import Path

marker = Path(sys.argv[1])
def finish(*_):
    marker.write_text('stopped')
    raise SystemExit(0)
signal.signal(signal.SIGTERM, finish)
marker.write_text('ready')
signal.pause()
"""
        process = supervisor.start("bot", [sys.executable, "-c", script, str(marker)], env={})
        deadline = time.monotonic() + 3
        while (not marker.exists() or marker.read_text() != "ready") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(marker.read_text(), "ready")
        supervisor.request_stop(signal.SIGTERM, None)
        with self.assertRaises(self.runtime.StopRequested):
            supervisor.check()
        supervisor.close()
        self.assertEqual(process.returncode, 0)
        self.assertEqual(marker.read_text(), "stopped")

    def test_shutdown_warns_once_and_names_all_forced_service_exits(self):
        supervisor = self.runtime.Supervisor()
        self.addCleanup(supervisor.close)
        script = """
import signal
import sys
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
signal.alarm(2)
Path(sys.argv[1]).touch()
signal.pause()
"""
        processes = []
        markers = [self.config / name for name in ("bot", "lavalink")]
        for marker in markers:
            processes.append(supervisor.start(marker.name, [sys.executable, "-c", script, str(marker)], env={}))
        deadline = time.monotonic() + 1
        while not all(marker.exists() for marker in markers) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(all(marker.exists() for marker in markers))
        output = io.StringIO()
        with patch.object(self.runtime, "SHUTDOWN_GRACE_SECONDS", 0.1, create=True), redirect_stderr(output):
            supervisor.close()
        self.assertEqual([process.returncode for process in processes], [-signal.SIGKILL, -signal.SIGKILL])
        self.assertEqual(output.getvalue().count("RUNTIME_STOP_FORCED"), 1)
        self.assertIn("lavalink, bot", output.getvalue())


if __name__ == "__main__":
    unittest.main()
