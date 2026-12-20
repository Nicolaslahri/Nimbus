"""End-to-end scenarios for the merged screen-aware behaviour, with fakes only (bridge, windows, page state):
nothing here touches the live desktop. Each test names the phrase the user says."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import nimbusd
from nimbusd import ScreenCtx, fast_path


def win(i="0xabc", app="google-chrome", ws="1", focused=False, recent=1, title="t"):
    return {"id": i, "app": app, "title": title, "workspace": ws, "focused": focused, "recent": recent}


class Page:
    """A fake browser extension: one active tab with a URL, optionally text typed into it."""

    def __init__(self, url="https://example.com/", typed=False, up=True, has_window=True, tabs=None):
        self.up, self.has_window, self.url, self.typed, self.tabs = up, has_window, url, typed, tabs
        self.calls = []

    def call(self, op, **kw):
        self.calls.append((op, kw))
        if op == "state":
            return {"url": self.url, "title": "T",
                    "tabs": self.tabs or [{"id": 1, "url": self.url, "active": True}],
                    "page": {"typed": self.typed}}
        if op == "windows":
            return [{"id": 7, "title": "t"}]
        if op == "media":
            return {"paused": kw.get("action") in ("pause", "status")}
        return {}

    def ops(self, name):
        return [kw for n, kw in self.calls if n == name]


YT_WATCH = "https://www.youtube.com/watch?v=abc"
YT_RESULTS = "https://www.youtube.com/results?search_query=x"


def ctx_for(page, focused_class="google-chrome"):
    """The ScreenCtx screen_ctx() builds, through the real function, with the focused window faked."""
    with mock.patch.object(nimbusd, "media_window", return_value={"app": focused_class, "class": focused_class}):
        return nimbusd.screen_ctx(page)


class World:
    """Run a phrase: fast_path with the real ctx (or a given model plan), then the executor with fake windows."""

    def __init__(self, text, page, windows, here="0xabc", ctx_class="google-chrome", plan=None):
        self.page, self.text = page, text
        self.hypr_exec, self.dispatch, self.hands = mock.Mock(), mock.Mock(), mock.Mock()
        self.ctx = ctx_for(page, ctx_class)
        got = fast_path(text, page, ctx=self.ctx) if plan is None else ("plan", plan)
        self.fast = got
        self.actions = got[1] if got else []
        d = mock.Mock(bridge=page, cfg={"guard": {"mode": "off"}})
        self.task = nimbusd.Task(d, text, False)
        self.task.hands = self.hands
        with mock.patch.object(nimbusd, "hypr_exec", self.hypr_exec), mock.patch.object(nimbusd, "dispatch", self.dispatch), \
                mock.patch.object(nimbusd, "emit"), mock.patch.object(nimbusd.time, "sleep"), \
                mock.patch.object(nimbusd.Task, "browser_window_here", staticmethod(lambda: here)), \
                mock.patch.object(nimbusd.Task, "point", return_value=None), \
                mock.patch.object(nimbusd.Task, "label", return_value="x"):
            self.results = self.task.run_actions([a for a in self.actions if a["do"] in ("web_go", "open")], windows)

    def navs(self):
        return self.page.ops("navigate")


class PlayLofi(unittest.TestCase):
    def test_on_youtube_stays_in_same_tab(self):
        page = Page(YT_RESULTS)
        w = World("play lofi on youtube", page, [win(focused=True)])
        self.assertNotIn("web_go", [a["do"] for a in w.actions])  # typed into YouTube's own search box
        self.assertEqual(w.actions[1]["do"], "web_type")
        self.assertEqual(w.navs(), [])
        self.assertFalse(any(a.get("new_tab") for a in w.actions))

    def test_on_gmail_with_half_written_email_opens_new_tab_and_says_why(self):
        page = Page("https://mail.google.com/mail/u/0/#inbox?compose=new", typed=True)
        w = World("play lofi on youtube", page, [win(focused=True)])
        self.assertEqual(len([a for a in w.actions if a["do"] == "web_go"]), 1)
        self.assertEqual(len(w.navs()), 1)
        self.assertTrue(w.navs()[0]["newTab"])
        self.assertIs(w.navs()[0]["focus"], False)
        self.assertIn("text typed", w.results[0])  # the reason is in the reply

    def test_on_gmail_without_typed_text_same_tab(self):
        page = Page("https://mail.google.com/mail/u/0/#inbox", typed=False)
        w = World("play lofi on youtube", page, [win(focused=True)])
        self.assertFalse(w.navs()[0]["newTab"])


class NewTab(unittest.TestCase):
    def test_open_this_in_a_new_tab_is_new_tab_when_model_plans_it(self):
        page = Page("https://example.com/")
        self.assertIsNone(fast_path("open this in a new tab", page, ctx=ctx_for(page)))
        w = World("open this in a new tab", page, [win(focused=True)], plan=[
            {"do": "web_go", "url": "https://example.org/x", "new_tab": True}])
        self.assertTrue(w.navs()[0]["newTab"])

    def test_naya_tab_kholo(self):
        self.assertTrue(nimbusd.NEW_TAB_ASKED.search("naya tab kholo"))
        page = Page("https://example.com/")
        got = fast_path("naya tab kholo", page, ctx=ctx_for(page))
        self.assertEqual(got[1], [{"do": "key", "keys": "ctrl+t"}])
        w = World("naya tab kholo, open github", page, [win(focused=True)], plan=[
            {"do": "web_go", "url": "https://github.com", "new_tab": True}])
        self.assertTrue(w.navs()[0]["newTab"])

    def test_naya_tab_phrase_fast_path_gets_new_tab_flag(self):
        page = Page("https://example.com/")
        got = fast_path("open github in a naya tab", page, ctx=ctx_for(page))
        self.assertTrue(got[1][0]["new_tab"])

    def test_another_one_is_not_a_new_tab_request(self):
        self.assertFalse(nimbusd.NEW_TAB_ASKED.search("play another one"))

    def test_model_new_tab_dropped_when_not_asked(self):
        page = Page("https://example.com/")
        w = World("open github", page, [win(focused=True)], plan=[
            {"do": "web_go", "url": "https://github.com", "new_tab": True}])
        self.assertFalse(w.navs()[0]["newTab"])


class OrdinalAndNext(unittest.TestCase):
    def test_play_another_one_goes_to_next_video_same_tab(self):
        page = Page(YT_WATCH)
        got = fast_path("play another one", page, ctx=ctx_for(page))
        self.assertEqual(got[1], [{"do": "video", "action": "next"}])

    def test_play_the_second_one_clicks_second_result(self):
        page = Page(YT_RESULTS)
        acts = fast_path("play the second one", page, ctx=ctx_for(page))[1]
        self.assertEqual(acts[-1]["do"], "web_click_selector")
        self.assertEqual(acts[-1]["nth"], 2)
        self.assertNotIn("web_go", [a["do"] for a in acts])
        self.assertNotIn("open", [a["do"] for a in acts])

    def test_play_the_second_one_off_youtube_is_not_a_search(self):
        page = Page("https://example.com/")
        got = fast_path("play the second one", page, ctx=ctx_for(page))
        if got:
            self.assertNotIn("web_go", [a["do"] for a in got[1]])


class Pause(unittest.TestCase):
    SPOTIFY = {"bus": "org.mpris.MediaPlayer2.spotify", "name": "Spotify", "status": "Playing"}
    CHROME = {"bus": "org.mpris.MediaPlayer2.chromium.instance1", "name": "Chromium", "status": "Playing"}

    def run_pause(self, front_class, page):
        sent = []
        win_ = {"app": front_class, "class": front_class, "title": "x", "address": "0x1", "recent": 0}
        with mock.patch.object(nimbusd, "media_window", return_value=win_), \
                mock.patch.object(nimbusd, "mpris_players", return_value=[dict(self.SPOTIFY), dict(self.CHROME)]), \
                mock.patch.object(nimbusd, "WIN", False), \
                mock.patch.object(nimbusd, "run", side_effect=lambda *a, **k: sent.append(a)):
            got = fast_path("pause", page, ctx=ctx_for(page, front_class))
            self.assertEqual(got[1], [{"do": "media", "action": "pause", "hint": ""}])
            nimbusd.media_control("pause", "", page)
        return sent

    def test_spotify_focused_pauses_only_spotify(self):
        page = Page(YT_WATCH)
        sent = self.run_pause("Spotify", page)
        self.assertEqual(len(sent), 1)
        self.assertIn("--dest=org.mpris.MediaPlayer2.spotify", sent[0])
        self.assertEqual(page.ops("media"), [])

    def test_youtube_focused_pauses_the_tab_and_leaves_spotify(self):
        page = Page(YT_WATCH)
        sent = self.run_pause("google-chrome", page)
        self.assertEqual(sent, [])
        self.assertIn({"action": "pause"}, page.ops("media"))


class CloseThis(unittest.TestCase):
    CLIENTS = [  # Nimbus's bar holds the keyboard (recent 0); the browser is what the user was on
        {"address": "0xbar", "class": "nimbus", "title": "n", "workspace": "1", "recent": 0},
        {"address": "0xchrome", "class": "google-chrome", "title": "c", "workspace": "1", "recent": 1},
        {"address": "0xterm", "class": "kitty", "title": "k", "workspace": "1", "recent": 2},
    ]

    def test_close_this_with_bar_focused_closes_window_under_it(self):
        order = []
        got = fast_path("close this", Page(up=False), ctx=ScreenCtx(focused_class="nimbus"))
        self.assertEqual(got[1], [{"do": "close_window"}])
        task = nimbusd.Task(mock.Mock(bridge=Page(up=False)), "close this", False)
        with mock.patch.object(nimbusd.desktop, "list_windows", return_value=[dict(c) for c in self.CLIENTS]), \
                mock.patch.object(nimbusd.desktop, "focus_window", side_effect=lambda a: order.append(("focus", a))), \
                mock.patch.object(nimbusd, "dispatch", side_effect=lambda s: order.append(("dispatch", s))), \
                mock.patch.object(nimbusd.time, "sleep"):
            task.act({"do": "close_window"}, [])
        self.assertEqual(order[0], ("focus", "0xchrome"))
        self.assertEqual(order[1][0], "dispatch")
        self.assertIn("window.close", order[1][1])

    def test_bar_never_is_the_target(self):
        self.assertEqual(nimbusd.desktop.target_window([dict(c) for c in self.CLIENTS])["address"], "0xchrome")


class OpenYoutubeAlready(unittest.TestCase):
    def test_fast_path_noop(self):
        page = Page(YT_WATCH)
        got = fast_path("open youtube", page, ctx=ctx_for(page))
        self.assertEqual(got[1], [])
        self.assertIn("Already", got[0])

    def test_executor_noop_when_model_plans_navigation(self):
        page = Page(YT_WATCH)
        w = World("open youtube", page, [win(focused=True)], plan=[{"do": "web_go", "url": "https://www.youtube.com"}])
        self.assertEqual(w.navs(), [])
        self.assertIn("already", w.results[0].lower())

    def test_open_youtube_when_it_is_another_tab_switches(self):
        page = Page("https://example.com/", tabs=[{"id": 1, "url": "https://example.com/", "active": True},
                                                   {"id": 2, "url": YT_WATCH}])
        w = World("open youtube", page, [win(focused=True)], plan=[{"do": "web_go", "url": "https://www.youtube.com"}])
        self.assertEqual(page.ops("switch_tab"), [{"tab": 2}])
        self.assertEqual(w.navs(), [])

    def test_home_page_asked_does_navigate(self):
        page = Page(YT_WATCH)
        w = World("open the youtube home page", page, [win(focused=True)],
                  plan=[{"do": "web_go", "url": "https://www.youtube.com"}])
        self.assertEqual(len(w.navs()), 1)


class OtherWorkspace(unittest.TestCase):
    def test_browser_elsewhere_is_not_pulled(self):
        page = Page("https://example.com/")
        w = World("open github", page, [win(ws="3")], here="", ctx_class="kitty")
        self.assertEqual(len(w.navs()), 1)
        self.assertFalse(w.navs()[0]["newTab"])
        self.assertIs(w.navs()[0]["focus"], False)
        w.dispatch.assert_not_called()
        w.hypr_exec.assert_not_called()
        self.assertIn("workspace 3", w.results[0])

    def test_typed_text_new_tab_elsewhere_still_not_focused(self):
        page = Page("https://mail.google.com/", typed=True)
        w = World("open github", page, [win(ws="3")], here="", ctx_class="kitty")
        self.assertTrue(w.navs()[0]["newTab"])
        self.assertIs(w.navs()[0]["focus"], False)
        w.dispatch.assert_not_called()

    def test_reuse_site_tab_does_not_raise_browser_elsewhere(self):
        page = Page("https://example.com/", tabs=[{"id": 2, "url": YT_WATCH}])
        w = World("open youtube", page, [win(ws="3")], here="", ctx_class="kitty",
                  plan=[{"do": "web_go", "url": "https://www.youtube.com"}])
        w.dispatch.assert_not_called()


class WindowsNoHyprland(unittest.TestCase):
    def test_visible_browser_window_falls_back_to_last_used(self):
        ws = [win("a", ws="", recent=3), win("b", ws="", recent=1)]
        with mock.patch.object(nimbusd, "active_workspace", side_effect=RuntimeError("no hypr")):
            self.assertEqual(nimbusd.visible_browser_window(ws)["id"], "b")

    def test_hypr_view_none_on_windows(self):
        with mock.patch.object(nimbusd, "WIN", True):
            self.assertIsNone(nimbusd.hypr_view())

    def test_browser_window_here_unknown(self):
        with mock.patch.object(nimbusd, "WIN", True):
            self.assertIsNone(nimbusd.Task.browser_window_here())

    def test_open_site_navigates_same_tab_without_hyprland_calls(self):
        page = Page("https://example.com/")
        with mock.patch.object(nimbusd, "WIN", True):
            w = World("open github", page, [win(ws="", focused=True)], here=None)
        self.assertEqual(len(w.navs()), 1)
        self.assertFalse(w.navs()[0]["newTab"])
        self.assertIs(w.navs()[0]["focus"], False)
        w.hypr_exec.assert_not_called()


class NoBrowserOpen(unittest.TestCase):
    def test_bridge_down_no_window_launches_once(self):
        w = World("open github", Page(up=False, has_window=False), [], here="", ctx_class="kitty")
        self.assertEqual(w.hypr_exec.call_count, 1)
        self.assertEqual(w.navs(), [])

    def test_bridge_up_but_no_browser_window_launches_not_navigates(self):
        w = World("open github", Page(up=True, has_window=False), [], here="", ctx_class="kitty")
        self.assertEqual(w.hypr_exec.call_count, 1)

    def test_play_with_no_browser_opens_at_most_one(self):
        w = World("play lofi on youtube", Page(up=False, has_window=False), [], here="", ctx_class="kitty")
        self.assertLessEqual(w.hypr_exec.call_count, 1)


class ConfirmAnswer(unittest.TestCase):
    def test_confirm_reply_reaches_the_waiting_confirm(self):
        """The daemon answers a confirm dialog with Task.answer_confirm; a second Task.answer (the question
        route) used to shadow it, so every confirm timed out as a no."""
        task = nimbusd.Task(mock.Mock(bridge=Page()), "x", False)
        task.answer_confirm("c1", True)
        self.assertTrue(task.answers["c1"])
        self.assertEqual([n for n in dir(nimbusd.Task) if n == "answer"], ["answer"])


if __name__ == "__main__":
    unittest.main()
