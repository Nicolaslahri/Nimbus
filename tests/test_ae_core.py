import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
import json
import unittest

import editing
from ae import core
from ae.core import AFTER_RUN, COMMANDS, HISTORY, REWRITERS, TOOLS, Context, NeedsApproval, SkillError, command, find_tools, match, run_command, run_tool, tool


class FakeCall:
    def __init__(self, responses=None):
        self.calls, self.responses = [], responses or {}

    def __call__(self, fn, args=None, timeout=30.0):
        self.calls.append((fn, args))
        r = self.responses.get(fn)
        return r(args) if callable(r) else r if r is not None else {}

    def names(self):
        return [c[0] for c in self.calls]


SNAP = {"project": {"name": "p.aep"}, "comp": {"id": 1, "name": "Main", "width": 1920, "height": 1080, "fps": 25, "duration": 10,
                                                "time": 0, "workStart": 0, "workEnd": 10}, "layers": [], "selection": []}


class Registry(unittest.TestCase):
    def setUp(self):
        self._c, self._t, self._r, self._a = list(COMMANDS), dict(TOOLS), list(REWRITERS), list(AFTER_RUN)

    def tearDown(self):
        COMMANDS[:] = self._c
        TOOLS.clear(); TOOLS.update(self._t)
        REWRITERS[:] = self._r
        AFTER_RUN[:] = self._a

    def test_reexports_are_the_editing_ones(self):
        import editing.core as ec
        self.assertIs(core.SkillError, ec.SkillError)
        self.assertIs(core.NeedsApproval, ec.NeedsApproval)
        self.assertIs(core.NUM, ec.NUM)
        self.assertEqual(core.num("two"), 2.0)
        self.assertEqual(core.normalize("Hey Nimbus, please Do it!"), "do it")
        with self.assertRaises(NeedsApproval):
            raise NeedsApproval("x")

    def test_registries_are_separate(self):
        self.assertIsNot(COMMANDS, editing.COMMANDS)
        self.assertIsNot(TOOLS, editing.TOOLS)
        self.assertTrue(COMMANDS, "ae.state registers commands")
        self.assertFalse({c.name for c in COMMANDS} & {c.name for c in editing.COMMANDS})
        for c in COMMANDS:   # AE phrases never leak into the Premiere matcher
            for ex in c.examples:
                m = editing.match(ex)
                self.assertTrue(m is None or m[0].name != c.name, ex)

    def test_examples_route(self):
        seen = 0
        for c in COMMANDS:
            for ex in c.examples:
                m = match(ex)
                self.assertIsNotNone(m, ex)
                self.assertEqual(m[0].module, c.module, ex)
                seen += 1
        self.assertGreater(seen, 3)

    def test_expansions_and_priority(self):
        @command("t_move", r"move {layer} to {time}", examples=["move title to 2s"])
        def _a(ctx, **kw): return kw

        @command("t_first", r"move layer 3 to 5", priority=5)
        def _b(ctx, **kw): return "first"

        for phrase in ("move title to 2s", "move layer 3 to 1:30", "move the logo bar to 12 frames", "move bg to the end"):
            m = match(phrase)
            self.assertIsNotNone(m, phrase)
        self.assertEqual(match("move layer 3 to 5")[0].name, "t_first")   # priority wins
        self.assertIsNone(match("move to"))

    def test_named_groups_become_kwargs(self):
        @command("t_scale", r"scale (?P<layer>{layer}) to (?P<pct>{num}) percent")
        def _a(ctx, layer, pct): return f"{layer}/{pct}"
        cmd, slots = match("scale the title to 50 percent")
        self.assertEqual(run_command(cmd, slots, Context(call=FakeCall())), "the title/50")

    def test_rewriters_run_in_order_after_normalize(self):
        seen = []

        @command("t_rw", r"final form")
        def _a(ctx): return "ok"
        REWRITERS.append(lambda t: (seen.append(("a", t)), t.replace("alpha", "beta"))[1])
        REWRITERS.append(lambda t: (seen.append(("b", t)), t.replace("beta", "final form"))[1])
        m = match("Hey Nimbus, ALPHA!")
        self.assertEqual(m[0].name, "t_rw")
        self.assertEqual(seen, [("a", "alpha"), ("b", "beta")])

    def test_after_run_hooks(self):
        got = []
        AFTER_RUN.append(lambda *a: got.append(a))
        AFTER_RUN.append(lambda *a: 1 / 0)           # a failing hook never breaks the skill

        @command("t_h", r"hook me")
        def _a(ctx): return "hooked"

        @tool("t_ht", "hook tool", {"x": "number"})
        def _t(ctx, x=1): return {"x": x}
        ctx = Context(call=FakeCall())
        cmd, slots = match("hook me")
        self.assertEqual(run_command(cmd, slots, ctx), "hooked")
        self.assertEqual(run_tool("t_ht", {"x": 3, "junk": 1}, ctx), {"x": 3})
        self.assertEqual([(g[0], g[1]) for g in got], [("command", "t_h"), ("tool", "t_ht")])
        self.assertEqual(got[1][2], {"x": 3})
        self.assertIs(got[0][3], ctx)
        self.assertEqual(got[0][4], "hooked")

    def test_run_tool_unknown_and_duplicate(self):
        with self.assertRaises(SkillError):
            run_tool("nope", {})
        with self.assertRaises(ValueError):
            tool("ae_state", "dup")(lambda ctx: 1)

    def test_find_tools_bm25(self):
        @tool("t_easing", "Apply easy ease to selected keyframes", {"kind": "ease"}, keywords=["keyframe", "easing"])
        def _a(ctx, kind="ease"): ...

        @tool("t_zoom", "Slow zoom on a layer", {}, keywords=["scale"])
        def _b(ctx): ...
        self.assertEqual(find_tools("easy ease keyframes")[0]["name"], "t_easing")
        self.assertEqual(find_tools("zzzz nothing"), [])
        self.assertIn("ae_state", [t["name"] for t in find_tools("what comp is selected layers")])

    def test_guide_names_the_ae_dispatch(self):
        self.assertIn('"do":"ae_skill"', core.GUIDE)
        self.assertIn("ae_find", core.GUIDE)


class Times(unittest.TestCase):
    def test_parse_time(self):
        p = core.parse_time
        self.assertEqual(p("2"), 2.0)
        self.assertEqual(p("1.5s"), 1.5)
        self.assertEqual(p("500ms"), 0.5)
        self.assertEqual(p("12f", 24), 0.5)
        self.assertEqual(p("1:30"), 90)
        self.assertEqual(p("0:01:30"), 90)
        self.assertAlmostEqual(p("0:00:01:12", 24), 1.5)
        self.assertIsNone(p("soon"))
        self.assertIsNone(p(None))

    def test_fmt(self):
        self.assertEqual(core.fmt_secs(12.5), "12.5 s")
        self.assertEqual(core.fmt_secs(3), "3 s")
        self.assertEqual(core.fmt_secs(0.3333), "0.33 s")


class ContextTests(unittest.TestCase):
    def test_ae_and_error_mapping(self):
        class AEError(Exception): ...

        def boom(fn, args=None, timeout=30.0): raise AEError("host said no")
        with self.assertRaises(SkillError) as e:
            Context(call=boom).ae("x")
        self.assertIn("host said no", str(e.exception))
        with self.assertRaises(SkillError):
            Context(call=FakeCall(), stopped=lambda: True).ae("x")

    def test_default_call_is_lazy_and_maps_aeerror(self):
        import sys
        import types
        fake = types.ModuleType("aftereffects")

        class AEError(Exception): ...
        seen = {}

        def call(fn, args=None, timeout=30.0, *, stopped=None):
            seen.update(fn=fn, args=args, timeout=timeout, stopped=stopped)
            if fn == "bad":
                raise AEError("nope")
            return {"ok": 1}
        fake.call, fake.AEError = call, AEError
        old = sys.modules.get("aftereffects")
        sys.modules["aftereffects"] = fake
        try:
            ctx = Context()
            self.assertEqual(ctx.ae("aeThing", {"a": 1}, 5), {"ok": 1})
            self.assertEqual((seen["fn"], seen["args"], seen["timeout"]), ("aeThing", {"a": 1}, 5))
            with self.assertRaises(SkillError):
                ctx.ae("bad")
        finally:
            if old is None:
                del sys.modules["aftereffects"]
            else:
                sys.modules["aftereffects"] = old

    def test_batch_one_round_trip(self):
        fc = FakeCall({"aeBatch": {"results": [{"ok": True, "data": 1}, {"ok": True, "data": {"a": 2}}]}})
        ctx = Context(call=fc)
        self.assertEqual(ctx.batch([("f1", {"x": 1}), ("f2", None)]), [1, {"a": 2}])
        self.assertEqual(fc.names(), ["aeBatch"])
        args = fc.calls[0][1]
        self.assertEqual(json.loads(args["stepsJson"]), [{"fn": "f1", "args": {"x": 1}}, {"fn": "f2", "args": {}}])
        self.assertIs(args["stopOnError"], True)

    def test_batch_failure(self):
        fc = FakeCall({"aeBatch": {"results": [{"ok": True, "data": 1}, {"ok": False, "error": "no layer"}]}})
        with self.assertRaises(SkillError) as e:
            Context(call=fc).batch([("a", {}), ("b", {})])
        self.assertIn("step 2 (b) failed: no layer", str(e.exception))
        out = Context(call=fc).batch([("a", {}), ("b", {})], stop_on_error=False)
        self.assertEqual(out[1]["error"], "no layer")

    def test_snapshot_cache_stale_and_light(self):
        fc = FakeCall({"aeSnapshot": SNAP})
        ctx = Context(call=fc)
        ctx.snapshot(); ctx.snapshot()
        self.assertEqual(fc.names(), ["aeSnapshot"])
        ctx.snapshot(light=True)                       # full satisfies light
        self.assertEqual(len(fc.calls), 1)
        ctx.snapshot(fresh=True)
        self.assertEqual(len(fc.calls), 2)
        ctx.stale(); ctx.snapshot(light=True)
        self.assertEqual(json.loads(fc.calls[-1][1]["optionsJson"]), {"light": True})
        ctx.snapshot()                                 # light does not satisfy full
        self.assertEqual(len(fc.calls), 4)
        self.assertEqual(json.loads(fc.calls[-1][1]["optionsJson"]), {"light": False})

    def test_comp_and_frames(self):
        ctx = Context(call=FakeCall({"aeSnapshot": SNAP}))
        self.assertEqual(ctx.fps, 25.0)
        self.assertEqual(ctx.frames(1.01), 25)
        self.assertAlmostEqual(ctx.snap(1.01), 1.0)
        self.assertEqual(ctx.comp()["name"], "Main")
        empty = Context(call=FakeCall({"aeSnapshot": {"comp": None}}))
        self.assertEqual(empty.fps, 30.0)
        with self.assertRaises(SkillError):
            empty.comp()
        ntsc = Context(call=FakeCall({"aeSnapshot": {"comp": {"frameRate": 29.97}}}))
        self.assertEqual(ntsc.fps, 29.97)

    def test_group_one_call_is_one_undo_entry(self):
        HISTORY.items = []   # the history keeps the last 50 only; start empty so the count is exact whatever ran before
        before = len(HISTORY.items)
        fc = FakeCall({"aeSnapshot": SNAP, "aeFade": {"ok": 1}})
        ctx = Context(call=fc)
        with ctx.group("Fade out"):
            ctx.ae("aeFade", {})
        e = HISTORY.items[-1]
        self.assertEqual((e.label, e.steps), ("Fade out", 1))
        self.assertGreater(e.time, 0)
        self.assertEqual(len(HISTORY.items), before + 1)

    def test_group_multi_call_counts_entries_and_stales(self):
        fc = FakeCall({"aeSnapshot": SNAP})
        ctx = Context(call=fc)
        ctx.snapshot()
        with ctx.group("Three things"):
            ctx.change("a"); ctx.change("b", undo_steps=2)
        self.assertEqual(HISTORY.items[-1].steps, 3)
        ctx.snapshot()
        self.assertEqual(fc.names().count("aeSnapshot"), 2)       # group made it stale
        with ctx.group("Dyn"):
            fc.responses["c"] = {"undoSteps": 4}
            ctx.change("c", undo_steps=None)
            ctx.change("d", undo_steps=lambda r: 5)
        self.assertEqual(HISTORY.items[-1].steps, 9)

    def test_group_without_calls_records_nothing_and_error_still_records(self):
        n = len(HISTORY.items)
        ctx = Context(call=FakeCall())
        with ctx.group("empty"):
            pass
        self.assertEqual(len(HISTORY.items), n)
        with self.assertRaises(SkillError):
            with ctx.group("partial"):
                ctx.change("a")
                raise SkillError("later step failed")
        self.assertEqual(HISTORY.items[-1].label, "partial")

    def test_history_is_capped_and_pops(self):
        h = core._History()
        for i in range(60):
            h.push(f"g{i}")
        self.assertEqual(len(h.items), 50)
        self.assertEqual(h.pop().label, "g59")


if __name__ == "__main__":
    unittest.main()
