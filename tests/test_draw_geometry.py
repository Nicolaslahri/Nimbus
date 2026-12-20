"""Coordinates for drawing: screenshot px -> layout points, ultrawide seam, monitors, dpr, DrawMap.js, ScreenEmitter."""
import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from drawing.geometry import (Box, Monitor, Point, ShotMap, clip_to_monitors, from_local, monitor_for,  # noqa: E402
                              overlay_pieces, screenshot_to_layout, to_local)
from drawing.screens import ScreenEmitter, ScreenTable, norm_name  # noqa: E402

try:
    from PySide6.QtGui import QGuiApplication as QCoreApplication  # a GUI app, so later modules in the same run can use screens
    from PySide6.QtQml import QJSEngine
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

LEFT = Monitor("DP-1", 0, 0, 1920, 1080)
RIGHT = Monitor("DP-2", 1920, 0, 2560, 1440)
WIN2 = Monitor("\\\\.\\DISPLAY2", 2560, -200, 3840, 2160, 1.5)


def ultrawide() -> ShotMap:
    # 3440x1440 cut in two halves of 1720x1440 stacked, scale 0.5, divider strip 6 px
    hw, h, k = 1720, 1440, 0.5
    hh = round(h * k)
    return ShotMap("DP-3", 100, 50, 3440, 1440, round(hw * k), 2 * hh + 6, k, True, hw, hh)


class ShotMapTests(unittest.TestCase):
    def test_plain_offset_and_scale(self):
        s = ShotMap.plain("DP-2", 1920, 0, 2560, 1440, 1280, 720)
        self.assertEqual(s.k, 0.5)
        self.assertEqual(tuple(s.point(100, 50)), (1920 + 200, 100))

    def test_off_image_rejected_never_clamped(self):
        s = ShotMap.plain("A", 0, 0, 1000, 500)
        for bad in ((-1, 5), (5, -1), (1000, 5), (5, 500)):
            with self.assertRaises(ValueError):
                s.point(*bad)
        with self.assertRaises(ValueError):
            s.rect(900, 400, 200, 50)

    def test_split_points_map_to_halves(self):
        s = ultrawide()
        self.assertEqual(s.point(10, 10), (100 + 20, 50 + 20))
        x, y = s.point(10, s.hh + s.GAP + 10)
        self.assertEqual((x, y), (100 + 1720 + 20, 50 + 20))

    def test_divider_strip_snaps_to_left_half_bottom(self):
        s = ultrawide()
        x, y = s.point(10, s.hh + 2)
        self.assertEqual(y, 50 + (s.hh - 1) / s.k)
        self.assertEqual(s.half_of(s.hh + 2), -1)
        self.assertEqual((s.half_of(0), s.half_of(s.hh), s.half_of(s.hh + s.GAP)), (0, -1, 1))

    def test_image_point_round_trip(self):
        s = ultrawide()
        for px, py in ((5, 5), (300, 700), (s.iw - 1, s.ih - 1), (40, s.hh + s.GAP + 3)):
            lx, ly = s.point(px, py)
            ix, iy = s.image_point(lx, ly)
            self.assertAlmostEqual(ix, px, 4)
            self.assertAlmostEqual(iy, py, 4)

    def test_rect_across_divider_becomes_two_boxes(self):
        s = ultrawide()
        boxes = s.rect(100, s.hh - 20, 60, 50)
        self.assertEqual(len(boxes), 2)
        left, right = boxes
        self.assertAlmostEqual(left.y2, 50 + s.h, 3)            # reaches the bottom of the left half
        self.assertAlmostEqual(right.y, 50, 3)                  # restarts at the top of the right half
        self.assertAlmostEqual(left.x + s.hw, right.x, 3)
        self.assertAlmostEqual(left.h, 20 / s.k, 3)
        self.assertAlmostEqual(right.h, (50 - 20 - s.GAP) / s.k, 3)     # the divider strip is not drawn on

    def test_rect_inside_one_half_is_one_box(self):
        s = ultrawide()
        self.assertEqual(len(s.rect(10, 10, 50, 50)), 1)
        self.assertEqual(len(s.rect(10, s.hh + s.GAP + 5, 50, 50)), 1)

    def test_split_layout_box_and_image_rects(self):
        s = ultrawide()
        b = Box(s.seam_x - 40, 100, 80, 30, "DP-3")
        parts = s.split_layout_box(b)
        self.assertEqual([round(p.w) for p in parts], [40, 40])
        rects = s.image_rects(b)
        self.assertEqual(len(rects), 2)
        self.assertLess(rects[0][1], s.hh)
        self.assertGreater(rects[1][1], s.hh)
        self.assertEqual(len(s.image_rects(Box(s.x + 10, 100, 80, 30))), 1)

    def test_line_across_divider_is_one_straight_segment(self):
        s = ultrawide()
        pts = s.points([(10, 10), (10, s.hh + s.GAP + 10)])
        self.assertEqual(len(pts), 2)
        self.assertGreater(pts[1][0], pts[0][0] + 1000)

    def test_of_duck_types_desktop_screen(self):
        class Sc:
            name, x, y, w, h, iw, ih, k, split = "X", 5, 6, 800, 600, 400, 300, 0.5, False
        s = ShotMap.of(Sc(), [Monitor("X", 5, 6, 800, 600)])
        self.assertEqual(tuple(s.point(10, 10)), (25, 26))
        self.assertEqual(s.monitor().name, "X")

    def test_screenshot_to_layout_names_the_monitor(self):
        a, b = ShotMap.plain("A", 0, 0, 100, 100), ShotMap.plain("B", 100, 0, 100, 100)
        self.assertEqual(screenshot_to_layout([a, b], "B", 10, 10), Point(110, 10))
        with self.assertRaises(ValueError):
            screenshot_to_layout([a, b], "C", 1, 1)


class MonitorTests(unittest.TestCase):
    def test_majority_area_wins(self):
        mons = [LEFT, RIGHT]
        self.assertEqual(monitor_for(Box(1800, 100, 300, 100), mons).name, "DP-2")     # 120 | 180
        self.assertEqual(monitor_for(Box(1700, 100, 300, 100), mons).name, "DP-1")     # 220 | 80
        self.assertEqual(monitor_for(Box(1950, 100, 50, 50), mons).name, "DP-2")

    def test_degenerate_box_goes_by_centre(self):
        self.assertEqual(monitor_for(Box(2000, 10, 0, 0), [LEFT, RIGHT]).name, "DP-2")
        self.assertIsNone(monitor_for(Box(9000, 10, 5, 5), [LEFT, RIGHT]))

    def test_negative_origin_monitor(self):
        above = Monitor("DP-9", 0, -1080, 1920, 1080)
        self.assertEqual(monitor_for(Box(10, -500, 100, 100), [LEFT, above]).name, "DP-9")

    def test_clip_to_monitors_one_piece_each(self):
        parts = clip_to_monitors(Box(1900, 100, 100, 50), [LEFT, RIGHT])
        self.assertEqual([(p.screen, p.x, p.w) for p in parts], [("DP-1", 1900, 20), ("DP-2", 1920, 80)])

    def test_overlay_pieces_whole_box_on_majority(self):
        (m, b), = overlay_pieces(Box(1700, 0, 300, 50), [LEFT, RIGHT])
        self.assertEqual((m.name, b.w), ("DP-1", 300))

    def test_secondary_monitor_local_is_not_absolute(self):
        """The Windows bug: a point on a secondary monitor must land near 0 in its own window, not at its absolute x."""
        x, y = to_local((2560 + 300, -200 + 90), WIN2)
        self.assertAlmostEqual(x, 200)
        self.assertAlmostEqual(y, 60)
        bx = to_local(Box(2560, -200, 300, 150), WIN2)
        self.assertEqual(bx, [0, 0, 200, 100])

    def test_local_round_trip(self):
        for mon in (LEFT, RIGHT, WIN2):
            p = from_local(to_local((mon.x + 33, mon.y + 44), mon), mon)
            self.assertAlmostEqual(p[0], mon.x + 33)
            self.assertAlmostEqual(p[1], mon.y + 44)

    def test_json_round_trip(self):
        self.assertEqual(Monitor.from_json(WIN2.to_json()), WIN2)


class ScreenTableTests(unittest.TestCase):
    def setUp(self):
        self.t = [0.0]
        self.mons = [Monitor("DP-1", 0, 0, 1920, 1080), Monitor("DP-2", 1920, 0, 2560, 1440)]
        self.calls = 0

        def prov():
            self.calls += 1
            return list(self.mons)
        self.prov = prov

    def table(self, windows=False):
        return ScreenTable(self.prov, windows, now=lambda: self.t[0], ttl=2.0)

    def test_cached_within_ttl_and_refreshed_after(self):
        tb = self.table()
        tb.monitors(); tb.monitors()
        self.assertEqual(self.calls, 1)
        self.t[0] = 3
        tb.monitors()
        self.assertEqual(self.calls, 2)

    def test_screen_change_invalidates_and_bumps_version(self):
        tb = self.table()
        v = tb.version or (tb.monitors() and tb.version)
        self.mons.append(Monitor("HDMI-A-1", 4480, 0, 1280, 720))
        self.assertEqual(len(tb.monitors()), 2)          # still cached
        tb.invalidate()
        self.assertEqual(len(tb.monitors()), 3)
        self.assertGreater(tb.version, v)

    def test_failed_read_keeps_last_good_table(self):
        tb = self.table()
        tb.monitors()
        self.mons.clear()
        tb.invalidate()
        self.assertEqual(len(tb.monitors()), 2)

    def test_linux_ignores_dpr(self):
        tb = self.table(windows=False)
        tb.set_dpr("DP-1", 2.0)
        self.assertEqual(tb.by_name("DP-1").dpr, 1.0)

    def test_windows_dpr_per_monitor_refreshed(self):
        self.mons = [Monitor("\\\\.\\DISPLAY1", 0, 0, 2560, 1440), Monitor("\\\\.\\DISPLAY2", 2560, 0, 3840, 2160)]
        tb = self.table(windows=True)
        self.assertEqual(tb.by_name("DISPLAY2").dpr, 1.0)
        v = tb.version
        self.assertTrue(tb.update_from_overlay([{"name": "DISPLAY2", "dpr": 1.5}, {"name": "display1", "dpr": 1.0}]))
        self.assertEqual(tb.by_name("\\\\.\\DISPLAY2").dpr, 1.5)
        self.assertEqual(tb.by_name("\\\\.\\DISPLAY1").dpr, 1.0)
        self.assertGreater(tb.version, v)
        self.assertFalse(tb.update_from_overlay([{"name": "DISPLAY2", "dpr": 1.5}]))     # no change
        self.assertTrue(tb.set_dpr("DISPLAY2", 2.0))                                      # moved to another scale
        self.assertEqual(tb.at(3000, 10).dpr, 2.0)

    def test_norm_name(self):
        self.assertEqual(norm_name("\\\\.\\DISPLAY2"), "display2")
        self.assertEqual(norm_name(" DP-1 "), "dp-1")

    def test_lookup(self):
        tb = self.table()
        self.assertEqual(tb.at(2000, 5).name, "DP-2")
        self.assertIsNone(tb.at(-5, 5))
        self.assertEqual(tb.for_box(Box(1800, 0, 300, 100)).name, "DP-2")


class ScreenEmitterTests(unittest.TestCase):
    def setUp(self):
        self.out = []
        mons = [Monitor("DP-1", 0, 0, 1920, 1080), Monitor("DP-2", 1920, 0, 2560, 1440)]
        self.tb = ScreenTable(lambda: mons, now=lambda: 0.0)
        self.em = ScreenEmitter(lambda k, p: self.out.append((k, p)), self.tb)

    def test_monitors_first_then_every_event_tagged(self):
        self.em("draw2", {"op": "upsert", "d": {"id": "d1", "screen": "DP-2"}})
        self.assertEqual(self.out[0][1]["op"], "monitors")
        self.assertEqual(self.out[0][1]["list"][1]["name"], "DP-2")
        self.assertEqual(self.out[1][1]["screen"], "DP-2")
        self.em("draw2", {"op": "remove", "id": "d1", "fade": True})
        self.assertEqual(self.out[-1][1]["screen"], "DP-2")          # goes to the overlay that holds it
        self.assertEqual(sum(1 for _, p in self.out if p["op"] == "monitors"), 1)

    def test_monitors_resent_on_change(self):
        self.em("draw2", {"op": "clear"})
        self.tb.set_dpr("DP-1", 1.0)
        self.tb.windows = True
        self.tb.set_dpr("DP-1", 2.0)
        self.em("draw2", {"op": "clear"})
        self.assertEqual(sum(1 for _, p in self.out if p["op"] == "monitors"), 2)

    def test_other_events_pass_through(self):
        self.em("other", {"x": 1})
        self.assertEqual(self.out, [("other", {"x": 1})])


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class DrawMapJsTests(unittest.TestCase):
    """DrawMap.js evaluated by a bare QJSEngine: the same code the QML hosts import."""

    @classmethod
    def setUpClass(cls):
        os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.pop("QT_QPA_PLATFORMTHEME", None)
        cls.app = QCoreApplication.instance() or QCoreApplication([])
        cls.eng = QJSEngine()
        src = (ROOT / "shell/draw/DrawMap.js").read_text(encoding="utf-8")
        src = re.sub(r"^\.pragma library\s*$", "", src, flags=re.M)
        res = cls.eng.evaluate(src + "\n;({local, size, rect, abs, absRect, contains, monitorAt, clipRect, path})")
        assert not res.isError(), res.toString()
        cls.js = res

    def call(self, fn, *args):
        r = self.js.property(fn).call([self.eng.toScriptValue(a) for a in args])
        self.assertFalse(r.isError(), r.toString())
        return r.toVariant()

    def test_linux_secondary_monitor_origin_subtracted(self):
        mon = {"x": 1920, "y": 0, "w": 2560, "h": 1440, "dpr": 1}
        self.assertEqual(self.call("local", mon, 2000, 100), {"x": 80, "y": 100})

    def test_windows_secondary_monitor_origin_then_dpr(self):
        mon = WIN2.to_json()
        p = self.call("local", mon, 2560 + 300, -200 + 90)
        self.assertAlmostEqual(p["x"], 200)
        self.assertAlmostEqual(p["y"], 60)
        r = self.call("rect", mon, [2560, -200, 300, 150])
        self.assertEqual((r["x"], r["y"], r["width"], r["height"]), (0, 0, 200, 100))

    def test_dpr_missing_or_zero_is_one(self):
        self.assertEqual(self.call("size", {"x": 0, "y": 0}, 12), 12)
        self.assertEqual(self.call("size", {"x": 0, "y": 0, "dpr": 0}, 12), 12)

    def test_abs_is_inverse_of_local(self):
        mon = WIN2.to_json()
        l = self.call("local", mon, 3000, 400)
        a = self.call("abs", mon, l["x"], l["y"])
        self.assertAlmostEqual(a["x"], 3000)
        self.assertAlmostEqual(a["y"], 400)
        r = self.call("rect", mon, [2600, -100, 90, 45])
        self.assertEqual([round(v, 3) for v in self.call("absRect", mon, r)], [2600, -100, 90, 45])

    def test_matches_python_to_local(self):
        for mon in (LEFT, RIGHT, WIN2):
            js = self.call("local", mon.to_json(), mon.x + 77, mon.y + 31)
            py = to_local((mon.x + 77, mon.y + 31), mon)
            self.assertAlmostEqual(js["x"], py[0])
            self.assertAlmostEqual(js["y"], py[1])

    def test_monitor_at_half_open(self):
        ms = [LEFT.to_json(), RIGHT.to_json()]
        self.assertEqual(self.call("monitorAt", ms, 1919, 5)["name"], "DP-1")
        self.assertEqual(self.call("monitorAt", ms, 1920, 5)["name"], "DP-2")
        self.assertIsNone(self.call("monitorAt", ms, 99999, 5))

    def test_clip_rect(self):
        self.assertEqual(self.call("clipRect", RIGHT.to_json(), [1900, 10, 100, 50]), [1920, 10, 80, 50])
        self.assertIsNone(self.call("clipRect", RIGHT.to_json(), [0, 10, 100, 50]))

    def test_path_absolute_pairs_mapped(self):
        mon = {"x": 1920, "y": 0, "w": 2560, "h": 1440, "dpr": 1}
        d = self.call("path", mon, "M 2000 100 C 2010 110 2020 120 2030 130 Z")
        self.assertEqual(d, "M 80.0 100.0 C 90.0 110.0 100.0 120.0 110.0 130.0 Z")

    def test_path_dpr_scales_everything(self):
        mon = {"x": 100, "y": 100, "w": 3000, "h": 2000, "dpr": 2}
        self.assertEqual(self.call("path", mon, "M 120 140 L 220 340"), "M 10.0 20.0 L 60.0 120.0")

    def test_path_q_and_negative_and_exponent(self):
        mon = {"x": 0, "y": 0, "w": 100, "h": 100, "dpr": 1}
        self.assertEqual(self.call("path", mon, "M-5.5,2e1 Q 1 2 3 4"), "M -5.5 20.0 Q 1.0 2.0 3.0 4.0")

    def test_path_arc_keeps_flags_and_angle(self):
        mon = {"x": 100, "y": 0, "w": 100, "h": 100, "dpr": 2}
        self.assertEqual(self.call("path", mon, "M 100 0 A 40 20 30 1 0 200 100"), "M 0.0 0.0 A 20.0 10.0 30 1 0 50.0 50.0")

    def test_path_h_v_and_relative(self):
        mon = {"x": 10, "y": 20, "w": 100, "h": 100, "dpr": 1}
        self.assertEqual(self.call("path", mon, "M 10 20 H 50 V 60 l 5 5 z"), "M 0.0 0.0 H 40.0 V 40.0 l 5.0 5.0 z")

    def test_path_empty(self):
        self.assertEqual(self.call("path", {"x": 0, "y": 0}, ""), "")


if __name__ == "__main__":
    unittest.main()
