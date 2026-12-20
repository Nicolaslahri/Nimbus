"""Live 2026-12-21: 'exit full screen of Chrome' was read as 'close the window called full screen of Chrome'."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import quick  # noqa: E402


class ExitFullScreen(unittest.TestCase):
    def test_phrases_never_close_a_window(self):
        for t in ("exit full screen of Chrome", "exit full screen", "exit fullscreen", "leave full screen",
                  "close full screen", "get out of full screen", "exit the full screen video"):
            label, a = quick.match(t)
            self.assertEqual(a["do"], "exit_fullscreen", t)
        self.assertEqual(quick.match("exit chrome")[1]["what"], "close")
        self.assertEqual(quick.match("full screen")[1]["what"], "fullscreen")

    def test_the_page_full_screen_goes_first(self):
        with mock.patch.object(quick, "BROWSER_FULLSCREEN", lambda: "exited"), mock.patch.object(quick, "sh") as sh:
            self.assertEqual(quick.exit_fullscreen("Chrome"), "Left full screen")
            sh.assert_not_called()

    def test_then_the_window(self):
        clients = '[{"address": "0x1", "class": "google-chrome", "title": "x", "fullscreen": 2}]'
        calls = []

        def sh(*a):
            calls.append(a)
            if a[1] == "clients":
                return clients
            if a[1] == "activewindow":
                return '{"address": "0x1", "fullscreen": 2}'
            return ""
        with mock.patch.object(quick, "BROWSER_FULLSCREEN", lambda: "not"), mock.patch.object(quick, "sh", side_effect=sh), \
             mock.patch.object(quick, "WIN", False):
            self.assertEqual(quick.exit_fullscreen(""), "Left full screen")
        self.assertIn(("hyprctl", "dispatch", "hl.dsp.window.fullscreen({mode=0})"), calls)

    def test_nothing_full_screen_says_so(self):
        with mock.patch.object(quick, "BROWSER_FULLSCREEN", lambda: "not"), \
             mock.patch.object(quick, "sh", side_effect=lambda *a: "[]" if a[1] == "clients" else "{}"), mock.patch.object(quick, "WIN", False):
            self.assertEqual(quick.exit_fullscreen(""), "Nothing is full screen")


if __name__ == "__main__":
    unittest.main()
