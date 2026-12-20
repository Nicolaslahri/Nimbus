"""ae/easing.py: cubic-bezier -> (speed, influence) maths, array-length rules, presets and generated key sequences."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import unittest

from ae import easing as E


class Bezier(unittest.TestCase):
    def test_table(self):
        # name: (bezier, out influence, out ratio, in influence, in ratio)
        rows = {
            "easy ease": ((1 / 3, 0, 2 / 3, 1), 33.33, 0.0, 33.33, 0.0),
            "snappy": ((0.2, 0, 0, 1), 20.0, 0.0, 100.0, 0.0),
            "smooth": ((0.4, 0, 0.2, 1), 40.0, 0.0, 80.0, 0.0),
            "expo out": ((0.16, 1, 0.3, 1), 16.0, 6.25, 70.0, 0.0),
            "back": ((0.34, 1.56, 0.64, 1), 34.0, 4.588235, 36.0, 0.0),
            "ease in cubic": ((0.55, 0.055, 0.675, 0.19), 55.0, 0.1, 32.5, 0.81 / 0.325),
        }
        for name, (b, oi, orr, ii, ir) in rows.items():
            o, i = E.bezier_sides(b)
            self.assertAlmostEqual(o["influence"], oi, 2, name)
            self.assertAlmostEqual(o["ratio"], orr, 4, name)
            self.assertAlmostEqual(i["influence"], ii, 2, name)
            self.assertAlmostEqual(i["ratio"], ir, 3, name)

    def test_formula_is_the_contract_one(self):
        x1, y1, x2, y2 = 0.25, 0.5, 0.75, 0.8
        o, i = E.bezier_sides((x1, y1, x2, y2))
        self.assertAlmostEqual(o["influence"], x1 * 100)
        self.assertAlmostEqual(o["ratio"], y1 / x1)
        self.assertAlmostEqual(i["influence"], (1 - x2) * 100)
        self.assertAlmostEqual(i["ratio"], (1 - y2) / (1 - x2))
        # speed = ratio * average speed
        avg = 100 / 2.0
        self.assertAlmostEqual(E.speed(o, avg), (y1 / x1) * avg)
        self.assertAlmostEqual(E.speed(i, avg), ((1 - y2) / (1 - x2)) * avg)

    def test_x1_zero_edge(self):
        o, _ = E.bezier_sides((0, 0, 0.5, 1))
        self.assertEqual(o, {"influence": 0.1, "ratio": 0.0})        # flat start: speed 0, influence at the floor
        o, _ = E.bezier_sides((0, 1, 0.5, 1))
        self.assertEqual(o["influence"], 0.1)
        self.assertEqual(o["ratio"], E.RATIO_CAP)                    # vertical start: finite, capped
        o, _ = E.bezier_sides((0, -1, 0.5, 1))
        self.assertEqual(o["ratio"], -E.RATIO_CAP)

    def test_x2_one_edge(self):
        _, i = E.bezier_sides((0.5, 0, 1, 1))
        self.assertEqual(i, {"influence": 0.1, "ratio": 0.0})
        _, i = E.bezier_sides((0.5, 0, 1, 0))
        self.assertEqual(i["influence"], 0.1)
        self.assertEqual(i["ratio"], E.RATIO_CAP)

    def test_influence_always_in_range(self):
        for x in (-0.5, 0, 0.0004, 0.5, 1, 1.5):
            self.assertTrue(0.1 <= E.clamp_influence(x * 100) <= 100)
        for b in ((0, 0, 1, 1), (1, 1, 0, 0), (0.5, 3, 0.5, -3)):
            o, i = E.bezier_sides(b)
            for s in (o, i):
                self.assertTrue(0.1 <= s["influence"] <= 100, b)
                self.assertTrue(abs(s["ratio"]) <= E.RATIO_CAP)

    def test_x_outside_unit_range_is_refused(self):
        with self.assertRaises(ValueError):
            E.bezier_sides((1.2, 0, 0.5, 1))
        with self.assertRaises(ValueError):
            E.bezier_sides((0.2, 0, -0.1, 1))

    def test_y_may_leave_the_unit_range(self):
        o, i = E.bezier_sides((0.34, 1.56, 0.64, 1.56))
        self.assertGreater(o["ratio"], 1)
        self.assertLess(i["ratio"], 0)


class Arrays(unittest.TestCase):
    def test_segment_avg_1d_and_nd(self):
        self.assertEqual(E.segment_avg(0, 100, 2.0), [50.0])
        self.assertEqual(E.segment_avg([0, 0], [100, 50], 2.0), [50.0, 25.0])
        self.assertEqual(E.segment_avg([0, 0, 0], [10, -20, 0], 1.0), [10.0, -20.0, 0.0])

    def test_segment_avg_spatial_is_one_magnitude(self):
        self.assertEqual(E.segment_avg([0, 0], [300, 400], 1.0, spatial=True), [500.0])
        self.assertEqual(E.segment_avg([0, 0, 0], [2, 3, 6], 7.0, spatial=True), [1.0])

    def test_zero_change_and_zero_duration(self):
        self.assertEqual(E.segment_avg(5, 5, 1.0), [0.0])
        self.assertEqual(E.segment_avg([1, 2], [1, 2], 1.0, spatial=True), [0.0])
        self.assertEqual(E.segment_avg(0, 100, 0.0), [0.0])
        self.assertEqual(E.segment_avg([0, 0], [1, 1], 0.0), [0.0, 0.0])
        o, _ = E.bezier_sides((0.16, 1, 0.3, 1))
        self.assertEqual(E.ease_for(o, E.segment_avg(7, 7, 1.0)), [{"speed": 0.0, "influence": 16.0}])

    def test_ease_array_lengths(self):
        o, i = E.bezier_sides((0.16, 1, 0.3, 1))
        self.assertEqual(len(E.ease_for(o, [10.0])), 1)                       # opacity, rotation
        self.assertEqual(len(E.ease_for(o, [10.0, 20.0])), 2)                 # scale 2D
        self.assertEqual(len(E.ease_for(o, [10.0, 20.0, 5.0])), 3)            # scale 3D
        self.assertEqual(len(E.ease_for(o, E.segment_avg([0, 0], [300, 400], 1, spatial=True))), 1)   # position: ONE
        self.assertEqual(len(E.ease_for(o, [10.0, 20.0], length=1)), 1)       # spatial rule on a multi-D avg
        self.assertEqual(E.ease_for(o, [10.0, 20.0], length=1)[0]["speed"], 62.5)
        self.assertEqual([e["speed"] for e in E.ease_for(o, [10.0], length=3)], [62.5] * 3)   # padded
        with self.assertRaises(ValueError):
            E.ease_for(o, [1.0], length=0)

    def test_ease_length_by_value_type(self):
        self.assertEqual(E.ease_length("TwoD_SPATIAL"), 1)
        self.assertEqual(E.ease_length("ThreeD_SPATIAL"), 1)
        self.assertEqual(E.ease_length("TwoD"), 2)
        self.assertEqual(E.ease_length("ThreeD"), 3)
        self.assertEqual(E.ease_length("OneD"), 1)
        self.assertEqual(E.ease_length("", 2), 2)

    def test_scale_ease_values(self):
        _, i = E.bezier_sides((0.16, 1, 0.3, 0.5))            # a sloped arrival
        avg = E.segment_avg([0, 0], [100, 50], 0.5)
        e = E.ease_for(i, avg)
        self.assertAlmostEqual(e[0]["speed"], (0.5 / 0.7) * 200, 3)
        self.assertAlmostEqual(e[1]["speed"], (0.5 / 0.7) * 100, 3)
        self.assertTrue(all(x["influence"] == 70.0 for x in e))

    def test_no_negative_zero(self):
        o, _ = E.bezier_sides((1 / 3, 0, 2 / 3, 1))
        s = E.speed(o, -50.0)
        self.assertEqual(str(s), "0.0")


class Presets(unittest.TestCase):
    def test_easy_ease(self):
        r = E.resolve("easy ease")
        self.assertEqual(r["out"], {"influence": 33.33, "ratio": 0.0})
        self.assertEqual(r["in"], {"influence": 33.33, "ratio": 0.0})
        self.assertEqual(r["interp"], "bezier")
        self.assertEqual(E.EASY_INFLUENCE, 33.33)

    def test_one_sided(self):
        r = E.resolve("ease in")
        self.assertIsNone(r["out"])
        self.assertEqual(r["in"], {"influence": 33.33, "ratio": 0.0})
        r = E.resolve("ease out")
        self.assertIsNone(r["in"])
        self.assertEqual(r["out"], {"influence": 33.33, "ratio": 0.0})

    def test_named_curves(self):
        self.assertEqual(E.resolve("snappy")["out"]["influence"], 20.0)
        self.assertEqual(E.resolve("snappy")["in"]["influence"], 100.0)
        self.assertEqual(E.resolve("smooth")["out"]["influence"], 40.0)
        self.assertEqual(E.resolve("expo out")["out"]["ratio"], 6.25)

    def test_linear_and_hold(self):
        for n in ("linear", "hold"):
            r = E.resolve(n)
            self.assertEqual(r["interp"], n)
            self.assertIsNone(r["out"])
            self.assertIsNone(r["in"])

    def test_aliases(self):
        self.assertEqual(E.canonical("Easy Ease In"), "ease in")
        self.assertEqual(E.canonical("ease_out"), "ease out")
        self.assertEqual(E.canonical("overshoot"), "back")
        self.assertEqual(E.canonical("bounce in"), "bounce")
        self.assertEqual(E.canonical(None), "easy ease")
        self.assertEqual(E.canonical("ease"), "easy ease")
        with self.assertRaises(ValueError):
            E.canonical("wobbly")

    def test_explicit_bezier(self):
        r = E.resolve(None, bezier=[0.2, 0, 0, 1])
        self.assertEqual(r["name"], "bezier")
        self.assertEqual(r["out"]["influence"], 20.0)
        self.assertEqual(r["in"]["influence"], 100.0)

    def test_two_key_sequence(self):
        seq = E.two_key_sequence(E.resolve("snappy"))
        self.assertEqual([(k["frac"], k["v"]) for k in seq], [(0.0, 0.0), (1.0, 1.0)])
        self.assertIsNone(seq[0]["in"])
        self.assertIsNone(seq[1]["out"])
        self.assertEqual(seq[0]["out"]["influence"], 20.0)
        self.assertEqual(seq[1]["in"]["influence"], 100.0)


class Sequences(unittest.TestCase):
    def check_shape(self, keys):
        self.assertEqual(keys[0]["frac"], 0.0)
        self.assertEqual(keys[-1]["frac"], 1.0)
        self.assertEqual(keys[-1]["v"], 1.0)
        self.assertEqual(keys[0]["v"], 0.0)
        fr = [k["frac"] for k in keys]
        self.assertEqual(fr, sorted(set(fr)))
        self.assertIsNone(keys[0]["in"])
        self.assertIsNone(keys[-1]["out"])
        for k in keys[1:-1]:
            self.assertIsNotNone(k["in"])
            self.assertIsNotNone(k["out"])
        for k in keys:
            for s in (k["in"], k["out"]):
                if s:
                    self.assertTrue(0.1 <= s["influence"] <= 100)

    def test_overshoot(self):
        keys = E.resolve("overshoot")["keys"]
        self.check_shape(keys)
        self.assertEqual(len(keys), 3)
        self.assertAlmostEqual(keys[1]["v"], 1.1)                 # 10% past B
        self.assertEqual(keys[1]["frac"], 0.6)
        for k in keys[1:2]:
            self.assertEqual(k["in"]["ratio"], 0.0)               # speed 0 at the peak
            self.assertEqual(k["out"]["ratio"], 0.0)
        self.assertAlmostEqual(E.resolve("overshoot", amount=0.25)["keys"][1]["v"], 1.25)

    def test_bounce(self):
        keys = E.resolve("bounce")["keys"]
        self.check_shape(keys)
        vs = [k["v"] for k in keys]
        self.assertEqual(vs, [0.0, 1.0, 0.75, 1.0, 0.93, 1.0])
        self.assertTrue(all(v <= 1.0 for v in vs))                 # a bounce never goes past B

    def test_elastic(self):
        keys = E.resolve("elastic")["keys"]
        self.check_shape(keys)
        self.assertGreater(keys[1]["v"], 1.0)
        self.assertLess(keys[2]["v"], 1.0)
        self.assertGreater(keys[3]["v"], 1.0)

    def test_two_key_sequence_prefers_generated(self):
        r = E.resolve("bounce")
        self.assertIs(E.two_key_sequence(r), r["keys"])


if __name__ == "__main__":
    unittest.main()
