"""The SYSTEM prompt tells the model the screen is the context and to act in place."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import unittest
from unittest import mock

import nimbusd


def render() -> str:
    return nimbusd.SYSTEM.format(os="Linux", iw=1920, ih=1080, layout="one 1920x1080 monitor")


class Rules(unittest.TestCase):
    def test_rules_present(self):
        s = render()
        for phrase in (
            "The screen is the context",
            "refer to what is visible or focused",
            "Act in place: same tab",
            "same workspace",
            "Never open, launch, focus, switch",
            "visual order of the element's box (top to bottom, left to right), not list or DOM order",
            "ask ONE short question",
            "never web-search to disambiguate",
            "play the second video\" = web_click the second video-title element",
            "Look at the screen first",
            "Ctrl+T, Ctrl+N and Ctrl+Shift+N only when the user asked for a new tab or window",
            "what_you_know_about_the_user first",
        ):
            self.assertIn(phrase, s)

    def test_old_pushy_lines_gone(self):
        s = render()
        self.assertNotIn("a URL with the query in it beats typing", s)
        self.assertNotIn("Open sites with \"open\" or \"web_go\"", s)

    def test_tool_order(self):
        s = render()
        i = lambda t: s.index(t)  # noqa: E731
        self.assertLess(i('"do":"web_click"'), i('"do":"web_go"'))
        self.assertLess(i('"do":"web_type"'), i('"do":"web_go"'))
        self.assertLess(i('"do":"video"'), i('"do":"web_go"'))

    def test_golden_rule_block(self):
        s = render()
        start = s.index("The screen is the context.")
        end = s.index("Be fast;")
        self.assertEqual(s[start:end].count("\n- "), 6)  # act in place, ordinals, unsaved input, ambiguity, in-place target, memory


class PageList(unittest.TestCase):
    def test_line_has_box(self):
        e = dict(n=3, role="link", name="Lo-fi mix", box=[10.4, 200, 300, 40])
        self.assertEqual(nimbusd.page_element_line(e), "3 link “Lo-fi mix” [10,200,300,40]")
        self.assertEqual(nimbusd.page_element_line(dict(n=1, role="button", name="x", focused=True)),
                         "1 button “x” (focused)")


class FakeModelReplay(unittest.TestCase):
    """'play the second video': the observation the model gets holds the list with boxes, the prompt holds the rule."""

    def test_second_video_observation(self):
        page = dict(elements=[
            dict(n=7, role="link", name="Video B", box=[600, 500, 300, 20]),
            dict(n=8, role="link", name="Video A", box=[600, 200, 300, 20]),
            dict(n=9, role="link", name="Video C", box=[600, 800, 300, 20]),
        ], scrollY=0, height=2000)
        bridge = mock.Mock(up=True)
        bridge.call.return_value = dict(url="https://www.youtube.com/results?search_query=x", title="x",
                                        tabs=[dict(id=1, active=True, title="x")], page=page)
        task = nimbusd.Task.__new__(nimbusd.Task)
        bridge.state.side_effect = lambda max=150, timeout=4: bridge.call("state")
        task.d = mock.Mock(bridge=bridge)
        win = dict(id="0x1", app="google-chrome", recent=0, focused=True)
        with mock.patch.object(nimbusd, "browser_window", return_value=win):
            note = nimbusd.Task.page_note(task, [win])
        payload = json.dumps(dict(browser=note, task="play the second video"), ensure_ascii=False)
        self.assertIn("[600,200,300,20]", payload)
        self.assertEqual(len(note["elements"]), 3)
        self.assertIn("web_click the second video-title element", render())
        self.assertIn("not list or DOM order", render())


if __name__ == "__main__":
    unittest.main()


class UnsavedInput(unittest.TestCase):
    def test_prompt_protects_typed_text(self):
        s = open("nimbusd.py", encoding="utf-8").read()
        self.assertIn("do not navigate it away", s)
