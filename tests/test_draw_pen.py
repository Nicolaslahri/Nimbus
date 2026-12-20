"""Pen mode: session timing, stroke box / crop / simplification, monitor choice, engine wiring, and the real QML."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import base64
import io
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from drawing import pen, pen_region
from drawing.engine import DrawEngine
from drawing.geometry import Monitor

ROOT = Path(__file__).resolve().parent.parent

try:
    from PIL import Image
    import PySide6  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False


def circle(cx, cy, r, n=60, p=0.5):
    return [[cx + r * math.cos(2 * math.pi * t / n), cy + r * math.sin(2 * math.pi * t / n), p] for t in range(n + 1)]


class RegionTests(unittest.TestCase):
    def test_bbox_pads_24(self):
        bb = pen_region.bbox([[[100, 200, .5], [160, 240, .5]]])
        self.assertEqual(bb, [76, 176, 108, 88])
        self.assertIsNone(pen_region.bbox([]))

    def test_region_clamped_to_frame_and_scaled(self):
        s = [circle(30, 30, 20)]
        r = pen_region.region_px(s, (0, 0), 1.0, (1920, 1080))
        self.assertEqual(r[:2], [0, 0])                      # padding would go negative: clamped
        r2 = pen_region.region_px([circle(500, 400, 50)], (100, 100), 2.0, (3840, 2160))
        self.assertEqual(r2, [(500 - 50 - 24 - 100) * 2, (400 - 50 - 24 - 100) * 2, 2 * (100 + 48), 2 * (100 + 48)])

    def test_region_off_frame_is_none(self):
        self.assertIsNone(pen_region.region_px([circle(5000, 5000, 10)], (0, 0), 1.0, (1920, 1080)))

    def test_origin_of_second_monitor(self):
        r = pen_region.region_px([circle(2500, 300, 40)], (1920, 0), 1.0, (1920, 1080))
        self.assertEqual(r[0], 2500 - 40 - 24 - 1920)

    def test_rdp_keeps_corners_drops_collinear(self):
        line = [[i, 0] for i in range(50)] + [[49, i] for i in range(1, 50)]
        out = pen_region.rdp(line, 0.5)
        self.assertEqual(len(out), 3)
        self.assertIn([49, 0], out)

    def test_simplify_limit_and_shape(self):
        big = [circle(500, 500, 200, n=5000)]
        out = pen_region.simplify(big, 1.0, 400)
        self.assertLessEqual(sum(len(s) for s in out), 400)
        xs = [p[0] for p in out[0]]
        self.assertAlmostEqual(min(xs), 300, delta=3)
        self.assertAlmostEqual(max(xs), 700, delta=3)

    def test_simplify_many_strokes_still_limited(self):
        strokes = [[[i, i, .5], [i + 5, i + 9, .5], [i + 10, i, .5]] for i in range(600)]
        self.assertLessEqual(sum(len(s) for s in pen_region.simplify(strokes, 1.0, 400)), 400)
        self.assertLessEqual(sum(len(s) for s in pen_region.simplify(strokes[:200], 1.0, 400)), 400)

    def test_simplify_scales_to_frame_px(self):
        out = pen_region.simplify([[[10, 20, .5], [30, 60, .5]]], 2.0)
        self.assertEqual(out, [[[20.0, 40.0], [60.0, 120.0]]])

    def test_build_crops_the_frame(self):
        frame = Image.new("RGB", (400, 300), "#101010") if HAVE else None
        if frame is None:
            self.skipTest("Pillow missing")
        for x in range(150, 250):
            for y in range(100, 200):
                frame.putpixel((x, y), (255, 0, 0))
        out = pen_region.build([circle(200, 150, 40)], "circle or loop", frame, (0, 0), 1.0)
        self.assertTrue(out["ok"])
        self.assertEqual(out["drawn_region"], [136, 86, 128, 128])
        crop = Image.open(io.BytesIO(base64.b64decode(out["crop"])))
        self.assertEqual(crop.size, (128, 128))
        r, g, b = crop.getpixel((64, 64))
        self.assertGreater(r, 200)
        self.assertIn("circle or loop", out["text"])
        self.assertIn("128x128", out["text"])

    def test_build_nothing_drawn(self):
        self.assertFalse(pen_region.build([], "mark")["ok"])

    def test_big_crop_is_shrunk(self):
        frame = Image.new("RGB", (4000, 3000), "#222")
        out = pen_region.build([[[10, 10, .5], [3900, 2900, .5]]], "mark", frame)
        im = Image.open(io.BytesIO(base64.b64decode(out["crop"])))
        self.assertLessEqual(max(im.size), pen_region.MAX_CROP_SIDE)


class SessionTests(unittest.TestCase):
    def test_monitor_under_cursor(self):
        mons = [Monitor("DP-1", 0, 0, 1920, 1080), Monitor("HDMI-1", 1920, 0, 2560, 1440)]
        self.assertEqual(pen.monitor_at(mons, 2000, 500).name, "HDMI-1")
        self.assertEqual(pen.monitor_at(mons, 1919, 1079).name, "DP-1")
        self.assertEqual(pen.monitor_at(mons, 9999, 9999).name, "DP-1")   # off every monitor: the first
        self.assertIsNone(pen.monitor_at([], 0, 0))

    def test_no_finish_before_pause_and_no_input_after_done(self):
        s = pen.PenSession("DP-1")
        self.assertFalse(s.idle_done(100))                       # nothing drawn yet
        s.add_stroke(circle(100, 100, 30), now=5.0)
        self.assertFalse(s.idle_done(6.1))
        self.assertTrue(s.idle_done(6.25))
        s.add_stroke(circle(300, 300, 30), now=7.0)               # a new stroke restarts the wait
        self.assertFalse(s.idle_done(7.5))
        self.assertTrue(s.finish())
        s.add_stroke(circle(1, 1, 30))
        self.assertEqual(len(s.strokes), 2)

    def test_cancel_blocks_finish(self):
        s = pen.PenSession("DP-1")
        s.add_stroke(circle(100, 100, 30))
        s.cancel()
        self.assertFalse(s.finish())

    def test_shape_hints(self):
        u = pen.PenSession("x"); u.add_stroke([[i * 10, 100 + (i % 2), .5] for i in range(30)])
        self.assertEqual(u.shape_hint(), "underline")
        c = pen.PenSession("x"); c.add_stroke(circle(100, 100, 50))
        self.assertEqual(c.shape_hint(), "circle or loop")

    def test_payload_matches_region_module(self):
        s = pen.PenSession("DP-1")
        s.add_stroke(circle(300, 300, 50))
        out = pen.payload(s, None, (0, 0), 1.0, "what is this")
        self.assertEqual(out["ask"], "what is this")
        self.assertEqual(out["drawn_region"], pen_region.region_px(s.strokes))


class EngineWiringTests(unittest.TestCase):
    def make(self):
        ev = []
        mons = [Monitor("DP-1", 0, 0, 1920, 1080)]
        from drawing import providers
        from drawing.geometry import ShotMap
        shot = ShotMap.plain("DP-1", 0, 0, 1920, 1080, 1280, 720)
        src = providers.build_sources(shot, marks=[])
        return DrawEngine(lambda e, d: ev.append((e, d)), lambda: src, lambda: mons), ev

    def test_ink_done_emits_pen_off_and_keeps_ink_30s(self):
        eng, ev = self.make()
        eng.pen_start("DP-1")
        out = eng.ink_done({"strokes": [circle(400, 400, 60)], "screen": "DP-1"})
        self.assertTrue(out["ok"])
        self.assertIn(("draw2", {"op": "pen", "on": False}), ev)
        d = eng.store.all()[0]
        self.assertEqual(d.shape, "ink")
        self.assertAlmostEqual(d.expires - eng.now(), 30, delta=3)

    def test_empty_ink_done_cancels(self):
        eng, ev = self.make()
        eng.pen_start("DP-1")
        out = eng.ink_done({"strokes": [], "screen": "DP-1"})
        self.assertFalse(out["ok"])
        self.assertIn(("draw2", {"op": "pen", "on": False}), ev)


@unittest.skipUnless(HAVE, "PySide6 / Pillow not installed")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        d = tempfile.mkdtemp(prefix="nimbus-pen-test-")
        cls.out = Path(d) / "pen.png"
        env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        r = subprocess.run([sys.executable, "-m", "drawing.harness.render_pen", str(cls.out)], cwd=ROOT, env=env,
                           capture_output=True, text=True, timeout=90)
        cls.stderr = r.stderr
        assert r.returncode == 0 and cls.out.exists(), r.stderr[-800:]
        cls.im = Image.open(cls.out).convert("RGB")
        cls.s = cls.im.width / 1920

    def cyan(self, x, y, w, h):
        im = self.im.crop((round(x * self.s), round(y * self.s), round((x + w) * self.s), round((y + h) * self.s)))
        px = im.get_flattened_data() if hasattr(im, 'get_flattened_data') else im.getdata()
        return sum(1 for r, g, b in px if abs(r - 0x83) < 24 and abs(g - 0xe4) < 24 and abs(b - 0xfa) < 24)

    def test_no_qml_errors(self):
        self.assertNotIn("LOG", self.stderr)
        self.assertNotIn("Error", self.stderr)

    def test_ink_lands_where_drawn_and_only_there(self):
        self.assertGreater(self.cyan(1250, 880, 330, 100), 300)       # the loop round Save
        self.assertGreater(self.cyan(700, 400, 300, 50), 100)         # the underline
        self.assertEqual(self.cyan(100, 600, 400, 300), 0)            # nothing elsewhere

    def test_toolbar_is_a_dark_pill_at_top(self):
        px = self.im.getpixel((round(960 * self.s), round(48 * self.s)))
        self.assertLess(sum(px), 200)                                  # glass is dark


if __name__ == "__main__":
    unittest.main()
