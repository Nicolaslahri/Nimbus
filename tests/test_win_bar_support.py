"""windows/win_bar_support.py: Start with Windows, the single-instance wait and the drawing bookkeeping."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))
sys.path.insert(0, str(ROOT / "tests"))
import win_bar_support as sup  # noqa: E402


class Autostart(unittest.TestCase):
    def test_path_is_in_the_startup_folder(self):
        p = sup.startup_lnk({"APPDATA": "C:\\Users\\a\\AppData\\Roaming"})
        self.assertEqual(p.name, "Nimbus.lnk")
        self.assertEqual(p.parent.name, "Startup")

    def test_enable_writes_shortcut_with_args_and_disable_removes(self):
        from test_win_lnk_r4 import FakeCom
        with tempfile.TemporaryDirectory() as d:
            env = {"APPDATA": d}
            bar = Path(d) / "O'Neil" / "windows" / "bar.py"
            bar.parent.mkdir(parents=True)
            com = FakeCom()
            self.assertTrue(sup.set_autostart(True, bar, ["--no-voice", "--other"], str(Path(d) / "python.exe"), None, env, com))
            args = com.writes[0][2]
            self.assertIn("O'Neil", args)
            self.assertIn("--no-voice", args)
            self.assertNotIn("--other", args)
            self.assertTrue(sup.autostart_enabled(env))
            self.assertFalse(sup.set_autostart(False, bar, [], "python.exe", None, env))
            self.assertFalse(sup.autostart_enabled(env))
            self.assertFalse(sup.set_autostart(False, bar, [], "python.exe", None, env))   # already off: fine

    def test_pythonw_is_preferred(self):
        from test_win_lnk_r4 import FakeCom
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "pythonw.exe").write_text("")
            bar = Path(d) / "windows" / "bar.py"
            bar.parent.mkdir()
            com = FakeCom()
            sup.set_autostart(True, bar, [], str(Path(d) / "python.exe"), None, {"APPDATA": d}, com)
            self.assertIn("pythonw.exe", com.writes[0][1])

    def test_failed_save_reports_off(self):
        from test_win_lnk_r4 import FakeCom
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(sup.set_autostart(True, Path(d) / "windows" / "bar.py", [], "python.exe", None, {"APPDATA": d},
                                               FakeCom(fail_write=OSError("x"))))


class SingleInstance(unittest.TestCase):
    def test_first_bar_gets_it(self):
        self.assertTrue(sup.acquire_single_instance(lambda: 1, lambda: 0))

    def test_second_bar_gives_up_at_once(self):
        closed = []
        self.assertFalse(sup.acquire_single_instance(lambda: 5, lambda: 183, 0.0, close=closed.append))
        self.assertEqual(closed, [5])   # the handle to the other bar's mutex must not be kept

    def test_relaunched_bar_waits_for_the_old_one(self):
        t = [0.0]
        calls = []

        def last_error():
            calls.append(1)
            return 183 if len(calls) < 4 else 0   # the old bar leaves on the 4th try
        ok = sup.acquire_single_instance(lambda: 7, last_error, 15.0, sleep=lambda s: t.__setitem__(0, t[0] + s),
                                         clock=lambda: t[0])
        self.assertTrue(ok)
        self.assertEqual(len(calls), 4)

    def test_wait_has_a_limit(self):
        t = [0.0]
        ok = sup.acquire_single_instance(lambda: 7, lambda: 183, 2.0, sleep=lambda s: t.__setitem__(0, t[0] + s),
                                         clock=lambda: t[0])
        self.assertFalse(ok)


class Draws(unittest.TestCase):
    def feed(self, tr, ev, data):
        tr.on_line(json.dumps({"ev": ev, "data": data}, ensure_ascii=False))

    def test_last_click_reports_cleared(self):
        tr = sup.DrawTracker()
        self.feed(tr, "draw", {"id": "a", "shape": "box"})
        self.feed(tr, "draw", {"id": "b", "shape": "text"})
        self.assertFalse(tr.gone("a", True))
        self.assertTrue(tr.gone("b", True))

    def test_expiry_never_reports(self):
        tr = sup.DrawTracker()
        self.feed(tr, "draw", {"id": "a"})
        self.assertFalse(tr.gone("a", False))

    def test_clear_event_forgets_everything(self):
        tr = sup.DrawTracker()
        self.feed(tr, "draw", {"id": "a"})
        self.feed(tr, "draw", {"clear": True})
        self.assertEqual(tr.ids, set())

    def test_other_lines_are_ignored(self):
        tr = sup.DrawTracker()
        tr.on_line("not json but says draw")
        self.feed(tr, "say", "I will draw a box")
        self.assertEqual(tr.ids, set())


if __name__ == "__main__":
    unittest.main()
