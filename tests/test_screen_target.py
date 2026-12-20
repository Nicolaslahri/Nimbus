import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import os
import unittest
from unittest import mock

import nimbusd


def win(i, app, ws, focused=False, recent=5):
    return {"id": i, "app": app, "title": "t", "workspace": ws, "focused": focused, "recent": recent}


def monitors(ws="1", special=""):
    return [{"focused": True, "activeWorkspace": {"name": ws}, "specialWorkspace": {"name": special}}]


class FakeBridge:
    up = True

    def __init__(self):
        self.calls = []

    def call(self, op, **kw):
        self.calls.append(op)
        return {"url": "https://x", "title": "X", "tabs": [{"id": 1, "active": True, "title": "X"}],
                "page": {"elements": [{"n": 1, "role": "button", "name": "Play"}]}}

    def state(self, max=150, timeout=4):
        return self.call("state", max=max, timeout=timeout)


def task(bridge):
    t = nimbusd.Task.__new__(nimbusd.Task)
    t.d = mock.Mock(bridge=bridge)
    return t


def hypr_fake(mons, cursor=None):
    def h(*args):
        if args[0] == "monitors":
            return mons
        if args[0] == "cursorpos":
            return cursor or {"x": 10, "y": 20}
        raise AssertionError(args)
    return h


class BrowserWindowHere(unittest.TestCase):
    def test_special_workspace_showing_is_not_toggled(self):
        clients = [{"address": "0xa", "class": "Google-chrome", "workspace": "1", "recent": 1}]
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "x"}), \
                mock.patch.object(nimbusd, "WIN", False), \
                mock.patch.object(nimbusd, "hypr", hypr_fake(monitors("1", "special:spotify"))), \
                mock.patch.object(nimbusd.desktop, "list_windows", return_value=clients), \
                mock.patch.object(nimbusd, "dispatch") as d:
            self.assertEqual(nimbusd.Task.browser_window_here(), "0xa")
        d.assert_not_called()

    def test_reveal_is_the_explicit_step(self):
        with mock.patch.object(nimbusd, "hypr", hypr_fake(monitors("1", "special:spotify"))), \
                mock.patch.object(nimbusd, "dispatch") as d:
            nimbusd.Task.reveal_special()
        self.assertIn("toggle_special", d.call_args[0][0])


class PageNote(unittest.TestCase):
    def note(self, windows, mons=None):
        b = FakeBridge()
        with mock.patch.object(nimbusd, "hypr", hypr_fake(mons or monitors("1"))):
            return task(b).page_note(windows), b

    def test_focused_terminal_chrome_elsewhere(self):
        n, b = self.note([win("t", "kitty", "1", True, 0), win("c", "Google-chrome", "2", False, 1)])
        self.assertNotIn("elements", n)
        self.assertEqual(b.calls, [])
        self.assertIn("focused window: kitty", n["focus"])
        self.assertIn("pointer position", n)

    def test_two_chromes_picks_focused(self):
        n, _ = self.note([win("a", "Google-chrome", "1", False, 0), win("b", "Google-chrome", "1", True, 3)])
        self.assertEqual(n["browser_window"], "b")
        self.assertNotIn("focus", n)

    def test_unfocused_browser_on_active_workspace_is_labelled(self):
        n, _ = self.note([win("t", "kitty", "1", True, 0), win("c", "Google-chrome", "1", False, 1)])
        self.assertEqual(n["browser_window"], "c")
        self.assertIn("not focused", n["browser_state"])
        self.assertIn("focused window: kitty", n["focus"])

    def test_unknown_workspace_falls_back_to_last_used_browser(self):
        ws = [{"id": "a", "app": "chrome", "focused": False, "workspace": "1", "recent": 3},
              {"id": "b", "app": "kate", "focused": True, "workspace": "1", "recent": 0}]
        with mock.patch.object(nimbusd, "active_workspace", side_effect=OSError):
            self.assertEqual(nimbusd.visible_browser_window(ws)["id"], "a")


if __name__ == "__main__":
    unittest.main()
