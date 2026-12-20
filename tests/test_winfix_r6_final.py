import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows")) if _p not in _sys.path]  # noqa: E402
import types
import unittest

import nimbusd
import win_bar_support as sup
from drawing import host as dhost


class RepeatedLead(unittest.TestCase):
    def test_collapses_exact_repeat(self):
        self.assertEqual(nimbusd.collapse_repeat_lead("what time is what time is it"), "what time is it")

    def test_leaves_normal_text_alone(self):
        for t in ("what time is it", "open open", "go go go", "play it again play it", "volume 30"):
            self.assertEqual(nimbusd.collapse_repeat_lead(t), t)

    def test_time_fast_path_hits(self):
        got = nimbusd.fast_path("what time is what time is it", nimbusd._NoBridge())
        ref = nimbusd.fast_path("what time is it", nimbusd._NoBridge())
        self.assertIsNotNone(ref)
        self.assertEqual(got, ref)


class EngineRaises(unittest.TestCase):
    def test_raised_no_target_is_draw_no_target(self):
        def boom(a):
            raise ValueError("d1: no usable target (n, mark, text, win or px)")
        eng = types.SimpleNamespace(draw=boom, open=lambda: False, context=lambda: [])
        t = types.SimpleNamespace(d=types.SimpleNamespace(draw=eng, overlay_until=0, overlay=[]))
        with self.assertRaises(dhost.DrawNoTarget):
            dhost.act(t, {"do": "draw"})


class SettingsCentre(unittest.TestCase):
    def test_centred_in_second_monitor(self):
        self.assertEqual(sup.center_in_area((1920, 0, 1600, 900), 960, 700, top_margin=48), (2240, 100))

    def test_clamped_when_taller_than_area(self):
        x, y = sup.center_in_area((0, 0, 1000, 600), 960, 700, top_margin=48)
        self.assertEqual((x, y), (20, 48))


if __name__ == "__main__":
    unittest.main()
