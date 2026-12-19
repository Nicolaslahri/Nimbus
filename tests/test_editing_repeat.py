"""Repeat skill: recording, again / more / less math, next-clip targeting, all-on-track in one group, expiry."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402
from editing import core, repeat as R  # noqa: E402
from editing.core import SkillError, command, match, run_command, run_tool, tool  # noqa: E402
from editing.testing import FakePremiere as _FakePremiere, make_timeline  # noqa: E402


class FakePremiere(_FakePremiere):
    safety = True       # this module tests the group safety net (snapshots, fingerprints, repeat memory), so keep it on


def tl(**kw):
    return make_timeline(video=[[("A-cam", 0, 5), ("B-cam", 5, 9), ("C-cam", 9, 12)], [("Title", 2, 6)]],
                         audio=[[("A-cam", 0, 5)]], playhead=1.0, **kw)


class Rig:
    """FakePremiere with a selection apply, plus test-only commands/tools that 'change' a value."""

    def __init__(self, timeline=None):
        self.fake = FakePremiere(timeline or tl())
        self.fake.on("nimbusSelectionApply", self.apply)
        self.fake.on("setValue", lambda a: {"ok": True})
        self.ctx_args = {}

    def apply(self, a):
        spec = json.loads(a["specJson"])
        T = self.fake.timeline["tracks"]
        if spec.get("clear"):
            for k in T:
                for t in T[k]:
                    for c in t["clips"]:
                        c["selected"] = False
        for c in spec["clips"]:
            T[c["kind"]][c["track"]]["clips"][c["index"]]["selected"] = True
        n = len(spec["clips"])
        return {"requested": n, "matched": n, "failed": [], "labelsSupported": True, "count": n, "selected": [], "verified": True}

    def ctx(self, **kw):
        return self.fake.context(**kw)

    def select(self, kind, track, index):
        for k in self.fake.timeline["tracks"]:
            for t in self.fake.timeline["tracks"][k]:
                for c in t["clips"]:
                    c["selected"] = False
        self.fake.timeline["tracks"][kind][track]["clips"][index]["selected"] = True


def setup_test_skills():
    @command("zz_louder", r"zz louder(?: (?P<db>\d+))?", examples=[])
    def louder(ctx, db=None):
        with ctx.group("Louder"):
            ctx.change("setValue", {"db": db, "t": [c["name"] for c in ctx.targets()]})
        return f"louder {db}"

    @command("zz_quieter", r"zz quieter(?: (?P<db>\d+))?", examples=[])
    def quieter(ctx, db=None):
        with ctx.group("Quieter"):
            ctx.change("setValue", {"db": db, "dir": "down"})
        return f"quieter {db}"

    @command("zz_opacity", r"zz opacity (?P<value>\d+)", examples=[])
    def opacity(ctx, value):
        with ctx.group("Opacity"):
            ctx.change("setValue", {"opacity": value, "t": [c["name"] for c in ctx.targets()]})
        return f"opacity {value}"

    @command("zz_info", r"zz info", examples=[])
    def info(ctx):
        return "info"

    @command("zz_flag", r"zz flag", examples=[])
    def flag(ctx):
        with ctx.group("Flag"):
            ctx.change("setValue", {"flag": True})
        return "flagged"

    @tool("zz_set", "test tool", {"speed": "number"})
    def zz_set(ctx, speed=1.0, relative=False):
        with ctx.group("Speed"):
            ctx.change("setValue", {"speed": speed})
        return f"speed {speed}"

    R.NUDGE.update({"zz_louder": ("db", "rel", 1.0), "zz_quieter": ("db", "rel", 1.0), "zz_opacity": ("value", "abs", 0.2),
                    "zz_set": ("speed", "abs", 0.2)})
    R.INVERSE.update({"zz_louder": "zz_quieter", "zz_quieter": "zz_louder"})
    R.DEFAULT_VALUE["zz_louder"] = 3.0
    R.LIMITS["zz_opacity"] = (0.0, 100.0)


def teardown_test_skills():
    core.COMMANDS[:] = [c for c in core.COMMANDS if not c.name.startswith("zz_")]
    core.TOOLS.pop("zz_set", None)
    for d in (R.NUDGE, R.INVERSE, R.DEFAULT_VALUE, R.LIMITS):
        for k in [k for k in d if k.startswith("zz_")]:
            d.pop(k)


def run(text, ctx):
    m = match(text)
    assert m, text
    return core.run_command(m[0], m[1], ctx=ctx)


class Base(unittest.TestCase):
    def setUp(self):
        setup_test_skills()
        R.forget()
        core.HISTORY.items.clear()
        self.rig = Rig()
        self.clock = [1000.0]
        self._now = R._now
        R._now = lambda: self.clock[0]

    def tearDown(self):
        R._now = self._now
        teardown_test_skills()
        R.forget()

    def values(self):
        return [a for f, a in self.rig.fake.calls if f == "setValue"]


class Recording(Base):
    def test_records_mutating_and_skips_read_only(self):
        ctx = self.rig.ctx()
        run("zz info", ctx)
        with self.assertRaises(SkillError):
            run("again", self.rig.ctx())
        run("zz opacity 80", self.rig.ctx())
        self.assertEqual(list(R._STATE.values())[0]["name"], "zz_opacity")
        run("zz info", self.rig.ctx())
        self.assertEqual(list(R._STATE.values())[0]["name"], "zz_opacity")

    def test_repeat_commands_are_not_remembered(self):
        run("zz opacity 80", self.rig.ctx())
        run("again", self.rig.ctx())
        self.assertEqual(list(R._STATE.values())[0]["name"], "zz_opacity")
        self.assertEqual(list(R._STATE.values())[0]["args"], {"value": "80"})

    def test_records_targets(self):
        self.rig.select("video", 0, 1)
        run("zz opacity 80", self.rig.ctx())
        t = list(R._STATE.values())[0]["targets"]
        self.assertEqual((t[0]["name"], t[0]["track"], t[0]["start"], t[0]["nodeId"]), ("B-cam", 0, 5.0, "node-B-cam"))

    def test_state_per_sequence_and_expiry(self):
        run("zz opacity 80", self.rig.ctx())
        other = Rig(make_timeline(video=[[("X", 0, 5)]], playhead=1.0))
        other.fake.timeline["id"] = "seq-2"
        with self.assertRaises(SkillError):
            run("again", other.ctx())
        self.clock[0] += 31 * 60
        with self.assertRaises(SkillError) as cm:
            run("again", self.rig.ctx())
        self.assertIn("30 minutes", str(cm.exception))
        self.assertEqual(R._STATE, {})

    def test_tool_is_recorded(self):
        run_tool("zz_set", {"speed": 2}, self.rig.ctx())
        self.assertEqual(list(R._STATE.values())[0]["kind"], "tool")
        out = run_tool("repeat_last", {"mode": "more"}, self.rig.ctx())
        self.assertEqual(self.values()[-1]["speed"], 2.4)
        self.assertIn("a bit more", out)


class Math(Base):
    def test_again_reruns_same_slots_with_echo(self):
        run("zz louder 4", self.rig.ctx())
        out = run("do that again", self.rig.ctx())
        self.assertEqual([v["db"] for v in self.values()], ["4", "4"])
        self.assertTrue(out.startswith("A-cam at 00:00 on V1"), out)
        self.assertIn("again", out)

    def test_relative_more_is_same_delta(self):
        run("zz louder 4", self.rig.ctx())
        run("a bit more", self.rig.ctx())
        run("thoda aur", self.rig.ctx())
        self.assertEqual([v["db"] for v in self.values()], ["4", "4", "4"])

    def test_relative_more_with_no_number_reruns(self):
        run("zz louder", self.rig.ctx())
        run("more", self.rig.ctx())
        self.assertEqual([v["db"] for v in self.values()], [None, None])

    def test_relative_less_uses_inverse_at_half(self):
        run("zz louder 4", self.rig.ctx())
        run("a bit less", self.rig.ctx())
        self.assertEqual(self.values()[-1], {"db": "2", "dir": "down"})
        self.assertEqual(list(R._STATE.values())[0]["name"], "zz_quieter")

    def test_relative_less_with_no_number(self):
        run("zz quieter", self.rig.ctx())
        with self.assertRaises(SkillError) as cm:
            run("less", self.rig.ctx())
        self.assertIn("no number", str(cm.exception))
        run("zz louder", self.rig.ctx())     # default 3 -> 1.5 down
        run("less", self.rig.ctx())
        self.assertEqual(self.values()[-1]["db"], "1.5")

    def test_absolute_more_and_less_twenty_percent(self):
        run("zz opacity 80", self.rig.ctx())
        run("again", self.rig.ctx())
        run("a bit less", self.rig.ctx())
        self.assertEqual([v["opacity"] for v in self.values()], ["80", "80", "64"])
        run("thoda kam", self.rig.ctx())     # steps from the NEW value
        self.assertEqual(self.values()[-1]["opacity"], "51.2")

    def test_absolute_clamps_and_reports_limit(self):
        run("zz opacity 90", self.rig.ctx())
        run("more", self.rig.ctx())
        self.assertEqual(self.values()[-1]["opacity"], "100")
        with self.assertRaises(SkillError) as cm:
            run("more", self.rig.ctx())
        self.assertIn("limit", str(cm.exception))

    def test_no_numeric_slot_says_so(self):
        run("zz flag", self.rig.ctx())
        with self.assertRaises(SkillError) as cm:
            run("a bit more", self.rig.ctx())
        self.assertIn("no number", str(cm.exception))
        self.assertEqual(len(self.values()), 1)

    def test_negative_step_flips_direction(self):
        R.NUDGE["zz_opacity"] = ("value", "abs", -0.2)
        run("zz opacity 50", self.rig.ctx())
        run("more", self.rig.ctx())
        self.assertEqual(self.values()[-1]["opacity"], "40")

    def test_undo_that_and_try(self):
        run("zz opacity 80", self.rig.ctx())
        calls = []
        from editing import undo
        orig = undo.undo_ops
        undo.undo_ops = lambda ctx, scope="last", count=1: calls.append((scope, count)) or "undone"
        try:
            out = run("undo that and try 55", self.rig.ctx())
        finally:
            undo.undo_ops = orig
        self.assertEqual(calls, [("last", 1)])
        self.assertEqual(self.values()[-1]["opacity"], "55")
        self.assertTrue(out.startswith("Undid it."))
        run("a bit less", self.rig.ctx())
        self.assertEqual(self.values()[-1]["opacity"], "44")

    def test_step_args_pure(self):
        self.assertEqual(R.step_args("tool", "zz_set", {"speed": 2}, "less")[1], {"speed": 1.6})
        self.assertEqual(R.step_args("command", "zz_opacity", {"value": "50"}, "more")[1], {"value": "60"})
        self.assertEqual(R.step_args("tool", "gain_adjust", {"by_db": 4}, "less")[1], {"by_db": -2.0})
        self.assertEqual(R.step_args("tool", "gain_adjust", {"set_db": -6}, "more")[1], {"set_db": -4.8})
        self.assertEqual(R.step_args("command", "speed_up", {"amount": "2"}, "less")[0], "speed_slow")
        self.assertEqual(R.step_args("tool", "trim_edge", {"edge": "end", "frames": 10}, "less")[1],
                         {"edge": "end", "frames": 5, "action": "extend", "ripple": True})
        self.assertEqual(R.step_args("command", "transitions_set_length", {"frames": "12"}, "more")[1], {"frames": "14.4"})

    def test_scale_overrides_step(self):
        run_tool("zz_set", {"speed": 2}, self.rig.ctx())
        run_tool("repeat_last", {"mode": "more", "scale": 0.5}, self.rig.ctx())
        self.assertEqual(self.values()[-1]["speed"], 3.0)


class Targeting(Base):
    def test_next_clip_moves_selection_and_playhead(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        out = run("same on the next clip", self.rig.ctx())
        T = self.rig.fake.timeline
        self.assertEqual([c["selected"] for c in T["tracks"]["video"][0]["clips"]], [False, True, False])
        self.assertEqual(T["playhead"], 5.0)
        self.assertEqual(self.values()[-1]["t"], ["B-cam"])
        self.assertTrue(out.startswith("B-cam at 00:05 on V1 on the next clip"), out)
        run("do that to the next clip", self.rig.ctx())
        self.assertEqual(self.values()[-1]["t"], ["C-cam"])
        with self.assertRaises(SkillError) as cm:
            run("do that to the next clip", self.rig.ctx())
        self.assertIn("last clip on V1", str(cm.exception))

    def test_previous_clip(self):
        self.rig.select("video", 0, 2)
        run("zz opacity 80", self.rig.ctx())
        run("same on the previous clip", self.rig.ctx())
        self.assertEqual(self.values()[-1]["t"], ["B-cam"])
        run("same on the previous clip", self.rig.ctx())
        run("same on the previous clip", self.rig.ctx()) if False else None
        with self.assertRaises(SkillError):
            run("same on the previous clip", self.rig.ctx())

    def test_stays_on_same_track(self):
        self.rig.select("video", 1, 0)         # Title, the only clip on V2
        run("zz opacity 80", self.rig.ctx())
        with self.assertRaises(SkillError) as cm:
            run("same on the next clip", self.rig.ctx())
        self.assertIn("V2", str(cm.exception))

    def test_gap_asks_which_clip(self):
        t = make_timeline(video=[[("L", 0, 3), ("R", 7, 9)]], playhead=5.0)
        rig = Rig(t)
        rig.select("video", 0, 0)
        run("zz opacity 80", rig.ctx())
        rig.select("video", 0, 0)
        rig.fake.timeline["tracks"]["video"][0]["clips"][0]["selected"] = False
        with self.assertRaises(SkillError) as cm:
            run("again", rig.ctx())
        msg = str(cm.exception)
        self.assertTrue(msg.startswith("Which clip?"))
        self.assertIn("L on V1", msg)
        self.assertIn("R on V1", msg)
        self.assertEqual(len(rig.fake.called("setValue")), 1)     # nothing was changed

    def test_all_on_track_runs_n_times_in_one_group(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        before = len(core.HISTORY.items)
        progress = []
        ctx = self.rig.ctx(progress=progress.append)
        out = run("do that to all clips on v1", ctx)
        self.assertEqual(len(self.values()), 1 + 3)
        self.assertEqual([v["t"] for v in self.values()[1:]], [["C-cam"], ["B-cam"], ["A-cam"]])   # last clip first
        self.assertEqual(len(core.HISTORY.items), before + 1)          # ONE Nimbus undo unit
        self.assertEqual(core.HISTORY.items[-1][1], 3)                 # covering all three Premiere changes
        self.assertEqual(len(progress), 3)
        self.assertIn("3 clips on V1", out)
        self.assertNotIn("group", ctx.__dict__)
        T = self.rig.fake.timeline
        self.assertEqual([c["selected"] for c in T["tracks"]["video"][0]["clips"]], [True, True, True])   # selection restored
        self.assertEqual(T["playhead"], 1.0)

    def test_all_selected(self):
        T = self.rig.fake.timeline["tracks"]["video"]
        T[0]["clips"][0]["selected"] = True
        T[0]["clips"][2]["selected"] = True
        R._after("command", "zz_opacity", {"value": "70"}, self._steps(self.rig.ctx()), None)
        run("do that to all selected", self.rig.ctx())
        self.assertEqual([v["t"] for v in self.values()], [["C-cam"], ["A-cam"]])

    def _steps(self, ctx):
        ctx.steps = 1
        return ctx

    def test_same_name_and_label_scopes(self):
        t = make_timeline(video=[[("X", 0, 2), ("Y", 2, 4), ("X", 4, 6)]], playhead=0.5)
        rig = Rig(t)
        rig.select("video", 0, 0)
        run("zz opacity 80", rig.ctx())
        run("do that to every clip with the same name", rig.ctx())
        self.assertEqual([v["t"] for v in rig.fake.called("setValue")[1:]], [["X"], ["X"]])
        with self.assertRaises(SkillError):
            run_tool("repeat_last", {"mode": "all", "scope": "nonsense word"}, rig.ctx())

    def test_partial_failure_reports_done_count(self):
        n = [0]

        def flaky(a):
            n[0] += 1
            if n[0] == 3:
                raise SkillError("handle ran out")
            return {"ok": True}
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        self.rig.fake.on("setValue", flaky)
        with self.assertRaises(SkillError) as cm:
            run("do that to all clips on v1", self.rig.ctx())
        self.assertIn("stopped after 2 of 3", str(cm.exception))

    def test_selection_that_does_not_verify_stops_before_editing(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        self.rig.fake.on("nimbusSelectionApply", lambda a: {"requested": 1, "matched": 0, "failed": ["video:0:1"],
                                                            "selected": [], "verified": False})
        with self.assertRaises(SkillError) as cm:
            run("same on the next clip", self.rig.ctx())
        self.assertIn("would not select", str(cm.exception))
        self.assertEqual(len(self.values()), 1)                      # the handler never ran on the wrong clip

    def test_wide_scope_args_are_dropped_for_next_and_all(self):
        seen = []

        @tool("zz_scoped", "scoped test tool", {"scope": "x", "track": "y", "value": "z"})
        def scoped(ctx, scope=None, track=None, value=None):
            seen.append((scope, track, value))
            with ctx.group("Scoped"):
                ctx.change("setValue", {"v": value})
            return "ok"
        try:
            self.rig.select("video", 0, 0)
            run_tool("zz_scoped", {"scope": "track", "track": "V1", "value": 5}, self.rig.ctx())
            run_tool("repeat_last", {"mode": "again"}, self.rig.ctx())
            run_tool("repeat_last", {"mode": "next"}, self.rig.ctx())
            run_tool("repeat_last", {"mode": "all", "scope": "v1"}, self.rig.ctx())
        finally:
            core.TOOLS.pop("zz_scoped", None)
        self.assertEqual(seen[0], ("track", "V1", 5))
        self.assertEqual(seen[1], ("track", "V1", 5))                # again: same scope
        self.assertTrue(all(x == (None, None, 5) for x in seen[2:]), seen)

    def test_ripple_choice_survives_the_opposite_command(self):
        self.assertEqual(R.step_args("command", "trim_off", {"n": "10", "unit": "frames", "edge": "end"}, "less"),
                         ("trim_extend", {"n": "5", "unit": "frames", "edge": "end", "rip": "ripple "}))
        self.assertEqual(R.step_args("command", "trim_off", {"n": "10", "unit": "frames", "edge": "end", "nr": "without ripple"},
                                     "less")[1].get("nr"), " without ripple")
        self.assertEqual(R.step_args("command", "trim_extend", {"n": "10", "unit": "frames"}, "less")[1].get("nr"), " without ripple")
        self.assertEqual(R.step_args("tool", "trim_edge", {"edge": "end", "action": "extend", "frames": 10}, "less")[1],
                         {"edge": "end", "action": "trim", "frames": 5, "ripple": False})

    def test_half_a_second_and_amount_words(self):
        self.assertEqual(R.step_args("command", "transitions_set_length", {"half": "half a second"}, "more")[1], {"secs": "0.6"})
        self.assertEqual(R.set_value("command", "transitions_set_length", {"half": "half a second"}, 1)[1], {"secs": "1"})
        n, a = R.step_args("command", "gain_louder", {"amt": "a lot"}, "less")
        self.assertEqual(n, "gain_quieter")
        self.assertNotIn("amt", a)
        self.assertIn("db", a)

    def test_tools_fades_frames_beat_seconds(self):
        self.assertEqual(R.step_args("tool", "fades_apply", {"frames": 10, "seconds": 3}, "more")[1], {"frames": 12, "seconds": 3})

    def test_try_checks_history_and_clip_before_undoing(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        core.HISTORY.push("Somebody else", 1)                        # another Nimbus edit happened since
        with self.assertRaises(SkillError) as cm:
            run("undo that and try 50", self.rig.ctx())
        self.assertIn("else was done", str(cm.exception))
        self.assertEqual(len(self.values()), 1)

    def test_all_refinds_clips_that_moved(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        T = self.rig.fake.timeline["tracks"]["video"][0]["clips"]
        r = R._row("video", self.rig.fake.timeline["tracks"]["video"][0], T[2])
        r["nodeId"] = None
        T[2]["name"] = "renamed"                                     # something else changed it
        with self.assertRaises(SkillError) as cm:
            R._refind(self.rig.ctx(), r)
        self.assertIn("moved", str(cm.exception))

    def test_tool_modes(self):
        self.rig.select("video", 0, 0)
        run("zz opacity 80", self.rig.ctx())
        run_tool("repeat_last", {"mode": "next"}, self.rig.ctx())
        self.assertEqual(self.values()[-1]["t"], ["B-cam"])
        run_tool("repeat_last", {"mode": "all", "scope": "v1"}, self.rig.ctx())
        self.assertEqual(len(self.values()), 2 + 3)
        with self.assertRaises(SkillError):
            run_tool("repeat_last", {"mode": "bogus"}, self.rig.ctx())


class Hook(Base):
    def test_registered_on_after_run(self):
        self.assertIn(R._after, core.AFTER_RUN)

    def test_wrap_when_core_has_no_after_run_then_unwrap(self):
        import types
        real = R.core
        ns = types.SimpleNamespace(run_command=core.run_command, run_tool=core.run_tool, Context=core.Context,
                                   COMMANDS=core.COMMANDS, TOOLS=core.TOOLS, track=core.track)
        # core.run_command already fires AFTER_RUN: take our hook out so only the wrapper can record
        core.AFTER_RUN.remove(R._after)
        R.core = ns
        try:
            self.assertEqual(R.install(), "wrap")
            self.assertEqual(R.install(), "wrap")                 # idempotent
            m = match("zz opacity 80")
            ns.run_command(m[0], m[1], ctx=self.rig.ctx())
            self.assertEqual(list(R._STATE.values())[0]["args"], {"value": "80"})
            self.assertTrue(getattr(editing, "run_command") is ns.run_command)
            ns.AFTER_RUN = []                                      # core caught up
            R.forget()
            ns.run_command(m[0], m[1], ctx=self.rig.ctx())         # wrapper hands over (this call is not recorded)
            self.assertEqual(R._ORIG, {})
            self.assertIn(R._after, ns.AFTER_RUN)
            self.assertIs(editing.run_command, core.run_command)
        finally:
            R.core = real
            R._ORIG.clear()
            editing.run_command, editing.run_tool = core.run_command, core.run_tool
            if R._after not in core.AFTER_RUN:
                core.AFTER_RUN.append(R._after)

    def test_hook_swallows_errors(self):
        class Bad:
            steps = 1

            def timeline(self):
                raise RuntimeError("boom")
        R._after("command", "zz_opacity", {}, Bad(), None)        # must not raise


class Registry(unittest.TestCase):
    def test_commands_registered_and_examples_route(self):
        names = {c.name for c in editing.COMMANDS if c.module.endswith("repeat")}
        self.assertEqual(names, {"repeat_again", "repeat_more", "repeat_less", "repeat_try", "repeat_next_clip",
                                 "repeat_previous_clip", "repeat_all"})
        for c in editing.COMMANDS:
            if c.module.endswith("repeat"):
                for ex in c.examples:
                    self.assertIs(match(ex)[0], c, ex)
        self.assertIn("repeat_last", editing.TOOLS)

    def test_phrases(self):
        for text, name in [("again", "repeat_again"), ("same again", "repeat_again"), ("ek baar aur", "repeat_again"),
                           ("a bit more", "repeat_more"), ("thoda aur", "repeat_more"), ("less", "repeat_less"),
                           ("thoda kam", "repeat_less"), ("undo that and try 40", "repeat_try"),
                           ("do that to all clips on v2", "repeat_all"), ("do that to all selected", "repeat_all"),
                           ("do that to every clip with the same name", "repeat_all"), ("do that to all blue clips", "repeat_all"),
                           ("same on the previous clip", "repeat_previous_clip")]:
            self.assertEqual(match(text)[0].name, name, text)
        self.assertEqual(match("do that to all blue clips")[1], {"color": "blue"})
        self.assertEqual(match("do that to all clips on v2")[1], {"trk": "v2"})

    def test_does_not_shadow_other_skills(self):
        import premiere
        for c in editing.COMMANDS:
            if c.module.endswith("repeat"):
                for ex in c.examples:
                    self.assertIsNone(premiere.match_quick(ex), ex)
        for text, other in [("undo everything", "undo_everything"), ("redo", "undo_redo"), ("zoom in", "zoom_in"),
                            ("make this louder", "gain_louder"), ("select all", "selection_all")]:
            got = match(text)
            self.assertTrue(got and got[0].name == other, (text, got and got[0].name))


if __name__ == "__main__":
    unittest.main()
