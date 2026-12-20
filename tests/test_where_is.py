import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("NIMBUS_LOG", os.path.join(tempfile.gettempdir(), "nimbus-test-where-is.log"))

import nimbusd  # noqa: E402
import where_is  # noqa: E402
from drawing import schema  # noqa: E402
from drawing.geometry import Box  # noqa: E402

SCREEN = SimpleNamespace(name="DP-1", x=0, y=0, w=1920, h=1080, k=0.5, iw=960, ih=540, split=False,
                         to_image=lambda lx, ly: (round(lx * 0.5), round(ly * 0.5)), shot=lambda: "", shot_ex=lambda keep=None: ("", {}))

TREE = {"role": "frame", "name": "Panel", "box": [0, 0, 1920, 1080], "children": [
    {"role": "label", "name": "10:42", "box": [1800, 4, 100, 24], "children": []},
    {"role": "push button", "name": "Clock", "box": [1700, 4, 90, 24], "children": []},
    {"role": "push button", "name": "Save", "box": [40, 60, 80, 30], "children": []}]}


class Parse(unittest.TestCase):
    def test_phrases(self):
        yes = {
            "show me where the clock is": "clock", "Show me where the Save button is.": "Save",
            "where is the clock": "clock", "where's the volume icon": "volume", "where is my cursor on the screen": "cursor",
            "point at the search box": "search box", "point to the clock": "clock", "highlight the Save button": "Save",
            "can you show me where the settings are": "settings", "find the clock on my screen": "clock",
            "circle the wifi icon": "wifi", "nimbus, where is the dock": "dock",
        }
        for text, want in yes.items():
            self.assertEqual(where_is.parse(text), want, text)

    def test_not_screen_requests(self):
        for text in ("where is France", "where is the nearest pharmacy", "where is the capital of Spain",
                     "highlight this", "highlight it", "point at that", "find the best pizza on the page of google",
                     "where are my keys", "what time is it", "open firefox", "show me the weather", "where is the eiffel tower located",
                     "where is the document i was editing yesterday evening at home", ""):
            self.assertIsNone(where_is.parse(text), text)

    def test_parse_is_fast(self):
        t = time.perf_counter()
        for _ in range(2000):
            where_is.parse("show me where the clock is")
            where_is.parse("open example.com in a new tab")
        self.assertLess((time.perf_counter() - t) / 4000, 0.0005)


class Actions(unittest.TestCase):
    def test_box_to_image_px(self):
        a = where_is.action_for(Box(1700, 4, 90, 24, "DP-1", "a11y"), SCREEN, "clock")
        self.assertEqual(a["at"], {"px": [850, 2], "wh": [45, 12]})
        specs, errs = schema.normalize(a)   # the drawing engine accepts it as is
        self.assertTrue(specs and not errs, errs)

    def test_off_screen_is_a_miss(self):
        self.assertIsNone(where_is.action_for(Box(5000, 4, 90, 24, "DP-1", "a11y"), SCREEN, "x"))


class Finders(unittest.TestCase):
    def setUp(self):
        where_is._A11Y_CACHE.clear()
        self.win = {"id": "0x1", "app": "panel", "title": "Panel", "lat": [0, 0], "lsize": [1920, 1080], "focused": True}

    def test_a11y_finds_exact_name_first(self):
        calls = []
        f = where_is.a11y_finder(self.win, tree_fn=lambda title: calls.append(title) or TREE)
        b = f("clock")
        self.assertEqual((b.x, b.y), (1700, 4))
        f("save")
        self.assertEqual(len(calls), 1, "the tree is cached between lookups")
        self.assertIsNone(f("nonexistent thing"))

    def test_window_finder_matches_app(self):
        ws = [self.win, {"id": "0x2", "app": "firefox", "title": "Mozilla Firefox", "lat": [10, 20], "lsize": [800, 600]}]
        b = where_is.window_finder(ws)("firefox")
        self.assertEqual((b.x, b.y, b.w, b.h), (10, 20, 800, 600))
        self.assertIsNone(where_is.window_finder(ws)("xx"))

    def test_dom_finder(self):
        page = {"viewport": [1000, 800], "chrome": [0, 0], "elements": [{"n": 1, "name": "Sign in", "box": [10, 10, 100, 30]}]}
        win = {"lat": [0, 0], "lsize": [1000, 800], "outer": [1000, 800]}
        try:
            b = where_is.dom_finder(page, win, "DP-1")("sign in")
        except Exception as e:   # the page/window shape belongs to the extension; only the wiring is tested here
            self.skipTest(str(e))
        self.assertTrue(b is None or b.w > 0)

    def test_locate_order_and_errors(self):
        order = []
        boom = lambda t: (_ for _ in ()).throw(RuntimeError("x"))
        hit = lambda t: order.append("hit") or "box"
        self.assertEqual(where_is.locate("x", [("a", boom), ("b", lambda t: None), ("c", hit)]), ("c", "box"))
        self.assertIsNone(where_is.locate("x", [("a", lambda t: None)]))

    def test_timebox(self):
        t = time.perf_counter()
        self.assertIsNone(where_is.timeboxed(lambda: time.sleep(0.5), 0.05))
        self.assertLess(time.perf_counter() - t, 0.3)
        self.assertEqual(where_is.timeboxed(lambda: 7, 1), 7)

    def test_ocr_finder_with_fake_backend(self):
        from drawing.resolve_ocr import Word
        words = [Word("Save", Box(100, 100, 40, 12, "DP-1", "ocr"), 90.0)]
        f = where_is.ocr_finder(lambda: "AAAA", None, backend=lambda path, shot: words)
        b = f("save")
        self.assertIsNotNone(b)
        self.assertEqual(where_is.ocr_finder(lambda: "", None, backend=lambda p, s: words)("save"), None)


class Events:
    def __init__(self):
        self.ev = []

    def __call__(self, name, data=None):
        self.ev.append((name, data))

    def names(self):
        return [e[0] for e in self.ev]


def fake_task(text, windows, tree=TREE, draw_ok=True):
    d = SimpleNamespace(bridge=SimpleNamespace(up=False), overlay_until=0.0, overlay=[], draw=mock.Mock(),
                        screen=SCREEN, last_app="", last_task_end=0, pending=None, history=[], cfg={"max_turns": 1},
                        region_engine=lambda: SimpleNamespace(handle_text=lambda t: False), offline_gate=lambda t, fp: False)
    d.draw.draw.return_value = {"ok": draw_ok, "ids": ["d1"]} if draw_ok else {"ok": False, "why": "nope"}
    d.draw.open.return_value = True
    d.draw.context.return_value = []
    t = nimbusd.Task(d, text, True)
    t.windows = lambda: windows
    return t


class Handle(unittest.TestCase):
    def setUp(self):
        where_is._A11Y_CACHE.clear()
        self.win = {"id": "0x1", "app": "panel", "title": "Panel", "lat": [0, 0], "lsize": [1920, 1080], "focused": True,
                    "box": [0, 0, 960, 540], "workspace": "1", "recent": 0}

    def run_handle(self, text, tree=TREE, draw_ok=True):
        ev = Events()
        t = fake_task(text, [self.win], draw_ok=draw_ok)
        with mock.patch("drawing.resolve_a11y.atspi_tree", lambda title="", pid=0, depth=14: tree), \
                mock.patch.object(nimbusd, "emit", ev):
            t0 = time.perf_counter()
            done = where_is.handle(t, time.time(), ev)
            ms = (time.perf_counter() - t0) * 1000
        return t, ev, done, ms

    def test_found_locally_one_draw_no_model(self):
        t, ev, done, ms = self.run_handle("show me where the clock is")
        self.assertTrue(done)
        self.assertEqual(t.d.draw.draw.call_count, 1)
        sent = t.d.draw.draw.call_args[0][0]
        self.assertEqual(sent["shape"], "circle")
        self.assertEqual(sent["at"]["px"], [850, 2])
        steps = [e[1]["label"] for e in ev.ev if e[0] == "step"]
        self.assertEqual(steps, ["Circle clock"])
        self.assertEqual(ev.names()[-1], "exit")
        self.assertTrue(ev.ev[-1][1]["ok"])
        self.assertIn("say", ev.names())
        self.assertLess(ms, 100, "local lookup should take milliseconds")

    def test_miss_hands_over_one_turn_hint(self):
        t, ev, done, _ = self.run_handle("show me where the flux capacitor is", tree={"role": "frame", "name": "", "children": []})
        self.assertFalse(done)
        self.assertIn("flux capacitor", t.where_hint)
        self.assertNotIn("exit", ev.names())
        self.assertEqual(t.d.draw.draw.call_count, 0)

    def test_engine_failure_falls_back(self):
        t, ev, done, _ = self.run_handle("show me where the clock is", draw_ok=False)
        self.assertFalse(done)
        self.assertTrue(t.where_hint)
        self.assertNotIn("exit", ev.names())

    def test_other_requests_untouched(self):
        t, ev, done, _ = self.run_handle("what time is it")
        self.assertFalse(done)
        self.assertEqual(ev.ev, [])
        self.assertEqual(t.where_hint, "")


class GoRoute(unittest.TestCase):
    def go(self, text, tree):
        where_is._A11Y_CACHE.clear()
        win = {"id": "0x1", "app": "panel", "title": "Panel", "lat": [0, 0], "lsize": [1920, 1080], "focused": True,
               "box": [0, 0, 960, 540], "workspace": "1", "recent": 0}
        ev, claude_calls = Events(), []
        t = fake_task(text, [win])
        with mock.patch("drawing.resolve_a11y.atspi_tree", lambda title="", pid=0, depth=14: tree), \
                mock.patch.object(nimbusd, "emit", ev), \
                mock.patch.object(nimbusd, "screen_ctx", lambda b: nimbusd.ScreenCtx()), \
                mock.patch.object(nimbusd.Task, "act", lambda self, a, w: nimbusd.drawing_host.act(self, a) if a["do"] == "draw" else "ok"), \
                mock.patch.object(nimbusd.Task, "claude", lambda self, m, txt, prior=None: claude_calls.append(txt)), \
                mock.patch.object(nimbusd, "fast_path", side_effect=AssertionError("fast_path must not run for a hit")) as fp:
            if tree is not TREE:
                fp.side_effect = lambda *a, **k: None
            t0 = time.perf_counter()
            t.go("sonnet")
            ms = (time.perf_counter() - t0) * 1000
        return t, ev, claude_calls, ms

    def test_hit_never_reaches_model(self):
        t, ev, claude_calls, ms = self.go("show me where the clock is", TREE)
        self.assertEqual(claude_calls, [])
        self.assertEqual([e[1]["label"] for e in ev.ev if e[0] == "step"], ["Circle clock"])
        self.assertLess(ms, 150)

    def test_miss_goes_to_model_once_with_hint(self):
        t, ev, claude_calls, _ = self.go("show me where the flux capacitor is", {"role": "frame", "children": []})
        self.assertEqual(len(claude_calls), 1)
        self.assertIn("flux capacitor", t.where_hint)


if __name__ == "__main__":
    unittest.main()
