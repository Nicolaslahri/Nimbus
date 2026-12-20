"""A draw is only "ok" when it really is on screen: unresolved targets and an overlay that never answers fail the
step (they used to return a JSON {"ok": false} that the step runner ticked green)."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402
import json
import threading
import types
import unittest

from drawing import host as dhost
from drawing import providers
from drawing.anchors import Sources, Unresolved, resolve
from drawing.engine import DrawEngine
from drawing.geometry import Monitor, ShotMap

MONS = [Monitor("DP-3", 0, 0, 5120, 1440), Monitor("HDMI-A-1", 5120, 0, 1920, 1080)]


def ultrawide_shot():
    """The 5120x1440 monitor cut in two halves stacked: the 1388x1568 image the model sees."""
    k = min(1388 / 2560, (1388 - 6) / (2 * 1440))
    return ShotMap("DP-3", 0, 0, 5120, 1440, 1388, 1568, k, True, 2560, round(1440 * k), 6, MONS)


def rig(confirm=0.0, overlay=True):
    shot = ultrawide_shot()
    ev = []
    holder = {}

    def emit(name, data):
        ev.append((name, data))
        if overlay and name == "draw2" and data.get("op") == "upsert":   # a live overlay answers from its own thread
            threading.Timer(0.01, holder["eng"].cmd, [{"cmd": "draw_shown", "id": data["d"]["id"],
                                                       "screen": data["d"]["screen"]}]).start()
    eng = DrawEngine(emit, lambda: Sources(shot=shot), lambda: MONS, now=lambda: 1000.0, confirm_s=confirm)
    holder["eng"] = eng
    return eng, ev


class Confirmed(unittest.TestCase):
    def test_px_box_on_the_right_half_lands_on_the_right_half(self):
        eng, ev = rig(confirm=1.0)
        shot = ultrawide_shot()
        y = shot.hh + 6 + 100                       # inside the bottom (right-half) part of the image
        r = eng.draw({"do": "draw", "shape": "box", "at": {"px": [200, y], "wh": [150, 40]}})
        self.assertTrue(r["ok"], r)
        up = [d for n, d in ev if d.get("op") == "upsert"][0]["d"]
        self.assertEqual(up["screen"], "DP-3")
        self.assertGreater(up["box"][0], 2560)      # right half of the 5120 wide monitor, not the left
        self.assertLess(up["box"][0], 5120)

    def test_overlay_silent_means_not_ok_and_nothing_left_behind(self):
        eng, ev = rig(confirm=0.1, overlay=False)
        r = eng.draw({"do": "draw", "shape": "box", "at": {"px": [200, 200], "wh": [100, 40]}})
        self.assertFalse(r["ok"])
        self.assertIn("overlay did not show", r["why"])
        self.assertFalse(eng.open())
        self.assertTrue(any(d.get("op") == "remove" for n, d in ev))

    def test_no_confirm_wait_when_host_does_not_answer(self):
        eng, _ = rig(confirm=0.0, overlay=False)    # windows / mac hosts
        self.assertTrue(eng.draw({"do": "draw", "shape": "box", "at": {"px": [200, 200], "wh": [100, 40]}})["ok"])

    def test_one_of_two_shapes_unconfirmed_reports_the_miss(self):
        eng, ev = rig(confirm=0.3, overlay=False)
        seen = []

        def emit(name, data):
            ev.append((name, data))
            if name == "draw2" and data.get("op") == "upsert" and not seen:   # only the first one is shown
                seen.append(1)
                threading.Timer(0.01, eng.cmd, [{"cmd": "draw_shown", "id": data["d"]["id"]}]).start()
        eng.emit = emit
        r = eng.draw({"do": "draw", "shapes": [{"shape": "box", "at": {"px": [100, 100], "wh": [50, 30]}},
                                               {"shape": "box", "at": {"px": [300, 100], "wh": [50, 30]}}]})
        self.assertTrue(r["ok"])
        self.assertEqual(len(r["ids"]), 1)
        self.assertEqual(len(r["errors"]), 1)


class Targets(unittest.TestCase):
    def test_text_not_found_falls_back_to_the_px_the_model_also_gave(self):
        r = resolve({"text": "Freefall", "px": [300.0, 200.0], "wh": [120.0, 30.0]}, Sources(shot=ultrawide_shot()), "box")
        self.assertEqual(r.kind, "px")
        self.assertGreater(r.box.w, 0)

    def test_text_without_px_says_how_to_retry(self):
        with self.assertRaises(Unresolved) as c:
            resolve({"text": "Freefall"}, Sources(shot=ultrawide_shot()), "box")
        self.assertIn("px", c.exception.why)

    def test_native_app_controls_are_text_targets(self):
        task = types.SimpleNamespace(ui={"elements": [{"n": 7, "role": "button", "name": "Freefall", "box": [100, 300, 200, 30]},
                                                      {"n": 8, "role": "button", "name": "", "box": [0, 0, 5, 5]}]})
        marks = dhost.ui_marks(task)
        self.assertEqual([m["id"] for m in marks], ["m7"])
        r = resolve({"text": "freefall"}, providers.build_sources(ultrawide_shot(), marks=marks), "box")
        self.assertEqual(r.box.rect(), [100, 300, 200, 30])


class HostAct(unittest.TestCase):
    @staticmethod
    def task(eng):
        return types.SimpleNamespace(d=types.SimpleNamespace(draw=eng, overlay_until=0, overlay=[]))

    def test_failed_draw_raises_so_the_step_fails(self):
        eng, _ = rig()
        with self.assertRaises(dhost.DrawFailed) as c:
            dhost.act(self.task(eng), {"do": "draw", "shape": "box", "at": {"text": "nowhere"}})
        self.assertIn("not found", str(c.exception))

    def test_good_draw_returns_json_ok(self):
        eng, _ = rig(confirm=1.0)
        t = self.task(eng)
        out = json.loads(dhost.act(t, {"do": "draw", "shape": "box", "at": {"px": [200, 200], "wh": [100, 40]}}))
        self.assertTrue(out["ok"])
        self.assertGreater(t.d.overlay_until, 0)

    def test_clear_never_raises(self):
        eng, _ = rig()
        self.assertTrue(json.loads(dhost.act(self.task(eng), {"do": "clear_drawing"}))["ok"])


if __name__ == "__main__":
    unittest.main()
