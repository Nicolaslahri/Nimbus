import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest
from unittest import mock

import quick
import voice_click as vc
from voice_click import Element, Monitor, Rect

TWO = [Monitor("A", Rect(0, 0, 1920, 1080)), Monitor("B", Rect(1920, 0, 1280, 1024))]


def el(x, y, w=80, h=30, name="x", role="push button"):
    return Element(name, role, Rect(x, y, w, h))


class Numbers(unittest.TestCase):
    def test_words_and_digits(self):
        for text, want in (("12", 12), ("twelve", 12), ("twenty one", 21), ("twenty-one", 21), ("one hundred five", 105),
                           ("hundred", 100), ("number 7", 7), ("for", 4), ("999", 999), ("click", None),
                           ("twenty twenty", None), ("1234", None), ("", None)):
            self.assertEqual(vc.parse_number(text), want, text)

    def test_reading_order_and_numbering(self):
        raw = [el(500, 12), el(10, 100), el(10, 10), el(300, 14), el(2000, 10)]
        got = vc.number_elements(raw, TWO)
        self.assertEqual([e.n for e in got], [1, 2, 3, 4, 5])
        # row 1 left to right (y 10/12/14 share a band), then the lower row, then monitor B last
        self.assertEqual([(e.rect.x, e.rect.y) for e in got], [(10, 10), (300, 14), (500, 12), (10, 100), (2000, 10)])
        self.assertEqual(got[-1].monitor, "B")

    def test_drops_duplicates_thin_and_offscreen(self):
        raw = [el(10, 10), el(11, 11, 79, 29), el(5, 5, 2, 40), el(-500, -500), el(3000, 3000), el(100, 100)]
        got = vc.number_elements(raw, TWO)
        self.assertEqual([(e.rect.x, e.rect.y) for e in got], [(10, 10), (100, 100)])

    def test_clipped_to_monitor_and_limit(self):
        got = vc.number_elements([el(1900, 10, 100, 30)], TWO)   # centre on B? 1950 is B
        self.assertEqual(got[0].monitor, "B")
        self.assertEqual(got[0].rect.x, 1920)
        many = [el(10 + (i % 20) * 90, 10 + (i // 20) * 40) for i in range(400)]
        self.assertEqual(len(vc.number_elements(many, TWO, limit=150)), 150)

    def test_badges_do_not_overlap(self):
        tight = vc.number_elements([el(10, 10, 60, 60), el(10, 10, 61, 61, role="link")], TWO)
        # the second is a near-duplicate of the first and is dropped; make a genuinely overlapping pair
        a, b = Element("a", "x", Rect(10, 10, 100, 100), 1), Element("b", "x", Rect(10, 10, 100, 90), 2)
        pos = vc.badge_positions([a, b])
        self.assertNotEqual(pos[1], pos[2])
        self.assertEqual(len(tight), 1)
        ra = Rect(pos[1][0] - vc.BADGE_W // 2, pos[1][1] - vc.BADGE_H // 2, vc.BADGE_W, vc.BADGE_H)
        rb = Rect(pos[2][0] - vc.BADGE_W // 2, pos[2][1] - vc.BADGE_H // 2, vc.BADGE_W, vc.BADGE_H)
        self.assertFalse(ra.intersects(rb))

    def test_walk_tree_skips_hidden_subtrees_and_limits(self):
        tree = {"r": ["a", "hid", "b"], "hid": ["c"], "a": [], "b": [], "c": []}
        info = lambda n: None if n == "hid" else ("push button", n, Rect(1, 1, 50, 50), n != "r")  # noqa: E731
        got = vc.walk_tree("r", lambda n: tree[n], info)
        self.assertEqual([e.name for e in got], ["a", "b"])
        self.assertEqual(len(vc.walk_tree("r", lambda n: tree[n], info, max_nodes=2)), 1)


class Grid(unittest.TestCase):
    def test_split_tiles_exactly(self):
        for r in (Rect(0, 0, 1920, 1080), Rect(7, 3, 100, 100), Rect(-1920, 0, 1366, 768)):
            cells = vc.split(r)
            self.assertEqual(len(cells), 9)
            self.assertEqual(sum(c.w * c.h for c in cells), r.w * r.h)
            self.assertEqual((cells[0].x, cells[0].y), (r.x, r.y))
            self.assertEqual((cells[-1].x + cells[-1].w, cells[-1].y + cells[-1].h), (r.x + r.w, r.y + r.h))

    def test_numbers_run_across_monitors(self):
        g = vc.GridState(TWO)
        cells = g.cells()
        self.assertEqual([c.n for c in cells], list(range(1, 19)))
        self.assertEqual({c.monitor for c in cells[:9]}, {"A"})
        self.assertEqual({c.monitor for c in cells[9:]}, {"B"})
        self.assertEqual(cells[9].rect.x, 1920)     # 10 is the top-left of monitor B

    def test_monitors_listed_left_to_right_whatever_the_order(self):
        g = vc.GridState(list(reversed(TWO)))
        self.assertEqual(g.cells()[0].monitor, "A")

    def test_drill_down_and_click(self):
        g = vc.GridState([Monitor("A", Rect(0, 0, 1800, 900))])
        self.assertEqual(g.choose(5).kind, "drill")          # middle cell 600x300 at (600,300)
        self.assertEqual(g.region, Rect(600, 300, 600, 300))
        self.assertEqual(g.center(), (900, 450))
        self.assertEqual(g.choose(1).kind, "drill")          # 200x100
        self.assertEqual(g.region, Rect(600, 300, 200, 100))
        last = g.choose(9)                                   # 67x33: both <= 80, so this number clicks
        self.assertEqual(last.kind, "click")
        self.assertTrue(Rect(600, 300, 200, 100).contains(*last.point))
        self.assertEqual(last.point, (766, 383))

    def test_click_point_on_second_monitor(self):
        g = vc.GridState(TWO)
        g.choose(10)                                          # B's top-left cell, 427x341 at (1920, 0)
        g.choose(5)
        self.assertTrue(TWO[1].rect.contains(*g.center()))

    def test_undo_and_bad_numbers(self):
        g = vc.GridState(TWO)
        self.assertEqual(g.choose(19).kind, "bad")
        self.assertEqual(g.choose(0).kind, "bad")
        self.assertFalse(g.undo())
        g.choose(3)
        g.choose(2)
        self.assertEqual(g.depth, 2)
        self.assertTrue(g.undo())
        self.assertEqual(g.depth, 1)
        self.assertEqual(len(g.cells()), 9)
        self.assertEqual([c.n for c in g.cells()], list(range(1, 10)))   # inside a cell the numbers restart at 1
        self.assertTrue(g.undo())
        self.assertEqual(len(g.cells()), 18)
        self.assertIsNone(g.center())

    def test_drawings_are_per_monitor(self):
        g = vc.GridState(TWO)
        rel = vc.grid_draws(g, True)
        self.assertEqual(len(rel), 36)
        b_box = next(d for d in rel if d["shape"] == "box" and d["monitor"] == "B")
        self.assertEqual(b_box["at"], [0, 0])                 # relative to monitor B
        absolute = vc.grid_draws(g, False)
        self.assertTrue(all("monitor" not in d for d in absolute))
        self.assertIn([1920, 0], [d["at"] for d in absolute])
        self.assertTrue(all(d["passthrough"] for d in rel))
        self.assertEqual(len({d["id"] for d in rel}), 36)


class Commands(unittest.TestCase):
    def setUp(self):
        vc._reset()
        self.events = []
        self.emit = lambda ev, data: self.events.append((ev, data))
        self.clicks = []
        patches = [mock.patch.object(vc, "monitors", return_value=TWO),
                   mock.patch.object(vc, "click_at", side_effect=lambda *a, **k: self.clicks.append((a, k))),
                   mock.patch.object(vc.time, "sleep")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def match(self, text):
        got = quick.match(text)
        return got[1] if got and got[1]["do"] == "voice_click" else None

    def test_phrases_only_when_active(self):
        self.assertEqual(self.match("show numbers"), {"do": "voice_click", "what": "numbers", "scope": "window"})
        self.assertEqual(self.match("show numbers in this app")["scope"], "app")
        self.assertEqual(self.match("show numbers on screen")["scope"], "screen")
        self.assertEqual(self.match("Show grid.")["what"], "grid")
        for t in ("click 12", "12", "double 4", "right twelve", "undo", "click", "cancel"):
            self.assertIsNone(self.match(t), t)               # nothing up: these are not ours

    def test_phrases_when_numbers_up(self):
        vc.MODE.kind, vc.MODE.until = "numbers", 1e18
        self.assertEqual(self.match("click 12"), {"do": "voice_click", "what": "select", "n": 12, "how": "click"})
        self.assertEqual(self.match("12")["n"], 12)
        self.assertEqual(self.match("double twelve")["how"], "double")
        self.assertEqual(self.match("right 3")["how"], "right")
        self.assertEqual(self.match("hover 3")["how"], "hover")
        self.assertEqual(self.match("hide numbers")["what"], "hide")
        self.assertIsNone(self.match("undo"))                 # numbers have no levels

    def test_click_by_number_end_to_end(self):
        els = [el(100, 100, 100, 40, "Save"), el(300, 100, 100, 40, "Open"), el(2000, 50, 100, 40, "Other screen")]
        with mock.patch.object(vc, "collect_elements", return_value=els):
            say = vc.run(quick.match("show numbers")[1], self.emit)
        self.assertIn("3 numbers", say)
        self.assertEqual(sum(1 for ev, _ in self.events if ev == "draw"), 1 + 3)   # clear + 3 badges
        self.assertEqual(self.events[1][1]["text"], "1")
        self.assertEqual(self.events[-1][1]["monitor"], "B")                       # number 3 is on monitor B
        self.events.clear()
        say = vc.run(quick.match("click three")[1], self.emit)
        self.assertEqual(self.clicks, [((2050, 70, "left", 1, False), {})])
        self.assertIn("Other screen", say)
        self.assertEqual(self.events[0], ("draw", {"clear": True}))
        self.assertFalse(vc.active())                                              # one click, then done

    def test_double_right_and_missing_number(self):
        els = [el(100, 100, 100, 40), el(300, 100, 100, 40)]
        with mock.patch.object(vc, "collect_elements", return_value=els):
            vc.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit)
        self.assertIn("No number 9", vc.run(quick.match("click 9")[1], self.emit))
        self.assertTrue(vc.active())
        vc.run(quick.match("double 2")[1], self.emit)
        self.assertEqual(self.clicks[-1][0], (350, 120, "left", 2, False))
        with mock.patch.object(vc, "collect_elements", return_value=els):
            vc.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit)
        vc.run(quick.match("right 1")[1], self.emit)
        self.assertEqual(self.clicks[-1][0], (150, 120, "right", 1, False))

    def test_empty_tree_falls_back_to_grid(self):
        with mock.patch.object(vc, "collect_elements", return_value=[]):
            say = vc.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit)
        self.assertIn("grid", say.lower())
        self.assertEqual(vc.MODE.kind, "grid")
        with mock.patch.object(vc, "collect_elements", side_effect=RuntimeError("no tree")):
            vc.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit)
        self.assertEqual(vc.MODE.kind, "grid")

    def test_grid_drill_undo_and_click_multi_monitor(self):
        vc.run(quick.match("show grid")[1], self.emit)
        self.assertEqual(vc.MODE.kind, "grid")
        self.assertIn("Zoomed", vc.run(quick.match("10")[1], self.emit))        # monitor B, top left
        self.assertEqual(vc.MODE.grid.depth, 1)
        self.assertIn("Back", vc.run(quick.match("undo")[1], self.emit))
        self.assertEqual(vc.MODE.grid.depth, 0)
        self.assertIn("whole screen", vc.run(quick.match("go back")[1], self.emit))
        vc.run(quick.match("10")[1], self.emit)
        vc.run(quick.match("5")[1], self.emit)
        self.assertEqual(vc.MODE.grid.depth, 2)
        vc.run(quick.match("click")[1], self.emit)                              # middle of the current cell
        (x, y, button, count, hover), _ = self.clicks[-1]
        self.assertTrue(TWO[1].rect.contains(x, y))
        self.assertEqual((button, count), ("left", 1))
        self.assertFalse(vc.active())

    def test_grid_numbers_click_when_cell_is_small(self):
        vc.run({"do": "voice_click", "what": "grid"}, self.emit)
        for n in (1, 5, 5):
            vc.run({"do": "voice_click", "what": "select", "n": n}, self.emit)
            if not vc.active():
                break
        else:
            vc.run({"do": "voice_click", "what": "select", "n": 5}, self.emit)
        self.assertEqual(len(self.clicks), 1)
        self.assertTrue(TWO[0].rect.contains(*self.clicks[0][0][:2]))

    def test_lapse_and_hide(self):
        vc.run({"do": "voice_click", "what": "grid"}, self.emit)
        vc.MODE.until = 0.0
        self.assertIsNone(self.match("12"))                                    # lapsed: nothing numbered any more
        vc.run({"do": "voice_click", "what": "grid"}, self.emit)
        self.assertEqual(vc.run(quick.match("hide grid")[1], self.emit), "Cleared.")
        self.assertFalse(vc.active())

    def test_mac_degrades(self):
        with mock.patch.object(vc, "MAC", True), mock.patch.object(vc, "WIN", False):
            with self.assertRaises(RuntimeError):
                vc.collect_elements("window")
            say = vc.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit)
        self.assertIn("accessibility", say)

    def test_runs_through_quick_run_and_fast_path(self):
        import nimbusd
        fp = nimbusd.fast_path("show numbers", mock.Mock(up=False))
        self.assertEqual(fp[1][0]["args"]["what"], "numbers")
        with mock.patch.object(vc, "collect_elements", return_value=[el(10, 10)]):
            self.assertIn("1 numbers", quick.run({"do": "voice_click", "what": "numbers", "scope": "window"}, self.emit))
        fp = nimbusd.fast_path("click 1", mock.Mock(up=False))
        self.assertEqual(fp[1][0]["args"]["n"], 1)


if __name__ == "__main__":
    unittest.main()
