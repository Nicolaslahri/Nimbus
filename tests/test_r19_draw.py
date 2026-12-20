"""R19 live failures (2026-12-20 20:41): 'circle the clock' ringed the word Clone; 'where is claude window' drew a
box that vanished a second later; highlights hard to see and lopsided."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import where_is  # noqa: E402
from drawing import host, layout, providers  # noqa: E402
from drawing.engine import DrawEngine  # noqa: E402
from drawing.follow import FollowSources, FollowTracker  # noqa: E402
from drawing.geometry import Box, Monitor, ShotMap  # noqa: E402
from drawing.resolve_ocr import Word, match_words  # noqa: E402

CLAUDE = "0x560f72006340"
# the real hyprctl clients: a maximized Claude (bar on the left edge of a 3840x1080 monitor) and a second window
CLIENTS = [
    {"address": CLAUDE, "mapped": True, "at": [61, 9], "size": [3770, 1062], "class": "com.anthropic.Claude",
     "title": "Claude", "focusHistoryID": 0},
    {"address": "0x560f7200aaaa", "mapped": True, "at": [61, 9], "size": [1800, 1000], "class": "kitty",
     "title": "kitty", "focusHistoryID": 1},
]
MON = Monitor("DP-3", 0, 0, 3840, 1080)


def screen():
    """desktop.Screen for a 3840x1080 ultrawide: two halves stacked in a 1388x1568 picture."""
    s = types.SimpleNamespace(name="DP-3", x=0, y=0, w=3840, h=1080, split=True, hw=1920.0, GAP=6)
    s.k = min(1388 / s.hw, (1388 - 6) / (2 * s.h))
    s.iw, s.hh = round(s.hw * s.k), round(s.h * s.k)
    s.ih = 2 * s.hh + 6
    s.to_image = lambda lx, ly: (round(lx * s.k), round(ly * s.k))   # not used by the new code
    return s


def engine(clients=CLIENTS, words=None, now=lambda: 1000.0):
    sc = screen()
    shot = ShotMap.of(sc, [MON])
    src = providers.build_sources(shot, clients=clients, active=CLAUDE, words=words)
    events = []
    eng = DrawEngine(lambda ev, d: events.append((ev, d)), lambda: src, lambda: [MON], now=now)
    return eng, events, shot


class OcrIsStrict(unittest.TestCase):
    WORDS = [Word("Clone", Box(300, 400, 60, 20, "DP-3", "ocr"), 0.95), Word("Settings", Box(10, 10, 80, 20, "DP-3", "ocr"), 0.95)]

    def test_clone_is_not_clock(self):
        self.assertIsNotNone(match_words("clock", self.WORDS), "the loose matcher still finds the look-alike")
        self.assertIsNone(match_words("clock", self.WORDS, strict=True))

    def test_exact_word_any_case_and_one_stray_char(self):
        ws = [Word("Settings", Box(10, 10, 80, 20, "DP-3", "ocr"), 0.95), Word("NickFlx", Box(10, 50, 80, 20, "DP-3", "ocr"), 0.95)]
        self.assertEqual(match_words("settings", ws, strict=True).x, 10)
        self.assertEqual(match_words("nickflix", ws, strict=True).y, 50)
        self.assertIsNone(match_words("set", ws, strict=True))          # a prefix of a longer word is not the word

    def test_ocr_finder_never_returns_clone_for_clock(self):
        f = where_is.ocr_finder(lambda: "AAAA", None, backend=lambda p, s: self.WORDS)
        self.assertIsNone(f("clock"))
        self.assertIsNotNone(f("settings"))

    def test_semantic_targets(self):
        for t in ("clock", "the time", "battery", "volume", "wifi", "bar", "claude window"[:0] or "window", "taskbar"):
            self.assertTrue(where_is.is_semantic(t), t)
        for t in ("Save", "claude window", "NickFlix"):
            self.assertFalse(where_is.is_semantic(t), t)

    def test_handle_skips_ocr_for_clock(self):
        asked = []
        task = types.SimpleNamespace(text="circle the clock", windows=lambda: [], d=types.SimpleNamespace(bridge=types.SimpleNamespace(up=False)),
                                     screen=screen(), where_hint="", stopped=False)
        task.screen.shot = lambda: asked.append("shot") or ""
        done = where_is.handle(task, 0.0, lambda *a, **k: None, shot_map_fn=lambda: None)
        self.assertFalse(done)
        self.assertEqual(asked, [], "no OCR for a clock: the model path runs")
        self.assertIn("clock", task.where_hint)

    def test_where_is_claude_window_parses(self):
        self.assertEqual(where_is.parse("where is claude  window"), "claude window")

    def test_window_finder_takes_app_name_with_window_word(self):
        ws = [{"id": "0x1", "app": "claude", "title": "Claude", "lat": [61, 9], "lsize": [3770, 1062]}]
        b = where_is.window_finder(ws)("claude window")
        self.assertEqual((b.x, b.w), (61, 3770))


class WindowBoxSurvivesFollowing(unittest.TestCase):
    """A {"win":"active"} box was stored with window='active'; the poll asked hyprctl for that 'address', found none
    twice in a row and dropped it ~1 s after it appeared."""

    def tracker(self, eng, clients):
        t = [1000.0]
        eng.now = lambda: t[0]
        ft = FollowTracker(eng, FollowSources(window_box=lambda a: host.window_box_of(clients, a), active_window=lambda: CLAUDE),
                           now=lambda: t[0])
        return ft, t

    def test_box_on_active_window_keeps_its_real_address(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"win": "active"}})
        self.assertTrue(r["ok"], r)
        self.assertEqual(eng.store.get(r["ids"][0]).window, CLAUDE)

    def test_class_word_resolves_to_the_address(self):
        eng, _, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"win": "claude"}})
        self.assertEqual(eng.store.get(r["ids"][0]).window, CLAUDE)

    def test_box_and_label_survive_many_polls(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shapes": [{"shape": "box", "at": {"win": "active"}},
                                               {"shape": "label", "text": "Claude window", "at": {"win": "active"}}]})
        self.assertEqual(len(r["ids"]), 2)
        ft, t = self.tracker(eng, CLIENTS)
        for _ in range(20):                       # 6 s of 300 ms polls
            t[0] += 0.3
            ft.poll()
        self.assertEqual(sorted(eng.store.items), sorted(r["ids"]))
        self.assertFalse([e for e in events if e[0] == "draw2" and e[1].get("op") == "remove"])

    def test_unknown_address_string_is_never_followed_or_dropped(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"px": [100, 100], "wh": [50, 50]}})
        d = eng.store.get(r["ids"][0])
        from dataclasses import replace
        d.at = replace(d.at, window="active", window_box=Box(0, 0, 10, 10))
        ft, t = self.tracker(eng, CLIENTS)
        for _ in range(5):
            t[0] += 0.3
            ft.poll()
        self.assertIsNotNone(eng.store.get(d.id))

    def test_closed_window_still_drops_after_two_misses(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"win": "active"}})
        ft, t = self.tracker(eng, [c for c in CLIENTS if c["address"] != CLAUDE])
        ft.poll()
        self.assertIsNotNone(eng.store.get(r["ids"][0]))
        ft.poll()
        self.assertIsNone(eng.store.get(r["ids"][0]))

    def test_window_box_of_ignores_address_case(self):
        self.assertEqual(host.window_box_of(CLIENTS, CLAUDE.upper().replace("0X", "0x")).w, 3770)
        self.assertIsNone(host.window_box_of(CLIENTS, ""))


class HitsStayOffTheBar(unittest.TestCase):
    def test_box_around_maximized_window_takes_no_clicks_outside_the_window(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"win": "active"}})
        hits = eng.payload(eng.store.get(r["ids"][0]))["hits"]
        self.assertTrue(hits)
        for x, y, w, h in hits:
            self.assertGreaterEqual(x, 61 - 1e-6, "no hit band over the bar at the left edge")
            self.assertGreaterEqual(y, 9 - 1e-6)
            self.assertLessEqual(x + w, 61 + 3770 + 1e-6)
            self.assertLessEqual(y + h, 9 + 1062 + 1e-6)

    def test_hits_never_leave_the_monitor(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "box", "at": {"px": [10, 10], "wh": [100, 100]}})   # top-left corner of the picture
        for x, y, w, h in eng.payload(eng.store.get(r["ids"][0]))["hits"]:
            self.assertGreaterEqual(x, 0)
            self.assertGreaterEqual(y, 0)

    def test_label_on_window_keeps_its_card_hit(self):
        eng, events, _ = engine()
        r = eng.draw({"do": "draw", "shape": "label", "text": "Claude window", "at": {"win": "active"}})
        p = eng.payload(eng.store.get(r["ids"][0]))
        self.assertTrue(any(h[2] > 100 for h in p["hits"]))


class Visible(unittest.TestCase):
    def test_default_lifetime_is_a_minute_and_explicit_seconds_win(self):
        eng, events, _ = engine()
        a = eng.draw({"do": "draw", "shape": "box", "at": {"win": "active"}})
        b = eng.draw({"do": "draw", "shape": "box", "at": {"win": "active"}, "seconds": 8})
        self.assertEqual(eng.payload(eng.store.get(a["ids"][0]))["seconds"], 60.0)
        self.assertEqual(eng.payload(eng.store.get(b["ids"][0]))["seconds"], 8.0)
        self.assertEqual(where_is.action_for(Box(100, 100, 50, 20, "DP-3"), screen(), "x")["seconds"], 60.0)

    def test_stroke_is_thicker(self):
        eng, _, _ = engine()
        r = eng.draw({"do": "draw", "shape": "circle", "at": {"px": [100, 100], "wh": [60, 30]}})
        stroke = [p for p in eng.store.get(r["ids"][0]).rendered.prims if p.get("role") == "stroke"][0]
        self.assertGreaterEqual(stroke["w"], 5.0)

    def test_circle_is_centred_on_the_word_everywhere_on_an_ultrawide(self):
        sc = screen()
        for bx, by, bw, bh in [(236.5, 205, 31.0, 17.0), (1034.4, 190, 66.5, 24.0), (2500.3, 601.7, 77.7, 19.3),
                               (3.2, 3.3, 20.1, 14.9), (3700.4, 1040.6, 60.2, 20.5)]:
            box = Box(bx, by, bw, bh, "DP-3", "ocr")
            act = where_is.action_for(box, sc, "word")
            eng, events, _ = engine()
            r = eng.draw(act)
            self.assertTrue(r["ok"], (box, r))
            d = eng.store.get(r["ids"][0])
            self.assertAlmostEqual(d.rendered.box.cx, box.cx, delta=0.5, msg=str(box))
            self.assertAlmostEqual(d.rendered.box.cy, box.cy, delta=0.5, msg=str(box))


class SemanticSkipsWindowFinder(unittest.TestCase):
    def test_time_does_not_box_a_window_titled_timeline(self):
        import where_is as w
        self.assertTrue(w.is_semantic("time"))
        self.assertFalse(w.is_semantic("claude window"))
        f = w.window_finder([{"app": "kdenlive", "title": "Timeline", "lat": [0, 0], "lsize": [10, 10]}])
        self.assertIsNotNone(f("time"))     # the finder alone would match: handle() must not ask it for semantic targets


if __name__ == "__main__":
    unittest.main()
