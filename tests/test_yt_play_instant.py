"""r41a-yt: every "play <anything> on youtube" form takes the instant path (first video's watch page, checked playing)."""
import time
import unittest
from types import SimpleNamespace
from unittest import mock
from unittest.mock import Mock

import nimbusd

PLAYS = [
    "play arijit singh songs on youtube", "play lofi hip hop on youtube", "put on arijit singh on youtube",
    "play arijit singh youtube", "youtube arijit singh", "youtube lofi hip hop beats", "Nimbus, play kesariya on YouTube.",
    "play tum hi ho on youtube please", "watch the weeknd on youtube", "on youtube play bella ciao", "youtube play bella ciao",
    "play kabira on youtube", "play the best of kishore kumar songs in youtube",
]
NOT_PLAYS = ["play it on youtube", "play this on youtube", "open youtube", "youtube", "youtube search cats", "youtube kholo",
             "play lofi on youtube music", "play lofi on spotify", "pause youtube", "play the next video on youtube"]


class Routing(unittest.TestCase):
    def test_instant_with_bridge_up_and_down(self):
        for bridge in (SimpleNamespace(up=True), nimbusd._NoBridge()):
            for t in PLAYS:
                with self.subTest(t=t, up=bridge.up):
                    r = nimbusd.fast_path(t, bridge)
                    self.assertIsNotNone(r)
                    self.assertEqual([x["do"] for x in r[1]], ["quiet", "yt_play"])

    def test_query_words(self):
        q = lambda t: nimbusd.fast_path(t, nimbusd._NoBridge())[1][1]["query"]  # noqa: E731
        self.assertEqual(q("play arijit singh songs on youtube"), "arijit singh songs")
        self.assertEqual(q("put on arijit singh on youtube"), "arijit singh")
        self.assertEqual(q("youtube arijit singh"), "arijit singh")
        self.assertEqual(q("play arijit singh youtube"), "arijit singh")

    def test_not_a_play_request(self):
        for t in NOT_PLAYS:
            with self.subTest(t=t):
                r = nimbusd.fast_path(t, nimbusd._NoBridge())
                self.assertFalse(r and any(x["do"] == "yt_play" for x in r[1]))

    def test_hindi_query(self):
        r = nimbusd.fast_path("play अरिजीत सिंह के गाने on youtube", nimbusd._NoBridge())
        self.assertTrue(r and any(x["do"] == "yt_play" for x in r[1]))


class FakeBridge:
    def __init__(self, statuses, up=True):
        self.up, self.calls, self.statuses = up, [], list(statuses)

    def call(self, op, timeout=12, **kw):
        self.calls.append((op, kw))
        if op == "navigate":
            return {"tabId": 5}
        if op == "media" and kw.get("action") == "status":
            return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {}


PLAYING = {"has_media": True, "playing": True, "paused": False, "current": 2.0, "title": "Gehra Hua - YouTube"}
PAUSED = {"has_media": True, "playing": False, "paused": True, "current": 0.0, "title": "Gehra Hua - YouTube"}


class Action(unittest.TestCase):
    def setUp(self):
        self.said = []
        self.task = nimbusd.Task(Mock(), "play arijit singh songs on youtube", False)
        self.task.waiting = lambda *a, **k: mock.MagicMock()
        for p in (mock.patch.object(nimbusd, "emit", lambda ev, d=None, **k: self.said.append((ev, d))),
                  mock.patch.object(nimbusd, "yt_first_video_id", lambda q, timeout=6.0: "abcdefghijk"),
                  mock.patch.object(time, "sleep", lambda s: None)):
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, br):
        return self.task.yt_play(br, {"do": "yt_play", "query": "arijit singh songs"}, [])

    def test_goes_straight_to_watch_page_and_says_after_playing(self):
        br = FakeBridge([PLAYING])
        self.run_it(br)
        nav = [kw for op, kw in br.calls if op == "navigate"]
        self.assertEqual(nav[0]["url"], "https://www.youtube.com/watch?v=abcdefghijk")
        self.assertEqual(self.said, [("say", "Playing Gehra Hua")])

    def test_presses_play_when_the_browser_held_it_back(self):
        br = FakeBridge([PAUSED, PLAYING])
        self.run_it(br)
        self.assertIn(("media", {"action": "play"}), [(op, {k: v for k, v in kw.items() if k != "timeout"}) for op, kw in br.calls])
        self.assertEqual(self.said[-1], ("say", "Playing Gehra Hua"))

    def test_never_says_playing_when_it_is_not(self):
        br = FakeBridge([PAUSED])
        with mock.patch.object(time, "time", side_effect=iter([0, 0.1, 0.2, 99, 99, 99, 99])):
            with self.assertRaises(RuntimeError):
                self.run_it(br)
        self.assertEqual(self.said, [])

    def test_bridge_down_opens_system_link_and_does_not_claim_playing(self):
        br = FakeBridge([PAUSED], up=False)
        opened = []
        with mock.patch.object(nimbusd, "hypr_exec", lambda c: opened.append(c)), \
             mock.patch.object(nimbusd, "open_command", lambda u: "xdg-open " + u), \
             mock.patch.object(time, "time", side_effect=iter(range(0, 1000, 5))):
            r = self.run_it(br)
        self.assertEqual(opened, ["xdg-open https://www.youtube.com/watch?v=abcdefghijk"])
        self.assertEqual(r, "opened, not verified")
        self.assertNotIn("Playing", self.said[-1][1])

    def test_no_video_id_falls_back_to_results_click(self):
        br = FakeBridge([PLAYING])
        acts = []
        with mock.patch.object(nimbusd, "yt_first_video_id", lambda q, timeout=6.0: ""):
            self.task.act = lambda a, w: acts.append(a["do"]) or "ok"
            self.run_it(br)
        self.assertEqual(acts, ["web_go", "web_click_selector"])


if __name__ == "__main__":
    unittest.main()
