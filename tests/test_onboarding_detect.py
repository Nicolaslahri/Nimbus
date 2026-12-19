"""Setup detection (nimbus_onboarding.detect): no real OS calls; sockets, filesystem and PATH are mocked or temporary."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from nimbus_onboarding import detect  # noqa: E402

REAL_PROBE = detect.probe_ports
SECRET = "sk-test-0123456789abcdefSECRETVALUE"


def write_login(home, **oauth):
    d = Path(home) / ".claude"
    d.mkdir(exist_ok=True)
    (d / ".credentials.json").write_text(json.dumps({"claudeAiOauth": oauth}))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        detect.invalidate()
        detect.EXTERNAL.clear()
        detect.HOOKS.update({"api_keys": lambda: [], "servers": lambda: 0, "log_path": None, "config_dir": None})
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "CLAUDE_CONFIG_DIR": "", "ANTHROPIC_API_KEY": ""})
        self.env.start()
        os.environ.pop("CLAUDE_CONFIG_DIR")
        os.environ.pop("ANTHROPIC_API_KEY")
        self.addCleanup(self.env.stop)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(detect.invalidate)
        # no real PATH lookup, no real sockets
        p = mock.patch.object(detect.shutil, "which", return_value=None)
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        p = mock.patch.object(detect, "probe_ports", return_value=[])
        self.probe = p.start(); self.addCleanup(p.stop)  # noqa: E702


class ClaudeLogin(Base):
    def test_missing_file(self):
        self.assertEqual(detect.claude_login(self.home), {"valid": False, "reason": "missing"})

    def test_file_exists_but_garbage(self):
        d = Path(self.home, ".claude"); d.mkdir()
        (d / ".credentials.json").write_text("{not json")
        self.assertEqual(detect.claude_login(self.home)["reason"], "unreadable")

    def test_file_exists_but_empty_login(self):
        write_login(self.home)
        self.assertEqual(detect.claude_login(self.home)["reason"], "empty")
        write_login(self.home, accessToken="  ")
        self.assertFalse(detect.claude_login(self.home)["valid"])

    def test_valid_login(self):
        write_login(self.home, accessToken="a", refreshToken="r", expiresAt=(time.time() + 3600) * 1000)
        self.assertTrue(detect.claude_login(self.home)["valid"])

    def test_expired_access_token_renews_with_refresh_token(self):
        write_login(self.home, accessToken="a", refreshToken="r", expiresAt=(time.time() - 60) * 1000,
                    refreshTokenExpiresAt=(time.time() + 86400) * 1000)
        self.assertTrue(detect.claude_login(self.home)["valid"])

    def test_expired_everything(self):
        write_login(self.home, accessToken="a", refreshToken="r", expiresAt=(time.time() - 60) * 1000,
                    refreshTokenExpiresAt=(time.time() - 30) * 1000)
        self.assertEqual(detect.claude_login(self.home)["reason"], "expired")
        write_login(self.home, accessToken="a", expiresAt=(time.time() - 60) * 1000)  # no refresh token
        self.assertEqual(detect.claude_login(self.home)["reason"], "expired")

    def test_never_returns_tokens(self):
        write_login(self.home, accessToken="TOKEN-ABC", refreshToken="TOKEN-DEF", expiresAt=(time.time() + 9) * 1000)
        self.assertNotIn("TOKEN", json.dumps(detect.claude_login(self.home)))


class Brain(Base):
    def cli(self, found=True, login=True):
        if found:
            p = mock.patch.object(detect, "find_claude", return_value="/bin/claude")
        else:
            p = mock.patch.object(detect, "find_claude", return_value=None)
        p.start(); self.addCleanup(p.stop)  # noqa: E702
        if login:
            write_login(self.home, accessToken="a", refreshToken="r", expiresAt=(time.time() + 3600) * 1000)

    def test_nothing(self):
        self.cli(found=False, login=False)
        r = detect.run_check("brain")
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["data"]["via"], [])

    @unittest.skipIf(sys.platform == "win32", "fixture fakes a POSIX home and a KDE desktop")

    def test_claude_cli_and_good_login(self):
        self.cli()
        r = detect.run_check("brain")
        self.assertEqual((r["status"], r["data"]["via"]), ("ok", ["claude"]))

    def test_login_file_without_cli_is_not_a_brain(self):
        self.cli(found=False)
        self.assertEqual(detect.run_check("brain")["status"], "fail")

    def test_cli_with_expired_login_is_not_a_brain_and_offers_sign_in(self):
        self.cli(login=False)
        write_login(self.home, accessToken="a", expiresAt=1000)
        r = detect.run_check("brain")
        self.assertEqual(r["status"], "fail")
        self.assertEqual(r["fix"]["do"], "signin")
        self.assertEqual(detect.run_check("claude_cli")["status"], "warn")

    def test_api_key_alone(self):
        self.cli(found=False, login=False)
        detect.HOOKS["api_keys"] = lambda: ["OpenAI"]
        r = detect.run_check("brain")
        self.assertEqual((r["status"], r["data"]["via"]), ("ok", ["key"]))
        self.assertIn("OpenAI", r["detail"])

    def test_local_server_alone(self):
        self.cli(found=False, login=False)
        self.probe.return_value = [{"name": "Ollama", "port": 11434}]
        r = detect.run_check("brain")
        self.assertEqual((r["status"], r["data"]["via"]), ("ok", ["local"]))
        self.assertIn("Ollama", r["detail"])

    def test_configured_server(self):
        self.cli(found=False, login=False)
        detect.HOOKS["servers"] = lambda: 1
        self.assertEqual(detect.run_check("brain")["data"]["via"], ["server"])

    def test_hook_failure_is_survivable(self):
        self.cli(found=False, login=False)
        detect.HOOKS["api_keys"] = mock.Mock(side_effect=RuntimeError("boom"))
        self.assertEqual(detect.run_check("brain")["status"], "fail")


class Probe(unittest.TestCase):
    def test_ports_probed_in_parallel_with_400ms_timeout(self):
        seen, lock = [], threading.Lock()

        class FakeSock:
            def __init__(self, *a):
                self.t = None
            def settimeout(self, t):
                self.t = t
            def connect_ex(self, addr):
                time.sleep(0.2)
                with lock:
                    seen.append((addr, self.t))
                return 0 if addr[1] in (11434, 8080) else 111
            def close(self):
                pass
        with mock.patch.object(detect.socket, "socket", FakeSock):
            t = time.time()
            hits = detect.probe_ports()
            took = time.time() - t
        self.assertEqual(sorted(h["port"] for h in hits), [8080, 11434])
        self.assertEqual({a for a, _ in seen}, {("127.0.0.1", p) for p in (8080, 11434, 1234, 5001)})
        self.assertEqual({t for _, t in seen}, {0.4})
        self.assertLess(took, 0.5)  # four 200 ms probes ran side by side, not one after another


class Builtins(Base):
    @unittest.skipIf(sys.platform == "win32", "fixture fakes a POSIX home and a KDE desktop")
    def test_os_desktop_python_log(self):
        with mock.patch.dict(os.environ, {"XDG_CURRENT_DESKTOP": "KDE", "XDG_SESSION_TYPE": "wayland"}):
            os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
            self.assertEqual(detect.check_desktop()["data"]["name"], "kde")
            self.assertIn("wayland", detect.check_os()["detail"])
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}):
            self.assertEqual(detect.check_desktop()["data"]["name"], "hyprland")
        self.assertEqual(detect.check_python()["detail"], sys.executable)
        log = Path(self.home, "nimbus.log")
        detect.HOOKS["log_path"] = str(log)
        self.assertEqual(detect.check_install_log()["status"], "todo")
        log.write_text("x")
        self.assertEqual(detect.check_install_log()["status"], "ok")
        self.assertEqual(detect.check_install_log()["detail"], str(log))

    def test_all_part_checks_missing(self):
        r = detect.run_all(force=True)
        for cid in detect.PART_CHECKS:
            self.assertEqual((r[cid]["status"], r[cid]["detail"], r[cid]["checked"]), ("todo", "not checked", False), cid)
        self.assertEqual(set(r), set(detect.ALL_IDS))

    def test_part_checks_are_used_when_loaded(self):
        detect.EXTERNAL["mic"] = lambda: {"status": "ok", "detail": "Built-in mic", "fix": None}
        detect.EXTERNAL["hotkeys"] = lambda: {"status": "warn", "detail": "taken", "fix": {"label": "Change", "do": "x"}}
        r = detect.run_all(force=True)
        self.assertEqual(r["mic"]["status"], "ok")
        self.assertEqual(r["hotkeys"]["fix"]["label"], "Change")
        self.assertEqual(r["talkback"]["detail"], "not checked")

    def test_a_crashing_or_garbage_check_cannot_break_the_run(self):
        detect.EXTERNAL["mic"] = mock.Mock(side_effect=RuntimeError("/home/x/secret path"))
        detect.EXTERNAL["talkback"] = lambda: "nonsense"
        r = detect.run_all(force=True)
        self.assertEqual(r["mic"]["status"], "warn")
        self.assertNotIn("secret path", r["mic"]["detail"])
        self.assertEqual(r["talkback"]["status"], "warn")

    def test_detail_is_redacted(self):
        detect.EXTERNAL["mic"] = lambda: {"status": "fail", "detail": f"bad key {SECRET} here", "fix": None}
        self.assertNotIn(SECRET, detect.run_all(force=True)["mic"]["detail"])


class CacheAndSpeed(Base):
    def test_cache_for_five_seconds_then_expires(self):
        now = [100.0]
        detect.clock = lambda: now[0]
        self.addCleanup(setattr, detect, "clock", time.monotonic)
        calls = []
        detect.EXTERNAL["mic"] = lambda: calls.append(1) or {"status": "ok", "detail": "", "fix": None}
        detect.run_check("mic"); detect.run_check("mic")  # noqa: E702
        self.assertEqual(len(calls), 1)
        now[0] += 4.9
        detect.run_check("mic")
        self.assertEqual(len(calls), 1)
        now[0] += 0.2
        detect.run_check("mic")
        self.assertEqual(len(calls), 2)
        detect.run_check("mic", force=True)
        self.assertEqual(len(calls), 3)

    def test_run_all_uses_cache(self):
        detect.run_all()
        self.probe.reset_mock()
        detect.run_all()
        self.probe.assert_not_called()
        detect.invalidate(["local_servers"])
        detect.run_all()
        self.probe.assert_called_once()

    def test_cold_run_is_fast(self):
        t = time.time()
        detect.run_all(force=True)
        self.assertLess(time.time() - t, 0.15)

    def test_slow_check_reports_checking_and_does_not_block(self):
        gate = threading.Event()
        detect.EXTERNAL["mic"] = lambda: (gate.wait(5), {"status": "ok", "detail": "", "fix": None})[1]
        self.addCleanup(gate.set)
        with mock.patch.object(detect, "BUDGET", 0.2):
            t = time.time()
            r = detect.run_all(force=True)
        self.assertLess(time.time() - t, 1)
        self.assertEqual(r["mic"]["status"], "checking")
        self.assertEqual(r["os"]["status"], "ok")
        gate.set()
        time.sleep(0.2)
        self.assertEqual(detect.cached()["mic"]["status"], "ok")

    def test_cached_never_runs_anything(self):
        r = detect.cached()
        self.assertTrue(all(v["status"] == "checking" for v in r.values()))
        self.probe.assert_not_called()


class NoNetwork(Base):
    def test_a_full_run_only_ever_dials_loopback(self):
        dialled = []

        class S:
            def settimeout(self, t): pass
            def connect_ex(self, a):
                dialled.append(a)
                return 1
            def close(self): pass
        boom = mock.Mock(side_effect=AssertionError("network call during detection"))
        with mock.patch.object(detect, "probe_ports", REAL_PROBE), \
                mock.patch.object(detect.socket, "socket", lambda *a: S()), \
                mock.patch.object(detect.socket, "getaddrinfo", boom), \
                mock.patch.object(detect.socket, "create_connection", boom):
            detect.run_all(force=True)
        self.assertEqual(len(dialled), 4)
        self.assertTrue(all(host == "127.0.0.1" for host, _ in dialled))


if __name__ == "__main__":
    unittest.main()
