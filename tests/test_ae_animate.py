"""ae/animate.py: phrases -> host specs (ease sides from ae/easing.py), tools, undo grouping, and the node host test."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import shutil
import subprocess
import unittest

from ae import animate, core
from ae.core import HISTORY, Context, SkillError, match, run_command, run_tool

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TG = "ADBE Transform Group"


def L(i, name, sel=False, **kw):
    return dict({"index": i, "name": name, "type": "solid", "selected": sel, "inPoint": 0, "outPoint": 5, "enabled": True}, **kw)


def snap(selected=(1,), n=3, fps=25):
    layers = [L(i, f"Layer {i}", sel=i in selected) for i in range(1, n + 1)]
    return {"project": {"name": "p.aep"}, "activeKind": "comp", "layers": layers, "selection": list(selected), "selectedProperties": [],
            "comp": {"id": 1, "name": "Main", "width": 1920, "height": 1080, "fps": fps, "frameRate": fps, "duration": 10, "time": 0,
                     "workStart": 0, "workEnd": 10, "numLayers": n}}


class Fake:
    def __init__(self, s=None, replies=None):
        self.s, self.calls, self.replies = s or snap(), [], replies or {}

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeSnapshot":
            return self.s
        r = self.replies.get(fn)
        if r is not None:
            return r(args) if callable(r) else r
        return {"changed": 2, "animated": 1, "deleted": 2, "verified": True, "warnings": [], "failed": []}

    def spec(self, fn):
        for f, a in self.calls:
            if f == fn:
                return json.loads(a["specJson"])
        raise AssertionError(f"{fn} was not called: {[c[0] for c in self.calls]}")

    def names(self):
        return [c[0] for c in self.calls]


def say(text, fake=None):
    fake = fake or Fake()
    m = match(text)
    assert m, f"{text!r} matched nothing"
    out = run_command(m[0], m[1], Context(call=fake, text=text))
    return out, fake, m[0].name


class Parse(unittest.TestCase):
    def p(self, t, fps=25.0):
        return animate.parse_animation(t, fps)

    def test_scale(self):
        r = self.p("scale 0 to 100 in half a second with ease")
        self.assertEqual((r["property"], r["from_value"], r["to_value"], r["duration"], r["preset"]), ("scale", 0, 100, 0.5, "easy ease"))
        r = self.p("scale 50 percent to 120% over 2 seconds snappy")
        self.assertEqual((r["from_value"], r["to_value"], r["duration"], r["preset"]), (50, 120, 2.0, "snappy"))
        r = self.p("scale up by 20 percent in 10 frames")
        self.assertEqual(r["to_value"], {"mul": 1.2})
        self.assertAlmostEqual(r["duration"], 0.4)
        self.assertEqual(self.p("scale to double in a second")["to_value"], {"mul": 2.0})
        with self.assertRaises(SkillError):
            self.p("scale it in a second")

    def test_fade(self):
        r = self.p("fade in over 10 frames")
        self.assertEqual((r["property"], r["from_value"], r["to_value"], r["at"]), ("opacity", 0, {"orig": 100}, "in"))
        self.assertAlmostEqual(r["duration"], 0.4)
        r = self.p("fade out at the end")
        self.assertEqual((r["to_value"], r["at"], r["align"]), (0, "out", "end"))
        self.assertEqual(self.p("fade this out")["at"], "out")
        r = self.p("fade out from here over 1 second")
        self.assertEqual((r["at"], r["duration"]), ("playhead", 1.0))

    def test_slide(self):
        r = self.p("slide in from the left over 1 second")
        self.assertEqual((r["property"], r["from_value"], r["duration"], r["at"]), ("position", {"offscreen": "left"}, 1.0, "in"))
        self.assertEqual(self.p("slide in from the bottom")["from_value"], {"offscreen": "bottom"})
        self.assertEqual(self.p("slide in")["from_value"], {"offscreen": "left"})
        r = self.p("slide out to the right")
        self.assertEqual((r["to_value"], r["at"], r["align"]), ({"offscreen": "right"}, "out", "end"))

    def test_pop_and_bounce(self):
        r = self.p("pop in")
        self.assertEqual((r["property"], r["from_value"], r["preset"], r["at"]), ("scale", 0, "back", "in"))
        self.assertEqual(self.p("bounce in")["preset"], "bounce")
        self.assertEqual(self.p("overshoot")["preset"], "back")
        self.assertEqual(self.p("elastic in")["preset"], "elastic")
        self.assertEqual(self.p("pop in smooth")["preset"], "smooth")
        r = self.p("pop out")
        self.assertEqual((r["to_value"], r["align"]), (0, "end"))

    def test_rotate_and_move(self):
        r = self.p("rotate 360 in 2 seconds")
        self.assertEqual((r["property"], r["to_value"], r["duration"]), ("rotation", {"by": 360.0}, 2.0))
        self.assertEqual(self.p("rotate counterclockwise 90 degrees in 1 second")["to_value"], {"by": -90.0})
        self.assertEqual(self.p("spin a full turn in 1 second")["to_value"], {"by": 360.0})
        self.assertEqual(self.p("rotate 2 turns in 3 seconds")["to_value"], {"by": 720.0})
        r = self.p("move this 200 pixels up over 20 frames")
        self.assertEqual((r["property"], r["to_value"]), ("position", {"by": [0.0, -200.0]}))
        self.assertAlmostEqual(r["duration"], 0.8)
        self.assertEqual(self.p("move it 50 px right over 1 second")["to_value"], {"by": [50.0, 0.0]})
        with self.assertRaises(SkillError):
            self.p("move it somewhere over 1 second")

    def test_stagger_and_times(self):
        r = self.p("fade in staggered by 3 frames over 1 second")
        self.assertAlmostEqual(r["stagger"], 0.12)
        self.assertEqual(r["duration"], 1.0)
        self.assertEqual(self.p("fade in with a 2 frame stagger")["stagger"], 0.08)
        self.assertEqual(self.p("fade in at 2.5 seconds")["at"], 2.5)

    def test_durations(self):
        d = animate.parse_duration
        self.assertEqual(d("in half a second"), 0.5)
        self.assertEqual(d("over a quarter of a second"), 0.25)
        self.assertEqual(d("for 250ms"), 0.25)
        self.assertEqual(d("in 12 frames", 24), 0.5)
        self.assertEqual(d("in two seconds"), 2.0)
        self.assertIsNone(d("nothing here"))


class Ease(unittest.TestCase):
    def test_easy_ease_on_selected_keys(self):
        out, f, name = say("easy ease")
        self.assertEqual(name, "ae_easy_ease")
        spec = f.spec("aeEaseKeys")
        self.assertEqual(spec["targets"], [])
        self.assertEqual(spec["keys"], "selected")
        self.assertEqual(spec["in"], {"influence": 33.33, "ratio": 0.0})
        self.assertEqual(spec["out"], {"influence": 33.33, "ratio": 0.0})
        self.assertEqual(spec["interp"], "bezier")
        self.assertIn("easy ease on 2 keys", out)
        self.assertNotIn("aeSnapshot", f.names())                  # no snapshot needed for the keys in the comp

    def test_ease_in_and_out_are_one_sided(self):
        s = say("ease in")[1].spec("aeEaseKeys")
        self.assertIsNone(s["out"])
        self.assertEqual(s["in"]["influence"], 33.33)
        s = say("ease out")[1].spec("aeEaseKeys")
        self.assertIsNone(s["in"])
        self.assertEqual(s["out"]["influence"], 33.33)
        s = say("easy ease in")[1].spec("aeEaseKeys")
        self.assertIsNone(s["out"])

    def test_styles(self):
        s = say("make it snappy")[1].spec("aeEaseKeys")
        self.assertEqual((s["out"]["influence"], s["in"]["influence"]), (20.0, 100.0))
        s = say("smooth these keys")[1].spec("aeEaseKeys")
        self.assertEqual((s["out"]["influence"], s["in"]["influence"]), (40.0, 80.0))
        s = say("linear keys")[1].spec("aeEaseKeys")
        self.assertEqual((s["interp"], s["in"], s["out"]), ("linear", None, None))
        s = say("hold keys")[1].spec("aeEaseKeys")
        self.assertEqual(s["interp"], "hold")

    def test_hindi(self):
        for p in ("isko ease kar do", "ise easy ease kar do", "ease karo"):
            out, f, name = say(p)
            self.assertEqual(name, "ae_easy_ease", p)
            self.assertEqual(f.spec("aeEaseKeys")["in"]["influence"], 33.33)

    def test_tool_with_layer_and_property(self):
        f = Fake()
        r = run_tool("ae_ease", {"preset": "expo out", "layer": "layer 2", "property": "position", "keys": "all"}, Context(call=f))
        s = f.spec("aeEaseKeys")
        self.assertEqual(s["targets"], [{"layer": 2, "path": [TG, "ADBE Position"]}])
        self.assertEqual(s["keys"], "all")
        self.assertEqual(s["out"], {"influence": 16.0, "ratio": 6.25})
        self.assertIn("expo out", r)

    def test_tool_layer_without_property_means_every_animated_property(self):
        f = Fake()
        run_tool("ae_ease", {"layer": "layer 1"}, Context(call=f))
        self.assertEqual(f.spec("aeEaseKeys")["targets"], [{"layer": 1, "path": None}])

    def test_bezier_and_side(self):
        f = Fake()
        run_tool("ae_ease", {"bezier": "[0.2, 0, 0, 1]", "side": "out"}, Context(call=f))
        s = f.spec("aeEaseKeys")
        self.assertEqual(s["out"]["influence"], 20.0)
        self.assertIsNone(s["in"])
        f = Fake()
        run_tool("ae_ease", {"bezier": [0.2, 0, 0, 1], "continuous": True}, Context(call=f))
        self.assertTrue(f.spec("aeEaseKeys")["continuous"])

    def test_overshoot_cannot_ease_existing_keys(self):
        with self.assertRaises(SkillError) as c:
            run_tool("ae_ease", {"preset": "overshoot"}, Context(call=Fake()))
        self.assertIn("ae_animate", str(c.exception))

    def test_unknown_preset(self):
        with self.assertRaises(SkillError):
            run_tool("ae_ease", {"preset": "wobbly"}, Context(call=Fake()))

    def test_unverified_is_reported(self):
        f = Fake(replies={"aeEaseKeys": {"changed": 2, "verified": False, "warnings": ["continuous: nope"], "failed": []}})
        out = run_tool("ae_ease", {}, Context(call=f))
        self.assertIn("read back something different", out)

    def test_each_call_is_one_undo_group(self):
        HISTORY.items.clear()
        say("easy ease")
        self.assertEqual([(h.label, h.steps) for h in HISTORY.items], [("ease keys", 1)])


class Animate(unittest.TestCase):
    def test_scale_zero_to_hundred(self):
        out, f, name = say("scale 0 to 100 in half a second with ease")
        self.assertEqual(name, "ae_scale_anim")
        s = f.spec("aeAnimate")
        self.assertEqual(s["targets"], [{"layer": 1, "path": [TG, "ADBE Scale"]}])
        self.assertEqual((s["from"], s["to"], s["duration"], s["at"], s["align"]), (0.0, 100.0, 0.5, "auto", "start"))
        self.assertEqual(s["interp"], "bezier")
        self.assertEqual([(k["frac"], k["v"]) for k in s["keys"]], [(0.0, 0.0), (1.0, 1.0)])
        self.assertEqual(s["keys"][0]["out"]["influence"], 33.33)
        self.assertIn("scale animated on 1 layer over 0.5 s", out)

    def test_snappy_scale_matches_the_smoke_check(self):
        s = say("scale 0 to 100 in half a second snappy")[1].spec("aeAnimate")
        self.assertEqual(s["keys"][0]["out"], {"influence": 20.0, "ratio": 0.0})
        self.assertEqual(s["keys"][1]["in"], {"influence": 100.0, "ratio": 0.0})

    def test_fade_in_and_out(self):
        s = say("fade in over 10 frames")[1].spec("aeAnimate")
        self.assertEqual((s["from"], s["to"], s["at"]), (0, {"orig": 100}, "in"))
        self.assertAlmostEqual(s["duration"], 0.4)
        s = say("fade out at the end")[1].spec("aeAnimate")
        self.assertEqual((s["from"], s["to"], s["at"], s["align"]), (None, 0, "out", "end"))

    def test_slide_in(self):
        s = say("slide in from the left over 1 second")[1].spec("aeAnimate")
        self.assertEqual(s["targets"][0]["path"], [TG, "ADBE Position"])
        self.assertEqual(s["from"], {"offscreen": "left"})

    def test_pop_in_builds_the_overshoot_key(self):
        s = say("pop in")[1].spec("aeAnimate")
        self.assertEqual(len(s["keys"]), 3)
        self.assertAlmostEqual(s["keys"][1]["v"], 1.1)

    def test_bounce_in(self):
        s = say("bounce in")[1].spec("aeAnimate")
        self.assertEqual(len(s["keys"]), 6)
        self.assertEqual(s["duration"], 0.8)

    def test_move_rotate(self):
        s = say("move this 200 pixels up over 20 frames")[1].spec("aeAnimate")
        self.assertEqual(s["to"], {"by": [0.0, -200.0]})
        s = say("rotate 360 in 2 seconds")[1].spec("aeAnimate")
        self.assertEqual((s["targets"][0]["path"], s["to"], s["duration"]), ([TG, "ADBE Rotate Z"], {"by": 360.0}, 2.0))

    def test_stagger_over_selected_layers(self):
        f = Fake(snap(selected=(1, 2, 3)))
        s = say("fade in all of these staggered by 3 frames", f)[1].spec("aeAnimate") if match("fade in all of these staggered by 3 frames") else None
        self.assertEqual([t["layer"] for t in s["targets"]], [1, 2, 3])
        self.assertAlmostEqual(s["stagger"], 0.12)

    def test_tool_values_and_times(self):
        f = Fake()
        run_tool("ae_animate", {"property": "position", "layer": "layer 2", "from_value": "left", "duration": "10 frames",
                                "at": "1.5", "preset": "expo out", "stagger": "2 frames"}, Context(call=f))
        s = f.spec("aeAnimate")
        self.assertEqual(s["targets"], [{"layer": 2, "path": [TG, "ADBE Position"]}])
        self.assertEqual(s["from"], {"offscreen": "left"})
        self.assertIsNone(s["to"])
        self.assertAlmostEqual(s["duration"], 0.4)
        self.assertEqual(s["at"], 1.5)
        self.assertAlmostEqual(s["stagger"], 0.08)
        self.assertEqual(s["keys"][0]["out"], {"influence": 16.0, "ratio": 6.25})

    def test_tool_spoken_relative_value(self):
        f = Fake()
        run_tool("ae_animate", {"property": "position", "to_value": "200 pixels up", "duration": 1}, Context(call=f))
        self.assertEqual(f.spec("aeAnimate")["to"], {"by": [0.0, -200.0]})
        f = Fake()
        run_tool("ae_animate", {"property": "scale", "to_value": "double", "duration": 1}, Context(call=f))
        self.assertEqual(f.spec("aeAnimate")["to"], {"mul": 2.0})

    def test_overshoot_amount(self):
        f = Fake()
        run_tool("ae_animate", {"property": "scale", "from_value": 0, "to_value": 100, "preset": "overshoot", "overshoot": 0.2},
                 Context(call=f))
        self.assertAlmostEqual(f.spec("aeAnimate")["keys"][1]["v"], 1.2)

    def test_linear_and_hold_animate(self):
        f = Fake()
        run_tool("ae_animate", {"property": "opacity", "from_value": 0, "to_value": 100, "preset": "hold"}, Context(call=f))
        s = f.spec("aeAnimate")
        self.assertEqual(s["interp"], "hold")
        self.assertEqual([k["out"] for k in s["keys"]], [None, None])

    def test_errors(self):
        with self.assertRaises(SkillError):
            run_tool("ae_animate", {"property": "opacity"}, Context(call=Fake()))             # nothing to animate
        with self.assertRaises(SkillError):
            run_tool("ae_animate", {"property": "opacity", "to_value": 0, "duration": 0}, Context(call=Fake()))
        with self.assertRaises(SkillError):
            run_tool("ae_animate", {"property": "opacity", "to_value": 0, "duration": "soon"}, Context(call=Fake()))
        with self.assertRaises(SkillError):
            run_tool("ae_animate", {"property": "opacity", "to_value": 0}, Context(call=Fake(snap(selected=()))))   # no layer selected
        with self.assertRaises(SkillError):
            run_tool("ae_animate", {"property": "blorp", "to_value": 0}, Context(call=Fake()))

    def test_other_host_errors_propagate(self):
        def boom(args):
            raise RuntimeError("x")
        f = Fake(replies={"aeAnimate": boom})
        with self.assertRaises(RuntimeError):
            run_tool("ae_animate", {"property": "opacity", "to_value": 0}, Context(call=f))

    def test_one_undo_group(self):
        HISTORY.items.clear()
        say("fade in over 10 frames")
        self.assertEqual([(h.label, h.steps) for h in HISTORY.items], [("animate", 1)])


class KeyOps(unittest.TestCase):
    def test_reverse(self):
        out, f, name = say("reverse these keyframes")
        self.assertEqual(name, "ae_reverse_keys")
        self.assertEqual(f.spec("aeKeysReverse")["keys"], "selected")
        self.assertIn("reversed 2 keys", out)

    def test_shift(self):
        s = say("shift these keys 10 frames later")[1].spec("aeKeysShift")
        self.assertAlmostEqual(s["seconds"], 0.4)
        s = say("shift these keys 10 frames earlier")[1].spec("aeKeysShift")
        self.assertAlmostEqual(s["seconds"], -0.4)
        s = say("nudge the keyframes back half a second")[1].spec("aeKeysShift")
        self.assertAlmostEqual(s["seconds"], -0.5)
        with self.assertRaises(SkillError):
            say("shift these keys a bit")

    def test_stretch(self):
        s = say("stretch these keys to 2 seconds")[1].spec("aeKeysScale")
        self.assertEqual(s["duration"], 2.0)
        s = say("stretch these keys by 2")[1].spec("aeKeysScale")
        self.assertEqual(s["factor"], 2.0)
        s = say("stretch these keyframes to twice as long")[1].spec("aeKeysScale")
        self.assertEqual(s["factor"], 2.0)
        s = say("stretch the keys by 50 percent")[1].spec("aeKeysScale")
        self.assertEqual(s["factor"], 0.5)

    def test_delete(self):
        out, f, _ = say("delete these keyframes")
        self.assertEqual(f.spec("aeKeysDelete")["keys"], "selected")
        self.assertIn("deleted 2 keys", out)

    def test_tool_errors(self):
        with self.assertRaises(SkillError):
            run_tool("ae_keys", {"action": "explode"}, Context(call=Fake()))
        with self.assertRaises(SkillError):
            run_tool("ae_keys", {"action": "stretch"}, Context(call=Fake()))

    def test_tool_with_target(self):
        f = Fake()
        run_tool("ae_keys", {"action": "reverse", "layer": "layer 3", "property": "opacity"}, Context(call=f))
        self.assertEqual(f.spec("aeKeysReverse")["targets"], [{"layer": 3, "path": [TG, "ADBE Opacity"]}])


class Registry(unittest.TestCase):
    def test_tools_registered_and_found(self):
        for n in ("ae_ease", "ae_animate", "ae_keys"):
            self.assertIn(n, core.TOOLS)
        names = [t["name"] for t in core.find_tools("easy ease the keyframes")]
        self.assertIn("ae_ease", names)
        self.assertIn("ae_animate", [t["name"] for t in core.find_tools("fade in over 10 frames")])

    def test_every_example_routes_to_its_command(self):
        for c in core.COMMANDS:
            if c.module == "ae.animate":
                for ex in c.examples:
                    m = match(ex)
                    self.assertTrue(m and m[0].module == "ae.animate", ex)

    def test_does_not_steal_plain_sets(self):
        for p in ("scale this to 50 percent", "move the layer", "what comp is this", "rotate"):
            m = match(p)
            self.assertTrue(m is None or m[0].module != "ae.animate", p)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class Host(unittest.TestCase):
    def test_cjs(self):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_animate.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ae_animate ok", r.stdout)

    def test_host_is_es3(self):
        import re
        with open(os.path.join(ROOT, "integrations", "aftereffects", "panel", "src", "host", "nimbus", "animate.jsx")) as fh:
            src = fh.read()
        body = re.sub(r"//[^\n]*", "", src)
        for bad in (r"\bconst\b", r"\blet\b", r"=>", r"\.forEach\(", r"\.indexOf\(", r"\.map\(", r"\.filter\(", r"`", r"\.in\b", r"\.class\b",
                    r",\s*[\]\}]"):
            self.assertIsNone(re.search(bad, body), bad)
        self.assertNotIn(".setValue(", body)                       # never setValue; only setValueAtTime
        self.assertIn("_aeGroup(", body)


if __name__ == "__main__":
    unittest.main()
