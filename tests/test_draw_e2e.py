"""End to end through DrawEngine: the four user stories from the drawing brief."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import unittest

from drawing import commands
from drawing.engine import DrawEngine
from drawing.anchors import Sources
from drawing.geometry import Box, Monitor, ShotMap


def rig(marks):
    src = Sources(shot=ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1280, 720), marks=lambda i: marks.get(i))
    ev = []
    eng = DrawEngine(lambda e, d: ev.append((e, d)), lambda: src, lambda: [Monitor("DP-1", 0, 0, 1920, 1080)], now=lambda: 1000.0)
    return eng, ev


class Stories(unittest.TestCase):
    def test_wallpaper_arrow_and_spotlight_are_anchored(self):
        marks = {"m1": Box(700, 400, 160, 40)}
        eng, ev = rig(marks)
        r = eng.draw({"do": "draw", "shapes": [
            {"shape": "spotlight", "at": {"mark": "m1"}},
            {"shape": "arrow", "at": {"px": [300, 200]}, "to": {"mark": "m1"}, "text": "Change wallpaper"}]})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(r["ids"]), 2)
        self.assertTrue(any(d.get("op") == "upsert" for e, d in ev))

    def test_missing_anchor_is_reported_not_drawn_at_origin(self):
        eng, ev = rig({})
        r = eng.draw({"do": "draw", "shape": "arrow", "at": {"px": [300, 200]}, "to": {"mark": "zz"}})
        self.assertFalse(r["ok"])
        self.assertFalse(any(d.get("op") == "upsert" for e, d in ev))

    def test_tutorial_next_and_clear(self):
        marks = {"m1": Box(100, 100, 80, 30), "m2": Box(300, 200, 80, 30)}
        eng, ev = rig(marks)
        r = eng.draw({"do": "draw", "shapes": [
            {"shape": "badge", "at": {"mark": "m1"}, "group": "t", "step": 1},
            {"shape": "badge", "at": {"mark": "m2"}, "group": "t", "step": 2}]})
        self.assertTrue(r["ok"], r)
        self.assertEqual(commands.parse("next", True), {"do": "draw_step", "dir": 1})
        eng.step(1)
        self.assertEqual(commands.parse("clear drawings"), {"do": "clear_drawing"})
        eng.clear({})
        self.assertTrue(any(d.get("op") == "clear" for e, d in ev))

    def test_pen_and_circled(self):
        self.assertEqual(commands.parse("let me draw"), {"do": "pen_start"})
        self.assertTrue(commands.wants_circled("explain what I circled"))


if __name__ == "__main__":
    unittest.main()
