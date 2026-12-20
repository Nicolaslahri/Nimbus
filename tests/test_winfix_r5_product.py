"""winfix-r5: the product fixes from the laptop's final-build report (tz fallback, redaction, learning.db, wallet over
loopback TCP, undo stamps, verify of Store apps, circle-ask trigger, git-dir removal, QML load log handler, ASR load time)."""
import os
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class Redaction(unittest.TestCase):
    def test_basic_digest_negotiate_credentials_are_blanked(self):
        import guard
        for scheme in ("Basic", "Digest", "Negotiate", "Token", "Bearer"):
            for blunt in (False, True):
                out = guard.redact(f"Authorization: {scheme} dXNlcjpwYXNzd29yZA==", blunt=blunt)
                self.assertNotIn("dXNlcjpwYXNzd29yZA", out, (scheme, blunt))


class TimeZoneFallback(unittest.TestCase):
    def test_utc_works_without_tzdata(self):
        from zoneinfo import ZoneInfoNotFoundError
        from scheduler import engine
        with mock.patch.object(engine, "ZoneInfo", side_effect=ZoneInfoNotFoundError("UTC")):
            self.assertEqual(engine.get_tz("UTC").utcoffset(None).total_seconds(), 0)
            with self.assertRaises(engine.ValidationError):
                engine.get_tz("Mars/Olympus")


class LearningCorrupt(unittest.TestCase):
    def test_a_corrupt_db_is_moved_aside_and_learning_stays_on(self):
        from learning import core
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "learning"))
            with open(os.path.join(d, "learning", "learn.db"), "wb") as f:
                f.write(b"this is not a database" * 400)
            closed = []
            real_close = core.Store.close
            with mock.patch.object(core.Store, "close", lambda self: (closed.append(1), real_close(self))[1]):
                s = core.Store.open(d)
            try:
                self.assertTrue(closed, "the broken file's connection was never closed")
                names = os.listdir(os.path.join(d, "learning"))
                self.assertTrue(any(".corrupt-" in n for n in names), names)
                self.assertIsNotNone(s.db.execute("select count(*) from sqlite_master").fetchone())
            finally:
                s.close()


class WalletLoopback(unittest.TestCase):
    def test_service_answers_over_loopback_tcp(self):
        from wallet import service as sv
        from wallet.audit import AuditLog

        class Backend:
            def status(self):
                return {"state": "locked"}
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"NIMBUS_WALLET_TCP": "1", "NIMBUS_WALLET_RUNTIME": d}):
            self.assertTrue(sv.use_tcp())
            self.assertTrue(sv.socket_path().endswith("wallet.port"))
            svc = sv.WalletService(Backend(), audit=AuditLog(os.path.join(d, "audit.jsonl")))
            srv, _t = sv.serve(svc)
            try:
                self.assertTrue(os.path.exists(sv.socket_path()))
                r = sv.WalletClient(svc.tokens["daemon"]).call("status")
                self.assertTrue(r["locked"])
                with self.assertRaises(sv.WalletRPCError):
                    sv.WalletClient("wrong-token").call("status")
            finally:
                srv.close()

    def test_client_reports_unreachable_service(self):
        from wallet import service as sv
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "wallet.port")
            Path(p).write_text("garbage")
            with self.assertRaises(Exception) as cm:
                sv.WalletClient("t", path=p).call("status")
            self.assertIn("unreachable", str(cm.exception))


class UndoStamps(unittest.TestCase):
    def test_stamps_never_repeat_inside_one_clock_tick(self):
        from editing import core
        with mock.patch.object(core.time, "time", return_value=1000.0):
            a, b, c = core.stamp(), core.stamp(), core.stamp()
        self.assertLess(a, b)
        self.assertLess(b, c)


class VerifyStoreApps(unittest.TestCase):
    def test_open_passes_when_the_app_window_is_new_even_if_not_in_front(self):
        import verify
        before = {"active": {"id": "1", "app": "chrome", "title": "x"}, "windows": {"1": ("chrome", "x")}}
        after = {"active": {"id": "1", "app": "chrome", "title": "x"},
                 "windows": {"1": ("chrome", "x"), "9": ("Calculator", "Calculator")}}
        exp = verify.expect({"do": "open", "target": "calculator"}, before)
        self.assertTrue(verify.check(exp, after).ok)
        # nothing new: still a failure
        self.assertFalse(verify.check(exp, {"active": after["active"], "windows": before["windows"]}).ok)


class CircleAsk(unittest.TestCase):
    def test_naming_a_control_is_a_drawing_not_a_region_pick(self):
        import region_ask as ra
        self.assertIsNone(ra.match_trigger("circle the calculator equals button"))
        self.assertIsNone(ra.match_trigger("highlight the save button"))
        self.assertEqual(ra.match_trigger("circle this"), "")
        self.assertEqual(ra.match_trigger("circle"), "")
        self.assertEqual(ra.match_trigger("circle it and translate"), "translate")

    def test_the_a11y_resolver_drops_the_role_word(self):
        from drawing.resolve_a11y import A11yResolver, Node
        from drawing.geometry import Box
        n = Node(id="0.1", role="button", name="Equals", box=Box(10, 10, 40, 40, "s", "a11y"), states=[])
        self.assertEqual(len(A11yResolver([n]).named("the equals button")), 1)
        self.assertEqual(len(A11yResolver([n]).named("equals")), 1)


class ReadOnlyGitDir(unittest.TestCase):
    def test_rmtree_force_removes_readonly_files(self):
        import skillpacks
        with tempfile.TemporaryDirectory() as d:
            g = Path(d) / ".git" / "objects"
            g.mkdir(parents=True)
            f = g / "pack"
            f.write_bytes(b"x")
            os.chmod(f, stat.S_IREAD)
            skillpacks._rmtree_force(str(Path(d) / ".git"))
            self.assertFalse((Path(d) / ".git").exists())


class ScrubbedEnv(unittest.TestCase):
    def test_values_are_strings(self):
        from repo_setup import safety
        env = safety.scrubbed_env(Path("/tmp/x"))
        self.assertTrue(all(isinstance(v, str) for v in env.values()))


class QtLoadHandler(unittest.TestCase):
    def test_the_python_handler_is_off_while_qml_loads(self):
        qt_core = __import__("PySide6.QtCore", fromlist=["x"])
        sys.path.insert(0, str(ROOT / "windows"))
        try:
            import qt_quiet
        finally:
            sys.path.remove(str(ROOT / "windows"))
        calls = []
        h = lambda *a: None  # noqa: E731
        with mock.patch.object(qt_core, "qInstallMessageHandler", side_effect=lambda x: calls.append(x)):
            qt_quiet.register(h)
            try:
                with qt_quiet.quiet_load():
                    self.assertEqual(calls, [None])
                self.assertEqual(calls, [None, h])
            finally:
                qt_quiet.register(None)

    def test_the_bar_loads_its_qml_inside_the_quiet_block(self):
        src = (ROOT / "windows" / "bar.py").read_text("utf-8")
        i = src.index("view.setSource(QUrl.fromLocalFile(str(qml)))")
        self.assertIn("qt_quiet.quiet_load()", src[i - 200:i])

    def test_no_property_named_palette_on_the_shell_roots(self):
        for rel in ("shell/shell.qml", "windows/bar.qml"):
            txt = (ROOT / rel).read_text("utf-8")
            self.assertNotIn("property var palette:", txt, rel)   # it overrides QQuickItem.palette and warns


class AsrLoadTime(unittest.TestCase):
    def test_loader_gets_longer_than_the_boot_budget(self):
        from voice.listening import asr_pool
        self.assertGreaterEqual(asr_pool.LOAD_MIN_S, 300.0)


if __name__ == "__main__":
    unittest.main()
