"""[A15] ae/quick.py: phrases -> one host call with the right spec. No After Effects needed (recorded-response fake)."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import os
import shutil
import subprocess
import time
import unittest

from ae import core, quick
from ae.core import HISTORY, Context, SkillError, match, run_command

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Fake:
    """call(fn, args, timeout=): records, answers from `answers` (dict fn -> dict or callable(spec) -> dict)."""

    def __init__(self, **answers):
        self.calls, self.answers = [], answers

    def __call__(self, fn, args=None, timeout=30.0):
        spec = json.loads(args["specJson"]) if args and "specJson" in args else args
        self.calls.append((fn, spec))
        a = self.answers.get(fn, {})
        if isinstance(a, Exception):
            raise a
        return a(spec) if callable(a) else dict(a)

    def specs(self, fn=None):
        return [s for f, s in self.calls if fn is None or f == fn]


def run(phrase, **answers):
    f = Fake(**answers)
    m = match(phrase)
    assert m, phrase
    ctx = Context(call=f)
    out = run_command(m[0], m[1], ctx)
    return out, f, ctx


T = {"time": 2.0, "frame": 50, "verified": True}
X = {"layers": [{"index": 1, "name": "Logo"}], "changed": [], "skipped": [], "verified": True}


class Time(unittest.TestCase):
    def test_absolute(self):
        out, f, _ = run("go to 2 seconds", aeQuickTime=T)
        self.assertEqual(f.calls, [("aeQuickTime", {"mode": "set", "seconds": 2.0})])
        self.assertIn("2 s", out)
        _, f, _ = run("jump to 500 ms", aeQuickTime=T)
        self.assertEqual(f.specs(), [{"mode": "set", "seconds": 0.5}])
        _, f, _ = run("go to 1:30", aeQuickTime=T)
        self.assertEqual(f.specs(), [{"mode": "set", "seconds": 90}])
        _, f, _ = run("go to 1.5s", aeQuickTime=T)
        self.assertEqual(f.specs(), [{"mode": "set", "seconds": 1.5}])

    def test_frames(self):
        for p, fr in [("go to frame 48", 48), ("go to 48 frames", 48), ("frame 12", 12)]:
            _, f, _ = run(p, aeQuickTime=T)
            self.assertEqual(f.specs(), [{"mode": "frame", "frame": fr}], p)

    def test_timecode_with_frames_asks_for_fps(self):
        snap = {"comp": {"fps": 25, "id": 1}, "layers": []}
        _, f, _ = run("go to 0:00:01:10", aeQuickTime=T, aeSnapshot=snap)
        self.assertAlmostEqual(f.specs("aeQuickTime")[0]["seconds"], 1.4)

    def test_edges_and_layer_points(self):
        for p, spec in [("go to the start", {"mode": "start"}), ("jump to the beginning", {"mode": "start"}), ("go to the end", {"mode": "end"}),
                        ("go to the work area end", {"mode": "workEnd"}), ("go to the in point of this layer", {"mode": "layerIn"}),
                        ("jump to the out point", {"mode": "layerOut"}), ("go to the in point of layer 3", {"mode": "layerIn", "layer": 3}),
                        ("go to the start of this layer", {"mode": "layerIn"}), ("next keyframe", {"mode": "nextKey"}),
                        ("previous keyframe", {"mode": "prevKey"}), ("go to the next marker", {"mode": "nextMarker"}),
                        ("prev marker", {"mode": "prevMarker"})]:
            _, f, _ = run(p, aeQuickTime=T)
            self.assertEqual(f.specs(), [spec], p)

    def test_steps(self):
        for p, spec in [("forward 10 frames", {"mode": "delta", "seconds": 0.0, "frames": 10.0}),
                        ("back 1 second", {"mode": "delta", "seconds": -1.0, "frames": -0.0}),
                        ("go back 2 seconds", {"mode": "delta", "seconds": -2.0, "frames": -0.0}),
                        ("skip ahead 5 seconds", {"mode": "delta", "seconds": 5.0, "frames": 0.0}),
                        ("back 3", {"mode": "delta", "seconds": -0.0, "frames": -3.0}),
                        ("step forward", {"mode": "delta", "frames": 1}), ("previous frame", {"mode": "delta", "frames": -1}),
                        ("forward a frame", {"mode": "delta", "seconds": 0.0, "frames": 1.0})]:
            _, f, _ = run(p, aeQuickTime=T)
            self.assertEqual(f.specs(), [spec], p)

    def test_navigation_is_not_an_undo_entry_and_one_call(self):
        top = HISTORY.items[-1] if HISTORY.items else None
        _, f, ctx = run("go to 2 seconds", aeQuickTime=T)
        self.assertEqual(len(f.calls), 1, "no snapshot, one round trip")
        self.assertEqual(ctx.steps, 0)
        self.assertIs(HISTORY.items[-1] if HISTORY.items else None, top)

    def test_clamped_and_unverified(self):
        out, _, _ = run("go to 99 seconds", aeQuickTime=dict(T, clamped=True))
        self.assertIn("end of the comp", out)
        with self.assertRaisesRegex(SkillError, "did not take"):
            run("go to 2 seconds", aeQuickTime=dict(T, verified=False))

    def test_host_error_is_plain(self):
        with self.assertRaises(SkillError) as e:
            run("next keyframe", aeQuickTime=SkillError("aeQuickTime failed: there is no next keyframe on the selected layers"))
        self.assertEqual(str(e.exception), "there is no next keyframe on the selected layers")


class WorkAreaAndMarkers(unittest.TestCase):
    def test_work_area(self):
        wa = {"start": 1.0, "end": 4.0, "verified": True}
        for p, mode in [("set work area start here", "startHere"), ("work area end here", "endHere"), ("set the work area end", "endHere"),
                        ("work area to this layer", "layer"), ("work area to the whole comp", "comp"), ("reset the work area", "comp")]:
            out, f, ctx = run(p, aeQuickWorkArea=wa)
            self.assertEqual(f.specs(), [{"mode": mode}], p)
            self.assertEqual(ctx.steps, 1, p)

    def test_marker_slots(self):
        r = {"time": 2.0, "name": "beat", "targets": ["layer 1"], "scope": "layer", "verified": True}
        for p, spec in [("add a marker", {"name": "", "scope": "auto"}), ("add a marker called beat", {"name": "beat", "scope": "auto"}),
                        ("add a comp marker", {"name": "", "scope": "comp"}), ("add a marker named drop on this layer", {"name": "drop", "scope": "layer"}),
                        ("add a marker called intro to the comp", {"name": "intro", "scope": "comp"}), ("mark here", {"name": "", "scope": "auto"}),
                        ("drop a marker here", {"name": "", "scope": "auto"})]:
            _, f, _ = run(p, aeQuickMarker=r)
            self.assertEqual(f.specs(), [spec], p)
        out, _, _ = run("add a marker called beat", aeQuickMarker=r)
        self.assertIn("'beat'", out)
        self.assertIn("layer 1", out)


class Transforms(unittest.TestCase):
    def test_specs(self):
        for p, spec in [("scale to 80 percent", {"op": "scaleTo", "value": 80.0}), ("scale it to 120", {"op": "scaleTo", "value": 120.0}),
                        ("set the scale to 50%", {"op": "scaleTo", "value": 50.0}),
                        ("bigger", {"op": "scaleBy", "factor": 1.2}), ("make it bigger", {"op": "scaleBy", "factor": 1.2}),
                        ("make it 10 percent bigger", {"op": "scaleBy", "factor": 1.1}), ("make it a bit bigger", {"op": "scaleBy", "factor": 1.2}),
                        ("smaller", {"op": "scaleBy", "factor": 0.8}), ("shrink it by 25 percent", {"op": "scaleBy", "factor": 0.75}),
                        ("move left 50 pixels", {"op": "move", "dx": -50.0, "dy": 0.0}), ("move up 20 px", {"op": "move", "dx": 0, "dy": -20.0}),
                        ("nudge it down", {"op": "move", "dx": 0, "dy": 10.0}), ("shift right by 5", {"op": "move", "dx": 5.0, "dy": 0.0}),
                        ("rotate 15 degrees", {"op": "rotateBy", "value": 15.0}), ("rotate it by 30", {"op": "rotateBy", "value": 30.0}),
                        ("rotate 10 degrees counterclockwise", {"op": "rotateBy", "value": -10.0}), ("rotate 90 degrees clockwise", {"op": "rotateBy", "value": 90.0}),
                        ("rotate it 20 degrees left", {"op": "rotateBy", "value": -20.0}), ("rotate -15", {"op": "rotateBy", "value": -15.0}),
                        ("rotate to 45 degrees", {"op": "rotateTo", "value": 45.0}), ("set the rotation to 0", {"op": "rotateTo", "value": 0.0}),
                        ("opacity 50", {"op": "opacity", "value": 50.0}), ("set opacity to 30 percent", {"op": "opacity", "value": 30.0}),
                        ("opacity to 100%", {"op": "opacity", "value": 100.0}),
                        ("flip horizontal", {"op": "flipH"}), ("flip it vertically", {"op": "flipV"}), ("flip", {"op": "flipH"}),
                        ("reset transform", {"op": "reset"}), ("reset the transform", {"op": "reset"})]:
            out, f, ctx = run(p, aeQuickTransform=X)
            self.assertEqual(f.specs(), [spec], p)
            self.assertEqual(ctx.steps, 1, p)
            self.assertEqual(ctx.ae_targets, [{"index": 1, "name": "Logo"}], p)

    def test_one_call_one_undo_entry(self):
        top = HISTORY.items[-1] if HISTORY.items else None
        _, f, ctx = run("scale to 80 percent", aeQuickTransform=X)
        self.assertEqual(len(f.calls), 1)
        self.assertIsNot(HISTORY.items[-1], top)
        self.assertEqual(HISTORY.items[-1].steps, 1)

    def test_failure_leaves_no_undo_entry(self):
        top = HISTORY.items[-1] if HISTORY.items else None
        with self.assertRaisesRegex(SkillError, "no layer is selected"):
            run("opacity 50", aeQuickTransform=SkillError("aeQuickTransform failed: no layer is selected to change, select one first"))
        self.assertIs(HISTORY.items[-1] if HISTORY.items else None, top)

    def test_reports_and_notes(self):
        out, _, _ = run("opacity 50", aeQuickTransform=dict(X, skipped=[{"index": 2, "name": "B", "why": "has its opacity driven by an expression"}]))
        self.assertIn("layer 1 (Logo)", out)
        self.assertIn("1 skipped", out)
        with self.assertRaisesRegex(SkillError, "did not take"):
            run("opacity 50", aeQuickTransform=dict(X, verified=False))

    def test_many_layers_named_briefly(self):
        rows = [{"index": i, "name": f"L{i}"} for i in range(1, 6)]
        out, _, _ = run("opacity 40", aeQuickTransform=dict(X, layers=rows))
        self.assertIn("5 layers (L1, L2, L3, ...)", out)


class LayersAndMenus(unittest.TestCase):
    def test_layer_ops(self):
        for p, spec in [("select all", {"op": "selectAll"}), ("deselect", {"op": "deselect"}), ("select next layer", {"op": "selectNext"}),
                        ("select the previous layer", {"op": "selectPrev"})]:
            if match(p)[0].module != "ae.quick":
                self.fail(f"{p!r} should be ours (priority beats the generic select)")
            _, f, _ = run(p, aeQuickLayer={"verified": True, "selected": 3, "layers": [{"index": 2, "name": "B"}]})
            self.assertEqual(f.specs(), [spec], p)

    def test_menu_commands_use_the_allow_list(self):
        for p, name, extra in [("play", "play", {}), ("stop", "stop", {}), ("preview from start", "preview", {"fromStart": True}),
                               ("undo", "undo", {}), ("redo", "redo", {})]:
            if match(p)[0].module != "ae.quick":
                continue                                        # another module owns it, that is the registry check working
            _, f, ctx = run(p, aeQuickMenu={"verified": True})
            self.assertEqual(f.specs(), [dict(extra, name=name)], p)
            self.assertEqual(ctx.steps, 0, "menu commands are not Nimbus undo entries")

    def test_menu_not_found_message(self):
        with self.assertRaisesRegex(SkillError, "could not find the play menu command"):
            run("play", aeQuickMenu=SkillError("aeQuickMenu failed: could not find the play menu command in this After Effects"))

    def test_save_and_copy(self):
        out, f, _ = run("save", aeQuickSave={"copy": False, "verified": True})
        self.assertEqual(f.specs(), [{}]); self.assertEqual(out, "Saved")
        out, f, _ = run("save a copy", aeQuickSave={"copy": True, "path": "C:\\Nimbus Backups\\p_1.aep", "bytes": 10, "verified": True})
        self.assertEqual(f.specs(), [{"copy": True}]); self.assertIn("p_1.aep", out)
        with self.assertRaisesRegex(SkillError, "never been saved"):
            run("save", aeQuickSave=SkillError("aeQuickSave failed: this project has never been saved, use File > Save As once"))

    def test_view(self):
        for p, spec in [("half resolution", {"op": "res", "factor": 2}), ("full resolution", {"op": "res", "factor": 1}),
                        ("quarter res", {"op": "res", "factor": 4}), ("set the resolution to third", {"op": "res", "factor": 3}),
                        ("toggle motion blur", {"op": "motionBlur", "state": "toggle"}), ("comp motion blur on", {"op": "motionBlur", "state": "on"}),
                        ("turn off the comp motion blur", {"op": "motionBlur", "state": "off"}),
                        ("make it fast", {"op": "fast"}), ("full quality", {"op": "full"}), ("back to full quality", {"op": "full"})]:
            _, f, ctx = run(p, aeQuickView={"verified": True, "motionBlur": True, "restored": True})
            self.assertEqual(f.specs(), [spec], p)
            self.assertEqual(ctx.steps, 1, p)

    def test_full_quality_message(self):
        out, _, _ = run("full quality", aeQuickView={"restored": False, "verified": True})
        self.assertIn("no earlier settings", out)

    def test_purge(self):
        out, f, _ = run("purge memory", aeQuickPurge={"purged": "all", "verified": True})
        self.assertEqual(f.calls[0][0], "aeQuickPurge")

    def test_probe_tool(self):
        f = Fake(aeQuickProbe={"allPresent": True})
        self.assertEqual(core.run_tool("ae_quick_probe", {}, Context(call=f)), {"allPresent": True})


class Registry(unittest.TestCase):
    def test_commands_registered_and_examples_route_to_them(self):
        names = {c.name for c in core.COMMANDS if c.module == "ae.quick"}
        self.assertGreaterEqual(len(names), 30, names)
        for c in core.COMMANDS:
            if c.module == "ae.quick":
                self.assertTrue(c.examples, c.name)
                for ex in c.examples:
                    self.assertEqual(match(ex)[0].name, c.name, ex)

    def test_skipped_commands_have_an_owner(self):
        for name in quick.SKIPPED:
            self.assertFalse([c for c in core.COMMANDS if c.name == name], name)

    def test_claim_step_aside(self):
        # a fresh registry state: _reg(claim=True) skips when every example already routes elsewhere
        before = list(core.COMMANDS)
        try:
            @core.command("zz_owner", r"zz thing", examples=["zz thing"])
            def _a(ctx): return "x"
            n = len(quick.SKIPPED)

            @quick._reg("zz_mine", [r"zz thing"], ["zz thing"], claim=True)
            def _b(ctx): return "mine"
            self.assertEqual(quick.SKIPPED[n:], ["zz_mine"])
            self.assertEqual(match("zz thing")[0].name, "zz_owner")

            @quick._reg("zz_mine2", [r"zz thing", r"zz other"], ["zz thing", "zz other"], claim=True)
            def _c(ctx): return "mine2"
            c = next(c for c in core.COMMANDS if c.name == "zz_mine2")
            self.assertEqual(c.examples, ["zz other"], "only the unowned phrase is claimed as an example")
            # a generic fallback (priority < 0) does not own a phrase
            core.command("zz_generic", r"yy .+", priority=-5, examples=["yy x"])(_a)

            @quick._reg("zz_mine3", [r"yy thing"], ["yy thing"], claim=True)
            def _d(ctx): return "mine3"
            self.assertEqual(match("yy thing")[0].name, "zz_mine3")
        finally:
            core.COMMANDS[:] = before
            quick.SKIPPED[:] = [n for n in quick.SKIPPED if not n.startswith("zz_")]

    def test_speed_of_a_match_plus_handler_overhead(self):
        m = match("scale to 80 percent")
        f = Fake(aeQuickTransform=X)
        t = time.perf_counter()
        for _ in range(200):
            run_command(m[0], m[1], Context(call=f))
        per = (time.perf_counter() - t) / 200 * 1000
        self.assertLess(per, 5.0, f"{per:.2f} ms of our own work per command")


class SmokeFile(unittest.TestCase):
    """tools/smoke_checks/ae_quick.py against a recorded-response host (what the real After Effects should answer)."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ae_quick_smoke", os.path.join(ROOT, "tools", "smoke_checks", "ae_quick.py"))
        cls.smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.smoke)

    def host(self):
        st = {"time": 0.0, "opacity": 100.0, "sel": [1], "calls": []}

        def call(fn, args=None, timeout=30):
            spec = json.loads(args["specJson"]) if args and "specJson" in args else (args or {})
            st["calls"].append(fn)
            if fn == "aeCompCreate":
                return {"id": 9, "name": spec["name"], "verified": True}
            if fn in ("aeSolid", "aeCompRemove"):
                return {}
            if fn == "aeQuickLayer":
                st["sel"] = spec.get("layers", st["sel"])
                return {"layers": [{"index": 1, "name": "s"}], "verified": True}
            if fn == "aeQuickTime":
                m = spec["mode"]
                st["time"] = {"set": spec.get("seconds"), "start": 0.0, "end": 5 - 1 / 30, "layerOut": 5.0}.get(m, st["time"])
                if m == "frame":
                    st["time"] = spec["frame"] / 30
                if m == "delta":
                    st["time"] += spec.get("seconds", 0) + spec.get("frames", 0) / 30
                return {"time": st["time"], "frame": round(st["time"] * 30), "verified": True}
            if fn == "aeQuickTransform":
                st["opacity"] = spec["value"]
                return {"layers": [{"index": 1, "name": "s"}], "changed": [{"keyed": False}], "skipped": [], "verified": True}
            if fn == "aeQuickRead":
                return {"time": st["time"], "layers": [{"index": 1, "name": "s", "opacity": st["opacity"], "keys": {"opacity": 0}}]}
            if fn == "aeQuickSave":
                return {"copy": bool(spec.get("copy")), "path": "C:\\b.aep", "bytes": 5, "verified": True}
            if fn == "aeQuickProbe":
                return {"caps": {"executeCommand": True}, "comp": {"markerProperty": True},
                        "menu": {"play": {"id": 1, "via": "name"}, "undo": {"id": 16, "via": "fallback id"}}, "allPresent": True}
            raise AssertionError(fn)
        return call, st

    def test_structure(self):
        self.assertEqual(self.smoke.APP, "ae")
        self.assertGreaterEqual(len(self.smoke.CHECKS), 10)
        names = [n for n, _, _ in self.smoke.CHECKS]
        self.assertEqual(len(set(names)), len(names))
        for n, fn, meta in self.smoke.CHECKS:
            self.assertTrue(callable(fn), n)
            self.assertIn("mutates", meta)
            self.assertIn("needs", meta)
        for needle in ("again", "time navigation", "undo"):
            self.assertTrue(any(needle in n for n in names), needle)

    def test_probe_save_time_and_again_pass_on_recorded_answers(self):
        for fn in (self.smoke.check_probe, self.smoke.check_save, self.smoke.check_time_navigation, self.smoke.check_opacity_again_and_nudges):
            call, st = self.host()
            detail = fn(call)
            self.assertIsInstance(detail, str, fn.__name__)
        call, st = self.host()
        self.smoke.check_time_navigation(call)
        self.assertEqual(st["calls"][-1], "aeCompRemove", "the scratch comp is always removed")

    def test_again_check_fails_when_the_host_disagrees(self):
        call, st = self.host()

        def wrong(fn, args=None, timeout=30):
            r = call(fn, args, timeout)
            if fn == "aeQuickRead":
                r["layers"][0]["opacity"] = 12.0
            return r
        with self.assertRaises(AssertionError):
            self.smoke.check_opacity_again_and_nudges(wrong)

    def test_scratch_comp_removed_on_failure(self):
        call, st = self.host()

        def boom(fn, args=None, timeout=30):
            if fn == "aeQuickTime":
                raise RuntimeError("host down")
            return call(fn, args, timeout)
        with self.assertRaises(RuntimeError):
            self.smoke.check_time_navigation(boom)
        self.assertIn("aeCompRemove", st["calls"])

    def test_save_skips_on_an_unsaved_project(self):
        def call(fn, args=None, timeout=30):
            raise RuntimeError("this project has never been saved, use File > Save As once")
        r = self.smoke.check_save(call)
        self.assertEqual(r[0], "skip")


@unittest.skipUnless(shutil.which("node"), "node not installed")
class HostThroughNode(unittest.TestCase):
    def test_cjs(self):
        r = subprocess.run(["node", os.path.join(ROOT, "tests", "ae_quick.cjs")], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Passed: ae quick", r.stdout)


if __name__ == "__main__":
    unittest.main()
