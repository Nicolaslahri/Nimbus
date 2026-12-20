import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import nimbusd


def bridge(url="https://www.reddit.com/r/x", tabs=None):
    b = mock.Mock(up=True, has_window=True)
    tabs = tabs if tabs is not None else [{"id": 1, "url": url, "active": True}]
    b.call.side_effect = lambda op, **kw: {"url": url, "tabs": tabs} if op == "state" else {}
    return b


def fp(text):
    return nimbusd.fast_path(text, mock.Mock(up=True))[1]


def webgos(actions):
    return [a for a in actions if a.get("do") == "web_go"]


def task(text, br):
    d = mock.Mock(bridge=br, cfg={"guard": {"mode": "off"}})  # these tests are about tabs, not the action guard
    t = nimbusd.Task(d, text, False)
    t.hands = mock.Mock()
    t.probe_window = mock.Mock()
    t.raise_browser = mock.Mock()
    return t


CHROME = {"app": "google-chrome", "focused": True}


class Asked(unittest.TestCase):
    def test_regex(self):
        for s in ("in a new tab", "open another tab", "in another window", "side by side", "in the background",
                  "in a different tab", "naya tab kholo"):
            self.assertTrue(nimbusd.NEW_TAB_ASKED.search(s), s)
        for s in ("play lofi", "open youtube", "play another song", "next one", "play another one"):
            self.assertFalse(nimbusd.NEW_TAB_ASKED.search(s), s)


class FastPath(unittest.TestCase):
    def test_open_site_same_tab(self):
        self.assertIs(webgos(fp("open youtube"))[0]["new_tab"], False)

    def test_open_in_new_tab(self):
        self.assertIs(webgos(fp("open youtube in a new tab"))[0]["new_tab"], True)

    def test_model_new_tab_not_asked_stays_in_tab(self):
        br = bridge("https://example.com/")
        t = task("go to github", br)
        t.browser_window_here = staticmethod(lambda: None)
        t.act({"do": "web_go", "url": "https://github.com/x", "new_tab": True}, [])
        navs = [c for c in br.call.call_args_list if c.args[0] == "navigate"]
        self.assertIs(navs[0].kwargs["newTab"], False)

    def test_new_tab_then_open(self):
        w = webgos(fp("open a new tab and open youtube"))
        self.assertEqual([x["new_tab"] for x in w], [True])

    def test_per_clause(self):
        acts = fp("open a new tab, then play lofi")
        self.assertEqual(acts[0], {"do": "key", "keys": "ctrl+t"})
        self.assertEqual([x["new_tab"] for x in webgos(acts)], [False])

    def test_play(self):
        self.assertIs(webgos(fp("play lofi beats"))[0]["new_tab"], False)
        self.assertIs(webgos(fp("play lofi beats in a new tab"))[0]["new_tab"], True)


class Act(unittest.TestCase):
    def test_open_on_youtube_does_not_navigate(self):
        br = bridge("https://www.youtube.com/watch?v=x")
        out = task("open youtube", br).act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": False}, [])
        self.assertIn("already", out)
        self.assertNotIn("navigate", [c.args[0] for c in br.call.call_args_list])

    def test_open_youtube_switches_to_existing_tab(self):
        br = bridge("https://www.reddit.com", [{"id": 1, "url": "https://www.reddit.com", "active": True},
                                              {"id": 7, "url": "https://www.youtube.com/watch?v=x", "active": False}])
        task("open youtube", br).act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": False}, [])
        br.call.assert_any_call("switch_tab", tab=7)
        self.assertNotIn("navigate", [c.args[0] for c in br.call.call_args_list])

    def test_home_page_navigates(self):
        br = bridge("https://www.youtube.com/watch?v=x")
        with mock.patch.object(nimbusd.Task, "browser_window_here", return_value=None):
            task("open the youtube home page", br).act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": False}, [])
        self.assertIn("navigate", [c.args[0] for c in br.call.call_args_list])

    def test_open_on_reddit_navigates_same_tab(self):
        br = bridge()
        with mock.patch.object(nimbusd.Task, "browser_window_here", return_value=None):
            task("open youtube", br).act({"do": "web_go", "url": "https://www.youtube.com", "new_tab": False}, [])
        nav = [c for c in br.call.call_args_list if c.args[0] == "navigate"]
        self.assertEqual(len(nav), 1)
        self.assertIs(nav[0].kwargs["newTab"], False)

    def test_search_on_youtube_still_navigates(self):
        br = bridge("https://www.youtube.com/watch?v=x")
        with mock.patch.object(nimbusd.Task, "browser_window_here", return_value=None):
            task("play lofi", br).act({"do": "web_go", "url": "https://www.youtube.com/results?search_query=lofi", "new_tab": False}, [])
        self.assertIn("navigate", [c.args[0] for c in br.call.call_args_list])

    def test_whatsapp_reuses_tab(self):
        br = bridge("https://www.reddit.com", [{"id": 1, "url": "https://www.reddit.com", "active": True, "title": "r"},
                                              {"id": 9, "url": "https://web.whatsapp.com/", "title": "WhatsApp"}])
        t = task("message mom on whatsapp", br)
        t.d.bridge = br
        t.windows = mock.Mock(return_value=[])
        with mock.patch.object(nimbusd, "find_app_window", return_value=None), mock.patch.object(nimbusd.time, "sleep"):
            t.whatsapp_message("mom", "hi")
        br.call.assert_any_call("switch_tab", tab=9)
        self.assertNotIn("navigate", [c.args[0] for c in br.call.call_args_list])

    def test_new_tab_keys_blocked_unless_asked(self):
        for keys in ("ctrl+shift+n", "ctrl+t", "ctrl+n"):
            t = task("clear the drawing", bridge())
            self.assertIn("skipped", t.act({"do": "key", "keys": keys}, [CHROME]))
            t.hands.keys.assert_not_called()
        t = task("start a new file", bridge())  # ctrl+n in an editor is "new file", not a browser tab
        t.act({"do": "key", "keys": "ctrl+n"}, [{"app": "kate", "focused": True}])
        t.hands.keys.assert_called_once_with("ctrl+n")
        t = task("open a new tab", bridge())
        t.act({"do": "key", "keys": "ctrl+t"}, [])
        t.hands.keys.assert_called_once_with("ctrl+t")


if __name__ == "__main__":
    unittest.main()
