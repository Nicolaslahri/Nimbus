import re
import unittest

import nimbusd


class FakeBridge:
    def __init__(self):
        self.calls = []

    def call(self, op, timeout=12, **kw):
        self.calls.append((op, timeout, kw))
        return {"clicked": "x"}


class ClickWaitTest(unittest.TestCase):
    def test_default_wait_and_timeout(self):
        br = FakeBridge()
        nimbusd.click_selector_call(br, {"selector": "a#video-title"})
        op, timeout, kw = br.calls[0]
        self.assertEqual(op, "click_selector")
        self.assertEqual(kw["wait_ms"], nimbusd.CLICK_WAIT_MS)
        self.assertGreater(timeout, nimbusd.CLICK_WAIT_MS / 1000.0)
        self.assertEqual(kw["nth"], 1)

    def test_explicit_wait_clamped(self):
        br = FakeBridge()
        nimbusd.click_selector_call(br, {"selector": "a", "wait_ms": 999999, "nth": 2})
        self.assertEqual(br.calls[0][2]["wait_ms"], 30000)
        self.assertEqual(br.calls[0][2]["nth"], 2)

    def test_click_targets_given_tab(self):
        br = FakeBridge()
        nimbusd.click_selector_call(br, {"selector": "a"}, 77)
        self.assertEqual(br.calls[0][2]["tab"], 77)
        nimbusd.click_selector_call(br, {"selector": "a"})
        self.assertNotIn("tab", br.calls[1][2])

    def test_task_remembers_navigated_tab(self):
        from unittest.mock import Mock
        class Nav(FakeBridge):
            def call(self, op, timeout=12, **kw):
                super().call(op, timeout, **kw)
                return {"tabId": 41, "windowId": 3} if op == "navigate" else {"clicked": "v"}
        br = Nav()
        t = nimbusd.Task(Mock(), "play lofi on youtube", False)
        t.navigate(br, url="https://youtube.com/results?search_query=lofi", newTab=False, focus=False, timeout=15)
        nimbusd.click_selector_call(br, {"selector": "a#video-title"}, getattr(t, "nav_tab", None))
        self.assertEqual(br.calls[-1][0], "click_selector")
        self.assertEqual(br.calls[-1][2]["tab"], 41)

    def test_selectors_cover_real_dom(self):
        for sel in (nimbusd.YT_VIDEO_LINKS, nimbusd.yt_first("lofi")["selector"]):
            self.assertIn("ytd-video-renderer a#video-title", sel)
            self.assertIn("yt-lockup-view-model", sel)
            self.assertIn("a[href^='/watch?v=']", sel)
            self.assertNotIn("/shorts", sel)


if __name__ == "__main__":
    unittest.main()
