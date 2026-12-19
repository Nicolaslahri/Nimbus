import ast, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import phrases


def act(text):
    r = phrases.match(text)
    return r["actions"][0] if r else None


class Starts(unittest.TestCase):
    def check(self, text, kind, params=None, max_s=None):
        r = phrases.match(text)
        self.assertIsNotNone(r, text)
        self.assertTrue(r["say"], text)
        self.assertEqual(len(r["actions"]), 1, text)
        a = r["actions"][0]
        self.assertEqual(a["do"], "loop", text)
        self.assertEqual(a["kind"], kind, text)
        for k, v in (params or {}).items():
            self.assertEqual(a["params"].get(k), v, f"{text}: {k}")
        self.assertEqual(a["limits"].get("max_s"), max_s, text)

    def test_scroll(self):
        c = self.check
        c("keep scrolling", "scroll", {"speed": 1.0, "dir": 1})
        c("keep scrolling slowly", "scroll", {"speed": 0.5})
        c("keep scrolling very slowly", "scroll", {"speed": 0.25})
        c("keep scrolling fast", "scroll", {"speed": 2.0})
        c("keep scrolling down", "scroll", {"dir": 1})
        c("keep scrolling up", "scroll", {"dir": -1})
        c("keep scrolling up slowly", "scroll", {"dir": -1, "speed": 0.5})
        c("Nimbus, keep scrolling slowly please", "scroll", {"speed": 0.5})
        c("scroll slowly until I say stop", "scroll", {"speed": 0.5})
        c("scroll down until I say stop", "scroll", {"dir": 1, "speed": 1.0})
        c("scroll fast until I say stop", "scroll", {"speed": 2.0})
        c("keep scrolling slowly for 10 minutes", "scroll", {"speed": 0.5}, 600)
        c("auto scroll slowly", "scroll", {"speed": 0.5})
        c("start scrolling slowly", "scroll", {"speed": 0.5})
        c("can you keep scrolling the page slowly", "scroll", {"speed": 0.5})
        c("scroll continuously", "scroll", {"speed": 1.0})
        c("scroll for 2 minutes", "scroll", {}, 120)

    def test_skip_ads(self):
        c = self.check
        c("keep skipping ads", "skip_ads")
        c("keep skipping the ads", "skip_ads")
        c("keep skipping youtube ads", "skip_ads")
        c("auto skip ads", "skip_ads")
        c("skip ads automatically", "skip_ads")
        c("keep skipping ads for an hour", "skip_ads", None, 3600)

    def test_refresh(self):
        c = self.check
        c("keep refreshing this page every 30 seconds", "refresh", {"every_s": 30.0})
        c("keep refreshing every minute", "refresh", {"every_s": 60.0})
        c("keep refreshing", "refresh", {"every_s": 30.0})
        c("refresh this page every 2 minutes", "refresh", {"every_s": 120.0})
        c("keep refreshing every 30 s", "refresh", {"every_s": 30.0})
        c("keep reloading the page every 10 seconds", "refresh", {"every_s": 10.0})
        c("keep refreshing every 1 second", "refresh", {"every_s": 5.0})
        c("keep refreshing this page every 30 seconds until the price drops", "refresh",
          {"every_s": 30.0, "until": {"change": "price"}})
        c("keep refreshing every minute until it says in stock", "refresh", {"until": {"text": "in stock"}})
        c("keep refreshing this page every 30 seconds for 2 hours", "refresh", {"every_s": 30.0}, 7200)
        c("refresh this page until tickets appear", "refresh", {"until": {"text": "tickets"}})

    def test_click(self):
        c = self.check
        c("keep clicking next every 10 seconds", "click_every", {"text": "next", "every_s": 10.0})
        c("keep clicking next", "click_every", {"text": "next", "every_s": 10.0})
        c("keep clicking the next button every 5 seconds", "click_every", {"text": "next", "every_s": 5.0})
        c("click next on each slide every 10 seconds", "click_every", {"text": "next", "every_s": 10.0})
        c("keep clicking load more every 2 seconds", "click_every", {"text": "load more", "every_s": 2.0})
        c("keep clicking next every minute", "click_every", {"every_s": 60.0})

    def test_read_along(self):
        c = self.check
        c("read this aloud and scroll along", "read_along", {"speak": True, "wpm": 160})
        c("read this page out loud while scrolling", "read_along", {"speak": True})
        c("read the article to me and scroll along", "read_along", {"speak": True})
        c("read this aloud slowly and scroll along", "read_along", {"speed": 0.5, "wpm": 80})

    def test_watch(self):
        c = self.check
        c("watch this page and tell me when sold out appears", "watch_page", {"text": "sold out"})
        c("watch this page and tell me when the build finishes", "watch_page", {"regex": phrases.DONE_RX})
        c("watch this page and let me know when the price drops", "watch_page", {"change": "price"})
        c("tell me when this page changes", "watch_page", {"change": True})
        c("tell me when tickets show up on this page", "watch_page", {"text": "tickets"})
        c("tell me when the download finishes", "watch_download", {"notify": True})
        c("let me know when my downloads are done", "watch_download")
        c("notify me when the download is complete", "watch_download")
        c("watch the download and tell me when it finishes", "watch_download")
        c("tell me when ffmpeg finishes", "watch_process", {"name": "ffmpeg"})
        c("tell me when firefox exits", "watch_process", {"name": "firefox"})
        c("let me know when pid 4242 exits", "watch_process", {"pid": 4242})
        c("tell me when the blender process ends", "watch_process", {"name": "blender"})

    def test_system(self):
        c = self.check
        c("keep my PC awake", "keep_awake")
        c("keep my pc awake for 2 hours", "keep_awake", None, 7200)
        c("keep the computer awake for half an hour", "keep_awake", None, 1800)
        c("keep my screen on", "keep_awake")
        c("don't let my pc sleep", "keep_awake")
        c("prevent my laptop from sleeping for 90 minutes", "keep_awake", None, 5400)
        c("keep the volume low", "volume_guard", {"level": 25})
        c("keep the volume low while I'm on a call", "volume_guard", {"level": 25, "while": "call"})
        c("keep the volume at 30%", "volume_guard", {"level": 30})
        c("keep volume quiet during meetings", "volume_guard", {"level": 15, "while": "call"})
        c("sleep timer 30 minutes", "sleep_timer", {"for_s": 1800}, 1860)
        c("set a sleep timer for an hour", "sleep_timer", {"for_s": 3600}, 3660)
        c("set a sleep timer for half an hour", "sleep_timer", {"for_s": 1800}, 1860)
        c("put the pc to sleep in 20 minutes", "sleep_timer", {"for_s": 1200}, 1260)

    def test_durations(self):
        d = phrases._dur
        self.assertEqual(d("30 seconds"), 30)
        self.assertEqual(d("30s"), 30)
        self.assertEqual(d("2 hours"), 7200)
        self.assertEqual(d("1 and a half hours"), 5400)
        self.assertEqual(d("minute"), 60)
        self.assertEqual(d("an hour"), 3600)
        self.assertEqual(d("half an hour"), 1800)
        self.assertEqual(d("two minutes"), 120)
        self.assertIsNone(d("soon"))

    def test_near_misses_return_none(self):
        for t in ["scroll down", "scroll up", "scroll", "scroll to the bottom", "scroll down a bit", "scroll down a little",
                  "keep scrolling to the bottom", "scroll faster", "scroll slower", "scroll down twice", "scroll back up",
                  "skip the ad", "skip ads", "refresh this page", "refresh", "reload the tab", "click next", "click the button",
                  "keep clicking", "keep clicking the mouse", "read this aloud", "read my email aloud and scroll along",
                  "tell me when it's done", "tell me when the build finishes", "tell me a joke",
                  "keep me awake", "keep it awake", "stay awake", "keep the volume up", "keep the volume at 100",
                  "keep the volume low while I game", "sleep timer", "set a sleep timer", "sleep in 30 minutes",
                  "watch this page", "keep an eye on it", "stop scrolling", "faster", "what's the weather", "", "   ", None,
                  "keep scrolling faster", "keep refreshing every soon", "sleep timer for a week"]:
            self.assertIsNone(phrases.match(t), repr(t))

    def test_shape_and_purity(self):
        r = phrases.match("keep scrolling slowly")
        # the first action's keys are mirrored at the top level: nimbusd.fast_path does `m.pop("say"); [m]`
        self.assertEqual(set(r) - set(r["actions"][0]), {"say", "actions"})
        self.assertEqual({k: r[k] for k in r["actions"][0]}, r["actions"][0])
        self.assertEqual(set(r["actions"][0]) - {"name"}, {"do", "kind", "params", "limits"})
        self.assertEqual(phrases.match("Keep Scrolling Slowly!"), phrases.match("keep scrolling slowly"))
        self.assertEqual(phrases.match("keep scrolling slowly"), phrases.match("keep scrolling slowly"))  # no hidden state
        with open(phrases.__file__) as fh:
            src = fh.read()
        imported = {getattr(n, 'module', None) or a.name for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom))
                    for a in (n.names if isinstance(n, ast.Import) else [n])}
        self.assertNotIn("nimbusd", imported)

    def test_all_kinds_reachable(self):
        got = {act(t)["kind"] for t in ["keep scrolling", "keep skipping ads", "keep refreshing", "keep clicking next",
               "read this aloud and scroll along", "tell me when this page changes", "tell me when the download finishes",
               "tell me when ffmpeg finishes", "keep my pc awake", "keep the volume low", "sleep timer 10 minutes"]}
        self.assertEqual(got, {"scroll", "skip_ads", "refresh", "click_every", "read_along", "watch_page", "watch_download",
                               "watch_process", "keep_awake", "volume_guard", "sleep_timer"})


if __name__ == "__main__":
    unittest.main()
