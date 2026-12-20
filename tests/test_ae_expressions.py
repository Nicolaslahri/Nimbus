"""After Effects expressions: the library (1D/2D/3D, both engines), commands, apply-with-read-back flows against recorded-style
host responses, and the node host tests (tests/ae_expressions.cjs)."""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HAVE_NODE = shutil.which("node") is not None
needs_node = unittest.skipUnless(HAVE_NODE, "node is not installed")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import ae  # noqa: E402
from ae import core  # noqa: E402
from ae import expressions as ex  # noqa: E402
from ae.core import Context, SkillError  # noqa: E402

POS = ["ADBE Transform Group", "ADBE Position"]
OPA = ["ADBE Transform Group", "ADBE Opacity"]
ROT = ["ADBE Transform Group", "ADBE Rotate Z"]
SCALE = ["ADBE Transform Group", "ADBE Scale"]
TEXT = ["ADBE Text Properties", "ADBE Text Document"]
KINDS = {tuple(POS): ("2d", 2), tuple(OPA): ("1d", 1), tuple(ROT): ("1d", 1), tuple(SCALE): ("2d", 2), tuple(TEXT): ("text", 0),
         tuple(ex.PROPS["orientation"]["path"]): ("3d", 3), tuple(ex.PROPS["box size"]["path"]): ("2d", 2)}

AE_ERROR = "Error: Syntax Error\nExpression disabled.\nError occurred at line 2.\nComp: 'Main'\nLayer: 1 ('Title')\nProperty: 'Position'"


class FakeAE:
    """Records calls; answers like the host. Override per test with .on(fn, handler)."""

    def __init__(self, layers=("Title", "Box"), selected=(1,), selected_props=None, engine="javascript", version=26.0, keys=0, kinds=None):
        self.calls, self.handlers = [], {}
        self.layers, self.selected, self.selected_props = list(layers), list(selected), selected_props or []
        self.engine, self.version, self.keys, self.kinds = engine, version, keys, dict(KINDS, **(kinds or {}))

    def on(self, fn, handler):
        self.handlers[fn] = handler
        return self

    def called(self, fn):
        return [a for f, a in self.calls if f == fn]

    def spec(self, fn):
        return json.loads(self.called(fn)[-1]["specJson"])

    def context(self):
        return Context(call=self)

    def __call__(self, fn, args=None, timeout=30):
        self.calls.append((fn, args or {}))
        if fn in self.handlers:
            return self.handlers[fn](args or {})
        return getattr(self, "_" + fn)(args or {})

    def _aeSnapshot(self, a):
        return {"comp": {"id": 1, "name": "Main", "fps": 30, "frameRate": 30, "duration": 10, "time": 0, "workStart": 0, "workEnd": 10},
                "layers": [{"index": i + 1, "name": n, "type": "solid", "selected": (i + 1) in self.selected} for i, n in enumerate(self.layers)],
                "selection": list(self.selected), "selectedProperties": self.selected_props}

    def _aeExpressionRead(self, a):
        spec = json.loads(a["specJson"])
        items = []
        for t in spec.get("targets") or []:
            kind, dims = self.kinds.get(tuple(t["path"]), ("1d", 1))
            items.append({"layer": t["layer"], "layerName": self.layers[t["layer"] - 1], "path": t["path"], "kind": kind, "dims": dims,
                          "canSetExpression": True, "numKeys": self.keys, "expression": "", "enabled": False, "error": ""})
        return {"items": items, "problems": [], "engine": self.engine, "version": self.version, "comp": {"name": "Main", "fps": 30}}

    def _aeExpressionSet(self, a):
        spec = json.loads(a["specJson"])
        rows = [{"layer": t["layer"], "layerName": self.layers[t["layer"] - 1], "property": "Transform > Position", "path": t["path"], "ok": True,
                 "enabled": True, "error": "", "restored": False, "engine": self.engine} for t in spec["targets"]]
        controls = [{"name": c["name"], "type": c["type"], "ok": True, "created": True, "layer": 1, "layerName": self.layers[0]} for c in spec.get("controls") or []]
        return {"results": rows, "controls": controls, "ok": True, "applied": len(rows), "failed": 0, "engine": self.engine, "version": self.version}


def sel_prop(layer, path, name="Position"):
    return {"layer": layer, "path": list(path), "name": name, "isGroup": False, "canSetExpression": True, "numKeys": 0, "selectedKeys": []}


def node_eval(cases):
    """cases: [{code, env}] -> list of results, evaluated in a vm with a small expression environment."""
    js = r"""
const vm = require('node:vm');
const cases = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const out = cases.map(c => {
  const env = Object.assign({
    time: 0, value: 0, index: 1, numKeys: 0, thisComp: { frameDuration: 1 / 30, width: 1920, height: 1080 },
    linear: (t, a, b, c, d) => { t = Math.min(Math.max(t, a), b); const k = (t - a) / (b - a); return Array.isArray(c) ? c.map((x, i) => x + (d[i] - x) * k) : c + (d - c) * k; },
    ease: (t, a, b, c, d) => { t = Math.min(Math.max(t, a), b); let k = (t - a) / (b - a); k = k * k * (3 - 2 * k); return c + (d - c) * k; },
    clamp: (v, lo, hi) => Math.min(Math.max(v, lo), hi), framesToTime: f => f / 30,
    seedRandom() {}, random: () => 0.25, posterizeTime() {}, wiggle: (f, a) => 'wiggle', Math
  }, c.env || {});
  try { return { ok: true, value: vm.runInNewContext(c.code, env) }; } catch (e) { return { ok: false, error: String(e) }; }
});
console.log(JSON.stringify(out));
"""
    p = subprocess.run(["node", "-e", js], input=json.dumps(cases), capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise AssertionError(p.stderr)
    return json.loads(p.stdout)


def read_host():
    with open(os.path.join(ROOT, "integrations", "aftereffects", "panel", "src", "host", "nimbus", "expressions.jsx"), encoding="utf-8") as fh:
        return fh.read()


def required(name):
    """Minimal params so every preset renders."""
    return {"look_at": {"target": "Target"}, "fit_box_size": {"text": "Label"}, "fit_box_position": {"text": "Label"},
            "parallax": {"controller": "Ctrl"}}.get(name, {})


def dims_for(p):
    return [d for d in p.dims] if p.dims != (0,) else [0]


class Library(unittest.TestCase):
    def test_every_preset_renders_for_every_dimension_and_engine(self):
        self._renders()

    def _renders(self):
        cases, labels = [], []
        for p in {pp.name: pp for pp in ex.PRESETS.values()}.values():
            for d in dims_for(p):
                for eng in (ex.JS, ex.LEGACY):
                    text = ex.render(p.name, d, eng, **required(p.name))
                    self.assertTrue(text.strip(), (p.name, d, eng))
                    cases.append({"code": "(function(){" + text + "\n})", "env": {}})
                    labels.append((p.name, d, eng, text))
        if not HAVE_NODE:
            return
        # syntax check: each text compiles as a function body (the last statement is the expression's value)
        res = node_eval([{"code": "new Function(" + json.dumps(c["code"][len("(function(){"):-len("\n})")]) + "); 1"} for c in cases])
        for r, lab in zip(res, labels):
            self.assertTrue(r["ok"], f"{lab[:3]}: {r.get('error')}\n{lab[3]}")

    def test_legacy_text_is_es3(self):
        bad = [r"\blet\s", r"\bconst\s", r"=>", r"`", r"\.\.\.", r"\bclass\s"]
        for p in {pp.name: pp for pp in ex.PRESETS.values()}.values():
            for d in dims_for(p):
                text = ex.render(p.name, d, ex.LEGACY, **required(p.name))
                for rx in bad:
                    self.assertIsNone(re.search(rx, text), f"{p.name} d={d} {rx}\n{text}")

    def test_unknown_engine_gets_the_universal_text(self):
        self.assertEqual(ex.render("bounce", 1, "unknown"), ex.render("bounce", 1, ex.LEGACY))
        self.assertIn("const ", ex.render("bounce", 1, ex.JS))

    def test_wiggle_variants(self):
        self.assertEqual(ex.render("wiggle", 2, ex.LEGACY, freq=2, amp=30), "wiggle(2, 30)")
        self.assertEqual(ex.render("wiggle", 1, ex.LEGACY, freq=1.5, amp=10), "wiggle(1.5, 10)")
        self.assertEqual(ex.render("wiggle", 2, ex.LEGACY, axis="x"), "var w = wiggle(2, 30);\n[w[0], value[1]]")
        self.assertEqual(ex.render("wiggle", 3, ex.LEGACY, axis="z"), "var w = wiggle(2, 30);\n[value[0], value[1], w[2]]")
        self.assertEqual(ex.render("wiggle", 3, ex.LEGACY, axis="xy"), "var w = wiggle(2, 30);\n[w[0], w[1], value[2]]")
        seeded = ex.render("wiggle", 2, ex.LEGACY, seed=7)
        self.assertIn("wiggle(freq, amp, 1, 0.5, time + 7000)", seeded)
        loop = ex.render("wiggle", 2, ex.LEGACY, loop_secs=4, seed=1)
        self.assertIn("var t = time % loopTime;", loop)
        self.assertIn("wiggle(freq, amp, 1, 0.5, t - loopTime + s)", loop)
        self.assertIn("linear(t, 0, loopTime, w1, w2)", loop)
        self.assertIn("wiggle(freq, amp, 3, 0.6, time + 0)", ex.render("wiggle", 2, ex.LEGACY, octaves=3, mult=0.6))
        with self.assertRaises(SkillError):
            ex.render("wiggle", 1, ex.LEGACY, axis="x")                 # one axis needs 2 or 3 values
        with self.assertRaises(SkillError):
            ex.render("wiggle", 2, ex.LEGACY, axis="z")

    def test_wiggle_slider_linked(self):
        t = ex.render("wiggle", 2, ex.LEGACY, amp_slider="Shake", controller="Ctrl")
        self.assertIn('thisComp.layer("Ctrl").effect("Shake")(1)', t)
        c = ex.required_controls("wiggle", amp_slider="Shake", controller="Ctrl")
        self.assertEqual([(x["type"], x["name"], x["layer"], x["value"]) for x in c], [("slider", "Shake", "Ctrl", 30.0)])

    def test_loop(self):
        self.assertEqual(ex.render("loop", 1), 'numKeys > 1 ? (loopOut("cycle")) : value')
        self.assertIn('loopOut("pingpong")', ex.render("loop", 2, kind="pingpong"))
        self.assertIn('loopIn("offset")', ex.render("loop", 2, kind="offset", direction="in"))
        self.assertIn('time < key(1).time ? loopIn("cycle") : loopOut("cycle")', ex.render("loop", 2, direction="both"))
        self.assertIn('loopOut("cycle", 2)', ex.render("loop", 2, keyframes=2))
        self.assertIn('loopOut("continue")', ex.render("loop", 2, kind="continue", keyframes=2))
        with self.assertRaises(SkillError):
            ex.render("loop", 2, kind="spiral")

    def test_spin_and_dims(self):
        self.assertEqual(ex.render("spin", 1, speed=180), "value + time * 180")
        self.assertEqual(ex.render("spin", 3, speed=-45, axis="x"), "value + [time * -45, 0, 0]")
        with self.assertRaises(SkillError):
            ex.render("spin", 2)
        with self.assertRaises(SkillError):
            ex.render("counter", 1)
        with self.assertRaises(SkillError):
            ex.render("wiggle", 2, speed=3)                              # unknown parameter

    def test_follow_and_trail(self):
        self.assertEqual(ex.render("follow", 2, frames=3), "index > 1 ? thisComp.layer(index - 1).transform.position.valueAtTime(time - framesToTime(3)) : value")
        self.assertIn("index < thisComp.numLayers", ex.render("follow", 2, leader="below"))
        named = ex.render("follow", 1, leader="Lead", frames=2, accessor="transform.opacity")
        self.assertIn('thisComp.layer("Lead")', named)
        self.assertIn("transform.opacity.valueAtTime(time - framesToTime(2) * Math.max(1, Math.abs(index - L.index)))", named)
        self.assertEqual(ex.render("trail", 2, frames=4), "valueAtTime(time - framesToTime(4))")
        self.assertIn("* (index - 1)", ex.render("trail", 2, per_layer=True))

    def test_look_at_fit_box_and_others(self):
        self.assertIn("lookAt(", ex.render("look_at", 3, target="Cam target"))
        self.assertIn("Math.atan2(v[1], v[0])) + -90", ex.render("look_at", 1, target="T", offset=-90))
        with self.assertRaises(SkillError):
            ex.render("look_at", 1)
        self.assertIn("sourceRectAtTime(time, false)", ex.render("fit_box_size", 2, text="Label", pad_x=30, pad_y=12))
        self.assertIn("[r.width + 30 * 2, r.height + 12 * 2]", ex.render("fit_box_size", 2, text="Label", pad_x=30, pad_y=12))
        self.assertIn("fromComp(t.toComp(", ex.render("fit_box_position", 2, text="Label"))
        self.assertEqual(ex.render("posterize", 1, fps=8), "posterizeTime(8);\nvalue")
        self.assertIn("random([0, 0], [100, 100])", ex.render("random_hold", 2, frames=6))
        self.assertIn("random(0, 100)", ex.render("random_hold", 1))
        self.assertIn("[value[0] * (1 + k), value[1] / (1 + k), value[2]]", ex.render("squash_stretch", 3))
        self.assertIn("value + [(cp[0] - thisComp.width / 2) * d, (cp[1] - thisComp.height / 2) * d, 0]", ex.render("parallax", 3, controller="Ctrl"))
        self.assertEqual(ex.render("clamp", 2, lo=0, hi=[50, 60]).replace(" ", ""), "clamp(value,[0,0],[50,60])")
        self.assertIn("linear(effect(\"Amount\")(1), 0, 100, [0, 0], [100, 100])", ex.render("remap", 2))
        self.assertIn("var t = (s - 0) / (100 - 0);", ex.render("remap", 1, clamp=False))
        self.assertIn("random() < 0.5 ? 20 : 100", ex.render("flicker", 1))

    def test_slider_link_types_and_dims(self):
        self.assertEqual(ex.render("slider_link", 1), 'effect("Amount")(1)')
        self.assertEqual(ex.render("slider_link", 2), 'var s = effect("Amount")(1);\n[s, s]')
        self.assertEqual(ex.render("slider_link", 3, mult=2, add=10), 'var s = effect("Amount")(1) * 2 + 10;\n[s, s, s]')
        self.assertEqual(ex.render("slider_link", 2, type="point", control="Aim", controller="Ctrl"), 'thisComp.layer("Ctrl").effect("Aim")(1)')
        self.assertEqual(ex.render("slider_link", 1, type="checkbox"), 'effect("Amount")(1) ? value : 0')
        c = ex.required_controls("slider_link", control="Size", type="color", controller="Ctrl", value=[1, 0, 0, 1])
        self.assertEqual((c[0]["type"], c[0]["name"], c[0]["layer"], c[0]["create"], c[0]["value"]), ("color", "Size", "Ctrl", True, [1, 0, 0, 1]))
        with self.assertRaises(SkillError):
            ex.required_controls("slider_link", type="hologram")

    def test_key_helpers_are_version_gated(self):
        self.assertEqual(ex.get_preset("key_hold").min_version, 26.0)
        self.assertEqual(ex.get_preset("key_progress").min_version, 26.0)
        self.assertEqual(ex.get_preset("echo").name, "trail")
        self.assertEqual(ex.get_preset("Inertia").name, "bounce")
        with self.assertRaises(SkillError):
            ex.get_preset("sparkle")

    def test_catalog_lists_params(self):
        cat = {c["name"]: c for c in ex.catalog()}
        self.assertIn("wiggle", cat)
        self.assertEqual(cat["wiggle"]["params"]["freq"]["default"], 2)
        self.assertEqual(cat["loop"]["needs_keyframes"], 2)
        self.assertEqual(cat["key_hold"]["min_ae_version"], 26.0)


@needs_node
class Evaluated(unittest.TestCase):
    """The text actually runs: counter formatting, remap, one-axis shapes, bounce in both engines."""

    def run_all(self, items):
        return [r["value"] if r["ok"] else r["error"] for r in node_eval(items)]

    def test_counter_formats(self):
        def c(**kw):
            return {"code": ex.render("counter", 0, ex.LEGACY, **kw), "env": {"time": kw.pop("_t", 100)}}
        cases = [c(start=0, end=499), c(start=0, end=1234567), c(start=0, end=12345678, rupee=True, indian=True), c(start=0, end=1234.5, decimals=2),
                 c(start=0, end=999), c(start=0, end=1000, prefix="$", suffix=" views"), c(start=0, end=-12345), c(start=0, end=1234567, thousands=False),
                 c(start=0, end=100000, rupee=True, indian=True), {"code": ex.render("counter", 0, ex.LEGACY, start=0, end=1000), "env": {"time": 1}},
                 {"code": ex.render("counter", 0, ex.JS, start=0, end=1234567), "env": {"time": 100}}]
        self.assertEqual(self.run_all(cases), ["499", "1,234,567", "₹1,23,45,678", "1,234.50", "999", "$1,000 views", "-12,345", "1234567",
                                                 "₹1,00,000", "500", "1,234,567"])

    def test_counter_from_slider(self):
        code = ex.render("counter", 0, ex.LEGACY, slider="Total", rupee=True)
        res = node_eval([{"code": code, "env": {"effect": "__x"}}])
        self.assertFalse(res[0]["ok"])                                   # effect() is AE's; the text must reference it
        env_effect = "function effect(n){ return function(i){ return 2500; }; }"
        res = node_eval([{"code": env_effect + "\n" + code}])
        self.assertEqual(res[0]["value"], "₹2,500")

    def test_remap_and_clamp_shapes(self):
        remap = ex.render("remap", 2, slider="Amount", out_min=[0, 0], out_max=[200, 100])
        eff = "function effect(n){ return function(i){ return 50; }; }\n"
        r = self.run_all([{"code": eff + remap}, {"code": ex.render("clamp", 1, lo=10, hi=20), "env": {"value": 99}}, {"code": ex.render("clamp", 1, lo=10, hi=20), "env": {"value": 5}}])
        self.assertEqual(r, [[100, 50], 20, 10])

    def test_wiggle_axis_shapes(self):
        env = {"value": [5, 6, 7], "wiggle": "(f, a) => [100, 200, 300]"}
        res = node_eval([{"code": "var wiggle = function(){ return [100, 200, 300]; };\n" + ex.render("wiggle", 3, ex.LEGACY, axis=ax), "env": {"value": [5, 6, 7]}} for ax in ("x", "y", "z", "xy")])
        self.assertEqual([r["value"] for r in res], [[100, 6, 7], [5, 200, 7], [5, 6, 300], [100, 200, 7]])

    def test_flicker_and_hold_use_the_seed(self):
        r = self.run_all([{"code": ex.render("flicker", 1, ex.LEGACY, probability=0.5, lo=20, hi=100)}, {"code": ex.render("random_hold", 1, ex.LEGACY)}])
        self.assertEqual(r, [20, 0.25])

    def test_bounce_both_engines_agree_and_overshoot(self):
        env = {"numKeys": 2, "value": 100, "time": 2.0,
               "nearestKey": lambda t: None}
        pre = ("var keys = [{time: 0, index: 1}, {time: 1, index: 2}];\n"
               "function nearestKey(t){ return Math.abs(t - 1) < Math.abs(t - 0) ? keys[1] : keys[0]; }\n"
               "function key(i){ return keys[i - 1]; }\nfunction velocityAtTime(t){ return 50; }\n")
        out = []
        for t in (0.5, 1.0, 1.05, 2.0):
            for eng in (ex.LEGACY, ex.JS):
                out.append({"code": pre + ex.render("bounce", 1, eng), "env": {"numKeys": 2, "value": 100, "time": t}})
        vals = [r["value"] for r in node_eval(out)]
        pairs = list(zip(vals[0::2], vals[1::2]))
        for a, b in pairs:
            self.assertAlmostEqual(a, b, places=9)
        self.assertEqual(pairs[0][0], 100)                                # before the last key's time n=1 -> n-1 key... value at start
        self.assertNotEqual(pairs[2][0], 100)                             # just after key 2: overshoot
        self.assertAlmostEqual(pairs[3][0], 100, delta=0.5)               # settled


class Commands(unittest.TestCase):
    def m(self, text):
        got = core.match(text)
        self.assertIsNotNone(got, text)
        return got[0].name, got[1]

    def test_phrases(self):
        self.assertEqual(self.m("add wiggle"), ("ae_expr_wiggle", {}))
        n, s = self.m("wiggle 2 times a second by 30 pixels")
        self.assertEqual((n, s), ("ae_expr_wiggle", {"freq": "2", "amp": "30"}))
        self.assertEqual(self.m("wiggle the rotation by 10 degrees"), ("ae_expr_wiggle", {"prop": "rotation", "amp": "10"}))
        self.assertEqual(self.m("isme wiggle laga do")[0], "ae_expr_wiggle")
        self.assertEqual(self.m("loop this")[0], "ae_expr_loop")
        n, s = self.m("ping pong loop")
        self.assertEqual(n, "ae_expr_loop")
        self.assertIn("pong", s["kind"])
        self.assertEqual(self.m("loop out offset")[1].get("kind2"), "offset")
        self.assertEqual(self.m("add bounce")[0], "ae_expr_bounce")
        n, s = self.m("make it follow the layer above with a 3 frame delay")
        self.assertEqual((n, s["leader"], s["frames"]), ("ae_expr_follow", "layer above", "3"))
        self.assertEqual(self.m("make it follow the logo layer")[1]["leader"], "logo")
        self.assertEqual(self.m("spin it")[0], "ae_expr_spin")
        self.assertEqual(self.m("spin it 180 degrees a second")[1]["speed"], "180")
        self.assertEqual(self.m("count up from 0 to 499"), ("ae_expr_counter", {"a": "0", "b": "499"}))
        self.assertEqual(self.m("count up from 0 to 100000 in 3 seconds in rupees")[1]["rupee"].strip(), "in rupees")
        self.assertEqual(self.m("link this to a slider"), ("ae_expr_slider", {"type": "slider"}))
        self.assertEqual(self.m("remove the expression")[0], "ae_expr_remove")
        self.assertEqual(self.m("turn off expressions"), ("ae_expr_toggle", {"onoff": "off"}))
        self.assertEqual(self.m("turn expressions back on")[1]["onoff3"], "on")
        self.assertEqual(self.m("bake the expression")[0], "ae_expr_bake")
        self.assertEqual(self.m("any expression errors")[0], "ae_expr_errors")
        self.assertEqual(self.m("any expression errors in the project")[1].get("proj").strip(), "in the project")
        self.assertEqual(self.m("posterize expression 12")[1]["fps"], "12")
        self.assertEqual(self.m("stop motion look")[0], "ae_expr_posterize")

    def test_does_not_steal_other_phrases(self):
        for t in ("rotate 90 degrees", "what comp is this", "loop the video"):
            got = core.match(t)
            self.assertTrue(got is None or not got[0].name.startswith("ae_expr_") or t == "loop the video", t)


class Applying(unittest.TestCase):
    def test_wiggle_command_applies_and_reads_back(self):
        f = FakeAE()
        out = core.run_command(core.match("wiggle 2 times a second by 30 pixels")[0], core.match("wiggle 2 times a second by 30 pixels")[1], ctx=f.context())
        self.assertEqual(out, "wiggle(2, 30) on 1 property, no expression errors")
        spec = f.spec("aeExpressionSet")
        self.assertEqual(spec["targets"], [{"layer": 1, "path": POS, "code": "wiggle(2, 30)"}])
        self.assertEqual([c[0] for c in f.calls if c[0].startswith("aeExpression")], ["aeExpressionRead", "aeExpressionSet"])

    def test_engine_decides_the_text(self):
        for eng, has_const in (("javascript", True), ("legacy", False), ("unknown", False)):
            f = FakeAE(engine=eng, keys=3)
            ex.apply_preset(f.context(), "bounce")
            code = f.spec("aeExpressionSet")["targets"][0]["code"]
            self.assertEqual("const " in code, has_const, eng)

    def test_dimensions_come_from_the_property(self):
        f = FakeAE(selected=(1,))
        ex.apply_preset(f.context(), "wiggle", {"axis": "y"})
        self.assertEqual(f.spec("aeExpressionSet")["targets"][0]["code"], "var w = wiggle(2, 30);\n[value[0], w[1]]")
        f = FakeAE()
        ex.apply_preset(f.context(), "wiggle", None, prop="rotation")
        self.assertEqual(f.spec("aeExpressionSet")["targets"][0]["code"], "wiggle(2, 30)")
        f = FakeAE()
        with self.assertRaises(SkillError) as cm:
            ex.apply_preset(f.context(), "wiggle", {"axis": "x"}, prop="opacity")
        self.assertIn("2 or 3 values", str(cm.exception))

    def test_ae_rejects_it_error_comes_back_verbatim_and_old_expression_restored(self):
        f = FakeAE()
        f.on("aeExpressionSet", lambda a: {"ok": False, "applied": 0, "failed": 1, "engine": "javascript", "controls": [], "results": [
            {"layer": 1, "layerName": "Title", "property": "Transform > Position", "path": POS, "ok": False, "enabled": False,
             "error": AE_ERROR, "line": 2, "restored": True, "previous": "value", "engine": "javascript"}]})
        with self.assertRaises(SkillError) as cm:
            ex.apply_preset_cmd = None
            core.run_command(*core.match("add wiggle"), ctx=f.context())
        msg = str(cm.exception)
        self.assertIn("Error occurred at line 2.", msg)
        self.assertIn("Syntax Error", msg)
        self.assertIn("previous expression was put back", msg)
        r = ex.apply_preset(f.context(), "wiggle")
        self.assertFalse(r["ok"])
        self.assertIn(AE_ERROR, r["failed"][0])

    def test_loop_needs_two_keys(self):
        f = FakeAE(keys=1)
        with self.assertRaises(SkillError) as cm:
            core.run_command(*core.match("loop this"), ctx=f.context())
        self.assertIn("needs 2 or more keyframes", str(cm.exception))
        self.assertEqual(f.called("aeExpressionSet"), [])                 # nothing was changed
        f = FakeAE(keys=2)
        out = core.run_command(*core.match("ping pong loop"), ctx=f.context())
        self.assertIn("ping pong loop", out)
        self.assertEqual(f.spec("aeExpressionSet")["targets"][0]["code"], 'numKeys > 1 ? (loopOut("pingpong")) : value')

    def test_partial_skip_is_reported(self):
        f = FakeAE(layers=("A", "B"), selected=(1, 2), keys=2)
        f.on("aeExpressionRead", lambda a: {"items": [{"layer": 1, "path": POS, "kind": "2d", "dims": 2, "canSetExpression": True, "numKeys": 2},
                                                      {"layer": 2, "path": POS, "kind": "2d", "dims": 2, "canSetExpression": True, "numKeys": 0}],
                                            "problems": [], "engine": "javascript", "version": 26.0})
        out = core.run_command(*core.match("loop this"), ctx=f.context())
        self.assertIn("skipped B > position: loop needs 2 or more keyframes", out)
        self.assertEqual(len(f.spec("aeExpressionSet")["targets"]), 1)

    def test_version_gate(self):
        f = FakeAE(version=25.6, keys=2)
        with self.assertRaises(SkillError) as cm:
            ex.apply_preset(f.context(), "key_hold")
        self.assertIn("needs After Effects 26 or newer (this is 25.6)", str(cm.exception))
        f = FakeAE(version=26.0, keys=2)
        ex.apply_preset(f.context(), "key_hold")
        self.assertIn("previousKey(time)", f.spec("aeExpressionSet")["targets"][0]["code"])

    def test_follow_derives_the_accessor_from_the_property(self):
        f = FakeAE()
        core.run_command(*core.match("make it follow the layer above with a 3 frame delay"), ctx=f.context())
        self.assertIn("thisComp.layer(index - 1).transform.position.valueAtTime(time - framesToTime(3))", f.spec("aeExpressionSet")["targets"][0]["code"])
        f = FakeAE()
        ex.apply_preset(f.context(), "follow", {"leader": "Lead"}, prop="opacity")
        self.assertIn("L.transform.opacity.valueAtTime", f.spec("aeExpressionSet")["targets"][0]["code"])

    def test_selected_properties_win(self):
        f = FakeAE(selected=(1,), selected_props=[sel_prop(2, OPA, "Opacity")], keys=0)
        ex.apply_preset(f.context(), "flicker")
        t = f.spec("aeExpressionSet")["targets"]
        self.assertEqual([(x["layer"], x["path"]) for x in t], [(2, OPA)])

    def test_spin_default_target_is_rotation_and_counter_text(self):
        f = FakeAE()
        core.run_command(*core.match("spin it 180 degrees a second"), ctx=f.context())
        self.assertEqual(f.spec("aeExpressionSet")["targets"][0], {"layer": 1, "path": ROT, "code": "value + time * 180"})
        f = FakeAE()
        out = core.run_command(*core.match("count up from 0 to 499"), ctx=f.context())
        t = f.spec("aeExpressionSet")["targets"][0]
        self.assertEqual(t["path"], TEXT)
        self.assertIn("linear(time, 0, 0 + 2, 0, 499)", t["code"])
        self.assertIn("count up from 0 to 499", out)

    def test_counter_with_slider_creates_the_control(self):
        f = FakeAE()
        ex.apply_preset(f.context(), "counter", {"slider": "Total", "end": 900})
        s = f.spec("aeExpressionSet")
        self.assertEqual(s["controls"], [{"type": "slider", "name": "Total", "layer": None, "create": True, "value": 900.0}])
        self.assertIn('effect("Total")(1)', s["targets"][0]["code"])

    def test_slider_link_command(self):
        f = FakeAE()
        out = core.run_command(*core.match("link this to a slider"), ctx=f.context())
        s = f.spec("aeExpressionSet")
        self.assertEqual(s["controls"][0]["type"], "slider")
        self.assertEqual(s["controls"][0]["name"], "Amount")
        self.assertEqual(s["targets"][0]["code"], 'var s = effect("Amount")(1);\n[s, s]')
        self.assertIn("Amount", out)

    def test_apply_is_one_undo_step(self):
        f = FakeAE()
        ctx = f.context()
        core.HISTORY.items = []
        ex.apply_preset(ctx, "wiggle")
        self.assertEqual(core.HISTORY.items[-1].steps, 1)
        self.assertEqual(ctx.steps, 1)

    def test_remove_toggle_bake_errors_routes(self):
        f = FakeAE(selected=(1,))
        f.on("aeExpressionClear", lambda a: {"items": [{"ok": True}], "removed": 3, "failed": 0})
        self.assertEqual(core.run_command(*core.match("remove the expression"), ctx=f.context()), "Removed 3 expressions")
        self.assertEqual(f.spec("aeExpressionClear")["scope"], "layers")
        self.assertEqual(f.spec("aeExpressionClear")["layers"], [1])
        f = FakeAE(selected=(), selected_props=[sel_prop(2, POS)])
        f.on("aeExpressionClear", lambda a: {"items": [], "removed": 1, "failed": 0})
        core.run_command(*core.match("remove the expression"), ctx=f.context())
        self.assertEqual(f.spec("aeExpressionClear")["targets"], [{"layer": 2, "path": POS}])
        f = FakeAE(selected=())
        with self.assertRaises(SkillError):
            core.run_command(*core.match("remove the expression"), ctx=f.context())
        f.on("aeExpressionClear", lambda a: {"items": [], "removed": 2, "failed": 0})
        ex.remove(f.context(), scope="comp")
        self.assertEqual(f.spec("aeExpressionClear")["scope"], "comp")

        f = FakeAE(selected=())
        f.on("aeExpressionToggle", lambda a: {"items": [{"ok": True}], "changed": 4, "failed": 0})
        self.assertEqual(core.run_command(*core.match("turn off expressions"), ctx=f.context()), "4 expressions turned off")
        self.assertEqual((f.spec("aeExpressionToggle")["scope"], f.spec("aeExpressionToggle")["enabled"]), ("comp", False))
        f.on("aeExpressionToggle", lambda a: {"items": [{"ok": False, "layerName": "Title", "property": "Position", "error": AE_ERROR}], "changed": 0, "failed": 1})
        with self.assertRaises(SkillError) as cm:
            core.run_command(*core.match("turn on expressions"), ctx=f.context())
        self.assertIn("Syntax Error", str(cm.exception))

        f = FakeAE(selected=(1,))
        f.on("aeExpressionBake", lambda a: {"items": [{"ok": True, "keys": 300}], "baked": 1, "failed": 0})
        self.assertEqual(core.run_command(*core.match("bake the expression"), ctx=f.context()), "Baked 1 expression to keyframes (300 keys each)")
        f.on("aeExpressionBake", lambda a: {"items": [{"ok": False, "layerName": "Title", "property": "Position", "error": "the expression is off or broken"}], "baked": 0, "failed": 1})
        with self.assertRaises(SkillError):
            core.run_command(*core.match("bake the expression"), ctx=f.context())

        f = FakeAE()
        f.on("aeExpressionErrors", lambda a: {"errors": [{"comp": "Main", "layerName": "Title", "property": "Transform > Position", "error": AE_ERROR, "line": 2}],
                                              "disabled": [], "scanned": 5})
        out = core.run_command(*core.match("any expression errors"), ctx=f.context())
        self.assertTrue(out.startswith("1 expression error:"))
        self.assertIn("Main > Title > Transform > Position: Error: Syntax Error", out)
        f.on("aeExpressionErrors", lambda a: {"errors": [], "disabled": [], "scanned": 5})
        self.assertEqual(core.run_command(*core.match("any expression errors"), ctx=f.context()), "No expression errors (5 expressions checked)")
        core.run_command(*core.match("any expression errors in the project"), ctx=f.context())
        self.assertEqual(f.spec("aeExpressionErrors")["scope"], "project")


class Tools(unittest.TestCase):
    def test_registered_and_findable(self):
        self.assertNotIn("expressions", ae.LOAD_ERRORS)
        for t in ("ae_expression", "ae_expression_preset", "ae_expression_presets", "ae_expression_read", "ae_expression_remove",
                  "ae_expression_toggle", "ae_expression_bake", "ae_expression_errors"):
            self.assertIn(t, ae.TOOLS)
        self.assertIn("ae_expression", [h["name"] for h in ae.find_tools("custom expression text with error read back")])
        self.assertIn("ae_expression_preset", [h["name"] for h in ae.find_tools("wiggle loop bounce expression")])

    def test_custom_code_reports_ae_error_verbatim(self):
        f = FakeAE()
        f.on("aeExpressionSet", lambda a: {"ok": False, "applied": 0, "failed": 1, "engine": "javascript", "controls": [], "results": [
            {"layer": 1, "layerName": "Title", "property": "Transform > Position", "path": POS, "ok": False, "enabled": False, "error": AE_ERROR,
             "line": 2, "restored": True, "previous": "", "engine": "javascript"}]})
        r = core.run_tool("ae_expression", {"target": "Title", "property": "position", "code": "var a = 1;\nwiggle(@@, 3)"}, ctx=f.context())
        self.assertFalse(r["ok"])
        self.assertEqual(r["errors"][0]["error"], AE_ERROR)
        self.assertEqual(r["errors"][0]["line"], 2)
        self.assertTrue(r["errors"][0]["restored"])
        self.assertEqual(f.spec("aeExpressionSet")["targets"], [{"layer": 1, "path": POS, "code": "var a = 1;\nwiggle(@@, 3)"}])

    def test_custom_code_clears_and_takes_controls(self):
        f = FakeAE()
        r = core.run_tool("ae_expression", {"target": "this", "property": "scale", "code": ""}, ctx=f.context())
        self.assertTrue(r["ok"])
        self.assertEqual(f.spec("aeExpressionSet")["targets"][0]["code"], "")
        f = FakeAE()
        core.run_tool("ae_expression", {"code": 'effect("Size")(1)', "property": "scale", "controls": [{"type": "slider", "name": "Size", "value": 80}]}, ctx=f.context())
        self.assertEqual(f.spec("aeExpressionSet")["controls"], [{"type": "slider", "name": "Size", "value": 80}])

    def test_property_phrases_and_matchname_paths(self):
        self.assertEqual(ex.resolve_prop("Position")["path"], POS)
        self.assertEqual(ex.resolve_prop("the opacity")["path"], OPA)
        self.assertEqual(ex.resolve_prop("fade")["path"], OPA)
        self.assertEqual(ex.resolve_prop("ADBE Transform Group > ADBE Scale")["path"], SCALE)
        self.assertEqual(ex.resolve_prop(["ADBE Effect Parade", "ADBE Gaussian Blur 2", "ADBE Gaussian Blur 2-0001"])["path"][-1], "ADBE Gaussian Blur 2-0001")
        self.assertIsNone(ex.resolve_prop(None))
        with self.assertRaises(SkillError):
            ex.resolve_prop("sparkliness")

    def test_layer_phrases(self):
        f = FakeAE(layers=("Title", "Title Bar", "Logo"), selected=(3,))
        ctx = f.context()
        self.assertEqual([l["index"] for l in ex._find_layers(ctx, "this")], [3])
        self.assertEqual([l["index"] for l in ex._find_layers(ctx, "layer 2")], [2])
        self.assertEqual([l["index"] for l in ex._find_layers(ctx, "logo")], [3])
        self.assertEqual([l["index"] for l in ex._find_layers(ctx, "all")], [1, 2, 3])
        with self.assertRaises(SkillError) as cm:
            ex._find_layers(ctx, "tit")
        self.assertIn("1 Title", str(cm.exception))
        with self.assertRaises(SkillError):
            ex._find_layers(ctx, "nothing here")

    def test_presets_tool_lists(self):
        r = core.run_tool("ae_expression_presets", {"query": "loop"}, ctx=FakeAE().context())
        self.assertIn("loop", [x["name"] for x in r])
        self.assertGreater(len(core.run_tool("ae_expression_presets", {}, ctx=FakeAE().context())), 15)


class HostFile(unittest.TestCase):
    def test_host_file_is_es3(self):
        src = read_host()
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
        src = re.sub(r"//[^\n]*", "", src)
        src = re.sub(r"\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", '""', src)
        bad = [(r"\blet\s+[A-Za-z_$]", "let"), (r"\bconst\s+[A-Za-z_$]", "const"), (r"=>", "arrow"), (r"`", "template"), (r"\.\.\.[A-Za-z_$\[]", "spread"),
               (r"\.(?:forEach|map|filter|reduce|indexOf|some|every|find|includes)\(", "ES5 array method"), (r"\b(?:Object\.keys|Array\.isArray)\b", "ES5 builtin"),
               (r"\.trim\(\)", "trim"), (r",\s*[\]\}]", "trailing comma"), (r"\bclass\s+\w", "class")]
        for i, line in enumerate(src.splitlines(), 1):
            for rx, what in bad:
                self.assertIsNone(re.search(rx, line), f"expressions.jsx:{i}: {what}: {line.strip()}")

    def test_every_unverified_call_is_marked(self):
        src = read_host()
        for what in ("setValuesAtTimes", "expressionEngine", "valueAtTime", "property(1)"):
            self.assertIn(what, src)
        self.assertGreaterEqual(src.count("VERIFY ON LAPTOP"), 3)


@needs_node
class JsxHost(unittest.TestCase):
    def test_node_host_tests(self):
        p = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_expressions.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


if __name__ == "__main__":
    unittest.main()
