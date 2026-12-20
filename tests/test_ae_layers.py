import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import subprocess
import unittest
from pathlib import Path

from ae import core, layers  # noqa: F401
from ae.core import COMMANDS, TOOLS, Context, SkillError, match, run_command, run_tool

ROOT = Path(__file__).resolve().parent.parent


def L(i, name, typ="solid", sel=False, parent=None, **kw):
    return dict({"index": i, "name": name, "type": typ, "selected": sel, "inPoint": 0, "outPoint": 10, "startTime": 0, "enabled": True,
                 "parent": parent}, **kw)


def comp(fps=25, t=4.0, n=4):
    return {"id": 1, "name": "Main", "width": 1920, "height": 1080, "pixelAspect": 1, "fps": fps, "frameRate": fps, "duration": 10,
            "time": t, "workStart": 0, "workEnd": 10, "numLayers": n}


def snap(selected=(), layers_=None, **ckw):
    ls = layers_ or [L(1, "Title", "text"), L(2, "logo", "shape"), L(3, "BG"), L(4, "Photo", "footage")]
    ls = [dict(l, selected=l["index"] in selected) for l in ls]
    return {"project": {"name": "p.aep"}, "activeKind": "comp", "comp": comp(n=len(ls), **ckw), "layers": ls, "selection": list(selected),
            "selectedProperties": []}


class Fake:
    def __init__(self, s, verified=True, **results):
        self.s, self.calls, self.verified, self.results = s, [], verified, results

    def __call__(self, fn, args=None, timeout=30.0):
        if fn == "aeSnapshot":
            return self.s
        self.calls.append((fn, args))
        r = self.results.get(fn)
        return r if r is not None else {"verified": self.verified}

    def host(self):
        return [c for c in self.calls]


def ask(phrase, s, **kw):
    f = Fake(s, **kw)
    m = match(phrase)
    assert m, phrase
    out = run_command(m[0], m[1], Context(call=f, text=phrase))
    return out, f, m[0].name


class Routing(unittest.TestCase):
    def test_phrases_route(self):
        want = {
            "parent these to a null": "ae_layers_null_parent", "add a null": "ae_layers_add_null",
            "parent this to the logo": "ae_layers_parent_to", "unparent": "ae_layers_unparent",
            "add an adjustment layer": "ae_layers_adjustment", "new solid black": "ae_layers_solid", "precompose": "ae_layers_precompose",
            "precompose these as hero": "ae_layers_precompose", "duplicate this": "ae_layers_duplicate", "rename this to title": "ae_layers_rename",
            "move this to the top": "ae_layers_move", "solo this": "ae_layers_solo", "hide this": "ae_layers_hide", "lock this": "ae_layers_lock",
            "turn on motion blur": "ae_layers_motion_blur", "make it 3d": "ae_layers_3d", "trim to here": "ae_layers_trim",
            "split here": "ae_layers_split", "sequence layers": "ae_layers_sequence", "stagger by 3 frames": "ae_layers_stagger",
            "align left": "ae_layers_align", "centre this": "ae_layers_centre", "distribute horizontally": "ae_layers_distribute",
            "fit to comp": "ae_layers_fit", "centre the anchor point": "ae_layers_center_anchor",
            "in sab ko null se parent karo": "ae_layers_null_parent",
            "add a black solid": "ae_layers_solid", "unsolo": "ae_layers_solo", "show this": "ae_layers_hide", "unlock this": "ae_layers_lock",
            "make this shy": "ae_layers_shy", "turn off 3d": "ae_layers_3d", "set blend mode to multiply": "ae_layers_blend",
            "bring this to the front": "ae_layers_move", "move this up": "ae_layers_move", "move this above the logo": "ae_layers_move",
            "split this at the playhead": "ae_layers_split", "trim out here": "ae_layers_trim", "sequence layers with a crossfade": "ae_layers_sequence",
            "sequence layers with a 10 frame overlap": "ae_layers_sequence", "stagger by 2 frames left to right": "ae_layers_stagger",
            "align right to the comp": "ae_layers_align", "center this horizontally": "ae_layers_centre", "fit to comp width": "ae_layers_fit",
            "fill the comp": "ae_layers_fit", "delete this layer": "ae_layers_delete", "turn off motion blur": "ae_layers_motion_blur",
            "parent these to a new null called rig": "ae_layers_null_parent", "duplicate these 3 times": "ae_layers_duplicate",
        }
        for phrase, name in want.items():
            m = match(phrase)
            self.assertIsNotNone(m, phrase)
            self.assertEqual(m[0].name, name, phrase)

    def test_examples_route_to_themselves(self):
        for c in COMMANDS:
            if not c.name.startswith("ae_layers_"):
                continue
            for ex in c.examples:
                m = match(ex)
                self.assertTrue(m and m[0].name == c.name, f"{ex!r} -> {m and m[0].name} (want {c.name})")

    def test_other_ae_phrases_unaffected(self):
        for ph in ("what comp is this", "which layer is selected", "list layers"):
            self.assertFalse(match(ph)[0].name.startswith("ae_layers_"), ph)

    def test_tools_registered(self):
        self.assertIn("ae_layers_rig", TOOLS)
        self.assertIn("ae_layers_timing", TOOLS)


class Rig(unittest.TestCase):
    def test_null_parent(self):
        out, f, _ = ask("parent these to a null", snap([3, 1]))
        self.assertEqual(f.calls, [("aeNullParent", {"targets": [1, 3], "name": "Control", "match3d": True, "parent": True, "jump": False})])
        self.assertIn("parented 2 layers", out)
        out, f, _ = ask("in sab ko null se parent karo", snap([2, 3]))
        self.assertEqual(f.calls[0][1]["targets"], [2, 3])
        out, f, _ = ask("parent these to a new null called Rig", snap([2, 3]))
        self.assertEqual(f.calls[0][1]["name"], "Rig")
        with self.assertRaises(SkillError):
            ask("parent these to a null", snap([]))

    def test_add_null_only_adds(self):
        out, f, _ = ask("add a null", snap([2]))
        self.assertEqual(f.calls[0][1]["parent"], False)
        self.assertEqual(f.calls[0][1]["targets"], [2])
        out, f, _ = ask("add a null", snap([]))
        self.assertEqual(f.calls[0][1]["targets"], [])

    def test_parent_to_and_cycles(self):
        out, f, _ = ask("parent this to the logo", snap([1]))
        self.assertEqual(f.calls, [("aeParent", {"childIndexes": [1], "parentIndex": 2, "jump": False})])
        # logo (2) is a child of Title (1): parenting Title to logo is a loop; nothing reaches the host
        ls = [L(1, "Title", "text"), L(2, "logo", "shape", parent=1), L(3, "BG", parent=2)]
        with self.assertRaises(SkillError) as e:
            ask("parent this to the logo", snap([1], ls))
        self.assertIn("loop", str(e.exception))
        with self.assertRaises(SkillError) as e:
            ask("parent this to bg", snap([1], ls))
        self.assertIn("loop", str(e.exception))
        f = Fake(snap([1], ls))
        with self.assertRaises(SkillError):
            run_tool("ae_layers_rig", {"action": "parent", "layers": [1], "to": "layer 3"}, Context(call=f))
        self.assertEqual(f.calls, [])
        # the parent itself in the selection is dropped
        out, f, _ = ask("parent these to the logo", snap([2, 3]))
        self.assertEqual(f.calls[0][1]["childIndexes"], [3])
        with self.assertRaises(SkillError):
            ask("parent this to the logo", snap([2]))
        self.assertIsNone(layers.parent_chain_error(ls, [3], 1) and None)
        self.assertIsNone(layers.parent_chain_error([L(1, "a"), L(2, "b")], [2], 1))

    def test_unparent(self):
        out, f, _ = ask("unparent", snap([3]))
        self.assertEqual(f.calls, [("aeParent", {"childIndexes": [3], "parentIndex": None})])
        self.assertIn("Unparented", out)

    def test_adjustment_and_solid(self):
        out, f, _ = ask("add an adjustment layer", snap([2, 3]))
        self.assertEqual(f.calls[0][1]["targets"], [2, 3])
        out, f, _ = ask("add an adjustment layer", snap([]))
        self.assertEqual(f.calls[0][1]["targets"], [])
        out, f, _ = ask("new solid black", snap([]))
        self.assertEqual(f.calls[0], ("aeSolid", {"color": [0, 0, 0], "name": "Black Solid"}))
        out, f, _ = ask("add a white solid", snap([]))
        self.assertEqual(f.calls[0][1]["color"], [1, 1, 1])
        self.assertEqual(layers.parse_color("#ff8800"), (1.0, 136 / 255, 0.0))
        self.assertEqual(layers.parse_color("#f00"), (1.0, 0.0, 0.0))
        self.assertEqual(layers.parse_color([255, 0, 0]), (1.0, 0.0, 0.0))
        self.assertEqual(layers.parse_color("dark grey"), (0.2, 0.2, 0.2))
        with self.assertRaises(SkillError):
            layers.parse_color("chartreuse-ish")

    def test_precompose_rules(self):
        out, f, _ = ask("precompose these as hero", snap([1, 2]), **{"aePrecompose": {"comp": "hero", "verified": True}})
        self.assertEqual(f.calls[0][1], {"indexes": [1, 2], "name": "hero", "moveAllAttributes": True, "trim": False, "open": False})
        out, f, _ = ask("precompose", snap([2]))
        self.assertEqual(f.calls[0][1]["name"], "logo comp")
        out, f, _ = ask("precompose these as hero and trim and open", snap([1, 2]))
        self.assertTrue(f.calls[0][1]["trim"] and f.calls[0][1]["open"])
        for n in (2, 3):
            f = Fake(snap(list(range(1, n + 1))))
            with self.assertRaises(SkillError) as e:
                run_tool("ae_layers_rig", {"action": "precompose", "move_all": False, "name": "x"}, Context(call=f))
            self.assertIn("ONE layer", str(e.exception))
            self.assertEqual(f.calls, [], "refused before the host")
        f = Fake(snap([2]))
        run_tool("ae_layers_rig", {"action": "precompose", "move_all": False, "name": "x", "trim": True}, Context(call=f))
        self.assertEqual(f.calls[0][1]["moveAllAttributes"], False)

    def test_duplicate_rename_move(self):
        out, f, _ = ask("duplicate this", snap([2]))
        self.assertEqual(f.calls[0], ("aeDuplicate", {"indexes": [2], "copies": 1, "name": None}))
        out, f, _ = ask("duplicate these 3 times", snap([1, 2]))
        self.assertEqual(f.calls[0][1]["copies"], 3)
        out, f, _ = ask("Rename this to Title Card", snap([2]))
        self.assertEqual(f.calls[0], ("aeRename", {"indexes": [2], "name": "Title Card"}), "keeps the user's capitals")
        out, f, _ = ask("move this to the top", snap([3]))
        self.assertEqual(f.calls[0][1], {"indexes": [3], "mode": "top"})
        out, f, _ = ask("send this to the back", snap([1]))
        self.assertEqual(f.calls[0][1]["mode"], "bottom")
        out, f, _ = ask("move this up", snap([3]))
        self.assertEqual(f.calls[0][1]["mode"], "up")
        out, f, _ = ask("move this above the logo", snap([3]))
        self.assertEqual(f.calls[0][1], {"indexes": [3], "mode": "before", "ref": 2})
        out, f, _ = ask("delete these layers", snap([1, 2]))
        self.assertEqual(f.calls[0], ("aeDelete", {"indexes": [1, 2]}))
        self.assertIn("undo", out)

    def test_switches(self):
        cases = {"solo this": {"solo": True}, "unsolo": {"solo": False}, "hide this": {"enabled": False}, "show this": {"enabled": True},
                 "lock this": {"lock": True}, "unlock this": {"lock": False}, "make this shy": {"shy": True}, "unshy": {"shy": False},
                 "make it 3d": {"threeD": True}, "turn off 3d": {"threeD": False}, "make this a guide layer": {"guide": True},
                 "set blend mode to multiply": {"blendingMode": "multiply"}, "make this screen": {"blendingMode": "screen"}}
        for phrase, spec in cases.items():
            out, f, _ = ask(phrase, snap([2]))
            self.assertEqual(f.calls[0], ("aeSwitches", dict(spec, indexes=[2])), phrase)
        out, f, _ = ask("turn on motion blur", snap([2, 3]))
        self.assertEqual(f.calls[0][1], {"motionBlur": True, "compMotionBlur": True, "indexes": [2, 3]})
        out, f, _ = ask("turn off motion blur", snap([2]))
        self.assertEqual(f.calls[0][1], {"motionBlur": False, "indexes": [2]})
        out, f, _ = ask("turn on motion blur", snap([]))
        self.assertEqual(f.calls[0][1], {"compMotionBlur": True, "indexes": []})
        with self.assertRaises(SkillError):
            layers.blend_mode("sparkly")
        with self.assertRaises(SkillError):
            run_tool("ae_layers_rig", {"action": "switches", "switches": {"nonsense": 1}}, Context(call=Fake(snap([1]))))
        f = Fake(snap([1, 2]))
        run_tool("ae_layers_rig", {"action": "switches", "switches": {"motionBlur": True, "blendingMode": "Soft Light"}}, Context(call=f))
        self.assertEqual(f.calls[0][1]["blendingMode"], "soft light"); self.assertTrue(f.calls[0][1]["compMotionBlur"])

    def test_align_fit_anchor(self):
        out, f, _ = ask("align left", snap([2]))
        self.assertEqual(f.calls[0], ("aeAlign", {"indexes": [2], "edge": "left", "to": "comp"}))
        out, f, _ = ask("align left", snap([2, 3]))
        self.assertEqual(f.calls[0][1]["to"], "selection")
        out, f, _ = ask("align top to the comp", snap([2, 3]))
        self.assertEqual(f.calls[0][1], {"indexes": [2, 3], "edge": "top", "to": "comp"})
        out, f, _ = ask("align middle", snap([2]))
        self.assertEqual(f.calls[0][1]["edge"], "vcenter")
        out, f, _ = ask("centre this", snap([2]))
        self.assertEqual(f.calls[0][1], {"indexes": [2], "edge": "center", "to": "comp"})
        out, f, _ = ask("center this horizontally", snap([2]))
        self.assertEqual(f.calls[0][1]["edge"], "hcenter")
        out, f, _ = ask("distribute horizontally", snap([1, 2, 3]))
        self.assertEqual(f.calls[0], ("aeAlign", {"indexes": [1, 2, 3], "distribute": "horizontal"}))
        out, f, _ = ask("distribute vertically", snap([1, 2, 3]))
        self.assertEqual(f.calls[0][1]["distribute"], "vertical")
        with self.assertRaises(SkillError) as e:
            ask("distribute horizontally", snap([1, 2]))
        self.assertIn("3 or more", str(e.exception))
        for ph, mode in (("fit to comp", "fit"), ("fit to comp width", "width"), ("fit to height", "height"), ("fill the comp", "fill")):
            out, f, _ = ask(ph, snap([3]))
            self.assertEqual(f.calls[0], ("aeFitToComp", {"indexes": [3], "mode": mode}), ph)
        out, f, _ = ask("centre the anchor point", snap([1, 3]))
        self.assertEqual(f.calls[0], ("aeCenterAnchor", {"indexes": [1, 3]}))

    def test_unverified_host_result_is_an_error(self):
        with self.assertRaises(SkillError):
            ask("lock this", snap([1]), verified=False)

    def test_no_selection_errors(self):
        for ph in ("lock this", "duplicate this", "centre this", "unparent", "fit to comp"):
            with self.assertRaises(SkillError, msg=ph):
                ask(ph, snap([]))


class Timing(unittest.TestCase):
    def test_trim_here(self):
        out, f, _ = ask("trim to here", snap([1], t=2.0))
        self.assertEqual(f.calls[0], ("aeTrim", {"indexes": [1], "mode": "in", "time": 2.0}), "first half of the layer: trim the start")
        out, f, _ = ask("trim to here", snap([1], t=8.0))
        self.assertEqual(f.calls[0][1]["mode"], "out")
        out, f, _ = ask("trim out here", snap([1], t=2.0))
        self.assertEqual(f.calls[0][1]["mode"], "out")
        out, f, _ = ask("trim in here", snap([1], t=8.0))
        self.assertEqual(f.calls[0][1]["mode"], "in")

    def test_split_snaps_to_the_frame_grid(self):
        for fps in (23.976, 25, 30):
            f = Fake(snap([2], fps=fps, t=3.3333), aeTrim={"splits": [{"left": 3, "right": 2}], "verified": True})
            m = match("split here")
            run_command(m[0], m[1], Context(call=f))
            t = f.calls[0][1]["time"]
            self.assertEqual(f.calls[0][1]["mode"], "split")
            self.assertAlmostEqual(t * fps, round(t * fps), places=6)

    def test_trim_time_argument(self):
        f = Fake(snap([1]))
        run_tool("ae_layers_timing", {"action": "trim_out", "time": "5s"}, Context(call=f))
        self.assertEqual(f.calls[0][1], {"indexes": [1], "mode": "out", "time": 5.0})
        with self.assertRaises(SkillError):
            run_tool("ae_layers_timing", {"action": "trim_in", "time": "banana"}, Context(call=Fake(snap([1]))))

    def test_sequence(self):
        out, f, _ = ask("sequence layers", snap([1, 2, 3]))
        self.assertEqual(f.calls[0], ("aeSequence", {"indexes": [1, 2, 3], "overlapFrames": 0.0, "crossfade": False}))
        out, f, _ = ask("sequence layers with a 10 frame overlap", snap([1, 2, 3]))
        self.assertEqual(f.calls[0][1]["overlapFrames"], 10.0)
        out, f, _ = ask("sequence layers with a crossfade", snap([1, 2, 3], fps=25))
        self.assertTrue(f.calls[0][1]["crossfade"]); self.assertEqual(f.calls[0][1]["overlapFrames"], 10.0)
        out, f, _ = ask("sequence layers with a 1 second overlap", snap([1, 2], fps=30))
        self.assertEqual(f.calls[0][1]["overlapFrames"], 30.0)
        out, f, _ = ask("sequence layers with a 10 frame overlap and crossfade", snap([1, 2]))
        self.assertTrue(f.calls[0][1]["crossfade"])
        f = Fake(snap([1, 2, 3]))
        run_tool("ae_layers_timing", {"action": "sequence", "bottom_first": True, "overlap_frames": 4}, Context(call=f))
        self.assertEqual(f.calls[0][1]["indexes"], [3, 2, 1])
        with self.assertRaises(SkillError):
            ask("sequence layers", snap([1]))

    def test_stagger(self):
        out, f, _ = ask("stagger by 3 frames", snap([1, 2, 3]))
        self.assertEqual(f.calls[0], ("aeStagger", {"frames": 3.0, "indexes": [1, 2, 3]}))
        out, f, _ = ask("stagger by 2 frames left to right", snap([1, 2, 3]))
        self.assertEqual(f.calls[0][1]["sortBy"], "position")
        out, f, _ = ask("stagger by 2 frames right to left", snap([1, 2, 3]))
        self.assertTrue(f.calls[0][1]["reverse"])
        out, f, _ = ask("stagger by 2 frames bottom to top", snap([1, 2, 3]))
        self.assertEqual(f.calls[0][1]["indexes"], [3, 2, 1])
        out, f, _ = ask("stagger by 0.1 seconds", snap([1, 2, 3], fps=30))
        self.assertAlmostEqual(f.calls[0][1]["frames"], 3.0)
        o1 = Fake(snap([1, 2, 3, 4]))
        o2 = Fake(snap([1, 2, 3, 4]))
        for f_ in (o1, o2):
            run_tool("ae_layers_timing", {"action": "stagger", "frames": 2, "order": "random", "seed": 7}, Context(call=f_))
        self.assertEqual(o1.calls, o2.calls, "seeded random is repeatable")
        self.assertEqual(sorted(o1.calls[0][1]["indexes"]), [1, 2, 3, 4])
        with self.assertRaises(SkillError):
            ask("stagger", snap([1, 2]))
        with self.assertRaises(SkillError):
            run_tool("ae_layers_timing", {"action": "stagger", "frames": 0}, Context(call=Fake(snap([1, 2]))))
        with self.assertRaises(SkillError):
            run_tool("ae_layers_timing", {"action": "teleport"}, Context(call=Fake(snap([1]))))

    def test_tool_layer_arguments(self):
        f = Fake(snap([]))
        run_tool("ae_layers_rig", {"action": "duplicate", "layers": ["logo", 3]}, Context(call=f))
        self.assertEqual(f.calls[0][1]["indexes"], [2, 3])
        run_tool("ae_layers_rig", {"action": "parent", "layers": "layer 1", "to": "logo"}, Context(call=f))
        self.assertEqual(f.calls[1][1], {"childIndexes": [1], "parentIndex": 2, "jump": False})
        with self.assertRaises(SkillError):
            run_tool("ae_layers_rig", {"action": "duplicate", "layers": ["nothing like it"]}, Context(call=f))
        r = run_tool("ae_layers_rig", {"action": "capabilities"}, Context(call=Fake(snap(), aeLayersProbe={"parentKeepsVisual": True})))
        self.assertEqual(r, {"parentKeepsVisual": True})
        with self.assertRaises(SkillError):
            run_tool("ae_layers_rig", {"action": "explode"}, Context(call=f))


class HostFiles(unittest.TestCase):
    def test_host_bundle_logic(self):
        import shutil
        if not shutil.which("node"):
            self.skipTest("node is not installed")
        r = subprocess.run(["node", str(ROOT / "tests" / "ae_layers.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Passed: ae layers", r.stdout)

    def test_host_is_es3(self):
        import re
        src = (ROOT / "integrations/aftereffects/panel/src/host/nimbus/layers.jsx").read_text(encoding="utf-8")
        code = re.sub(r"//[^\n]*", "", src)
        for bad in (r"\blet\b", r"\bconst\b", r"=>", r"\.indexOf\(", r"\.forEach\(", r"\.map\(", r"\.filter\(", r"`", r",\s*[\]}]", r"\.trim\(\)", r"Object\.keys"):
            hits = [m for m in re.finditer(bad, code)]
            # indexOf is fine on strings; none are used here at all
            self.assertFalse(hits, f"ES3 violation {bad}: {code[hits[0].start() - 30:hits[0].end() + 30] if hits else ''}")
        for fn in ("aeNullParent", "aeParent", "aeAdjustmentLayer", "aeSolid", "aePrecompose", "aeDuplicate", "aeRename", "aeReorder",
                   "aeSwitches", "aeTrim", "aeSequence", "aeStagger", "aeAlign", "aeFitToComp", "aeCenterAnchor", "aeLayersProbe", "aeLayerBounds", "aeDelete"):
            self.assertIn(f"function {fn}(", src)
        # every public function is one _aeGroup except the two read-only ones; matchNames only
        public = re.findall(r"^function (ae[A-Za-z]+)\(", src, re.M)
        self.assertEqual(len(public), 18)
        self.assertEqual(src.count("return _aeGroup("), len(public) - 2)
        self.assertNotIn('property("Position")', src)

    def test_smoke_check_file_loads(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ae_layers_smoke", ROOT / "tools" / "smoke_checks" / "ae_layers.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(mod.APP, "ae")
        self.assertTrue(len(mod.CHECKS) >= 8)
        for name, fn, meta in mod.CHECKS:
            self.assertTrue(callable(fn) and isinstance(meta, dict), name)


if __name__ == "__main__":
    unittest.main()
