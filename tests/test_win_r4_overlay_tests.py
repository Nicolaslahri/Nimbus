"""winfix-r4:overlay-tests: overlay expiry, first-chance crash logging, NIMBUS_LOG precedence, script mode."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


class OverlayExpiry(unittest.TestCase):
    def test_delegate_does_not_touch_bridge_directly(self):
        qml = (ROOT / "windows" / "overlay.qml").read_text("utf-8")
        line = next(l for l in qml.splitlines() if "onExpired:" in l)
        self.assertNotIn("bridge.", line)
        self.assertIn("root.drawingExpired(did)", line)
        fn = next(l for l in qml.splitlines() if "function drawingExpired" in l)
        self.assertIn('typeof bridge !== "undefined"', fn)   # a torn-down window context must not throw
        self.assertIn("drawingGone(id, false)", fn)


class CrashLog(unittest.TestCase):
    def test_windows_does_not_use_first_chance_faulthandler(self):
        src = (ROOT / "windows" / "bar.py").read_text("utf-8")
        body = src[src.index("def enable_crash_log"):src.index("def setup_logging")]
        self.assertIn('sys.platform == "win32"', body)
        self.assertIn("_install_crash_filter(faulthandler)", body)
        self.assertIn("SetUnhandledExceptionFilter", src)

    @unittest.skipUnless(sys.platform == "win32", "needs kernel32")
    def test_filter_installs_and_faulthandler_stays_off(self):
        import faulthandler
        sys.path.insert(0, str(ROOT / "windows"))
        import bar
        faulthandler.disable()
        with mock.patch.object(bar, "_crash_filter", None):
            self.assertTrue(bar._install_crash_filter(faulthandler))
            self.assertFalse(faulthandler.is_enabled())


class LogPrecedence(unittest.TestCase):
    def test_nimbus_log_beats_nimbus_data(self):
        import win_store
        log, data = os.path.abspath("x/explicit.log"), os.path.abspath("y/data")
        with mock.patch.dict(os.environ, {"NIMBUS_LOG": log, "NIMBUS_DATA": data}):
            self.assertEqual(win_store.log_path("nimbus.log"), log)
            self.assertEqual(win_store.log_path("other.log"), os.path.join(data, "other.log"))
        with mock.patch.dict(os.environ, {"NIMBUS_LOG": log}):
            os.environ.pop("NIMBUS_DATA", None)
            self.assertEqual(win_store.log_path("other.log"), os.path.join(os.path.dirname(log), "other.log"))


class ScriptMode(unittest.TestCase):
    def test_every_test_module_imports_as_a_script(self):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONPATH="")
        bad = []
        for f in sorted((ROOT / "tests").glob("test_*.py")):
            if f.name == Path(__file__).name:
                continue
            r = subprocess.run([sys.executable, str(f), "--help"], cwd=str(ROOT), env=env, capture_output=True,
                               text=True, timeout=120)
            if "ModuleNotFoundError" in r.stderr or "ImportError" in r.stderr:
                bad.append(f.name + ": " + r.stderr.strip().splitlines()[-1])
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
