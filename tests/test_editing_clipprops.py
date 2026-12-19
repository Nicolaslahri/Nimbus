"""clipprops: pure logic, command matching, and handlers against FakePremiere (no Premiere needed)."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from editing import clipprops as cp  # noqa: E402
from editing.core import COMMANDS, HISTORY, NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


def fake_apply(fake, fail=None, animated=()):
    """A stand-in for nimbusClipPropsApply: every op succeeds and echoes its value, unless fail[op] gives a reason."""
    fail = fail or {}

    def handler(args):
        spec = json.loads(args["specJson"])
        results, steps = [], 0
        for t in spec["targets"]:
            res = {"kind": t["kind"], "track": t["track"], "clip": t["clip"], "name": "c", "ops": []}
            o = t["ops"]
            if o.get("probeAnimated"):
                n = 2 if (t["track"], t["clip"]) in animated else 0
                res["ops"].append({"op": "animated", "ok": True, "verified": True, "value": n})
                results.append(res)
                continue
            for k, v in o.items():
                if k == "clearKeyframes":
                    continue
                if k in fail:
                    res["ops"].append({"op": k, "ok": False, "verified": False, "reason": fail[k]})
                    continue
                row = {"op": k, "ok": True, "verified": True, "value": v}
                if k in ("flipH", "flipV"):
                    row["added"] = True
                if k == "crop":
                    row["op"] = "crop"
                if k == "cropReset":
                    row["op"] = "crop"
                res["ops"].append(row)
                steps += 2 if row.get("added") else 1
            results.append(res)
        return {"results": results, "steps": steps}
    fake.on("nimbusClipPropsApply", handler)


def setup(selected=("A",), text="", **kw):
    clips = [("A", 0, 5), ("B", 5, 9), ("C", 9, 12)]
    tl = make_timeline(video=[clips], audio=[[("A", 0, 5)]], selected=selected, playhead=1.0)
    fake = FakePremiere(tl)
    fake_apply(fake, **kw)
    return fake, fake.context(text=text)


def last_ops(fake):
    return json.loads(fake.called("nimbusClipPropsApply")[-1]["specJson"])["targets"]


class Pure(unittest.TestCase):
    def test_blend_parsing(self):
        self.assertEqual(cp.parse_blend("multiply"), "Multiply")
        self.assertEqual(cp.parse_blend("Linear Dodge"), "Linear Dodge (Add)")
        self.assertEqual(cp.parse_blend("add"), "Linear Dodge (Add)")
        self.assertEqual(cp.parse_blend("screen mode"), "Screen")
        with self.assertRaises(SkillError):
            cp.parse_blend("sparkly")

    def test_label_parsing(self):
        self.assertEqual(cp.parse_label("Blue"), (9, "Blue"))
        self.assertEqual(cp.parse_label("red"), (6, "Rose"))
        self.assertEqual(cp.parse_label("mango"), (7, "Mango"))
        self.assertEqual(cp.parse_label(15), (15, "Yellow"))
        with self.assertRaises(SkillError):
            cp.parse_label("chartreuse")

    def test_fit_scale(self):
        self.assertEqual(cp.fit_scale("fit", 1920, 1080, 3840, 2160), 50.0)
        self.assertEqual(cp.fit_scale("fit", 1920, 1080, 1080, 1920), 56.25)   # portrait phone clip
        self.assertEqual(cp.fit_scale("fill", 1920, 1080, 1080, 1920), 177.78)
        self.assertEqual(cp.fit_scale("stretch", 1920, 1080, 960, 1080), (200.0, 100.0))

    def test_pct_limits(self):
        self.assertEqual(cp.pct("half", "x", 0, 100), 0.5)
        with self.assertRaises(SkillError):
            cp.pct(150, "opacity")
        with self.assertRaises(SkillError):
            cp.pct("lots", "opacity")

    def test_report_honest(self):
        res = [{"ops": [{"op": "opacity", "ok": True, "verified": True}]},
               {"ops": [{"op": "opacity", "ok": False, "reason": "animated"}]},
               {"ops": [{"op": "opacity", "ok": True, "verified": False}]}]
        msg = cp.report(res, [("opacity", "opacity to 50%")])
        self.assertIn("opacity to 50% on 1 clip", msg)
        self.assertIn("has keyframes", msg)
        self.assertIn("could not confirm", msg)
        with self.assertRaises(SkillError):
            cp.report([{"ops": [{"op": "opacity", "ok": False, "reason": "x"}]}], [("opacity", "p")])


class Matching(unittest.TestCase):
    def test_every_example_routes_to_its_command(self):
        n = 0
        for c in [c for c in COMMANDS if c.module == cp.__name__]:
            for ex in c.examples:
                m = match(ex)
                self.assertIsNotNone(m, f"{ex!r} matched nothing")
                self.assertEqual(m[0].name, c.name, f"{ex!r} went to {m[0].name}")
                n += 1
        self.assertGreater(n, 30)

    def test_slots(self):
        c, s = match("set opacity to 50%")
        self.assertEqual((c.name, s), ("clipprops_opacity", {"value": "50"}))
        c, s = match("crop the left edge by 10 percent")
        self.assertEqual((c.name, s["side"], s["value"]), ("clipprops_crop", "left", "10"))
        c, s = match("rotate this clip 15 degrees counterclockwise")
        self.assertEqual(s, {"deg": "15", "dir": "counterclockwise"})
        c, s = match("flip it vertically")
        self.assertEqual(s, {"axis": "vertically"})
        self.assertEqual(match("flip it")[0].name, "clipprops_flip")

    def test_not_stealing_other_phrases(self):
        for t in ("add marker", "cut here", "mark in", "go to start", "save project", "show the timeline", "undo"):
            m = match(t)
            self.assertTrue(m is None or not m[0].name.startswith("clipprops_"), t)


class Handlers(unittest.TestCase):
    def test_opacity_selected_clip(self):
        fake, ctx = setup()
        before = len(HISTORY.items)
        out = run_command(*match("set opacity to 40"), ctx=ctx)
        self.assertEqual(out, "Set opacity to 40% on 1 clip")
        t = last_ops(fake)
        self.assertEqual(len(t), 1)
        self.assertEqual((t[0]["kind"], t[0]["track"], t[0]["clip"], t[0]["ops"]), ("video", 0, 0, {"opacity": 40.0}))
        self.assertEqual(len(HISTORY.items), before + 1)
        self.assertLessEqual(len([c for c in fake.calls if c[0] not in ("nimbusTimeline", "getPlayheadPosition")]), 1)

    def test_locked_track_is_not_touched(self):
        fake, ctx = setup()
        fake.timeline["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError) as e:
            run_command(*match("set opacity to 40"), ctx=ctx)
        self.assertIn("locked", str(e.exception))
        self.assertFalse(fake.called("nimbusClipPropsApply"))

    def test_playhead_clip_when_nothing_selected(self):
        fake, ctx = setup(selected=())
        run_command(*match("opacity 20 percent"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["clip"], 0)   # playhead 1.0 sits in clip A

    def test_transparent_inverts(self):
        fake, ctx = setup()
        run_command(*match("make it 40% transparent"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"]["opacity"], 60.0)

    def test_rotate_relative_and_direction(self):
        fake, ctx = setup()
        out = run_command(*match("rotate it 90 degrees"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"rotateBy": 90.0})
        self.assertIn("90 degrees clockwise", out)
        run_command(*match("rotate this clip 15 degrees counterclockwise"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"rotateBy": -15.0})
        run_command(*match("rotate left"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"rotateBy": -90})

    def test_rotation_absolute(self):
        fake, ctx = setup()
        run_command(*match("set rotation to 45"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"rotation": 45.0})

    def test_flip_message(self):
        fake, ctx = setup()
        self.assertEqual(run_command(*match("flip it horizontally"), ctx=ctx), "Flipped 1 clip horizontally")
        self.assertEqual(last_ops(fake)[0]["ops"], {"flipH": True})
        run_command(*match("flip this vertically"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"flipV": True})

    def test_flip_already_flipped(self):
        fake, ctx = setup()
        fake.on("nimbusClipPropsApply", lambda a: {"results": [{"kind": "video", "track": 0, "clip": 0, "ops": [
            {"op": "flipH", "ok": True, "verified": True, "already": True}]}], "steps": 0})
        out = run_command(*match("flip it horizontally"), ctx=ctx)
        self.assertIn("Already flipped", out)

    def test_crop_sides(self):
        fake, ctx = setup()
        run_command(*match("crop left 10 percent"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"crop": {"left": 10.0}})
        run_command(*match("crop 5% on all sides"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"]["crop"], {"left": 5.0, "right": 5.0, "top": 5.0, "bottom": 5.0})
        run_command(*match("reset crop"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"cropReset": True})

    def test_crop_rejects_everything_gone(self):
        fake, ctx = setup()
        with self.assertRaises(SkillError):
            cp.crop(ctx, {"left": 60, "right": 50})
        with self.assertRaises(SkillError):
            cp.crop(ctx, {"top": 120})

    def test_blend(self):
        fake, ctx = setup()
        out = run_command(*match("set blend mode to multiply"), ctx=ctx)
        self.assertIn("Multiply", out)
        self.assertEqual(last_ops(fake)[0]["ops"], {"blend": "Multiply"})
        run_command(*match("make it overlay mode"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"blend": "Overlay"})

    def test_blend_unknown_is_a_clear_error(self):
        fake, ctx = setup()
        with self.assertRaises(SkillError) as e:
            run_command(*match("set blend mode to sparkly"), ctx=ctx)
        self.assertIn("blend mode", str(e.exception))
        self.assertFalse(fake.called("nimbusClipPropsApply"))

    def test_enable_disable_cover_audio_too(self):
        fake, ctx = setup(selected=("A",))
        out = run_command(*match("disable this clip"), ctx=ctx)
        t = last_ops(fake)
        self.assertEqual(sorted(x["kind"] for x in t), ["audio", "video"])   # linked A is selected on both tracks
        self.assertTrue(out.startswith("Disabled"))
        self.assertEqual(t[0]["ops"], {"enabled": False})
        run_command(*match("enable this clip"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"enabled": True})

    def test_rename_keeps_capitals(self):
        fake, ctx = setup()
        ctx.text = "Rename this clip to Interview A"
        out = run_command(*match(ctx.text), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"name": "Interview A"})
        self.assertEqual(out, "Renamed 1 clip to Interview A")

    def test_rename_many_numbers_them(self):
        fake, ctx = setup(selected=("A", "B"))
        out = cp.rename(ctx, "Shot")
        names = [t["ops"]["name"] for t in last_ops(fake)]
        self.assertEqual(names, ["Shot 01", "Shot 02"])
        self.assertIn("01", out)

    def test_label(self):
        fake, ctx = setup()
        out = run_command(*match("label this clip blue"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"label": 9})
        self.assertIn("Blue", out)
        run_command(*match("label it red"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"], {"label": 6})

    def test_fit_uses_sequence_size(self):
        fake, ctx = setup()
        out = run_command(*match("scale to frame size"), ctx=ctx)
        f = last_ops(fake)[0]["ops"]["fit"]
        self.assertEqual((f["mode"], f["seqW"], f["seqH"]), ("fit", 1920.0, 1080.0))
        self.assertIn("1920x1080", out)
        run_command(*match("fill the frame"), ctx=ctx)
        self.assertEqual(last_ops(fake)[0]["ops"]["fit"]["mode"], "fill")

    def test_fit_falls_back_to_probing_the_file(self):
        fake, ctx = setup()
        calls = []

        def handler(args):
            t = json.loads(args["specJson"])["targets"]
            calls.append(t)
            row = {"op": "fit", "ok": True, "verified": True, "value": 50}
            if "srcW" not in t[0]["ops"]["fit"]:
                row = {"op": "fit", "ok": False, "verified": False, "reason": "nosource"}
            return {"results": [{"kind": "video", "track": 0, "clip": 0, "ops": [row]}], "steps": 1}
        fake.on("nimbusClipPropsApply", handler)
        orig = cp._probe_size
        cp._probe_size = lambda p: (3840, 2160)
        try:
            out = run_command(*match("set to frame size"), ctx=ctx)
        finally:
            cp._probe_size = orig
        self.assertEqual(len(calls), 2)
        self.assertEqual((calls[1][0]["ops"]["fit"]["srcW"], calls[1][0]["ops"]["fit"]["srcH"]), (3840, 2160))
        self.assertIn("Scaled 1 clip", out)

    def test_fit_gives_up_cleanly(self):
        fake, ctx = setup()
        fake.on("nimbusClipPropsApply", lambda a: {"results": [{"kind": "video", "track": 0, "clip": 0, "ops": [
            {"op": "fit", "ok": False, "reason": "nosource"}]}], "steps": 0})
        orig = cp._probe_size
        cp._probe_size = lambda p: None
        try:
            with self.assertRaises(SkillError) as e:
                run_command(*match("scale to frame size"), ctx=ctx)
        finally:
            cp._probe_size = orig
        self.assertIn("source size", str(e.exception))

    def test_reset_motion(self):
        fake, ctx = setup()
        out = run_command(*match("reset motion"), ctx=ctx)
        self.assertIn("Reset motion on 1 clip", out)
        self.assertTrue(last_ops(fake)[0]["ops"]["resetMotion"])

    def test_reset_asks_before_deleting_keyframes(self):
        fake, ctx = setup(animated=[(0, 0)])
        with self.assertRaises(NeedsApproval) as e:
            run_command(*match("reset motion"), ctx=ctx)
        self.assertIn("keyframes", e.exception.summary)
        ok = fake.context(approved=True)
        run_command(*match("reset motion"), ctx=ok)
        self.assertTrue(last_ops(fake)[0]["ops"]["clearKeyframes"])

    def test_failures_are_reported_not_hidden(self):
        fake, ctx = setup(fail={"opacity": "animated"})
        with self.assertRaises(SkillError) as e:
            run_command(*match("set opacity to 50"), ctx=ctx)
        self.assertIn("keyframes", str(e.exception))

    def test_many_clips_need_approval(self):
        tl = make_timeline(video=[[(f"c{i}", i, i + 1) for i in range(40)]])
        fake = FakePremiere(tl)
        fake_apply(fake)
        with self.assertRaises(NeedsApproval):
            run_tool("clipprops_set", {"opacity": 50, "scope": "all"}, fake.context())
        out = run_tool("clipprops_set", {"opacity": 50, "scope": "all"}, fake.context(approved=True))
        self.assertIn("40 clips", out)

    def test_track_scope(self):
        tl = make_timeline(video=[[("a", 0, 1)], [("b", 0, 1), ("c", 1, 2)]])
        fake = FakePremiere(tl)
        fake_apply(fake)
        run_tool("clipprops_set", {"opacity": 10, "scope": "v2"}, fake.context())
        self.assertEqual([(t["track"], t["clip"]) for t in last_ops(fake)], [(1, 0), (1, 1)])
        with self.assertRaises(SkillError):
            run_tool("clipprops_set", {"opacity": 10, "scope": "v9"}, fake.context())

    def test_tool_combines_properties_in_one_call(self):
        fake, ctx = setup()
        out = run_tool("clipprops_set", {"opacity": 70, "blend": "screen", "rotate_by": 10, "crop_left": 5, "label": "green"}, ctx)
        self.assertEqual(len(fake.called("nimbusClipPropsApply")), 1)
        o = last_ops(fake)[0]["ops"]
        self.assertEqual((o["opacity"], o["blend"], o["rotateBy"], o["crop"], o["label"]), (70.0, "Screen", 10.0, {"left": 5.0}, 13))
        self.assertIn("opacity to 70%", out)

    def test_tool_needs_something(self):
        fake, ctx = setup()
        with self.assertRaises(SkillError):
            run_tool("clipprops_set", {}, ctx)

    def test_undo_steps_follow_the_real_count(self):
        fake, ctx = setup()
        HISTORY.items.clear()
        run_tool("clipprops_set", {"opacity": 70, "flip": "horizontal"}, ctx)
        self.assertEqual(HISTORY.items[-1][1], 3)   # opacity (1) + flip effect added (2)

    def test_info_formats(self):
        fake, ctx = setup()
        fake.on("nimbusClipPropsRead", {"clips": [{"name": "A", "enabled": True, "opacity": 80, "blend": "Normal", "scale": 100,
                                                   "rotation": 0, "crop": {"left": 5, "right": 0, "top": 0, "bottom": 0}, "flipH": True}]})
        out = run_tool("clipprops_info", {}, ctx)
        self.assertIn("opacity 80%", out)
        self.assertIn("flipped H", out)


if __name__ == "__main__":
    unittest.main()
