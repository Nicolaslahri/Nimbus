import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest.mock import Mock, patch

import nimbusd


class FakeBridge:
    def __init__(self, up=True, has_window=True, url="https://example.com/", typed=False):
        self.up, self.has_window, self.url, self.typed, self.calls = up, has_window, url, typed, []

    def call(self, name, **kw):
        self.calls.append((name, kw))
        return {"url": self.url, "page": {"typed": self.typed}} if name == "state" else {}

    def navs(self):
        return [kw for n, kw in self.calls if n == "navigate"]


def win(app="google-chrome", ws="1", focused=False, recent=1):
    return {"id": "0xabc", "app": app, "title": "t", "workspace": ws, "focused": focused, "recent": recent}


class Run:
    """Run a phrase through fast_path and the executor with a fake bridge and fake windows."""

    def __init__(self, text, bridge, windows, here, fast=True):
        self.bridge, self.windows, self.text = bridge, windows, text
        self.hypr_exec, self.dispatch, self.hands = Mock(), Mock(), Mock()
        d = Mock(bridge=bridge)
        self.task = nimbusd.Task(d, text, False)
        self.task.hands = self.hands
        label, self.actions = nimbusd.fast_path(text, bridge)
        with patch.object(nimbusd, "hypr_exec", self.hypr_exec), patch.object(nimbusd, "dispatch", self.dispatch), \
                patch.object(nimbusd, "emit"), patch.object(nimbusd.time, "sleep"), \
                patch.object(nimbusd.Task, "browser_window_here", staticmethod(lambda: here)), \
                patch.object(nimbusd.Task, "point", return_value=None), patch.object(nimbusd.Task, "label", return_value="x"):
            self.results = self.task.run_actions([a for a in self.actions if a["do"] in ("web_go", "open")], windows)


class WebGoSameTab(unittest.TestCase):
    def test_browser_on_other_workspace_navigates_in_place(self):
        for phrase in ("open github", "play lofi on youtube"):
            b = FakeBridge()
            r = Run(phrase, b, [win(ws="1")], here="")
            self.assertEqual(len(b.navs()), 1, phrase)
            self.assertFalse(b.navs()[0]["newTab"])
            r.hypr_exec.assert_not_called()
            r.dispatch.assert_not_called()  # no focus change, no workspace switch

    def test_browser_here_is_focused_then_same_tab(self):
        b = FakeBridge()
        r = Run("open github", b, [win(ws="2")], here="0xabc")
        self.assertFalse(b.navs()[0]["newTab"])
        r.hypr_exec.assert_not_called()

    def test_bridge_down_focused_browser_uses_address_bar(self):
        b = FakeBridge(up=False, has_window=False)
        r = Run("open github", b, [win(focused=True)], here="0xabc")
        r.hypr_exec.assert_not_called()
        keys = [c.args[0] for c in r.hands.keys.call_args_list]
        self.assertEqual(keys, ["ctrl+l", "enter"])
        r.hands.type.assert_called_once()
        self.assertIn("github", r.hands.type.call_args.args[0])

    def test_no_browser_anywhere_launches_once(self):
        b = FakeBridge(up=False, has_window=False)
        r = Run("open github", b, [], here="")
        self.assertEqual(r.hypr_exec.call_count, 1)

    def test_new_tab_asked(self):
        b = FakeBridge()
        Run("open github in a new tab", b, [win(ws="1")], here="0xabc")
        self.assertTrue(b.navs()[0]["newTab"])

    def test_one_navigation_for_open(self):
        b = FakeBridge()
        r = Run("open reddit", b, [win(ws="1")], here="")
        self.assertEqual(len(b.navs()), 1)
        r.hypr_exec.assert_not_called()

    def test_duplicate_navigation_is_dropped(self):
        b = FakeBridge()
        d = Mock(bridge=b)
        t = nimbusd.Task(d, "open reddit", False)
        t.act = Mock(return_value="ok")
        with patch.object(nimbusd, "emit"), patch.object(nimbusd.Task, "point", return_value=None), \
                patch.object(nimbusd.Task, "label", return_value="x"):
            t.run_actions([{"do": "web_go", "url": "https://www.reddit.com", "new_tab": True},
                           {"do": "open", "target": "https://reddit.com/"}], [])
        self.assertEqual(t.act.call_count, 1)

    def test_already_there_is_a_noop(self):
        b = FakeBridge(url="https://www.reddit.com/")
        r = Run("open reddit", b, [win(ws="1")], here="0xabc")
        self.assertEqual(b.navs(), [])

    def test_typed_text_on_page_gets_a_new_tab(self):
        b = FakeBridge(url="https://forms.example.com/apply", typed=True)
        Run("open github", b, [win(ws="1")], here="0xabc")
        self.assertEqual(len(b.navs()), 1)
        self.assertTrue(b.navs()[0]["newTab"])


if __name__ == "__main__":
    unittest.main()
