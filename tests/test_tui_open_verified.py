"""Owner report 2026-12-20 23:56: "open btop" said "Opening btop" and ended done, but no window ever existed,
and "close btop" then found nothing. An open must be verified, and the window must be findable by the program's name."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import terminal_apps  # noqa: E402
import quick  # noqa: E402


def _which(c):
    return "/usr/bin/" + c if c in ("btop", "foot", "kitty") else None


class TuiOpenIsVerified(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(terminal_apps.shutil, "which", side_effect=_which),
                  mock.patch.object(terminal_apps, "_cached", None),
                  mock.patch.object(terminal_apps, "_cache_path", return_value="/nonexistent/t.json")):
            p.start()
            self.addCleanup(p.stop)

    def test_program_that_never_shows_a_window_is_an_error(self):
        started = []
        with self.assertRaises(RuntimeError) as cm:
            terminal_apps.launch("btop", {"terminal": "foot"}, started.append, clients=lambda: [], wait=0.3)
        self.assertEqual(started, ["env LC_ALL=C.UTF-8 LANG=C.UTF-8 foot -T btop -a btop btop"])
        self.assertIn("did not open a window", str(cm.exception))

    def test_unrelated_new_window_does_not_count(self):
        lists = iter([[{"address": "0x1", "class": "firefox", "title": "x"}]] +
                     [[{"address": "0x1", "class": "firefox", "title": "x"},
                       {"address": "0x2", "class": "firefox", "title": "y"}]] * 20)
        with self.assertRaises(RuntimeError):
            terminal_apps.launch("btop", {"terminal": "foot"}, lambda c: None, clients=lambda: next(lists), wait=0.3)

    def test_window_that_appears_is_done(self):
        w = {"address": "0x9", "class": "btop", "title": "btop"}
        lists = iter([[], [w], [w]])
        r = terminal_apps.launch("btop", {"terminal": "foot"}, lambda c: None, clients=lambda: next(lists), wait=1, settle=0)
        self.assertEqual(r, "opened btop in foot")

    def test_window_that_flashes_and_quits_is_an_error(self):
        lists = iter([[], [{"address": "0x9", "class": "btop", "title": "btop"}], []])
        with self.assertRaises(RuntimeError) as cm:
            terminal_apps.launch("btop", {"terminal": "foot"}, lambda c: None, clients=lambda: next(lists), wait=1, settle=0)
        self.assertIn("quit at once", str(cm.exception))

    def test_terminal_without_title_flag_accepts_its_own_new_window(self):
        w = {"address": "0x9", "class": "org.kde.konsole", "title": "Shell"}
        lists = iter([[], [w], [w]])
        with mock.patch.object(terminal_apps, "detect_terminal", return_value="konsole"):
            r = terminal_apps.launch("btop", {}, lambda c: None, clients=lambda: next(lists), wait=1, settle=0)
        self.assertEqual(r, "opened btop in konsole")

    def test_cannot_check_outside_hyprland_stays_done(self):
        with mock.patch.object(terminal_apps, "_clients", return_value=None):
            self.assertEqual(terminal_apps.launch("btop", {"terminal": "foot"}, lambda c: None), "opened btop in foot")

    def test_window_title_and_class_carry_the_program_name(self):
        for term in ("foot", "kitty", "alacritty", "ghostty", "xterm", "gnome-terminal"):
            argv = terminal_apps.argv_for(term, "btop")
            self.assertTrue(any("btop" in a and a != "btop" or a == "btop" for a in argv[1:-1]) or term == "gnome-terminal", term)
            self.assertEqual(argv[-1], "btop")
        self.assertIn("-T", terminal_apps.argv_for("foot", "btop"))

    def test_close_finds_the_window_the_open_made(self):
        import json
        win = {"address": "0xa", "class": "btop", "title": "btop", "pid": 4242, "workspace": {"name": "1"}, "focusHistoryID": 0}
        calls = []

        def fake_sh(*cmd, **k):
            calls.append(cmd)
            if cmd[:2] == ("hyprctl", "clients"):
                return json.dumps([win])
            if cmd[:2] == ("hyprctl", "activeworkspace"):
                return json.dumps({"name": "1"})
            return "ok"
        with mock.patch.object(quick, "sh", fake_sh), mock.patch.object(quick, "WIN", False), \
                mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}):
            r = quick.window_cmd("close", "btop")
        self.assertNotIn("No btop", r)


if __name__ == "__main__":
    unittest.main()
