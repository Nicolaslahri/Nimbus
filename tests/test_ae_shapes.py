"""[A14] ae/shapes.py: brand params, preset trees (outline snapshots), draw-on key timing, geometry from the target's bounds, the
phrases, the tool's host calls, and the host JSX through node (tests/ae_shapes.cjs, which also builds every preset tree in a fake
After Effects whose stale property references throw). No After Effects needed."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ae  # noqa: E402,F401
from ae import core, shapes as S  # noqa: E402
from ae.core import Context, SkillError, match, run_command, run_tool  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMP = {"id": 1, "name": "Main", "width": 1920, "height": 1080, "fps": 30, "duration": 12, "time": 0}
TGT = {"index": 3, "name": "Title", "inPoint": 1, "outPoint": 6}
BOUNDS = {"rect": {"left": 760, "top": 490, "width": 400, "height": 80}, "rotated": False, "name": "Title"}


def f(v):
    if isinstance(v, float): return ("%g" % round(v,2))
    if isinstance(v, list): return "[" + ",".join(f(x) for x in v) + "]"
    if isinstance(v, dict):
        if "keys" in v: return "keys(" + ";".join("%g=%s%s" % (k["t"], f(k["v"]), "" if "ease" in k else "/"+k.get("interp","")) for k in v["keys"]) + ")"
        if "expr" in v: return "expr(%s)" % f(v.get("v"))
    return str(v) if not isinstance(v,(int,)) else str(v)
def outline(sp):
    out=[]
    L=sp["layer"]
    out.append("layer %s target=%s place=%s parent=%s in=%s out=%s" % (sp["name"], L["target"], L["place"], L["parent"], L["inPoint"], L["outPoint"]))
    if sp.get("text"): out.append("text %r at %s size %s" % (sp["text"]["string"], f(sp["text"]["position"]), sp["text"]["fontSize"]))
    def walk(nodes, d):
        for n in nodes:
            pad="  "*d
            if n["type"]=="group":
                out.append(pad+"group "+n["name"]+" "+" ".join("%s=%s"%(k,f(v)) for k,v in n["transform"].items()))
                walk(n["contents"], d+1)
            else:
                items=[(k,v) for k,v in n.items() if k not in("type","name") and v is not None]
                out.append(pad+n["type"]+" "+" ".join("%s=%s"%(k,f(v)) for k,v in items))
    walk(sp["contents"],1)
    return "\n".join(out)



EXPECTED = {
 "underline": "layer Underline - Title target=3 place=above parent=False in=1.0 out=6.0\n  group Underline \n    path vertices=[[760,580],[1160,580]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.8,0] width=8 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.6=100) offset=0",
 "hand_underline": "layer Hand Underline - Title target=3 place=above parent=False in=1.0 out=6.0\n  group Hand Underline \n    path vertices=[[756,581.32],[824,584.91],[892,578.2],[960,582.75],[1028,583.97],[1096,583.26],[1164,579.84]] closed=False inTangents=[[0,0],[-22.67,0],[-22.67,0],[-22.67,0],[-22.67,0],[-22.67,0],[-22.67,0]] outTangents=[[22.67,0],[22.67,0],[22.67,0],[22.67,0],[22.67,0],[22.67,0],[0,0]]\n    stroke color=[1,0.8,0] width=8 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.7=100) offset=0",
 "circle": "layer Circle - Title target=3 place=above parent=False in=1.0 out=6.0\n  group Circle position=[960,530] rotation=-6\n    ellipse size=[593.69,141.14] position=[0,0]\n    stroke color=[1,0.8,0] width=8 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.7=100) offset=0",
 "box": "layer Highlight - Title target=3 place=below parent=False in=1.0 out=6.0\n  group Highlight \n    rect size=expr([424,104]) position=expr([960,530]) roundness=12\n    fill color=[1,0.8,0] opacity=100",
 "arrow": "layer Arrow - Title target=3 place=top parent=False in=1.0 out=6.0\n  group Head \n    path vertices=[[706.21,513.1],[738,530],[706.21,546.9]] closed=False inTangents=[[0,0],[0,0],[0,0]] outTangents=[[0,0],[0,0],[0,0]]\n    stroke color=[1,0.8,0] width=8 cap=round join=round opacity=100\n    trim start=0 end=keys(1.33=0;1.6=100) offset=0\n  group Shaft \n    path vertices=[[478.8,530],[738,530]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.8,0] width=8 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.42=100) offset=0",
 "divider": "layer Line - Title target=3 place=top parent=False in=1.0 out=6.0\n  group Line \n    path vertices=[[760,590],[1160,590]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.8,0] width=4 cap=butt join=round opacity=100\n    trim start=0 end=keys(1=0;1.6=100) offset=0",
 "progress_bar": "layer Progress Bar target=None place=top parent=False in=0 out=12.0\n  group Bar position=[96,1021.5] anchor=[0,0] scale=expr([100,100])\n    rect size=[1728,9] position=[864,0] roundness=4.5\n    fill color=[1,0.8,0] opacity=100\n  group Track position=[96,1021.5]\n    rect size=[1728,9] position=[864,0] roundness=4.5\n    fill color=[1,1,1] opacity=25",
 "badge": "layer Badge - Title target=None place=top parent=False in=1.0 out=6.0\ntext 'SALE' at [1160,490] size 65.34\n  group Badge position=[1160,490] scale=keys(1=[0,0];1.22=[115,115];1.38=[100,100]) rotation=-8\n    star points=16 outer=118.8 inner=99.79 position=[0,0] rotation=0 polygon=False outerRoundness=0 innerRoundness=0\n    fill color=[1,0.8,0] opacity=100",
 "button": "layer Button - Title target=None place=top parent=False in=1.0 out=6.0\ntext 'Learn more' at [960,651] size 34.02\n  group Button position=[960,651] scale=keys(1=[85,85];1.3=[100,100]) opacity=keys(1=0;1.3=100)\n    rect size=[453.6,81] position=[0,0] roundness=40.5\n    fill color=[1,0.8,0] opacity=100",
 "speech_bubble": "layer Speech Bubble - Title target=3 place=top parent=False in=1.0 out=6.0\ntext 'Hi' at [960,369.84] size 44.06\n  group Bubble position=[960,369.84] scale=keys(1=[80,80];1.25=[100,100])\n    rect size=[311.04,129.6] position=[0,0] roundness=24\n    path vertices=[[-22,63.8],[0,110.16],[22,63.8]] closed=True inTangents=[[0,0],[0,0],[0,0]] outTangents=[[0,0],[0,0],[0,0]]\n    merge mode=add\n    fill color=[1,0.8,0] opacity=100",
 "stripes": "layer Stripes target=None place=bottom parent=False in=0 out=12.0\n  group Stripes position=[960,540] rotation=35\n    rect size=[60,2863.78] position=[0,0] roundness=0\n    fill color=[1,0.8,0] opacity=18\n    repeater copies=21 offset=-10.5 position=[120,0]",
 "dots": "layer Dots target=None place=bottom parent=False in=0 out=12.0\n  group Dots position=[0,20]\n    ellipse size=[10,10] position=[0,0]\n    fill color=[1,0.8,0] opacity=25\n    repeater copies=25 offset=0 position=[80,0]\n    repeater copies=14 offset=0 position=[0,80]",
 "check": "layer Check Mark - Title target=3 place=top parent=False in=1.0 out=6.0\n  group Check position=[960,530]\n    path vertices=[[-28.16,1.76],[-7.04,24.64],[31.68,-22.88]] closed=False inTangents=[[0,0],[0,0],[0,0]] outTangents=[[0,0],[0,0],[0,0]]\n    stroke color=[0.18,0.8,0.44] width=7.92 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.45=100) offset=0",
 "cross": "layer Cross - Title target=3 place=top parent=False in=1.0 out=6.0\n  group Stroke 1 position=[960,530]\n    path vertices=[[-26.4,-26.4],[26.4,26.4]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.23,0.19] width=7.92 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.22=100) offset=0\n  group Stroke 2 position=[960,530]\n    path vertices=[[26.4,-26.4],[-26.4,26.4]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.23,0.19] width=7.92 cap=round join=round opacity=100\n    trim start=0 end=keys(1.18=0;1.4=100) offset=0",
 "strike": "layer Strike - Title target=3 place=above parent=False in=1.0 out=6.0\n  group Strike \n    path vertices=[[754,531.6],[1166,531.6]] closed=False inTangents=[[0,0],[0,0]] outTangents=[[0,0],[0,0]]\n    stroke color=[1,0.23,0.19] width=6.4 cap=round join=round opacity=100\n    trim start=0 end=keys(1=0;1.35=100) offset=0"
}


def L(i, name, typ, sel=False, a=0, b=10):
    return {"index": i, "name": name, "type": typ, "selected": sel, "inPoint": a, "outPoint": b, "enabled": True}


class Host:
    """Records the host calls; answers the snapshot, bounds, build and modify calls."""

    def __init__(self, layers=None, comp=None, rotated=False):
        self.layers = layers or [L(1, "Logo", "ShapeLayer"), L(2, "Subtitle", "TextLayer"), L(3, "Title", "TextLayer", True, 1, 6), L(4, "Text", "TextLayer"), L(5, "Old Price", "TextLayer")]
        self.comp = dict(comp or COMP)
        self.calls = []
        self.rotated = rotated

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        if fn == "aeSnapshot":
            return {"project": {}, "comp": self.comp, "layers": self.layers, "selectedProperties": []}
        spec = json.loads(args["specJson"]) if args and "specJson" in args else {}
        if fn == "aeShapeBounds":
            l = next(x for x in self.layers if x["index"] == spec["layer"])
            return {"index": l["index"], "name": l["name"], "rect": dict(BOUNDS["rect"]), "rotated": self.rotated, "time": spec["time"]}
        if fn == "aeShapeBuild":
            return {"layer": 1, "name": spec["name"], "verified": True, "warnings": [], "items": 3}
        if fn == "aeShapeModify":
            return {"op": spec["op"], "layers": [{"layer": i, "changed": 1} for i in spec["layers"]], "verified": True, "warnings": []}
        if fn == "aeShapeProbe":
            return {"items": {"rect": {"ok": True}}}
        raise AssertionError(f"unexpected host call {fn}")

    def builds(self):
        return [json.loads(a["specJson"]) for f, a in self.calls if f == "aeShapeBuild"]

    def names(self):
        return [f for f, _ in self.calls]


def env(bounds=True, **kw):
    return S.Env(S.brand(), dict(COMP, **kw), dict(BOUNDS) if bounds else None, dict(TGT) if bounds else None)


def build(preset, params=None, bounds=True):
    p = S.PRESETS[preset]
    return p.fn(env(bounds and p.target is not False), params or {})


def walk(nodes):
    for n in nodes:
        yield n
        if n["type"] == "group":
            yield from walk(n["contents"])


def find(spec, typ):
    return [n for n in walk(spec["contents"]) if n["type"] == typ]


class NoBrandFile(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        self.dir = d
        self.path = os.path.join(d, "brand.json")
        p = mock.patch.object(S, "brand_path", lambda: self.path)
        p.start()
        self.addCleanup(p.stop)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))


class Colours(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(S.parse_color("#ff0000"), [1.0, 0.0, 0.0])
        self.assertEqual(S.parse_color("f00"), [1.0, 0.0, 0.0])
        self.assertEqual(S.parse_color("Red"), [1.0, 0.2314, 0.1882])
        self.assertEqual(S.parse_color([255, 128, 0]), [1.0, 0.502, 0.0])
        self.assertEqual(S.parse_color([0.5, 0.25, 1]), [0.5, 0.25, 1.0])
        self.assertEqual(S.parse_color(None, "blue"), S.parse_color("blue"))

    def test_bad(self):
        for bad in ("nonsense", "#12", [1, 2], None):
            with self.assertRaises(SkillError):
                S.parse_color(bad)


class Brand(NoBrandFile):
    def test_defaults_without_a_file(self):
        b = S.brand()
        self.assertEqual(b["color"], S.parse_color("#ffcc00"))
        self.assertEqual((b["stroke_width"], b["roundness"]), (8.0, 24.0))
        self.assertNotIn("success", b)

    def test_file_overrides(self):
        self.write({"colors": {"accent": "#00ff88", "text": "#111111"}, "strokeWidth": 12, "corner_radius": 40, "error": "#cc0000"})
        b = S.brand()
        self.assertEqual(b["color"], [0.0, 1.0, 0.5333])
        self.assertEqual(b["text"], S.parse_color("#111111"))
        self.assertEqual((b["stroke_width"], b["roundness"]), (12.0, 40.0))
        self.assertEqual(b["error"], S.parse_color("#cc0000"))

    def test_flat_keys_win_and_bad_values_fall_back(self):
        self.write({"accent": "magenta", "color": "#000000", "stroke_width": "wide", "roundness": -3})
        b = S.brand()
        self.assertEqual(b["color"], S.parse_color("magenta"))
        self.assertEqual((b["stroke_width"], b["roundness"]), (8.0, 24.0))

    def test_broken_files_are_ignored(self):
        for text in ("{not json", "[1, 2]", ""):
            self.write(text)
            self.assertEqual(S.brand()["color"], S.parse_color("#ffcc00"))

    def test_brand_reaches_every_stroked_and_filled_preset(self):
        self.write({"accent": "#00ff88", "stroke_width": 14, "roundness": 40})
        green = S.parse_color("#00ff88")
        for name in ("underline", "hand_underline", "circle", "arrow", "divider"):
            sp = build(name)
            for st in find(sp, "stroke"):
                self.assertEqual(st["color"], green, name)
        self.assertEqual(find(build("underline"), "stroke")[0]["width"], 14)
        self.assertEqual(find(build("circle"), "stroke")[0]["width"], 14)
        self.assertEqual(find(build("divider"), "stroke")[0]["width"], 7)          # a divider is half the brand stroke
        for name in ("box", "badge", "button", "speech_bubble", "stripes", "dots", "progress_bar"):
            self.assertEqual(find(build(name), "fill")[0]["color"], green, name)
        self.assertEqual(find(build("button"), "rect")[0]["roundness"], 40.5)       # a pill is half the height unless given
        self.assertEqual(find(build("speech_bubble"), "rect")[0]["roundness"], 40)

    def test_params_beat_the_brand(self):
        self.write({"accent": "#00ff88", "stroke_width": 14})
        st = find(build("underline", {"color": "red", "stroke_width": 3}), "stroke")[0]
        self.assertEqual((st["color"], st["width"]), (S.parse_color("red"), 3.0))
        self.assertEqual(find(build("box", {"roundness": 2}), "rect")[0]["roundness"], 2)
        self.assertEqual(find(build("button", {"roundness": 5}), "rect")[0]["roundness"], 5)

    def test_check_cross_strike_use_the_brand_semantic_colours(self):
        self.assertEqual(find(build("check"), "stroke")[0]["color"], S.SUCCESS)
        self.assertEqual(find(build("cross"), "stroke")[0]["color"], S.ERROR)
        self.assertEqual(find(build("strike"), "stroke")[0]["color"], S.ERROR)
        self.write({"success": "#112233", "error": "#445566", "accent": "#00ff88"})
        self.assertEqual(find(build("check"), "stroke")[0]["color"], S.parse_color("#112233"))
        self.assertEqual(find(build("strike"), "stroke")[0]["color"], S.parse_color("#445566"))
        self.assertEqual(find(build("strike", {"color": "blue"}), "stroke")[0]["color"], S.parse_color("blue"))


class Snapshots(NoBrandFile):
    def test_outlines(self):
        for name, want in EXPECTED.items():
            p = S.PRESETS[name]
            e = S.Env(S.brand(), COMP, dict(BOUNDS), dict(TGT)) if p.target is not False else S.Env(S.brand(), COMP)
            got = outline(p.fn(e, {"badge": {"text": "SALE"}, "speech_bubble": {"text": "Hi"}}.get(name, {})))
            self.assertEqual(got, want, name)

    def test_every_preset_is_json(self):
        for name, p in S.PRESETS.items():
            sp = p.fn(env(p.target is not False), {})
            self.assertEqual(json.loads(json.dumps(sp)), sp, name)
            self.assertEqual(sp["version"], 1)
            self.assertTrue(sp["contents"] and all(c["type"] == "group" for c in sp["contents"]), name)

    def test_order_inside_a_group_is_path_painter_modifier(self):
        order = {"path": 0, "rect": 0, "ellipse": 0, "star": 0, "merge": 1, "stroke": 2, "fill": 2, "trim": 3, "repeater": 3}
        for name, p in S.PRESETS.items():
            sp = p.fn(env(p.target is not False), {})
            for g in (n for n in walk(sp["contents"]) if n["type"] == "group"):
                ranks = [order[n["type"]] for n in g["contents"]]
                self.assertEqual(ranks, sorted(ranks), f"{name}/{g['name']}: {[n['type'] for n in g['contents']]}")


class Timing(NoBrandFile):
    def trim_keys(self, sp):
        return [t["end"]["keys"] for t in find(sp, "trim")]

    def test_underline_draws_on_from_the_target_start(self):
        k = self.trim_keys(build("underline"))[0]
        self.assertEqual([(x["t"], x["v"]) for x in k], [(1.0, 0), (1.6, 100)])
        self.assertTrue(all(x["interp"] == "bezier" and "ease" in x for x in k))

    def test_start_and_duration_params(self):
        k = self.trim_keys(build("underline", {"start": 4.5, "duration": 0.25}))[0]
        self.assertEqual([x["t"] for x in k], [4.5, 4.75])
        self.assertEqual(build("underline", {"start": 4.5})["layer"]["inPoint"], 4.5)

    def test_playhead_inside_the_target_starts_there(self):
        sp = S.PRESETS["underline"].fn(S.Env(S.brand(), dict(COMP, time=3.0), dict(BOUNDS), dict(TGT)), {})
        self.assertEqual(self.trim_keys(sp)[0][0]["t"], 3.0)
        sp = S.PRESETS["underline"].fn(S.Env(S.brand(), dict(COMP, time=9.0), dict(BOUNDS), dict(TGT)), {})
        self.assertEqual(self.trim_keys(sp)[0][0]["t"], 1.0, "a playhead outside the target starts at the target's in point")

    def test_arrow_head_follows_the_shaft(self):
        sp = build("arrow")
        shaft, head = [g for g in sp["contents"] if g["name"] == "Shaft"][0], [g for g in sp["contents"] if g["name"] == "Head"][0]
        s_end = find({"contents": [shaft]}, "trim")[0]["end"]["keys"]
        h_start = find({"contents": [head]}, "trim")[0]["end"]["keys"]
        self.assertLess(h_start[0]["t"], s_end[1]["t"] + 0.5)
        self.assertGreater(h_start[0]["t"], s_end[0]["t"])
        self.assertAlmostEqual(h_start[1]["t"], 1.6, places=3)

    def test_cross_second_stroke_is_delayed(self):
        sp = build("cross")
        a, b = [g["contents"][-1]["end"]["keys"][0]["t"] for g in sp["contents"]]
        self.assertGreater(b, a)

    def test_ease_arrays_are_one_element_for_trim_and_two_for_scale(self):
        k = self.trim_keys(build("underline"))[0][0]["ease"]
        self.assertEqual((len(k["in"]), len(k["out"])), (1, 1))
        self.assertEqual(set(k["out"][0]), {"speed", "influence"})
        sc = find(build("button"), "rect")  # the group's scale keys carry 2-element eases
        g = build("button")["contents"][0]["transform"]["scale"]["keys"][0]["ease"]
        self.assertEqual((len(g["in"]), len(g["out"])), (2, 2))
        self.assertTrue(sc)

    def test_easy_ease_sides_come_from_ae_easing(self):
        k = self.trim_keys(build("underline"))[0]
        self.assertEqual(k[0]["ease"]["out"][0]["influence"], 33.33)
        self.assertEqual(k[0]["ease"]["out"][0]["speed"], 0.0)
        k2 = self.trim_keys(build("underline", {"easing": "snappy"}))[0]
        self.assertEqual(k2[0]["ease"]["out"][0]["influence"], 20.0)
        self.assertEqual(k2[1]["ease"]["in"][0]["influence"], 100.0)

    def test_linear_and_hold_eases(self):
        k = self.trim_keys(build("underline", {"easing": "linear"}))[0]
        self.assertTrue(all(x["interp"] == "linear" and "ease" not in x for x in k))

    def test_without_ae_easing_the_keys_are_linear(self):
        with mock.patch.object(S, "E", None):
            k = self.trim_keys(build("underline"))[0]
        self.assertEqual([(x["t"], x["v"], x["interp"]) for x in k], [(1.0, 0, "linear"), (1.6, 100, "linear")])

    def test_animate_false_leaves_no_trim_and_no_keys(self):
        for name in ("underline", "circle", "arrow", "divider", "strike", "check", "cross", "hand_underline"):
            sp = build(name, {"animate": False})
            self.assertEqual(find(sp, "trim"), [], name)
        sp = build("badge", {"animate": False})
        self.assertEqual(sp["contents"][0]["transform"]["scale"], [100, 100])

    def test_divider_from_the_centre_keys_start_and_end(self):
        sp = build("divider", {"from_center": True}, bounds=False)
        t = find(sp, "trim")[0]
        self.assertEqual([x["v"] for x in t["start"]["keys"]], [50, 0])
        self.assertEqual([x["v"] for x in t["end"]["keys"]], [50, 100])

    def test_keys_helper_shapes(self):
        k = S.keys([(0, [0, 0]), (0.5, [110, 110]), (1, [100, 100])])["keys"]
        self.assertEqual(len(k), 3)
        self.assertEqual(k[0]["ease"]["in"], k[0]["ease"]["out"], "the first key has no incoming segment: both sides copy the outgoing one")
        self.assertEqual(len(k[1]["ease"]["in"]), 2)
        self.assertEqual(k[2]["ease"]["out"], k[2]["ease"]["in"])


class Geometry(NoBrandFile):
    def test_underline_sits_below_the_measured_bottom(self):
        sp = build("underline")
        p = find(sp, "path")[0]
        self.assertEqual(p["vertices"], [[760.0, 580.0], [1160.0, 580.0]])             # bottom 570 + gap (6 + 8/2)
        self.assertEqual(build("underline", {"gap": 20})["contents"][0]["contents"][0]["vertices"][0][1], 590.0)
        self.assertEqual(build("underline", {"padding": 10})["contents"][0]["contents"][0]["vertices"][0][0], 750.0)

    def test_underline_width_follows_the_bounds(self):
        wide = S.PRESETS["underline"].fn(S.Env(S.brand(), COMP, {"rect": {"left": 100, "top": 100, "width": 900, "height": 40}}, dict(TGT)), {})
        v = find(wide, "path")[0]["vertices"]
        self.assertEqual(v[1][0] - v[0][0], 900)

    def test_circle_holds_the_corners_of_the_rect(self):
        sp = build("circle", {"padding": 0})
        el = find(sp, "ellipse")[0]
        a, b = el["size"][0] / 2, el["size"][1] / 2
        for cx, cy in ((200, 40), (-200, 40), (200, -40), (-200, -40)):
            self.assertLessEqual((cx / a) ** 2 + (cy / b) ** 2, 1.0 + 1e-6)
        self.assertEqual(sp["contents"][0]["transform"]["position"], [960.0, 530.0])
        self.assertEqual(el["position"], [0.0, 0.0])

    def test_box_follows_the_target_by_expression(self):
        sp = build("box", {"padding": 20})
        r = find(sp, "rect")[0]
        self.assertEqual(r["size"]["v"], [440.0, 120.0])
        self.assertIn('thisComp.layer("Title")', r["size"]["expr"])
        self.assertIn("sourceRectAtTime(time, false)", r["size"]["expr"])
        self.assertIn("+ 40", r["size"]["expr"])
        self.assertIn("toComp", r["position"]["expr"])
        self.assertEqual(sp["layer"]["place"], "below")
        self.assertEqual(sp["layer"]["target"], 3)

    def test_box_escapes_awkward_layer_names(self):
        e = S.Env(S.brand(), COMP, dict(BOUNDS), {"index": 1, "name": 'He said "hi"\\', "inPoint": 0, "outPoint": 5})
        sp = S.PRESETS["box"].fn(e, {})
        expr = find(sp, "rect")[0]["size"]["expr"]
        self.assertIn(json.dumps('He said "hi"\\'), expr)

    def test_arrow_stops_short_of_the_target_edge(self):
        sp = build("arrow", {"gap": 30})
        shaft = [g for g in sp["contents"] if g["name"] == "Shaft"][0]
        v = find({"contents": [shaft]}, "path")[0]["vertices"]
        self.assertEqual(v[1], [730.0, 530.0])                                         # target left edge 760 minus the gap
        self.assertEqual(v[0][1], 530.0)

    def test_arrow_directions_and_explicit_positions(self):
        sp = build("arrow", {"from": "top right", "length": 100, "gap": 10})
        v = find({"contents": [g for g in sp["contents"] if g["name"] == "Shaft"]}, "path")[0]["vertices"]
        self.assertGreater(v[0][0], v[1][0])
        self.assertLess(v[0][1], v[1][1])
        sp = build("arrow", {"at": "100,200", "from": "300,200"}, bounds=False)
        v = find({"contents": [g for g in sp["contents"] if g["name"] == "Shaft"]}, "path")[0]["vertices"]
        self.assertEqual(v, [[300.0, 200.0], [100.0, 200.0]])
        head = find({"contents": [g for g in sp["contents"] if g["name"] == "Head"]}, "path")[0]["vertices"]
        self.assertEqual(head[1], [100.0, 200.0])
        self.assertAlmostEqual(head[0][1] - 200, 200 - head[2][1], places=3)

    def test_arrow_needs_a_target_or_a_position(self):
        with self.assertRaises(SkillError):
            S.PRESETS["arrow"].fn(S.Env(S.brand(), COMP), {})

    def test_rect_edge(self):
        rc = {"left": 0, "top": 0, "width": 200, "height": 100}
        self.assertEqual(S.rect_edge(rc, (1000, 50)), (200.0, 50.0))
        self.assertEqual(S.rect_edge(rc, (100, -900)), (100.0, 0.0))
        self.assertEqual(S.rect_edge(rc, (100, 50)), (100.0, 50.0))
        x, y = S.rect_edge(rc, (300, 200))
        self.assertAlmostEqual(x, 100 + 200 / 3)
        self.assertEqual(y, 100.0)                                          # the diagonal leaves through the bottom edge

    def test_point_forms(self):
        c = {"width": 1000, "height": 500}
        self.assertEqual(S.point("10,20", c), [10.0, 20.0])
        self.assertEqual(S.point("50%, 20%", c), [500.0, 100.0])
        self.assertEqual(S.point([3, 4], c), [3.0, 4.0])
        self.assertEqual(S.point({"x": 1, "y": 2}, c), [1.0, 2.0])
        self.assertEqual(S.point("top left", c), [200.0, 100.0])
        self.assertEqual(S.point("center", c), [500.0, 250.0])
        self.assertIsNone(S.point(None, c))
        with self.assertRaises(SkillError):
            S.point("somewhere", c)

    def test_progress_bar_spans_the_safe_area_and_fills_by_expression(self):
        sp = build("progress_bar", bounds=False)
        bar = [g for g in sp["contents"] if g["name"] == "Bar"][0]
        self.assertIn("time / thisComp.duration", bar["transform"]["scale"]["expr"])
        self.assertEqual(bar["transform"]["position"], [96.0, 1021.5])                  # 5 % side margins, 5 % bottom margin (YouTube)
        self.assertEqual(find({"contents": [bar]}, "rect")[0]["size"], [1728.0, 9.0])
        self.assertEqual((sp["layer"]["inPoint"], sp["layer"]["outPoint"]), (0, 12.0))
        self.assertIsNone(sp["layer"]["target"])

    def test_progress_bar_uses_the_platform_safe_zone(self):
        e = S.Env(S.brand(), dict(COMP, width=1080, height=1920))
        sp = S.PRESETS["progress_bar"].fn(e, {})                                         # a 1080x1920 comp is a vertical platform
        bar = sp["contents"][0]
        self.assertAlmostEqual(bar["transform"]["position"][1], 1920 * (1 - 0.22) - 7.5, delta=0.01)    # 1080x1920: the first vertical platform (shorts)
        sp2 = S.PRESETS["progress_bar"].fn(e, {"platform": "tiktok"})
        self.assertAlmostEqual(sp2["contents"][0]["transform"]["position"][1], 1920 * 0.75 - 7.5, delta=0.01)
        self.assertAlmostEqual(sp2["contents"][0]["transform"]["position"][0], 1080 * 0.06, delta=0.01)
        edge = S.PRESETS["progress_bar"].fn(e, {"edge": True})
        self.assertEqual(edge["contents"][0]["transform"]["position"], [0.0, 1920 - 7.5])
        top = S.PRESETS["progress_bar"].fn(e, {"position": "top"})
        self.assertLess(top["contents"][0]["transform"]["position"][1], 300)

    def test_progress_bar_without_a_track(self):
        self.assertEqual([g["name"] for g in build("progress_bar", {"track": False}, bounds=False)["contents"]], ["Bar"])

    def test_strike_crosses_the_middle_of_the_price(self):
        v = find(build("strike"), "path")[0]["vertices"]
        self.assertEqual([v[0][1], v[1][1]], [531.6, 531.6])
        self.assertEqual((v[0][0], v[1][0]), (754.0, 1166.0))

    def test_badge_corner_and_safe_zone(self):
        sp = build("badge", bounds=False)
        self.assertEqual(sp["contents"][0]["transform"]["position"], [1920 * 0.95 - 118.8, 1080 * 0.05 + 118.8])
        self.assertEqual(find(sp, "star")[0]["points"], 16)
        self.assertIsNone(sp["text"])
        sp = build("badge", {"text": "SALE", "position": "100,100", "points": 24})
        self.assertEqual(sp["text"]["string"], "SALE")
        self.assertEqual(sp["text"]["position"], [100.0, 100.0])
        self.assertEqual(find(sp, "star")[0]["points"], 24)

    def test_button_size_follows_the_label(self):
        short, long_ = build("button", {"text": "Go"}, bounds=False), build("button", {"text": "Subscribe to the channel now"}, bounds=False)
        self.assertLess(find(short, "rect")[0]["size"][0], find(long_, "rect")[0]["size"][0])
        self.assertEqual(find(short, "rect")[0]["size"][1], 81.0)
        self.assertEqual(short["text"]["string"], "Go")

    def test_bubble_tail_points_at_the_target_and_merges(self):
        sp = build("speech_bubble")
        types = [n["type"] for n in sp["contents"][0]["contents"]]
        self.assertEqual(types, ["rect", "path", "merge", "fill"])
        tri = find(sp, "path")[0]
        self.assertTrue(tri["closed"])
        tip = tri["vertices"][1]
        g = sp["contents"][0]["transform"]["position"]
        self.assertEqual(round(g[0] + tip[0]), 960)                                      # directly above the target's centre
        self.assertEqual(round(g[1] + tip[1]), 480)                                      # 10 px above its top

    def test_stripes_and_dots_cover_the_frame(self):
        sp = build("stripes", bounds=False)
        rep = find(sp, "repeater")[0]
        self.assertGreaterEqual(rep["copies"] * rep["position"][0], (1920 ** 2 + 1080 ** 2) ** 0.5)
        self.assertEqual(rep["offset"], -rep["copies"] / 2)
        dots = build("dots", bounds=False)
        cols, rows = [r["copies"] for r in find(dots, "repeater")]
        pos = dots["contents"][0]["transform"]["position"]
        self.assertAlmostEqual(pos[0] + (cols - 1) * 80, 1920 - pos[0], places=3)
        self.assertAlmostEqual(pos[1] + (rows - 1) * 80, 1080 - pos[1], places=3)
        self.assertEqual(dots["layer"]["place"], "bottom")

    def test_rotation_is_documented_as_ignored(self):
        self.assertIn("ROTATION and PARENTS ARE IGNORED", S.__doc__)
        h = Host(rotated=True)
        r = S.make(Context(call=h), "underline", "Title")
        self.assertTrue(any("ignores rotation" in w for w in r["warnings"]), r["warnings"])


class Running(NoBrandFile):
    def ctx(self, h=None, text=""):
        h = h or Host()
        return Context(call=h, text=text), h

    def test_underline_is_snapshot_bounds_build(self):
        ctx, h = self.ctx()
        r = run_tool("ae_shape", {"preset": "underline", "target": "Title"}, ctx)
        self.assertEqual(h.names(), ["aeSnapshot", "aeShapeBounds", "aeShapeBuild"])
        self.assertEqual(json.loads(h.calls[1][1]["specJson"]), {"layer": 3, "time": 1})            # playhead 0 is before the layer: its in point
        sp = h.builds()[0]
        self.assertEqual(sp["layer"]["target"], 3)
        self.assertTrue(r["verified"])
        self.assertEqual(r["preset"], "underline")

    def test_selection_is_the_default_target(self):
        ctx, h = self.ctx()
        run_tool("ae_shape", {"preset": "circle"}, ctx)
        self.assertEqual(h.builds()[0]["layer"]["target"], 3)

    def test_several_selected_layers_get_one_shape_each_and_one_undo_label(self):
        h = Host([L(1, "A", "TextLayer", True), L(2, "B", "TextLayer", True), L(3, "C", "TextLayer")])
        ctx = Context(call=h)
        core.HISTORY.items = []   # the history keeps the last 50 only; start empty so the count is exact whatever ran before
        before = len(core.HISTORY.items)
        r = run_tool("ae_shape", {"preset": "underline"}, ctx)
        # the first shape lands at index 1 (above A), which pushes B from 2 to 3: the second build must aim at B's NEW index
        self.assertEqual([b["layer"]["target"] for b in h.builds()], [1, 3])
        self.assertEqual(len(r["layers"]), 2)
        self.assertEqual(len(core.HISTORY.items), before + 1)
        self.assertEqual(core.HISTORY.items[-1].steps, 2)

    def test_no_target_and_no_selection_asks_which_layer(self):
        h = Host([L(1, "A", "TextLayer"), L(2, "B", "TextLayer")])
        with self.assertRaises(SkillError) as cm:
            run_tool("ae_shape", {"preset": "underline"}, Context(call=h))
        self.assertIn("which layer", str(cm.exception).lower())

    def test_presets_without_a_target_skip_the_bounds_call(self):
        ctx, h = self.ctx()
        run_tool("ae_shape", {"preset": "progress_bar"}, ctx)
        run_tool("ae_shape", {"preset": "stripes"}, ctx)
        self.assertNotIn("aeShapeBounds", h.names())
        self.assertEqual(h.names().count("aeShapeBuild"), 2)

    def test_arrow_at_a_position_ignores_the_selection(self):
        ctx, h = self.ctx()
        run_tool("ae_shape", {"preset": "arrow", "params": {"at": "50%,50%"}}, ctx)
        self.assertNotIn("aeShapeBounds", h.names())
        self.assertIsNone(h.builds()[0]["layer"]["target"])

    def test_badge_and_button_do_not_grab_the_selection(self):
        ctx, h = self.ctx()
        run_tool("ae_shape", {"preset": "badge"}, ctx)
        run_tool("ae_shape", {"preset": "button"}, ctx)
        self.assertNotIn("aeShapeBounds", h.names())

    def test_aliases_and_unknown_presets(self):
        for alias, want in (("hand drawn underline", "hand_underline"), ("Sale-Badge", "badge"), ("highlight", "box"), ("callout", "circle"),
                            ("strike through", "strike"), ("check mark", "check"), ("progress bar", "progress_bar"), ("tick", "check")):
            self.assertEqual(S.canonical(alias), want)
        with self.assertRaises(SkillError):
            S.canonical("octagon")

    def test_modify_thicker_thinner_color_out(self):
        h = Host([L(1, "Line", "ShapeLayer", True), L(2, "T", "TextLayer")])
        for preset, params, check in (("thicker", {}, lambda s: s["factor"] == 1.5), ("thinner", {}, lambda s: abs(s["factor"] - 0.6667) < 1e-3),
                                      ("thicker", {"width": 20}, lambda s: s["width"] == 20), ("color", {"color": "red"}, lambda s: s["color"] == S.parse_color("red")),
                                      ("animate_out", {"start": 4}, lambda s: s["start"] == 4 and s["duration"] == 0.4)):
            h.calls.clear()
            r = run_tool("ae_shape", {"preset": preset, "params": params}, Context(call=h))
            sp = json.loads(next(a for f, a in h.calls if f == "aeShapeModify")["specJson"])
            self.assertEqual(sp["layers"], [1])
            self.assertTrue(check(sp), (preset, sp))
            self.assertEqual(r["layers"], [1])

    def test_modify_refuses_non_shape_layers(self):
        h = Host([L(1, "T", "TextLayer", True)])
        with self.assertRaises(SkillError):
            run_tool("ae_shape", {"preset": "color", "params": {"color": "red"}}, Context(call=h))
        with self.assertRaises(SkillError):
            run_tool("ae_shape", {"preset": "color"}, Context(call=Host([L(1, "S", "ShapeLayer", True)])))

    def test_probe_goes_to_the_host(self):
        ctx, h = self.ctx()
        r = run_tool("ae_shape", {"preset": "probe"}, ctx)
        self.assertEqual(h.names(), ["aeShapeProbe"])
        self.assertTrue(r["items"]["rect"]["ok"])

    def test_the_tool_is_registered_and_findable(self):
        self.assertIn("ae_shape", core.TOOLS)
        names = [t["name"] if isinstance(t, dict) else t.name for t in core.find_tools("draw an arrow pointing at the logo", 5)]
        self.assertIn("ae_shape", names)


FIRST_GROUP = {"underline": "Underline", "hand_underline": "Hand Underline", "circle": "Circle", "arrow": "Head", "box": "Highlight",
               "progress_bar": "Bar", "divider": "Line", "button": "Button", "strike": "Strike", "check": "Check", "badge": "Badge",
               "cross": "Stroke 1"}


class Phrases(NoBrandFile):
    def test_every_example_routes_to_a_shape_command(self):
        own = [c for c in core.COMMANDS if c.module == "ae.shapes"]
        self.assertGreaterEqual(len(own), 12)
        for c in own:
            for ex in c.examples:
                m = match(ex)
                self.assertTrue(m, ex)
                if ex == "make it red":
                    continue
                self.assertEqual(m[0].name, c.name, ex)

    def test_each_phrase_draws_the_right_preset(self):
        for phrase, preset in (("underline this", "underline"), ("draw an underline under the title", "underline"),
                               ("add a hand drawn underline under the title", "hand_underline"), ("circle this", "circle"),
                               ("circle callout on the logo", "circle"), ("isko circle karo", "circle"),
                               ("add an arrow pointing at the logo", "arrow"), ("box behind the text", "box"), ("highlight box", "box"),
                               ("add a progress bar", "progress_bar"), ("draw on line", "divider"), ("add a button", "button"),
                               ("strike through the old price", "strike"), ("add a check mark", "check"), ("add a starburst", "badge"),
                               ("add a cross mark", "cross")):
            h = Host()
            m = match(phrase)
            self.assertTrue(m, phrase)
            out = run_command(m[0], m[1], Context(call=h, text=phrase))
            self.assertTrue(h.builds(), phrase)
            self.assertIn("Added", out, phrase)
            self.assertEqual(h.builds()[0]["contents"][0]["name"], FIRST_GROUP[preset], phrase)
            self.assertEqual(len(h.builds()), 1, phrase)

    def test_named_targets_resolve_through_ae_resolve(self):
        h = Host()
        m = match("draw an underline under the title")
        run_command(m[0], m[1], Context(call=h))
        self.assertEqual(h.builds()[0]["layer"]["target"], 3)
        h = Host()
        m = match("circle callout on the logo")
        run_command(m[0], m[1], Context(call=h))
        self.assertEqual(h.builds()[0]["layer"]["target"], 1)

    def test_button_label_from_the_phrase(self):
        h = Host()
        m = match("add a subscribe button")
        run_command(m[0], m[1], Context(call=h))
        self.assertEqual(h.builds()[0]["text"]["string"], "Subscribe")

    def test_thicker_and_recolor_on_a_shape_layer(self):
        h = Host([L(1, "Line", "ShapeLayer", True)])
        out = run_command(*match("make the line thicker"), Context(call=h))
        self.assertIn("thicker", out)
        out = run_command(*match("make it red"), Context(call=h, text="make it red"))
        self.assertIn("red", out)
        out = run_command(*match("animate it out"), Context(call=h, text="animate it out"))
        self.assertIn("out", out)
        self.assertEqual([f for f in h.names() if f == "aeShapeModify"], ["aeShapeModify"] * 3)

    def test_recolor_and_animate_out_defer_when_no_shape_is_selected(self):
        h = Host([L(1, "Title", "TextLayer", True)])
        seen = []
        fake = core.Command("other_red", [r"make it red"], lambda ctx, **k: seen.append("other") or "text made red", [], "ae.other")
        with mock.patch.object(core, "COMMANDS", [fake] + list(core.COMMANDS)):
            out = run_command(*match("make it red"), Context(call=h, text="make it red"))
        self.assertEqual(seen, ["other"])
        self.assertEqual(out, "text made red")
        self.assertNotIn("aeShapeModify", h.names())

    def test_nothing_to_defer_to_says_so(self):
        h = Host([L(1, "Title", "TextLayer", True)])
        with mock.patch.object(core, "COMMANDS", [c for c in core.COMMANDS if c.module == "ae.shapes"]):
            with self.assertRaises(SkillError) as cm:
                run_command(*match("animate it out"), Context(call=h, text="animate it out"))
        self.assertIn("shape layer", str(cm.exception))

    def test_phrases_do_not_steal_plain_edits(self):
        for phrase in ("underline", "make the text bigger", "add a sale badge 30 percent off"):
            m = match(phrase)
            if m:
                self.assertNotEqual(m[0].name, "ae_shape_box", phrase)


@unittest.skipUnless(shutil.which("node"), "node not installed")
class HostThroughNode(NoBrandFile):
    def test_host_builds_every_preset_tree_in_the_fake_app(self):
        specs = {}
        for name, p in S.PRESETS.items():
            params = {"badge": {"text": "SALE"}, "speech_bubble": {"text": "Hi"}, "button": {"text": "Go"}}.get(name, {})
            specs[name] = p.fn(env(p.target is not False), params)
            specs[name + " (still)"] = p.fn(env(p.target is not False), dict(params, animate=False))
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(specs, f)
        self.addCleanup(os.unlink, f.name)
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_shapes.cjs"), f.name], capture_output=True, text=True, timeout=180)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        self.assertIn("python preset underline builds", r.stdout)
        self.assertIn("python preset stripes (still) builds", r.stdout)

    def test_host_alone(self):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_shapes.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])


if __name__ == "__main__":
    unittest.main()
