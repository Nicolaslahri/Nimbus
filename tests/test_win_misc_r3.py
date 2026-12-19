import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))
import win_apps  # noqa: E402
import win_audio  # noqa: E402
import win_bar_support as sup  # noqa: E402
from tests.test_win_files import make_lnk  # noqa: E402


class Sv:
    def __init__(self):
        self.calls = []

    def SetMute(self, v, ctx):
        self.calls.append(("mute", v))

    def GetMute(self):
        return 1

    def SetMasterVolume(self, v, ctx):
        self.calls.append(("vol", v))


class MiscR3(unittest.TestCase):
    def test_gitignore_has_fonts(self):
        self.assertIn("windows/fonts/", (ROOT / ".gitignore").read_text().split())

    def test_app_volume_all_none_is_noop(self):
        sv = Sv()
        rows = [{"name": "Spotify", "exe": "spotify", "volume": 40, "_s": type("S", (), {"SimpleAudioVolume": sv})()}]
        out = win_audio._app_volume("spotify", rows, None, None, None)
        self.assertEqual(sv.calls, [])
        self.assertIn("40", out)
        win_audio._app_volume("spotify", rows, None, None, False)
        self.assertEqual(sv.calls, [("mute", 0)])

    def test_index_does_not_hold_lock_while_building(self):
        win_apps._cache.update(at=0, entries=[])
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return [win_apps.Entry("x", "aumid", "id")]
        orig = win_apps._start_apps
        win_apps._start_apps = slow
        try:
            t = threading.Thread(target=win_apps.index, args=(True,))
            t.start()
            self.assertTrue(started.wait(2))
            got = win_apps._lock.acquire(timeout=1)
            self.assertTrue(got)
            if got:
                win_apps._lock.release()
            release.set()
            t.join(5)
            self.assertTrue(any(e.name == "x" for e in win_apps._cache["entries"]))
        finally:
            win_apps._start_apps = orig
            release.set()

    def _run(self, written_target):
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA": d}
            bar = Path(d) / "windows" / "bar.py"
            bar.parent.mkdir(parents=True)
            py = str(Path(d) / "python.exe")

            def run(script):
                sup.startup_lnk(env).write_bytes(make_lnk(written_target(py)))
                return True
            res = sup.set_autostart(True, bar, [], py, run, env)
            return res, sup.autostart_enabled(env)

    def test_mangled_shortcut_fails_honestly(self):
        self.assertEqual(self._run(lambda p: p.replace("python", "pyth?n")), (False, False))

    def test_good_shortcut_ok(self):
        self.assertEqual(self._run(lambda p: p), (True, True))


if __name__ == "__main__":
    unittest.main()
