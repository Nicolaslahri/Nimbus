"""Browser helpers must act in place: no raising, no workspace switching, no window focus unless asked."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import nimbusd

ROOT = Path(__file__).resolve().parent.parent


def win(wid, app, ws, focused=False, title="t"):
    return {"id": wid, "app": app, "title": title, "workspace": ws, "focused": focused,
            "recent": 0 if focused else 1, "box": None}


TERM_WS2_CHROME_WS1 = [win("0xT", "kitty", "2", True, "term"), win("0xC", "google-chrome", "1", False, "Home - Chrome")]


class FakeBridge:
    up, has_window = True, True

    def __init__(self):
        self.calls = []

    def call(self, op, timeout=5, **kw):
        self.calls.append((op, kw))
        if op == "windows":
            return [{"id": 77, "focused": False, "title": "Home - Chrome"}]
        return {}


def make_task(text, windows):
    d = mock.Mock()
    d.bridge = FakeBridge()
    t = nimbusd.Task(d, text, False)
    t.hands = mock.Mock()
    return t, d.bridge


class RaiseBrowser(unittest.TestCase):
    def run_act(self, text, action, windows, here):
        t, br = make_task(text, windows)
        with mock.patch.object(nimbusd, "dispatch") as disp, \
                mock.patch.object(nimbusd.Task, "browser_window_here", return_value=here), \
                mock.patch.object(nimbusd.time, "sleep"):
            out = t.act(action, windows)
        return out, br, disp

    def test_open_youtube_does_not_switch_workspace(self):
        out, br, disp = self.run_act("open youtube", {"do": "web_go", "url": "youtube.com", "new_tab": True},
                                     TERM_WS2_CHROME_WS1, "")
        disp.assert_not_called()
        nav = [kw for op, kw in br.calls if op == "navigate"]
        self.assertEqual(len(nav), 1)
        self.assertIs(nav[0]["focus"], False)
        self.assertEqual(nav[0]["windowId"], 77)
        self.assertIn("workspace 1", out)

    def test_open_youtube_in_view_uses_that_window_without_focus(self):
        ws = [win("0xC", "google-chrome", "2", False, "Home - Chrome"), win("0xT", "kitty", "2", True)]
        out, br, disp = self.run_act("play this video on youtube", {"do": "web_go", "url": "youtube.com/x", "new_tab": True},
                                     ws, "0xC")
        disp.assert_not_called()
        nav = [kw for op, kw in br.calls if op == "navigate"][0]
        self.assertIs(nav["newTab"], False)
        self.assertIs(nav["focus"], False)
        self.assertEqual(nav["windowId"], 77)

    def test_switch_tab_does_not_raise(self):
        out, br, disp = self.run_act("switch to the second tab", {"do": "web_tab", "tab": 5}, TERM_WS2_CHROME_WS1, "")
        disp.assert_not_called()
        self.assertEqual(br.calls[0][0], "switch_tab")

    def test_fullscreen_video_elsewhere_does_not_raise_or_press_key(self):
        t, br = make_task("fullscreen the video", TERM_WS2_CHROME_WS1)
        with mock.patch.object(nimbusd, "dispatch") as disp, mock.patch.object(nimbusd.time, "sleep"):
            out = t.act({"do": "video", "action": "fullscreen"}, TERM_WS2_CHROME_WS1)
        disp.assert_not_called()
        t.hands.keys.assert_not_called()
        self.assertIn("workspace 1", out)

    def test_fullscreen_video_same_workspace_raises(self):
        ws = [win("0xC", "google-chrome", "2"), win("0xT", "kitty", "2", True)]
        t, br = make_task("fullscreen the video", ws)
        with mock.patch.object(nimbusd, "dispatch") as disp, mock.patch.object(nimbusd.time, "sleep"):
            t.act({"do": "video", "action": "fullscreen"}, ws)
        disp.assert_called_once()
        t.hands.keys.assert_called_once_with("f")

    def test_naming_the_browser_allows_raise(self):
        t, _ = make_task("open chrome", TERM_WS2_CHROME_WS1)
        with mock.patch.object(nimbusd, "dispatch") as disp:
            self.assertIsNone(t.raise_browser(TERM_WS2_CHROME_WS1))
        disp.assert_called_once()
        self.assertIn("0xC", disp.call_args[0][0])

    def test_unnamed_raise_on_other_workspace_is_a_noop(self):
        t, _ = make_task("go on", TERM_WS2_CHROME_WS1)
        with mock.patch.object(nimbusd, "dispatch") as disp:
            self.assertEqual(t.raise_browser(TERM_WS2_CHROME_WS1), "page is on workspace 1")
        disp.assert_not_called()


@unittest.skipUnless(shutil.which("node") is not None, "node missing")
class ExtensionNavigate(unittest.TestCase):
    def test_navigate_in_named_window(self):
        # the rewritten extension keeps this contract in its own suite (extension/test/tabs/tabs.test.mjs)
        r = subprocess.run(["node", "--test", "--test-name-pattern=navigate newTab focuses the window only when asked",
                            str(ROOT / "extension" / "test" / "tabs" / "tabs.test.mjs")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
