"""[A15] ae/repeat.py: what is remembered, the nudge math, and which layers a repeat hits. No After Effects needed."""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import time
import unittest

from ae import core, quick, repeat
from ae.core import Context, SkillError, match, run_command

LAYERS = [("Title", "text"), ("Sub", "text"), ("Bar", "shape"), ("BG", "solid")]


def snap(selected=(), layers=LAYERS):
    rows = [{"index": i + 1, "name": n, "type": t, "selected": (i + 1) in selected, "inPoint": 0, "outPoint": 10, "enabled": True,
             "startTime": 0, "parent": None, "solo": False, "shy": False, "locked": False, "label": 0}
            for i, (n, t) in enumerate(layers)]
    return {"project": {"name": "p.aep"}, "comp": {"id": 7, "name": "Main", "width": 1920, "height": 1080, "fps": 25, "duration": 10, "time": 0, "numLayers": len(rows)},
            "layers": rows, "selection": [r["index"] for r in rows if r["selected"]], "selectedProperties": []}


class AE:
    """A tiny fake After Effects: remembers the selection, answers transforms with the layers it hit."""

    def __init__(self, selected=(1,), layers=LAYERS):
        self.layers, self.selected, self.calls = layers, list(selected), []
        self.extra = {}

    def __call__(self, fn, args=None, timeout=30.0):
        spec = json.loads(args["specJson"]) if args and "specJson" in args else (args or {})
        self.calls.append((fn, spec))
        if fn in self.extra:
            r = self.extra[fn]
            return r(spec) if callable(r) else r
        if fn == "aeSnapshot":
            return snap(self.selected, self.layers)
        if fn == "aeQuickLayer" and spec["op"] == "select":
            self.selected = list(spec["layers"])
            return {"layers": [{"index": i, "name": self.layers[i - 1][0]} for i in self.selected], "verified": True}
        if fn == "aeQuickTransform":
            if not self.selected:
                raise SkillError("aeQuickTransform failed: no layer is selected to change, select one first")
            return {"layers": [{"index": i, "name": self.layers[i - 1][0]} for i in self.selected], "skipped": [], "verified": True}
        if fn == "aeQuickTime":
            return {"time": 1.0, "frame": 25, "verified": True}
        return {}

    def specs(self, fn):
        return [s for f, s in self.calls if f == fn]


def say(phrase, ae):
    m = match(phrase)
    assert m, phrase
    return run_command(m[0], m[1], Context(call=ae))


class Hook(unittest.TestCase):
    def setUp(self):
        repeat.forget()

    def test_hook_installed_once(self):
        self.assertEqual(core.AFTER_RUN.count(repeat._after), 1)
        repeat.install()
        self.assertEqual(core.AFTER_RUN.count(repeat._after), 1)

    def test_remembers_a_change_with_its_layers(self):
        ae = AE(selected=(2,))
        say("opacity 50", ae)
        rec = repeat.last(Context(call=ae))
        self.assertEqual((rec["name"], rec["args"]), ("ae_q_opacity", {"n": "50"}))
        self.assertEqual(rec["targets"], [{"index": 2, "name": "Sub"}])

    def test_navigation_reads_selection_and_repeat_are_not_remembered(self):
        ae = AE()
        say("opacity 50", ae)
        for p in ["go to 2 seconds", "next keyframe", "what comp is this", "again", "a bit more", "select all"]:
            try:
                say(p, ae)
            except SkillError:
                pass
        self.assertEqual(repeat.last(Context(call=ae))["name"], "ae_q_opacity")

    def test_nothing_remembered(self):
        with self.assertRaisesRegex(SkillError, "nothing to repeat"):
            say("again", AE())

    def test_failed_command_is_not_remembered(self):
        ae = AE(selected=())
        with self.assertRaises(SkillError):
            say("opacity 50", ae)
        with self.assertRaisesRegex(SkillError, "nothing to repeat"):
            say("again", ae)

    def test_expires(self):
        ae = AE()
        say("opacity 50", ae)
        repeat._STATE["?"]["t"] = time.time() - repeat.TTL - 5
        for k in list(repeat._STATE):
            repeat._STATE[k]["t"] = time.time() - repeat.TTL - 5
        with self.assertRaisesRegex(SkillError, "nothing to repeat"):
            say("again", ae)

    def test_tools_are_remembered_too(self):
        @core.tool("zz_t", "t", {"n": "x"})
        def _t(ctx, n=1):
            ctx.steps += 1
            return {"message": f"did {n}"}
        try:
            core.run_tool("zz_t", {"n": 4}, Context(call=AE()))
            rec = repeat.last(Context(call=AE()))
            self.assertEqual((rec["kind"], rec["name"], rec["args"]), ("tool", "zz_t", {"n": 4}))
            self.assertIn("did 4", say("again", AE()))
        finally:
            core.TOOLS.pop("zz_t", None)


class Again(unittest.TestCase):
    def setUp(self):
        repeat.forget()

    def test_again_runs_the_same_call(self):
        ae = AE(selected=(1,))
        say("scale to 80 percent", ae)
        out = say("again", ae)
        self.assertEqual(ae.specs("aeQuickTransform"), [{"op": "scaleTo", "value": 80.0}] * 2)
        self.assertIn("again", out)
        self.assertIn("Title", out)

    def test_again_is_one_call_per_run(self):
        ae = AE()
        say("rotate 15 degrees", ae)
        n = len(ae.calls)
        say("again", ae)
        self.assertEqual(len(ae.calls) - n, 1, "no snapshot, no selection call, one host call")

    def test_again_with_nothing_selected_reselects_the_remembered_layers(self):
        ae = AE(selected=(2, 3))
        say("opacity 50", ae)
        ae.selected = []
        say("again", ae)
        self.assertEqual(ae.specs("aeQuickLayer"), [{"op": "select", "layers": [2, 3]}])
        self.assertEqual(ae.selected, [2, 3])

    def test_again_is_one_undo_unit(self):
        ae = AE()
        say("opacity 50", ae)
        top = core.HISTORY.items[-1]
        say("again", ae)
        self.assertIsNot(core.HISTORY.items[-1], top)
        self.assertTrue(core.HISTORY.items[-1].label.startswith("Repeat:"))
        self.assertEqual(core.HISTORY.items[-1].steps, 1)

    def test_again_twice_does_not_stack_the_group_override(self):
        ae = AE()
        ctx = Context(call=ae)
        say("opacity 50", ae)
        say("again", ae)
        self.assertNotIn("group", ctx.__dict__)


class Nudge(unittest.TestCase):
    def step(self, name, args, d, scale=None):
        return repeat.step_args("command", name, args, d, scale)

    def test_absolute_plus_minus_20_percent(self):
        self.assertEqual(self.step("ae_q_opacity", {"n": "50"}, "more"), ("ae_q_opacity", {"n": "60"}))
        self.assertEqual(self.step("ae_q_opacity", {"n": "50"}, "less"), ("ae_q_opacity", {"n": "40"}))
        self.assertEqual(self.step("ae_q_scale_to", {"n": "80"}, "more"), ("ae_q_scale_to", {"n": "96"}))
        self.assertEqual(self.step("ae_q_scale_to", {"n": "80"}, "less"), ("ae_q_scale_to", {"n": "64"}))
        self.assertEqual(self.step("ae_q_scale_to", {"n": "80"}, "more", 0.5), ("ae_q_scale_to", {"n": "120"}))

    def test_opacity_clamps(self):
        self.assertEqual(self.step("ae_q_opacity", {"n": "90"}, "more")[1]["n"], "100")
        with self.assertRaisesRegex(SkillError, "already at the limit"):
            self.step("ae_q_opacity", {"n": "100"}, "more")
        with self.assertRaisesRegex(SkillError, "zero"):
            self.step("ae_q_opacity", {"n": "0"}, "less")

    def test_relative_more_is_the_same_delta(self):
        self.assertEqual(self.step("ae_q_move", {"dir": "left", "n": "50"}, "more"), ("ae_q_move", {"dir": "left", "n": "50"}))
        self.assertEqual(self.step("ae_q_rotate", {"n": "15"}, "more"), ("ae_q_rotate", {"n": "15"}))

    def test_relative_less_is_the_opposite_half(self):
        self.assertEqual(self.step("ae_q_move", {"dir": "left", "n": "50"}, "less"), ("ae_q_move", {"dir": "right", "n": "25"}))
        self.assertEqual(self.step("ae_q_move", {"dir": "up"}, "less"), ("ae_q_move", {"dir": "down", "n": "5"}))     # default 10 px
        self.assertEqual(self.step("ae_q_bigger", {"n": "30"}, "less"), ("ae_q_smaller", {"n": "15"}))
        self.assertEqual(self.step("ae_q_smaller", {}, "less"), ("ae_q_bigger", {"n": "10"}))
        self.assertEqual(self.step("ae_q_bigger", {}, "more"), ("ae_q_bigger", {"n": "20"}))
        self.assertEqual(self.step("ae_q_rotate", {"n": "20"}, "less"), ("ae_q_rotate", {"n": "10", "dir": "counterclockwise"}))
        self.assertEqual(self.step("ae_q_rotate", {"n": "20", "dir": "counterclockwise"}, "less"), ("ae_q_rotate", {"n": "10", "dir": "clockwise"}))
        self.assertEqual(self.step("ae_q_rotate", {"n": "20", "sign": "-"}, "less"), ("ae_q_rotate", {"n": "10", "dir": "clockwise"}))

    def test_rotate_to_keeps_its_sign(self):
        self.assertEqual(self.step("ae_q_rotate_to", {"n": "45"}, "more"), ("ae_q_rotate_to", {"n": "54"}))
        self.assertEqual(self.step("ae_q_rotate_to", {"n": "45", "sign": "-"}, "more"), ("ae_q_rotate_to", {"n": "54", "sign": "-"}))
        self.assertEqual(self.step("ae_q_rotate_to", {"n": "45", "sign": "-"}, "less"), ("ae_q_rotate_to", {"n": "36", "sign": "-"}))

    def test_a_lot_scales_the_step(self):
        self.assertEqual(self.step("ae_q_move", {"dir": "left", "n": "50"}, "more", 1.0), ("ae_q_move", {"dir": "left", "n": "100"}))

    def test_unknown_command_has_no_number(self):
        with self.assertRaisesRegex(SkillError, "no number"):
            self.step("ae_fx_add", {"x": "1"}, "more")

    def test_end_to_end_more_and_less(self):
        ae = AE()
        say("opacity 50", ae)
        say("a bit more", ae)
        say("a bit less", ae)                         # steps from the REMEMBERED 60, not the original 50
        say("more", ae)
        self.assertEqual([s["value"] for s in ae.specs("aeQuickTransform")], [50.0, 60.0, 48.0, 57.6])
        out = say("a little less", ae)
        self.assertIn("a bit less", out)

    def test_more_on_a_move_then_less(self):
        ae = AE()
        say("move left 50 pixels", ae)
        say("a bit more", ae)
        say("a bit less", ae)
        self.assertEqual([(s["dx"], s["dy"]) for s in ae.specs("aeQuickTransform")], [(-50, 0), (-50, 0), (25, 0)])

    def test_phrase_variants(self):
        for p, name in [("again", "ae_repeat_again"), ("do that again", "ae_repeat_again"), ("repeat", "ae_repeat_again"), ("one more time", "ae_repeat_again"),
                        ("a bit more", "ae_repeat_more"), ("more", "ae_repeat_more"), ("a lot more", "ae_repeat_more"),
                        ("a bit less", "ae_repeat_less"), ("a little less", "ae_repeat_less"), ("a lot less", "ae_repeat_less"),
                        ("same on the next layer", "ae_repeat_next_layer"), ("do that on the layer above", "ae_repeat_next_layer"),
                        ("do that to all selected", "ae_repeat_all"), ("do that to all text layers", "ae_repeat_all"),
                        ("same on all selected layers", "ae_repeat_all")]:
            self.assertEqual(match(p)[0].name, name, p)


class Targeting(unittest.TestCase):
    def setUp(self):
        repeat.forget()

    def test_next_layer_selects_the_one_below_then_runs(self):
        ae = AE(selected=(1,))
        say("opacity 50", ae)
        out = say("same on the next layer", ae)
        self.assertEqual(ae.specs("aeQuickLayer"), [{"op": "select", "layers": [2]}])
        self.assertEqual(ae.specs("aeQuickTransform")[-1], {"op": "opacity", "value": 50.0})
        self.assertEqual(ae.selected, [2])
        self.assertIn("Sub", out)
        say("same on the next layer", ae)                  # remembered target moved on: 2 -> 3
        self.assertEqual(ae.selected, [3])

    def test_previous_layer_and_the_edges(self):
        ae = AE(selected=(2,))
        say("opacity 50", ae)
        say("same on the previous layer", ae)
        self.assertEqual(ae.selected, [1])
        with self.assertRaisesRegex(SkillError, "no layer above"):
            say("same on the previous layer", ae)
        ae2 = AE(selected=(4,))
        repeat.forget()
        say("opacity 50", ae2)
        with self.assertRaisesRegex(SkillError, "no layer below"):
            say("do that on the next layer", ae2)
        self.assertEqual(len(ae2.specs("aeQuickTransform")), 1, "nothing ran")

    def test_next_layer_for_several_targets_shifts_all(self):
        ae = AE(selected=(1, 2))
        say("opacity 50", ae)
        say("same on the next layer", ae)
        self.assertEqual(ae.selected, [2, 3])

    def test_all_selected_runs_once_on_the_selection(self):
        ae = AE(selected=(1, 3))
        say("rotate 15 degrees", ae)
        n = len(ae.specs("aeQuickTransform"))
        out = say("do that to all selected", ae)
        self.assertEqual(len(ae.specs("aeQuickTransform")) - n, 1)
        self.assertEqual(ae.specs("aeQuickLayer"), [], "no reselect, the selection is already the target")
        self.assertIn("2 layers", out)

    def test_all_text_layers_selects_them_and_runs_once(self):
        ae = AE(selected=(3,))
        say("opacity 50", ae)
        out = say("do that to all text layers", ae)
        self.assertEqual(ae.specs("aeQuickLayer"), [{"op": "select", "layers": [1, 2]}])
        self.assertEqual(ae.selected, [1, 2])
        self.assertEqual(len(ae.specs("aeQuickTransform")), 2)
        self.assertIn("2 layers", out)
        self.assertEqual(repeat.last(Context(call=ae))["targets"], [{"index": 1, "name": "Title"}, {"index": 2, "name": "Sub"}])

    def test_no_layers_of_that_kind(self):
        ae = AE(selected=(1,))
        say("opacity 50", ae)
        with self.assertRaisesRegex(SkillError, "no camera layers|no .*layers"):
            say("do that to all camera layers", ae)

    def test_all_selected_with_nothing_selected(self):
        ae = AE(selected=(1,))
        say("opacity 50", ae)
        ae.selected = []
        with self.assertRaisesRegex(SkillError, "nothing is selected"):
            say("do that to all selected", ae)

    def test_one_layer_handler_loops_inside_one_ae_undo_group(self):
        @core.command("zz_single", r"zz single (?P<n>\d+)")
        def single(ctx, n):
            sel = ctx.ae("aeWhat")
            if sel["count"] != 1:
                raise SkillError(f"that is {sel['count']} layers, which one?")
            ctx.steps += 1
            ctx.ae("aeDoOne", {"n": n})
            return f"did {n}"
        before = list(core.COMMANDS)
        try:
            ae = AE(selected=(1,))
            ae.extra["aeWhat"] = lambda s: {"count": len(ae.selected)}
            say("zz single 7", ae)
            ae.calls.clear()
            out = say("do that to all text layers", ae)
            names = [f for f, _ in ae.calls]
            self.assertEqual(names.count("aeQuickGroupBegin"), 1)
            self.assertEqual(names.count("aeQuickGroupEnd"), 1)
            self.assertEqual(names.count("aeDoOne"), 2, "once per layer")
            self.assertLess(names.index("aeQuickGroupBegin"), names.index("aeDoOne"))
            self.assertGreater(len(names) - 1 - names[::-1].index("aeQuickGroupEnd"), len(names) - 1 - names[::-1].index("aeDoOne"))
            self.assertEqual(ae.selected, [1, 2], "the group is reselected afterwards")
            self.assertIn("did 7", out)
        finally:
            core.COMMANDS[:] = before

    def test_loop_is_one_history_unit_however_many_layers(self):
        @core.command("zz_single2", r"zz single2 (?P<n>\d+)")
        def single(ctx, n):
            if ctx.ae("aeWhat")["count"] != 1:
                raise SkillError("that is several layers, which one?")
            ctx.steps += 1
            ctx.ae("aeDoOne", {"n": n})
            return "ok"
        before = list(core.COMMANDS)
        try:
            ae = AE(selected=(1,))
            ae.extra["aeWhat"] = lambda s: {"count": len(ae.selected)}
            say("zz single2 7", ae)
            say("do that to all text layers", ae)
            self.assertEqual(core.HISTORY.items[-1].steps, 1, "one held-open AE group is one undo entry")
        finally:
            core.COMMANDS[:] = before

    def test_again_after_delete_never_reselects_stale_indexes(self):
        ae = AE(selected=(2,))
        ae.extra["aeQuickLayer"] = lambda s: ({"layers": [{"index": 2, "name": "Sub"}], "count": 1, "numLayers": 3, "verified": True}
                                              if s["op"] == "delete" else {"layers": [], "verified": True})
        say("delete this layer", ae)
        ae.selected = []
        ae.calls.clear()
        with self.assertRaisesRegex(SkillError, "no layer is selected|nothing is selected|select"):
            say("again", ae)
        self.assertFalse([s for s in ae.specs("aeQuickLayer") if s.get("op") == "select"], "must not select the old indexes")

    def test_group_end_runs_even_when_a_layer_fails(self):
        @core.command("zz_boom", r"zz boom")
        def boom(ctx):
            ctx.steps += 1
            if ctx.ae("aeWhat")["count"] != 1:
                raise SkillError("that is several layers, which one?")
            if ctx.ae("aeWhat").get("fail"):
                raise SkillError("boom")
            return "ok"
        before = list(core.COMMANDS)
        try:
            ae = AE(selected=(1,))
            calls = {"n": 0}

            def what(s):
                calls["n"] += 1
                return {"count": len(ae.selected), "fail": ae.selected == [2]}
            ae.extra["aeWhat"] = what
            say("zz boom", ae)
            with self.assertRaisesRegex(SkillError, "boom"):
                say("do that to all text layers", ae)
            self.assertIn("aeQuickGroupEnd", [f for f, _ in ae.calls])
        finally:
            core.COMMANDS[:] = before


class ToolPath(unittest.TestCase):
    def setUp(self):
        repeat.forget()

    def test_tool_actions(self):
        ae = AE(selected=(1,))
        say("opacity 50", ae)
        run = lambda **a: core.run_tool("ae_repeat", a, Context(call=ae))  # noqa: E731
        self.assertIn("again", run(action="again")["message"])
        run(action="more")
        run(action="next")
        self.assertEqual(ae.selected, [2])
        run(action="all", target="all text layers")
        self.assertEqual(ae.selected, [1, 2])
        with self.assertRaisesRegex(SkillError, "action is"):
            run(action="sideways")
        self.assertIn("ae_repeat", [t["name"] for t in core.find_tools("repeat that again")])


class Speed(unittest.TestCase):
    def test_again_overhead(self):
        repeat.forget()
        ae = AE()
        say("opacity 50", ae)
        t = time.perf_counter()
        for _ in range(100):
            say("again", ae)
        per = (time.perf_counter() - t) / 100 * 1000
        self.assertLess(per, 5.0, f"{per:.2f} ms")


if __name__ == "__main__":
    unittest.main()
