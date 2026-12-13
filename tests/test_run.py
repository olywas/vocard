import importlib.util
import io
import os
import signal
import stat
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch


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
        self.assertEqual(env["bot"]["HAS_SPOTIFY_SECRET"], "1")
        self.assertEqual(env["bot"]["PYTHONPATH"], "/opt/bot-deps")
        self.assertEqual(env["bot"]["MONGODB_URL"],
                         "mongodb://vocard:app-secret@127.0.0.1:27017/vocard?authSource=vocard")
        self.assertEqual(env["dashboard"]["CLIENT_SECRET_ID"], "oauth-test-secret")
        self.assertEqual(env["dashboard"]["REDIRECT_URL"], "https://music.example.test/callback")
        self.assertEqual(env["dashboard"]["PYTHONPATH"], "/opt/dashboard-deps")
        self.assertEqual(env["lavalink"]["SPOTIFY_CLIENT_SECRET"], "spotify-secret")
        for name, child_env in env.items():
            with self.subTest(child=name):
                self.assertNotIn("root-secret", "\n".join(child_env.values()))
                self.assertNotIn("PRIVATE_VARIABLE", child_env)
                for owner, value in (("bot", "discord-test-token"), ("dashboard", "oauth-test-secret"),
                                     ("lavalink", "spotify-secret")):
                    if name != owner:
                        self.assertNotIn(value, child_env.values())

    def test_credentials_keep_identity_and_restrict_access(self):
        with self.runtime.lock_config(self.config):
            first = self.runtime.load_secrets(self.config, create=True)
        with self.runtime.lock_config(self.config):
            second = self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(first, second)
        self.assertEqual(len(set(first.values())), 5)
        self.assertTrue(all(len(value) == 64 for value in first.values()))
        self.assertEqual(stat.S_IMODE((self.config / ".runtime-secrets.json").stat().st_mode), 0o600)

    def test_refuses_to_replace_missing_credentials_for_existing_database(self):
        (self.config / "db").mkdir()
        (self.config / "db" / "WiredTiger").touch()
        with self.assertRaises(self.runtime.RuntimeFailure) as result:
            self.runtime.load_secrets(self.config, create=True)
        self.assertEqual(result.exception.code, "RUNTIME_SECRETS_MISSING")
        self.assertFalse((self.config / ".runtime-secrets.json").exists())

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
