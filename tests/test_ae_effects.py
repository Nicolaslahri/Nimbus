import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from ae import core, effects  # noqa: F401
from ae.core import Context, SkillError, match, run_command, run_tool

ROOT = Path(__file__).resolve().parent.parent
E = effects.EFFECTS


def apply_row(layer=1, name="Title", effect=1, effect_name="Glow", match_name="ADBE Glo2", sets=(), failed=(), **kw):
    return dict({"layer": layer, "layerName": name, "matchName": match_name, "set": list(sets), "failed": list(failed), "effect": effect,
                 "effectName": effect_name}, **kw)


def setrow(alias, mn, name, value, verified=True, **kw):
    return dict({"alias": alias, "matchName": mn, "name": name, "value": value, "verified": verified, "resolved": False}, **kw)


class Fake:
    """Recorded-shape responses of the host functions; .on(fn, handler_or_value) overrides."""

    def __init__(self, selected=(1,)):
        self.calls, self.handlers = [], {}
        self.snap = {"comp": {"id": 1, "name": "Main", "fps": 25, "width": 1920, "height": 1080, "duration": 5, "time": 0, "numLayers": 3},
                     "layers": [{"index": i, "name": n, "type": "solid", "selected": i in selected} for i, n in enumerate(["Title", "BG", "Logo"], 1)],
                     "selection": list(selected), "selectedProperties": [], "project": {}, "activeKind": "comp"}

    def on(self, fn, h):
        self.handlers[fn] = h
        return self

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeSnapshot":
            return self.snap
        h = self.handlers.get(fn)
        if h is None:
            raise AssertionError(f"unexpected host call {fn}")
        return h(args) if callable(h) else h

    def ctx(self, **kw):
        return Context(call=self, **kw)

    def spec(self, fn=None, i=-1):
        calls = [c for c in self.calls if fn is None or c[0] == fn]
        return json.loads(calls[i][1]["specJson"])

    def names(self):
        return [c[0] for c in self.calls]


def ask(phrase, fake):
    m = match(phrase)
    assert m, phrase
    return run_command(m[0], m[1], fake.ctx())


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self._env = os.environ.get("NIMBUS_AE_FX_CACHE")
        os.environ["NIMBUS_AE_FX_CACHE"] = os.path.join(self.tmp, "ae-effects-cache.json")

    def tearDown(self):
        if self._env is None:
            os.environ.pop("NIMBUS_AE_FX_CACHE", None)
        else:
            os.environ["NIMBUS_AE_FX_CACHE"] = self._env
        shutil.rmtree(self.tmp, ignore_errors=True)


class Table(unittest.TestCase):
    def test_schema(self):
        self.assertGreaterEqual(len(E), 50)
        for k, e in E.items():
            self.assertTrue(e["matchName"], k)
            self.assertTrue(e["label"] and e["aliases"], k)
            for alias, p in e["params"].items():
                self.assertTrue(p["name"], (k, alias))
                self.assertIn(p["type"], ("slider", "angle", "color", "point", "checkbox", "dropdown", "layer"), (k, alias))
                for f in ("unit", "default", "verified", "aliases"):
                    self.assertIn(f, p, (k, alias))
                self.assertIs(p["verified"], False, f"{k}.{alias}: only a laptop dump may verify a parameter")
                self.assertTrue(p["matchName"] is None or (isinstance(p["matchName"], str) and p["matchName"].startswith(e["matchName"])), (k, alias))

    def test_effect_aliases_unique(self):
        seen = {}
        for k, e in E.items():
            for a in [*e["aliases"], e["label"], e["matchName"]]:
                other = seen.setdefault(effects.key(a), k)
                self.assertEqual(other, k, f"alias {a!r} claimed by {other} and {k}")

    def test_param_aliases_unique_per_effect(self):
        for k, e in E.items():
            seen = {}
            for alias, p in e["params"].items():
                for a in [alias, p["name"], *p["aliases"]]:
                    other = seen.setdefault(effects.key(a), alias)
                    self.assertEqual(other, alias, f"{k}: {a!r} names both {other} and {alias}")

    def test_required_matchnames(self):
        want = {"gaussian blur": "ADBE Gaussian Blur 2", "glow": "ADBE Glo2", "fill": "ADBE Fill", "tint": "ADBE Tint", "drop shadow": "ADBE Drop Shadow",
                "turbulent displace": "ADBE Turbulent Displace", "fast box blur": "ADBE Box Blur2", "hue saturation": "ADBE HUE SATURATION",
                "curves": "ADBE CurvesCustom", "levels": "ADBE Easy Levels2", "lumetri": "ADBE Lumetri", "gradient ramp": "ADBE Ramp",
                "fractal noise": "ADBE Fractal Noise", "transform": "ADBE Geometry2", "motion tile": "ADBE Tile", "linear wipe": "ADBE Linear Wipe",
                "keylight": "Keylight 906", "tritone": "ADBE Tritone", "directional blur": "ADBE Motion Blur", "radial blur": "ADBE Radial Blur",
                "cc radial fast blur": "CC Radial Fast Blur", "exposure": "ADBE Exposure2", "brightness and contrast": "ADBE Brightness & Contrast 2",
                "invert": "ADBE Invert", "4 color gradient": "ADBE 4ColorGradient", "noise": "ADBE Noise", "grain": "ADBE Add Grain", "vignette": "CC Vignette",
                "offset": "ADBE Offset", "mirror": "ADBE Mirror", "echo": "ADBE Echo", "posterize time": "ADBE Posterize Time", "set matte": "ADBE Set Matte3",
                "venetian blinds": "ADBE Venetian Blinds", "roughen edges": "ADBE Roughen Edges", "stroke": "ADBE Stroke", "wave warp": "ADBE Wave Warp",
                "bulge": "ADBE Bulge", "optics compensation": "ADBE Optics Compensation", "cc lens": "CC Lens", "sharpen": "ADBE Sharpen",
                "unsharp mask": "ADBE Unsharp Mask2", "camera lens blur": "ADBE Camera Lens Blur", "slider control": "ADBE Slider Control",
                "angle control": "ADBE Angle Control", "colour control": "ADBE Color Control", "checkbox control": "ADBE Checkbox Control",
                "point control": "ADBE Point Control", "layer control": "ADBE Layer Control", "dropdown control": "ADBE Dropdown Control"}
        for phrase, mn in want.items():
            self.assertEqual(effects.table_effect(phrase).match, mn, phrase)

    def test_fill_naming_trap(self):
        self.assertEqual(effects.table_effect("fill").match, "ADBE Fill")
        self.assertEqual(effects.table_effect("color fill").match, "ADBE Fill")
        self.assertEqual(effects.table_effect("cc composite").match, "CC Composite")
        self.assertIsNone(effects.table_effect("cc fill"))

    def test_aliases_that_name_a_setting(self):
        self.assertEqual(effects.find_param(effects.table_effect("brightness and contrast"), "contrast", fuzzy=False)[0], "contrast")
        self.assertEqual(effects.find_param(effects.table_effect("hue saturation"), "saturation", fuzzy=False)[0], "saturation")


class Colours(unittest.TestCase):
    def test_parse(self):
        P = effects.parse_color
        self.assertEqual(P("red"), [1, 0, 0, 1])
        self.assertEqual(P("Black"), [0, 0, 0, 1])
        self.assertEqual(P("#ff8000"), [1, 0.502, 0, 1])
        self.assertEqual(P("#f00"), [1, 0, 0, 1])
        self.assertEqual(P("#ff000080"), [1, 0, 0, 0.502])
        self.assertEqual(P("rgb(0, 255, 0)"), [0, 1, 0, 1])
        self.assertEqual(P("255,255,255"), [1, 1, 1, 1])
        self.assertEqual(P([0.2, 0.4, 0.6]), [0.2, 0.4, 0.6, 1])
        self.assertEqual(P([255, 0, 0, 255]), [1, 0, 0, 1])
        self.assertEqual(P("dark blue"), [0, 0.1, 0.5, 1])
        self.assertEqual(P("light red"), [1, 0.5, 0.5, 1])
        self.assertEqual(P("colour")[:0], [])  if False else None
        for bad in ("nonsense", "#12", "1,2", "#ggg"):
            with self.assertRaises(SkillError, msg=bad):
                P(bad)

    def test_all_values_in_range(self):
        for name in effects.COLOR_WORDS:
            c = effects.parse_color(name)
            self.assertEqual(len(c), 4)
            self.assertTrue(all(0 <= x <= 1 for x in c), name)


class Catalog(unittest.TestCase):
    CAT = [{"displayName": n, "matchName": m, "category": "c"} for n, m in [
        ("Gaussian Blur", "ADBE Gaussian Blur 2"), ("CC Light Rays", "CC Light Rays"), ("CC Light Burst 2.5", "CC Light Burst 2.5"),
        ("Glow", "ADBE Glo2"), ("Light Sweep", "APC Sweep"), ("Fast Box Blur", "ADBE Box Blur2"), ("Color Balance (HLS)", "ADBE Color Balance (HLS)")]]

    def test_fuzzy_search(self):
        S = effects.search_catalog
        self.assertEqual(S(self.CAT, "cc light rays")[0]["matchName"], "CC Light Rays")
        self.assertEqual(S(self.CAT, "light rays")[0]["matchName"], "CC Light Rays")
        self.assertEqual(S(self.CAT, "gaussian")[0]["matchName"], "ADBE Gaussian Blur 2")
        self.assertEqual(S(self.CAT, "Glow")[0]["matchName"], "ADBE Glo2")
        self.assertEqual(S(self.CAT, "gausian blurr")[0]["matchName"], "ADBE Gaussian Blur 2")      # typo
        self.assertEqual(S(self.CAT, "ADBE Box Blur2")[0]["displayName"], "Fast Box Blur")
        self.assertEqual(S(self.CAT, "colour balance hls")[0]["matchName"], "ADBE Color Balance (HLS)")
        self.assertEqual(S(self.CAT, "xyzzy plugh"), [])
        self.assertEqual(S(self.CAT, ""), [])
        self.assertEqual(len(S(self.CAT, "light", 2)), 2)


class Resolve(CacheCase):
    def test_table_then_catalog_then_cache(self):
        f = Fake().on("aeEffectCatalog", {"version": 26.0, "count": 2, "effects": Catalog.CAT})
        ctx = f.ctx()
        self.assertEqual(effects.resolve_effect("glow", ctx).match, "ADBE Glo2")
        self.assertEqual(f.calls, [])                                                   # the table needs no host call
        d = effects.resolve_effect("cc light rays", ctx)
        self.assertEqual((d.match, d.label, d.key), ("CC Light Rays", "CC Light Rays", None))
        self.assertEqual(f.names(), ["aeEffectCatalog"])
        effects.resolve_effect("light burst", f.ctx())
        self.assertEqual(f.names(), ["aeEffectCatalog"], "catalog cached per version")
        data = json.loads(Path(os.environ["NIMBUS_AE_FX_CACHE"]).read_text())
        self.assertEqual(data["last_version"], "26.0")
        self.assertEqual(len(data["versions"]["26.0"]["catalog"]), len(Catalog.CAT))
        self.assertEqual(data["versions"]["26.0"]["effects"]["cc light rays"], "CC Light Rays")
        f2 = Fake()
        self.assertEqual(effects.resolve_effect("cc light rays", f2.ctx()).match, "CC Light Rays")
        self.assertEqual(f2.calls, [], "a learned name needs no catalog")

    def test_not_found(self):
        f = Fake().on("aeEffectCatalog", {"version": 26.0, "effects": Catalog.CAT})
        with self.assertRaisesRegex(SkillError, "no effect called 'zorp'"):
            effects.resolve_effect("zorp", f.ctx())
        with self.assertRaisesRegex(SkillError, "which effect"):
            effects.resolve_effect("  ", f.ctx())

    def test_matchname_passthrough_without_catalog(self):
        self.assertEqual(effects.resolve_effect("CC Light Rays").match, "CC Light Rays")
        with self.assertRaises(SkillError):
            effects.resolve_effect("light rays")


class Params(CacheCase):
    def test_build(self):
        g = effects.table_effect("glow")
        b = effects.build_params(g, {"intensity": 2, "radius": "40px", "Glow Colors": "A & B Colors", "colour a": "red", "threshold": {"mul": 0.5}})
        by = {x["alias"]: x for x in b}
        self.assertEqual(by["intensity"]["matchName"], "ADBE Glo2-0004"); self.assertEqual(by["intensity"]["value"], 2.0)
        self.assertEqual(by["radius"]["value"], 40.0)
        self.assertEqual(by["colors"]["value"], 2)                          # dropdown by option name -> 1-based index
        self.assertEqual(by["color_a"]["value"], [1, 0, 0, 1])
        self.assertEqual((by["threshold"]["op"], by["threshold"]["value"]), ("mul", 0.5))
        k = effects.build_params(g, {"intensity": {"keys": [{"time": 0, "value": 0}, {"time": 1.5, "value": 3}]}})[0]
        self.assertEqual(k["keys"], [{"time": 0.0, "value": 0.0}, {"time": 1.5, "value": 3.0}]); self.assertNotIn("value", k)
        x = effects.build_params(g, {"radius": {"expression": "wiggle(1,5)"}})[0]
        self.assertEqual(x["expression"], "wiggle(1,5)")

    def test_unknown_names_go_to_the_host_by_display_name(self):
        g = effects.table_effect("glow")
        b = effects.build_params(g, {"Mystery Setting": 3, "ADBE Glo2-0009": 1})
        self.assertEqual((b[0]["matchName"], b[0]["name"], b[0]["alias"]), (None, "Mystery Setting", "Mystery Setting"))
        self.assertEqual(b[1]["matchName"], "ADBE Glo2-0009")
        unknown = effects.EffectDef(None, "CC Light Rays", "CC Light Rays")
        self.assertEqual(effects.build_params(unknown, {"Intensity": 80})[0]["name"], "Intensity")

    def test_types(self):
        p = lambda t, **kw: dict({"type": t, "name": "X"}, **kw)  # noqa: E731
        C = effects.coerce
        self.assertEqual(C(p("slider"), "12.5 px"), 12.5); self.assertEqual(C(p("angle"), "90 degrees"), 90.0)
        self.assertEqual(C(p("point"), "100, 200"), [100.0, 200.0]); self.assertEqual(C(p("point"), [1, 2]), [1.0, 2.0])
        self.assertIs(C(p("checkbox"), "on"), True); self.assertIs(C(p("checkbox"), "off"), False); self.assertIs(C(p("checkbox"), 0), False)
        self.assertEqual(C(p("dropdown", options=["A", "B"]), "b"), 2); self.assertEqual(C(p("dropdown"), "3"), 3)
        self.assertEqual(C(p("layer"), "2"), 2); self.assertEqual(C(p("layer"), "Matte"), "Matte")
        for t, v in (("slider", "lots"), ("point", [1]), ("dropdown", "zzz")):
            with self.assertRaises(SkillError, msg=t):
                C(p(t, options=["A"]), v)

    def test_cached_matchnames_win(self):
        effects.remember_params(26.0, [{"effect": "ADBE Glo2", "alias": "radius", "matchName": "ADBE Glo2-0042"}])
        b = effects.build_params(effects.table_effect("glow"), {"radius": 5})[0]
        self.assertEqual(b["matchName"], "ADBE Glo2-0042")
        self.assertIsNone(effects.cached_param("ADBE Glo2", "nope"))

    def test_param_for_resolve(self):
        r = effects.param("glow intensity")
        self.assertEqual(r["path"], ["ADBE Effect Parade", "ADBE Glo2", "ADBE Glo2-0004"])
        self.assertEqual(effects.param("the intensity of the glow")["path"][-1], "ADBE Glo2-0004")
        self.assertEqual(effects.param("blur")["path"][-1], "ADBE Gaussian Blur 2-0001")
        self.assertEqual(effects.param("fill color")["dims"], 4)
        for bad in ("position", "glow wibble", "fractal noise scale"):
            with self.assertRaises(SkillError, msg=bad):
                effects.param(bad)


class Phrases(unittest.TestCase):
    CASES = {"add glow": "ae_fx_add", "blur 20": "ae_fx_amount", "gaussian blur 15": "ae_fx_amount", "add drop shadow": "ae_fx_add",
             "fill it red": "ae_fx_color", "tint it": "ae_fx_add", "add turbulent displace": "ae_fx_add", "add noise": "ae_fx_add",
             "add a vignette": "ae_fx_add", "make the glow stronger": "ae_fx_stronger", "set blur to 40": "ae_fx_set", "remove the blur": "ae_fx_remove",
             "turn off the glow": "ae_fx_toggle", "remove all effects": "ae_fx_remove_all", "copy effects to the other layers": "ae_fx_copy",
             "what effects are on this": "ae_fx_list", "add effect cc light rays": "ae_fx_add", "isme glow daal do": "ae_fx_add",
             "Hey Nimbus, add a Glow.": "ae_fx_add", "add 4-colour gradient": "ae_fx_add", "add brightness & contrast to layer 2": "ae_fx_add",
             "make the blur a bit smaller": "ae_fx_stronger", "less glow": "ae_fx_stronger", "disable the drop shadow": "ae_fx_toggle",
             "switch the glow off": "ae_fx_toggle", "tint it blue": "ae_fx_color", "set the glow intensity to 2": "ae_fx_set"}

    def test_routes(self):
        for p, name in self.CASES.items():
            m = match(p)
            self.assertIsNotNone(m, p)
            self.assertEqual(m[0].name, name, p)

    def test_every_example_routes_home(self):
        for c in core.COMMANDS:
            if c.module == "ae.effects":
                for ex in c.examples:
                    self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_unrelated_phrases_pass_through(self):
        for p in ("what comp is this", "add a marker", "add a keyframe", "add text layer", "fade this out", "remove the layer", "remove all keyframes",
                  "what is selected", "blur is nice"):
            m = match(p)
            self.assertTrue(m is None or m[0].module != "ae.effects", p)


class Commands(CacheCase):
    def test_add_glow_selected_one_round_trip(self):
        f = Fake().on("aeEffectApply", {"version": 26, "applied": 1, "resolved": [], "layers": [apply_row()]})
        out = ask("add glow", f)
        self.assertEqual(f.names(), ["aeEffectApply"])                  # "this layer" needs no snapshot
        s = f.spec()
        self.assertEqual(s["layers"], "selected"); self.assertFalse(s["reuse"])
        self.assertEqual(s["effect"]["matchName"], "ADBE Glo2"); self.assertEqual(s["effect"]["params"], [])
        self.assertEqual(out, "Added Glow on Title.")

    def test_blur_20_reuses_and_reports(self):
        f = Fake().on("aeEffectApply", {"version": 26, "resolved": [], "layers": [
            apply_row(effect=1, effect_name="Gaussian Blur", match_name="ADBE Gaussian Blur 2", reused=True,
                      sets=[setrow("blurriness", "ADBE Gaussian Blur 2-0001", "Blurriness", 20)])]})
        out = ask("blur 20", f)
        s = f.spec()
        self.assertTrue(s["reuse"])
        self.assertEqual(s["effect"]["params"][0]["matchName"], "ADBE Gaussian Blur 2-0001"); self.assertEqual(s["effect"]["params"][0]["value"], 20.0)
        self.assertEqual(out, "Updated Gaussian Blur on Title: Blurriness 20.")
        ask("gaussian blur 15", f); self.assertEqual(f.spec()["effect"]["params"][0]["value"], 15.0)
        ask("set blur to 40", f); self.assertEqual(f.spec()["effect"]["params"][0]["value"], 40.0)

    def test_contrast_names_its_own_setting(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row()]})
        ask("contrast 25", f)
        self.assertEqual(f.spec()["effect"]["params"][0]["matchName"], "ADBE Brightness & Contrast 2-0002")

    def test_fill_red_and_hex(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row(effect_name="Fill", match_name="ADBE Fill")]})
        ask("fill it red", f)
        s = f.spec(); self.assertEqual(s["effect"]["matchName"], "ADBE Fill"); self.assertEqual(s["effect"]["params"][0]["value"], [1, 0, 0, 1])
        self.assertTrue(s["reuse"])
        ask("fill it #00ff00", f); self.assertEqual(f.spec()["effect"]["params"][0]["value"], [0, 1, 0, 1])
        ask("tint it blue", f)
        t = f.spec(); self.assertEqual((t["effect"]["matchName"], t["effect"]["params"][0]["matchName"]), ("ADBE Tint", "ADBE Tint-0002"))
        ask("tint it", f); self.assertEqual(f.spec()["effect"]["params"], [])

    def test_layer_by_name_and_number(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row(layer=3, name="Logo")]})
        ask("add glow to layer 3", f)
        self.assertEqual(f.spec()["layers"], [3]); self.assertIn("aeSnapshot", f.names())
        ask("add glow to logo", f); self.assertEqual(f.spec()["layers"], [3])

    def test_stronger_and_weaker(self):
        f = Fake().on("aeEffectSet", {"version": 26, "resolved": [], "layers": [
            {"layer": 1, "layerName": "Title", "effects": [{"effect": 1, "effectName": "Glow", "matchName": "ADBE Glo2",
                                                             "set": [setrow("intensity", "ADBE Glo2-0004", "Glow Intensity", 1.5)], "failed": []}]}]})
        out = ask("make the glow stronger", f)
        s = f.spec(); p = s["effect"] if False else s["params"][0]
        self.assertEqual((p["op"], p["value"], p["alias"]), ("mul", 1.5, "intensity")); self.assertEqual(s["effect"], {"matchName": "ADBE Glo2"})
        self.assertEqual(out, "Made Glow stronger on Title: Glow Intensity 1.5.")
        ask("make the blur smaller", f)
        self.assertAlmostEqual(f.spec()["params"][0]["value"], 1 / 1.5)
        self.assertEqual(f.spec()["params"][0]["alias"], "blurriness")
        ask("less glow", f); self.assertAlmostEqual(f.spec()["params"][0]["value"], 1 / 1.5)
        ask("more glow", f); self.assertEqual(f.spec()["params"][0]["value"], 1.5)

    def test_stronger_when_missing(self):
        f = Fake().on("aeEffectSet", {"layers": [{"layer": 1, "layerName": "Title", "error": "no effect Glow on layer 1"}]})
        with self.assertRaisesRegex(SkillError, "no effect Glow on layer 1"):
            ask("make the glow stronger", f)

    def test_remove(self):
        f = Fake().on("aeEffectRemove", {"removed": 1, "layers": [{"layer": 1, "layerName": "Title", "removed": ["Gaussian Blur"]}]})
        self.assertEqual(ask("remove the blur", f), "Removed Gaussian Blur from Title.")
        self.assertEqual(f.spec()["effect"], {"matchName": "ADBE Gaussian Blur 2", "which": "all"})
        f.on("aeEffectRemove", {"removed": 2, "layers": [{"layer": 1, "layerName": "Title", "removed": ["Glow", "Tint"]}]})
        self.assertEqual(ask("remove all effects", f), "Removed Glow, Tint from Title.")
        self.assertEqual(f.spec()["effect"], "all")
        f.on("aeEffectRemove", {"removed": 0, "layers": [{"layer": 1, "layerName": "Title", "removed": []}]})
        with self.assertRaisesRegex(SkillError, "no Gaussian Blur on Title"):
            ask("remove the blur", f)
        with self.assertRaisesRegex(SkillError, "has no effects"):
            ask("remove all effects", f)

    def test_toggle(self):
        f = Fake().on("aeEffectToggle", {"changed": 1, "layers": [{"layer": 1, "layerName": "Title", "effects": [{"name": "Glow", "enabled": False}]}]})
        self.assertEqual(ask("turn off the glow", f), "Turned Glow off on Title.")
        self.assertIs(f.spec()["enabled"], False)
        ask("turn on the glow", f); self.assertIs(f.spec()["enabled"], True)
        ask("disable the drop shadow", f); self.assertIs(f.spec()["enabled"], False)
        ask("enable the drop shadow", f); self.assertIs(f.spec()["enabled"], True)
        f.on("aeEffectToggle", {"changed": 0, "layers": [{"layer": 1, "layerName": "Title", "effects": []}]})
        with self.assertRaisesRegex(SkillError, "no Glow on Title"):
            ask("turn off the glow", f)

    def test_list(self):
        f = Fake().on("aeEffectList", {"version": 26, "layers": [{"layer": 1, "layerName": "Title", "effects": [
            {"index": 1, "name": "Glow", "matchName": "ADBE Glo2", "enabled": True, "params": [
                {"index": 4, "name": "Glow Intensity", "matchName": "ADBE Glo2-0099", "kind": "number", "value": 1}]},
            {"index": 2, "name": "Tint", "matchName": "ADBE Tint", "enabled": False, "params": []}]}]})
        self.assertEqual(ask("what effects are on this", f), "Title: Glow, Tint (off).")
        self.assertEqual(f.spec()["layers"], "selected")
        f.on("aeEffectList", {"layers": [{"layer": 2, "layerName": "BG", "effects": []}]})
        self.assertEqual(ask("what effects are on layer 2", f), "BG: no effects.")

    def test_copy_to_other_layers(self):
        f = Fake(selected=(1,)).on("aeEffectCopy", {"copied": 2, "layers": []})
        self.assertEqual(ask("copy effects to the other layers", f), "Copied effects from layer 1 to 2 layers.")
        s = f.spec(); self.assertEqual((s["from"]["layer"], s["to"]), (1, [2, 3]))
        f2 = Fake(selected=(2, 3)).on("aeEffectCopy", {"copied": 1, "layers": []})
        ask("copy effects to the other layers", f2); self.assertEqual(f2.spec()["to"], [3]); self.assertEqual(f2.spec()["from"]["layer"], 2)
        f3 = Fake(selected=(1,)).on("aeEffectCopy", {"copied": 1, "layers": []})
        ask("copy effects to logo", f3); self.assertEqual(f3.spec()["to"], [3])
        ask("copy the glow to the other layers", f3); self.assertEqual(f3.spec()["from"]["effect"], {"matchName": "ADBE Glo2", "which": "all"})
        with self.assertRaisesRegex(SkillError, "select the layer"):
            ask("copy effects to the other layers", Fake(selected=()))

    def test_add_any_effect_name_goes_to_catalog(self):
        f = Fake().on("aeEffectCatalog", {"version": 26.0, "effects": Catalog.CAT}).on(
            "aeEffectApply", {"layers": [apply_row(effect_name="CC Light Rays", match_name="CC Light Rays")]})
        out = ask("add effect light rays", f)
        self.assertEqual(f.names(), ["aeEffectCatalog", "aeEffectApply"])
        self.assertEqual(f.spec()["effect"]["matchName"], "CC Light Rays"); self.assertEqual(out, "Added CC Light Rays on Title.")

    def test_hinglish(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row()]})
        self.assertEqual(ask("isme glow daal do", f), "Added Glow on Title.")

    def test_all_layers_failed_is_an_error_partial_is_a_note(self):
        f = Fake().on("aeEffectApply", {"layers": [{"layer": 1, "layerName": "Title", "error": "After Effects cannot add \"ADBE Glo2\" here"}]})
        with self.assertRaisesRegex(SkillError, "cannot add"):
            ask("add glow", f)
        f.on("aeEffectApply", {"layers": [apply_row(), {"layer": 2, "layerName": "BG", "error": "layer 2 is locked"}]})
        out = ask("add glow", f)
        self.assertIn("Added Glow on Title", out); self.assertIn("Skipped BG: layer 2 is locked", out)

    def test_failed_and_unverified_params_are_spoken(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row(sets=[setrow("radius", "m", "Glow Radius", 12, verified=False)],
                                                              failed=[{"param": "wibble", "error": "no parameter wibble on Glow"}])]})
        out = ask("set the glow radius to 12", f)
        self.assertIn("Could not set wibble (no parameter wibble on Glow)", out); self.assertIn("did not report the value", out)

    def test_resolved_params_are_cached(self):
        d = tempfile.mkdtemp()
        os.environ["NIMBUS_AE_FX_CACHE"] = os.path.join(d, "c.json")
        try:
            f = Fake().on("aeEffectApply", {"version": 26.0, "resolved": [{"effect": "ADBE Glo2", "alias": "radius", "matchName": "ADBE Glo2-0042", "name": "Glow Radius"}],
                                            "layers": [apply_row(sets=[setrow("radius", "ADBE Glo2-0042", "Glow Radius", 9, resolved=True)])]})
            ask("set the glow radius to 9", f)
            self.assertEqual(effects.cached_param("ADBE Glo2", "radius"), "ADBE Glo2-0042")
            ask("set the glow radius to 10", f)
            self.assertEqual(f.spec()["effect"]["params"][0]["matchName"], "ADBE Glo2-0042")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_one_undo_entry_per_command(self):
        f = Fake().on("aeEffectApply", {"layers": [apply_row()]})
        core.HISTORY.items = []
        ctx = f.ctx()
        m = match("add glow")
        with ctx.group("add glow"):
            run_command(m[0], m[1], ctx)
        self.assertEqual([(h.label, h.steps) for h in core.HISTORY.items], [("add glow", 1)])


class Tools(CacheCase):
    def test_registered(self):
        self.assertIn("ae_effect", core.TOOLS); self.assertIn("ae_effect_list", core.TOOLS)
        self.assertEqual(core.find_tools("add a glow effect to the layer")[0]["name"], "ae_effect")
        self.assertEqual(core.find_tools("what effects are on this layer")[0]["name"] in ("ae_effect_list", "ae_effect"), True)

    def test_add_with_params(self):
        f = Fake().on("aeEffectApply", {"version": 26, "layers": [apply_row(layer=2, name="BG", effect_name="Gaussian Blur", match_name="ADBE Gaussian Blur 2",
                                                                              sets=[setrow("blurriness", "ADBE Gaussian Blur 2-0001", "Blurriness", 30)])]})
        r = run_tool("ae_effect", {"layer": 2, "effect": "gaussian blur", "params": {"blurriness": 30}, "bogus": 1}, f.ctx())
        self.assertEqual(f.spec()["layers"], [2])
        self.assertEqual(r["summary"], "Added Gaussian Blur on BG: Blurriness 30.")
        self.assertNotIn("_eff", r)
        json.dumps(r)                                                   # AI results are JSON

    def test_actions(self):
        f = Fake()
        f.on("aeEffectApply", {"layers": [apply_row()]}).on("aeEffectSet", {"layers": [{"layer": 1, "layerName": "Title", "effects": [{"set": [], "failed": []}]}]})
        f.on("aeEffectRemove", {"removed": 1, "layers": [{"layer": 1, "layerName": "Title", "removed": ["Glow"]}]})
        f.on("aeEffectToggle", {"changed": 1, "layers": [{"layer": 1, "layerName": "Title"}]})
        f.on("aeEffectReorder", {"moved": 1, "layers": [{"layer": 1, "layerName": "Title"}]})
        f.on("aeEffectCopy", {"copied": 1, "layers": []})
        run_tool("ae_effect", {"effect": "glow", "action": "apply"}, f.ctx()); self.assertTrue(f.spec("aeEffectApply")["reuse"])
        run_tool("ae_effect", {"effect": "glow", "action": "set", "params": {"intensity": 2}}, f.ctx())
        self.assertEqual(f.spec("aeEffectSet")["params"][0]["value"], 2.0)
        run_tool("ae_effect", {"effect": "glow", "action": "remove"}, f.ctx())
        run_tool("ae_effect", {"action": "remove"}, f.ctx()); self.assertEqual(f.spec("aeEffectRemove")["effect"], "all")
        run_tool("ae_effect", {"effect": "glow", "action": "disable"}, f.ctx()); self.assertIs(f.spec("aeEffectToggle")["enabled"], False)
        run_tool("ae_effect", {"effect": "glow", "action": "toggle"}, f.ctx()); self.assertEqual(f.spec("aeEffectToggle")["enabled"], "toggle")
        run_tool("ae_effect", {"effect": "glow", "action": "move", "to": "bottom"}, f.ctx()); self.assertEqual(f.spec("aeEffectReorder")["to"], "bottom")
        run_tool("ae_effect", {"layer": "selected", "action": "copy", "to": "other layers"}, f.ctx()); self.assertEqual(f.spec("aeEffectCopy")["to"], [2, 3])
        with self.assertRaisesRegex(SkillError, "action must be"):
            run_tool("ae_effect", {"effect": "glow", "action": "explode"}, f.ctx())

    def test_list_learns_and_reports_table_differences(self):
        f = Fake().on("aeEffectList", {"version": 26.0, "layers": [{"layer": 1, "layerName": "Title", "effects": [
            {"index": 1, "name": "Glow", "matchName": "ADBE Glo2", "enabled": True, "params": [
                {"index": 3, "name": "Glow Radius", "matchName": "ADBE Glo2-0003", "kind": "number", "value": 10},
                {"index": 4, "name": "Glow Intensity", "matchName": "ADBE Glo2-0044", "kind": "number", "value": 1}]}]}]})
        r = run_tool("ae_effect_list", {"layer": "selected"}, f.ctx())
        self.assertEqual(r["table_diff"], {"ADBE Glo2": {"intensity": ["ADBE Glo2-0004", "ADBE Glo2-0044"]}})
        self.assertEqual(effects.cached_param("ADBE Glo2", "intensity"), "ADBE Glo2-0044")
        self.assertEqual(f.spec()["depth"], 2)
        run_tool("ae_effect_list", {"effect": "glow", "depth": 1}, f.ctx())
        self.assertEqual(f.spec(), {"layers": "selected", "depth": 1, "effect": {"matchName": "ADBE Glo2", "which": "all"}})


class Host(unittest.TestCase):
    def test_node_fake_parade(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        r = subprocess.run([node, str(ROOT / "tests" / "ae_effects.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Passed: ae effects", r.stdout)

    def test_host_file_is_es3(self):
        src = (ROOT / "integrations" / "aftereffects" / "panel" / "src" / "host" / "nimbus" / "effects.jsx").read_text(encoding="utf-8")
        import re
        code = re.sub(r"//[^\n]*", "", src)
        code = re.sub(r'"(?:[^"\\\n]|\\.)*"', '""', code)
        for bad, why in ((r"\bconst\b", "const"), (r"\blet\b", "let"), (r"=>", "arrow"), (r"`", "template string"), (r",\s*[\]\}]", "trailing comma"),
                         (r"\.\.\.", "spread"), (r"\bclass\b", "class")):
            self.assertIsNone(re.search(bad, code), why)
        self.assertNotIn("setValue(", re.sub(r"prop\.setValue\(wanted\)", "", code).replace("p.setValue", ""), "setValue only through the keyed-aware path")


if __name__ == "__main__":
    unittest.main()
