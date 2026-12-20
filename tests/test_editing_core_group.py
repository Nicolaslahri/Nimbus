"""editing/core.py: group = unit of safety (snapshot on enter, fingerprints, measured steps), AFTER_RUN hooks, describe, bridge."""
import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import core  # noqa: E402
from editing.core import AFTER_RUN, HISTORY, Context, Entry, SkillError, entry_of, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere as _FakePremiere, make_timeline  # noqa: E402


class FakePremiere(_FakePremiere):
    safety = True       # this module tests the group safety net (snapshots, fingerprints, repeat memory), so keep it on


def base_tl():
    return make_timeline(video=[[("A-cam", 12, 20), ("B", 20, 25)]], audio=[[("A-cam", 12, 20)]], fps=25)


class Snap:
    def __init__(self):
        self.ensured = []
        self.fail = False

    def ensure(self, ctx, label, bulk=False):
        if self.fail:
            raise RuntimeError("clone failed")
        self.ensured.append(label)
        return f"s{len(self.ensured)}"

    def restore(self, ctx, snapshot_id=None):
        return "ok"


class Base(unittest.TestCase):
    def setUp(self):
        HISTORY.items = []
        self.fake = FakePremiere(timeline=base_tl())
        self.hits = []
        self.saved = sys.modules.get("editing.snapshot")
        self.had_attr = hasattr(editing, "snapshot")
        sys.modules["editing.snapshot"] = None          # default: module absent
        if self.had_attr:
            self._attr = editing.snapshot
            del editing.snapshot
        self.undo_steps = 1

        def edit(a):
            c = self.fake.timeline["tracks"]["video"][0]["clips"]
            c[0]["end"] += 1
            return {"undoSteps": self.undo_steps} if self.undo_steps is not None else {}
        self.fake.on("edit", edit)
        self._hooks = list(AFTER_RUN)               # other modules register hooks too (repeat, capabilities): restore them
        del AFTER_RUN[:]
        self.addCleanup(self._restore)

    def _restore(self):
        AFTER_RUN[:] = self._hooks
        if self.saved is None:
            sys.modules.pop("editing.snapshot", None)
        else:
            sys.modules["editing.snapshot"] = self.saved
        if hasattr(editing, "snapshot") and not self.had_attr:
            del editing.snapshot
        if self.had_attr:
            editing.snapshot = self._attr

    def use_snap(self):
        snap = Snap()
        sys.modules["editing.snapshot"] = snap
        editing.snapshot = snap
        return snap


class GroupRecording(Base):
    def test_entry_has_snapshot_and_fingerprints_and_old_readers_work(self):
        snap = self.use_snap()
        ctx = self.fake.context()
        with ctx.group("Fade out"):
            ctx.change("edit", undo_steps=1)
        e = HISTORY.items[-1]
        self.assertEqual(snap.ensured, ["Fade out"])
        self.assertEqual(e[0], "Fade out")
        self.assertEqual(e[1], 1)
        self.assertEqual(e[3], "s1")
        self.assertTrue(e[4] and e[5] and e[4] != e[5])                # before != after: the edit changed the timeline
        self.assertEqual(e.as_tuple()[:3], (e[0], e[1], e[2]))
        for label, steps, ts in HISTORY.items:                          # the old 3-tuple reader
            self.assertEqual((label, steps), ("Fade out", 1))
        self.assertEqual(e[:2], ("Fade out", 1))
        self.assertEqual(entry_of(("x", 2, 3.0)).snapshot_id, None)
        self.assertIsInstance(entry_of(("x", 2, 3.0, "s9", "a", "b")), Entry)
        self.assertEqual(entry_of(("x", 2, 3.0, "s9", "a", "b"))[5], "b")

    def test_entry_survives_copy(self):
        e = Entry("x", 2, 3.0, "s9", "a", "b", True)
        for c in (copy.copy(e), copy.deepcopy(e)):
            self.assertEqual((c.as_tuple(), c.inexact), (e.as_tuple(), True))

    def test_stopped_group_still_records_after_fingerprint(self):
        ctx = self.fake.context()
        with self.assertRaises(SkillError):
            with ctx.group("Cut"):
                ctx.change("edit")
                ctx.stopped = lambda: True                    # the user pressed stop mid-operation
                ctx.pp("edit")
        e = HISTORY.items[-1]
        self.assertEqual(e[1], 1)
        self.assertTrue(e.fp_after, "the group must still read the timeline back to record where it left it")

    def test_no_snapshot_module_still_records(self):
        ctx = self.fake.context()
        with ctx.group("Cut"):
            ctx.change("edit")
        self.assertIsNone(HISTORY.items[-1].snapshot_id)
        self.assertEqual(HISTORY.items[-1][1], 1)

    def test_snapshot_failure_never_fails_the_edit(self):
        snap = self.use_snap()
        snap.fail = True
        ctx = self.fake.context()
        with ctx.group("Cut"):
            ctx.change("edit")
        self.assertEqual(len(HISTORY.items), 1)
        self.assertIsNone(HISTORY.items[-1].snapshot_id)

    def test_snapshot_false_and_nested_groups(self):
        snap = self.use_snap()
        ctx = self.fake.context()
        with ctx.group("Quiet", snapshot=False):
            ctx.change("edit")
        self.assertEqual(snap.ensured, [])
        with ctx.group("Outer"):
            with ctx.group("Inner"):
                ctx.change("edit")
        self.assertEqual(snap.ensured, ["Outer"])                      # only the outermost group snapshots

    def test_empty_group_records_nothing(self):
        snap = self.use_snap()
        ctx = self.fake.context()
        with ctx.group("Nothing"):
            pass
        self.assertEqual(HISTORY.items, [])
        self.assertEqual(snap.ensured, ["Nothing"])                    # ensure itself dedupes by fingerprint

    def test_failure_inside_group_propagates_and_keeps_partial_steps(self):
        ctx = self.fake.context()
        with self.assertRaises(SkillError):
            with ctx.group("Half"):
                ctx.change("edit")
                raise SkillError("boom")
        self.assertEqual(HISTORY.items[-1][:2], ("Half", 1))


class MeasuredSteps(Base):
    def test_measured_beats_estimate_and_marks_inexact(self):
        self.undo_steps = 3
        ctx = self.fake.context()
        with ctx.group("Big"):
            ctx.change("edit", undo_steps=1)
        e = HISTORY.items[-1]
        self.assertEqual(e[1], 3)
        self.assertTrue(e.inexact)

    def test_agreeing_estimate_is_exact(self):
        self.undo_steps = 2
        ctx = self.fake.context()
        with ctx.group("Two"):
            ctx.change("edit", undo_steps=2)
        self.assertFalse(HISTORY.items[-1].inexact)

    def test_none_and_callable_and_missing_measurement(self):
        self.undo_steps = 4
        ctx = self.fake.context()
        with ctx.group("None"):
            ctx.change("edit", undo_steps=None)
        self.assertEqual((HISTORY.items[-1][1], HISTORY.items[-1].inexact), (4, False))
        with ctx.group("Callable"):
            ctx.change("edit", undo_steps=lambda r: 2)
        self.assertEqual((HISTORY.items[-1][1], HISTORY.items[-1].inexact), (4, True))
        self.undo_steps = None                                         # the host did not measure: the estimate stands
        with ctx.group("Estimate"):
            ctx.change("edit", undo_steps=5)
        self.assertEqual((HISTORY.items[-1][1], HISTORY.items[-1].inexact), (5, False))

    def test_inexact_flag_does_not_leak_into_next_group(self):
        self.undo_steps = 3
        ctx = self.fake.context()
        with ctx.group("Off"):
            ctx.change("edit", undo_steps=1)
        self.undo_steps = 1
        with ctx.group("Fine"):
            ctx.change("edit", undo_steps=1)
        self.assertFalse(HISTORY.items[-1].inexact)


class Hooks(Base):
    def setUp(self):
        super().setUp()
        self.cmd = core.Command("t_hook_cmd", [r"hook me"], lambda ctx: "done it", [], "tests")
        if "t_hook_tool" not in core.TOOLS:
            core.tool("t_hook_tool", "test tool", {"x": "n"})(lambda ctx, x=1: f"x={x}")
        self.addCleanup(lambda: core.TOOLS.pop("t_hook_tool", None))

    def test_hooks_fire_once_with_kind_name_args_ctx_result(self):
        AFTER_RUN.append(lambda *a: self.hits.append(a))
        ctx = self.fake.context()
        self.assertEqual(run_command(self.cmd, {}, ctx=ctx), "done it")
        self.assertEqual(run_tool("t_hook_tool", {"x": 3, "junk": 1}, ctx=ctx), "x=3")
        self.assertEqual(len(self.hits), 2)
        self.assertEqual(self.hits[0], ("command", "t_hook_cmd", {}, ctx, "done it"))
        self.assertEqual(self.hits[1][:2], ("tool", "t_hook_tool"))
        self.assertEqual(self.hits[1][2], {"x": 3, "junk": 1})
        self.assertIs(self.hits[1][3], ctx)
        self.assertEqual(self.hits[1][4], "x=3")

    def test_failing_hook_is_logged_not_raised_and_others_still_run(self):
        def bad(*a):
            raise RuntimeError("hook broke")
        AFTER_RUN.extend([bad, lambda *a: self.hits.append(a)])
        with self.assertLogs("nimbus.editing", level="WARNING") as lg:
            self.assertEqual(run_command(self.cmd, {}, ctx=self.fake.context()), "done it")
        self.assertIn("hook broke", "\n".join(lg.output))
        self.assertEqual(len(self.hits), 1)

    def test_no_hook_when_the_skill_fails(self):
        AFTER_RUN.append(lambda *a: self.hits.append(a))
        def fail(ctx):
            raise SkillError("nope")
        bad = core.Command("t_bad", [r"x"], fail, [], "tests")
        with self.assertRaises(SkillError):
            run_command(bad, {}, ctx=self.fake.context())
        with self.assertRaises(SkillError):
            run_tool("does_not_exist", {}, ctx=self.fake.context())
        self.assertEqual(self.hits, [])


class DescribeAndBridge(Base):
    def test_describe(self):
        ctx = self.fake.context()
        self.assertEqual(ctx.describe({"name": "A-cam", "start": 12.0, "track": 0, "trackType": "video"}), "A-cam at 00:12 on V1")
        self.assertEqual(ctx.describe({"name": "VO", "start": 75.0, "track": 1, "trackType": "audio"}), "VO at 01:15 on A2")
        self.assertEqual(ctx.describe({"name": "B", "start": 12.2}), "B at 00:12+5f")        # 25 fps: 0.2 s = 5 frames
        self.assertEqual(ctx.describe({"name": "Long", "start": 3725.0, "track": 0}), "Long at 1:02:05 on V1")

    def test_describe_from_selected_target(self):
        tl = make_timeline(video=[[("A-cam", 12, 20)]], selected=("A-cam",), fps=25)
        ctx = FakePremiere(timeline=tl).context()
        self.assertEqual(ctx.describe(ctx.targets()[0]), "A-cam at 00:12 on V1")

    def test_pp_batch_timeline_go_through_the_bridge(self):
        ctx = self.fake.context()
        seen = []

        class B:
            def evaluate(s, fn, args=None, timeout=30.0):
                seen.append((fn, timeout))
                return self_fake(fn, args)
        self_fake = lambda fn, args: self.fake(fn, args)
        ctx._bridge = B()
        ctx.timeline(fresh=True)
        ctx.pp("edit", {}, timeout=7)
        ctx.batch([("edit", {})])
        self.assertEqual([f for f, _ in seen], ["nimbusTimeline", "edit", "nimbusBatch"])
        self.assertEqual(seen[1][1], 7)

    def test_explicit_call_uses_that_call_not_cep(self):
        ctx = self.fake.context()
        self.assertEqual(type(ctx.bridge).__name__, "_CallBridge")
        self.assertEqual(ctx.bridge.timeline()["name"], "Sequence 01")

    def test_default_context_prefers_cep_bridge_when_importable(self):
        built = []

        class Cep:
            def __init__(s):
                built.append(1)

            def evaluate(s, fn, args=None, timeout=30.0):
                return {"fn": fn}
        mod = type(sys)("editing.bridge")
        mod.CepBridge = Cep
        saved = sys.modules.get("editing.bridge")
        sys.modules["editing.bridge"] = mod
        try:
            ctx = Context()
            self.assertEqual(ctx.pp("ping"), {"fn": "ping"})
            self.assertEqual(built, [1])
        finally:
            if saved is None:
                sys.modules.pop("editing.bridge", None)
            else:
                sys.modules["editing.bridge"] = saved

    def test_default_context_falls_back_when_bridge_missing(self):
        saved = sys.modules.get("editing.bridge")
        sys.modules["editing.bridge"] = None
        try:
            self.assertEqual(type(Context().bridge).__name__, "_CallBridge")
        finally:
            if saved is None:
                sys.modules.pop("editing.bridge", None)
            else:
                sys.modules["editing.bridge"] = saved

    def test_public_names_kept(self):
        for n in ("command", "tool", "Context", "HISTORY", "NUM", "TRACK", "num", "track", "run_command", "run_tool", "find_tools", "GUIDE"):
            self.assertTrue(hasattr(core, n), n)


if __name__ == "__main__":
    unittest.main()
