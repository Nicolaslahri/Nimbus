"""'this' / 'it' / 'here' mean the window on screen, never Nimbus's own bar or the first one in a list."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import unittest
from unittest import mock

import desktop
import nimbusd
import quick


def win(addr, cls, ws="1", recent=5, title=""):
    return {"address": addr, "class": cls, "title": title or cls, "at": [0, 0], "size": [100, 100],
            "workspace": ws, "recent": recent}


NO_BRIDGE = mock.Mock(up=False)


def fast(phrase, windows, last_app=""):
    with mock.patch.object(desktop, "list_windows", return_value=windows), \
         mock.patch.object(nimbusd, "find_app_window", return_value=None):
        return nimbusd.fast_path(phrase, NO_BRIDGE, last_app=last_app)


class Resolver(unittest.TestCase):
    def test_skips_nimbus_bar(self):
        ws = [win("0xbar", "nimbus", recent=0), win("0xkitty", "kitty", recent=1), win("0xfox", "firefox", recent=2)]
        self.assertEqual(desktop.target_window(ws)["address"], "0xkitty")

    def test_skips_minimized(self):
        ws = [win("0xa", "firefox", ws="special:minimized", recent=0), win("0xb", "kitty", recent=3)]
        self.assertEqual(desktop.target_window(ws)["address"], "0xb")

    def test_refocus_when_bar_holds_focus(self):
        ws = [win("0xbar", "nimbus", recent=0), win("0xapp", "kitty", recent=1)]
        with mock.patch.object(desktop, "list_windows", return_value=ws), \
             mock.patch.object(desktop, "focus_window") as fw, mock.patch.object(desktop.time, "sleep"):
            self.assertEqual(desktop.focus_target_window()["address"], "0xapp")
        fw.assert_called_once_with("0xapp")

    def test_no_refocus_when_app_focused(self):
        ws = [win("0xapp", "kitty", recent=0), win("0xbar", "nimbus", recent=1)]
        with mock.patch.object(desktop, "list_windows", return_value=ws), mock.patch.object(desktop, "focus_window") as fw:
            desktop.focus_target_window()
        fw.assert_not_called()


class Phrases(unittest.TestCase):
    def test_close_this(self):
        for p in ("close this", "close it", "close this window", "quit that"):
            self.assertEqual(fast(p, [])[1], [{"do": "close_window"}], p)

    def test_open_this_in_file_manager(self):
        ws = [win("0xd", "org.kde.dolphin", recent=0)]
        for p in ("open this", "open the selected one", "open it"):
            self.assertEqual(fast(p, ws)[1], [{"do": "key", "keys": "Return"}], p)

    def test_open_it_goes_to_model_with_note(self):
        ws = [win("0xf", "firefox", recent=0)]
        self.assertIsNone(fast("open it", ws))
        self.assertIsNone(fast("open that file", ws))
        self.assertTrue(nimbusd.DEICTIC_OPEN.match("open that file"))
        self.assertIn("do not launch", nimbusd.NO_LAUNCH_NOTE)
        self.assertFalse(nimbusd.DEICTIC_OPEN.match("open firefox"))

    def test_workspace_relative(self):
        self.assertEqual(fast("go to the next workspace", [])[1], [{"do": "workspace", "rel": "next"}])
        self.assertEqual(fast("previous workspace", [])[1], [{"do": "workspace", "rel": "prev"}])
        self.assertEqual(fast("switch to the other desktop", [])[1], [{"do": "workspace", "rel": "other"}])
        self.assertEqual(fast("workspace 3", [])[1], [{"do": "workspace", "n": 3}])

    def test_ask_it_prefers_visible_chat(self):
        ws = [win("0xg", "chatgpt", recent=0), win("0xc", "claude", ws="4", recent=3)]
        self.assertEqual(fast("ask it to write a poem", ws, last_app="claude")[1][0]["app"], "chatgpt")

    def test_ask_it_falls_back_to_last_app(self):
        ws = [win("0xk", "kitty", recent=0)]
        with mock.patch.object(desktop, "list_windows", return_value=ws), \
             mock.patch.object(nimbusd, "find_app_window", return_value=win("0xc", "claude")):
            got = nimbusd.fast_path("ask it to write a poem", NO_BRIDGE, last_app="claude")
        self.assertEqual(got[1][0]["app"], "claude")


class QuickWindowCmd(unittest.TestCase):
    CLIENTS = [
        {"address": "0xc3", "class": "chrome", "title": "a", "pid": 3, "workspace": {"name": "3"}, "focusHistoryID": 1},
        {"address": "0xc1", "class": "chrome", "title": "b", "pid": 1, "workspace": {"name": "1"}, "focusHistoryID": 4},
        {"address": "0xbar", "class": "nimbus", "title": "n", "pid": 9, "workspace": {"name": "1"}, "focusHistoryID": 0},
        {"address": "0xk", "class": "kitty", "title": "k", "pid": 2, "workspace": {"name": "1"}, "focusHistoryID": 2},
    ]

    def run_cmd(self, what, target="", ws=""):
        calls = []

        def fake_sh(*cmd, **kw):
            calls.append(cmd)
            if cmd[:2] == ("hyprctl", "clients"):
                return json.dumps(self.CLIENTS)
            if cmd[:2] == ("hyprctl", "activeworkspace"):
                return json.dumps({"name": "1"})
            return ""
        with mock.patch.dict(quick.os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), \
             mock.patch.object(quick, "WIN", False), mock.patch.object(quick, "sh", fake_sh):
            quick.window_cmd(what, target, ws)
        return [c[2] for c in calls if c[:2] == ("hyprctl", "dispatch")]

    def test_named_prefers_active_workspace(self):
        self.assertIn('address:0xc1', self.run_cmd("minimize", "chrome")[0])

    def test_this_skips_nimbus_bar(self):
        self.assertIn('address:0xc3', self.run_cmd("close")[0])
        self.assertNotIn("0xbar", self.run_cmd("close")[0])

    def test_move_this(self):
        self.assertIn('address:0xc3', self.run_cmd("move", "", "2")[0])
        m = quick.match("move this to workspace 2")
        self.assertEqual(m[1]["target"], "")


if __name__ == "__main__":
    unittest.main()


class RealPhrasingAndWindows(unittest.TestCase):
    """Real Hyprland classes and titles, and the way a person actually says it out loud."""
    WS = [win("0xbar", "nimbus", recent=0, title="nimbus"),
          win("0xd", "org.kde.dolphin", recent=1, title="Downloads \u2014 Dolphin"),
          win("0xc", "google-chrome", ws="2", recent=2, title="Inbox (3) - rahul@gmail.com - Gmail - Google Chrome")]

    def test_resolver_with_real_titles_still_skips_the_bar(self):
        self.assertEqual(desktop.target_window(self.WS)["address"], "0xd")

    def test_polite_tail_does_not_send_a_plain_command_to_the_model(self):
        for p in ("close this, please", "Close this please.", "close that window please", "open this, please"):
            r = fast(p, self.WS)
            self.assertIsNotNone(r, p)
        self.assertEqual(fast("close this, please", self.WS)[1], [{"do": "close_window"}])
        self.assertEqual(fast("open this please", self.WS)[1], [{"do": "key", "keys": "Return"}])


class OrdinalNotSelected(unittest.TestCase):
    def test_ordinal_in_file_manager_goes_to_model(self):
        ws = [win("0xf", "org.gnome.Nautilus", recent=0)]
        self.assertIsNone(fast("open the second result", ws))
        self.assertEqual(fast("open this", ws)[1], [{"do": "key", "keys": "Return"}])
