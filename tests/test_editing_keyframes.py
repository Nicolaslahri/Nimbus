"""Keyframes skill: pure planning logic, handlers against FakePremiere, and the instant commands."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import premiere  # noqa: E402
from editing import core  # noqa: E402
from editing import keyframes as kf  # noqa: E402
from editing.core import NeedsApproval, SkillError  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


_TMP = tempfile.mkdtemp(prefix="kf-caps-")
os.environ["NIMBUS_PREMIERE_CAPS"] = os.path.join(_TMP, "premiere-caps.json")      # report() must never touch the real table
os.environ["NIMBUS_CAPS_AUTOPROBE"] = "0"


def say(text, ctx):
    got = core.match(text)
    assert got, f"{text!r} matched nothing"
    return core.run_command(got[0], got[1], ctx=ctx), got[0].name


def one_clip(playhead=5.0, selected=("A",), fps=30.0, extra=None, audio=True):
    row = {"name": "A", "start": 0.0, "end": 10.0, "inPoint": 2.0, "outPoint": 12.0}
    row.update(extra or {})
    return make_timeline(video=[[row]], audio=[[("A", 0, 10)]] if audio else None, playhead=playhead, selected=selected, fps=fps)


def ease_ok(args):
    return {"style": args["style"], "added": 6, "properties": [{"component": "Motion", "property": args["prop"], "segments": 1, "added": 6,
                                                                  "skipped": "", "errors": [], "keys": 8}],
            "ops": 20, "verified": True, "order": "tv_first", "timeBase": "media", "readbackProof": None}


def set_ok(args):
    keys = json.loads(args["keysJson"])
    return {"component": "Motion", "property": args["prop"], "added": len(keys), "failed": [], "verified": True,
            "ops": 1 + 2 * len(keys), "keys": keys, "order": "tv_first", "timeBase": "media", "readbackProof": None}


class Pure(unittest.TestCase):
    def test_resolve_prop(self):
        self.assertEqual(kf.resolve_prop("zoom")[0], "scale")
        self.assertEqual(kf.resolve_prop("Fade")[0], "opacity")
        self.assertEqual(kf.resolve_prop("audio level")[1], "audio")
        self.assertEqual(kf.resolve_prop("anchor")[0], "anchor point")
        self.assertEqual(kf.resolve_prop("Gaussian Blur:Blurriness")[0], "Gaussian Blur:Blurriness")
        self.assertIsNone(kf.resolve_prop(None))
        self.assertIsNone(kf.resolve_prop("all"))

    def test_norm_value(self):
        self.assertIsNone(kf.norm_value(None))
        self.assertIsNone(kf.norm_value("current"))
        self.assertEqual(kf.norm_value("110%"), 110.0)
        self.assertEqual(kf.norm_value("45 degrees"), 45.0)
        self.assertEqual(kf.norm_value("x1.15"), {"mul": 1.15})
        self.assertEqual(kf.norm_value("+10"), {"add": 10.0})
        self.assertEqual(kf.norm_value("0.4, 0.6"), [0.4, 0.6])
        self.assertEqual(kf.norm_value({"dx": 0.1, "junk": 3}), {"dx": 0.1})
        with self.assertRaises(SkillError):
            kf.norm_value("banana")

    def test_resolve_times(self):
        clip = {"start": 4.0, "end": 14.0}
        fps = 25.0
        self.assertEqual(kf.resolve_times("start", clip, 0, fps), [4.0])
        self.assertEqual(kf.resolve_times("end", clip, 0, fps), [13.96])      # last frame, not the exclusive end
        self.assertEqual(kf.resolve_times("edges", clip, 0, fps), [4.0, 13.96])
        self.assertEqual(kf.resolve_times("playhead", clip, 6.013, fps), [6.0])
        self.assertEqual(kf.resolve_times("playhead", clip, 20, fps), [])      # playhead not over this clip
        self.assertEqual(kf.resolve_times(None, clip, 6, fps), [6.0])
        self.assertEqual(kf.resolve_times("1, 3.5", clip, 0, fps), [5.0, 7.52])  # seconds from clip start, snapped to the 25 fps grid
        self.assertEqual(kf.resolve_times(2, clip, 0, fps), [6.0])
        with self.assertRaises(SkillError):
            kf.resolve_times("50", clip, 0, fps)
        with self.assertRaises(SkillError):
            kf.resolve_times("sometime", clip, 0, fps)

    def test_plan_animation(self):
        clip = {"start": 0.0, "end": 10.0}
        k = kf.plan_animation(clip, 30.0, 100, "x1.2")
        self.assertEqual([x["time"] for x in k], [0.0, round(10 - 1 / 30, 10)] if False else [0.0, k[1]["time"]])
        self.assertAlmostEqual(k[1]["time"], 10 - 1 / 30, places=6)
        self.assertEqual(k[1]["value"], {"mul": 1.2})
        k = kf.plan_animation(clip, 30.0, None, 50, over="first", seconds=2)
        self.assertEqual((k[0]["time"], k[1]["time"], k[0]["value"]), (0.0, 2.0, None))
        k = kf.plan_animation(clip, 30.0, 0, 100, over="last", seconds=3)
        self.assertAlmostEqual(k[0]["time"], 10 - 1 / 30 - 3, places=2)
        with self.assertRaises(SkillError):
            kf.plan_animation({"start": 0, "end": 0.01}, 30.0, 0, 1)
        with self.assertRaises(SkillError):
            kf.plan_animation(clip, 30.0, 0, 1, over="sideways")

    def test_ease_selection_mirrors_the_host_rule(self):
        self.assertEqual(kf.ease_selection(4, "both"), [0, 1, 2, 3])
        self.assertEqual(kf.ease_selection(4, "in"), [1, 2, 3])
        self.assertEqual(kf.ease_selection(4, "out"), [0, 1, 2])
        self.assertEqual(kf.ease_selection(1, "in"), [0])

    def test_ramp_points(self):
        for style in kf.RAMP_STYLES:
            for d in (1.0, 2.5, 6.0, 30.0):
                pts = kf.ramp_points(style, d, 25, 300)
                self.assertEqual(pts[0][0], 0)
                self.assertAlmostEqual(pts[-1][0], d, places=3, msg=style)
                times = [t for t, _ in pts]
                self.assertEqual(times, sorted(set(times)), f"{style} {d}")
                self.assertTrue(all(s > 0 for _, s in pts))
        dip = kf.ramp_points("dip", 10, 20)
        self.assertEqual(min(s for _, s in dip), 20)
        self.assertEqual(dip[0][1], dip[-1][1])
        self.assertEqual(kf.ramp_points("ramp_up", 10, 25, 400)[-1][1], 400)
        with self.assertRaises(SkillError):
            kf.ramp_points("sideways", 5)

    def test_ramp_source_used(self):
        self.assertAlmostEqual(kf.ramp_source_used([(0, 100), (10, 100)]), 10)
        self.assertAlmostEqual(kf.ramp_source_used([(0, 50), (10, 50)]), 5)
        self.assertAlmostEqual(kf.ramp_source_used([(0, 100), (10, 300)]), 20)   # linear ramp: average 200%

    def test_ramp_segments_cover_the_clip_on_frames(self):
        fps = 30.0
        pts = kf.ramp_points("dip", 6.0, 25)
        segs = kf.ramp_segments(pts, fps)
        self.assertEqual(segs[0][0], 0)
        self.assertAlmostEqual(segs[-1][1], 6.0, places=2)
        for (a, b, s), nxt in zip(segs, segs[1:] + [None]):
            self.assertGreater(b, a)
            self.assertAlmostEqual(a * fps, round(a * fps), places=6)
            if nxt:
                self.assertAlmostEqual(b, nxt[0], places=6)
                self.assertNotEqual(s, nxt[2])          # equal neighbours are merged
        speeds = [s for *_, s in segs]
        self.assertEqual(speeds[0], 100)
        self.assertEqual(min(speeds), 25)
        self.assertGreater(len(segs), 4)
        flat = kf.ramp_segments([(0, 100), (5, 100)], fps)
        self.assertEqual(flat, [(0.0, 5.0, 100.0)])

    def test_fmt_time(self):
        self.assertEqual(kf.fmt_time(0), "0 s")
        self.assertEqual(kf.fmt_time(2.5), "2.5 s")
        self.assertEqual(kf.fmt_time(90.25), "1:30.25")


class Add(unittest.TestCase):
    def setUp(self):
        self.fake = FakePremiere(one_clip(playhead=5.0))
        self.fake.on("nimbusKeyframesSet", set_ok)
        self.fake.on("nimbusKeyframesEase", ease_ok)
        self.ctx = self.fake.context()
        core.HISTORY.items = []

    def test_add_at_playhead_is_one_set_call_and_undoable(self):
        out = kf.add_keyframes(self.ctx, "zoom", "playhead", value=None)
        a = self.fake.called("nimbusKeyframesSet")[0]
        self.assertEqual((a["prop"], a["trackType"], a["trackIndex"], a["clipIndex"]), ("scale", "video", 0, 0))
        self.assertEqual(json.loads(a["keysJson"]), [{"time": 5.0, "value": None}])
        self.assertIn("Added 1 scale keyframe", out)
        label, steps, _ = core.HISTORY.items[-1]
        self.assertEqual((label, steps), ("Add scale keyframes", 3))
        names = [n for n, _ in self.fake.calls if n != "nimbusSnapshotTake"]
        self.assertEqual(names.count("nimbusBatch"), 1)        # one bridge round trip for the whole command
        self.assertIn("check the Effect Controls", out)        # read-back is not proof until the probe says so

    def test_edges_value_and_ease(self):
        out = kf.add_keyframes(self.ctx, "opacity", "edges", 0, "ease")
        a = self.fake.called("nimbusKeyframesSet")[0]
        keys = json.loads(a["keysJson"])
        self.assertEqual([k["time"] for k in keys], [0.0, 10 - 1 / 30 if False else keys[1]["time"]])
        self.assertAlmostEqual(keys[1]["time"], 10 - 1 / 30, places=6)
        self.assertEqual(keys[0]["value"], 0.0)
        self.assertEqual(a["interp"], "linear")              # an ease is sampled into linear keys, never bezier handles
        e = self.fake.called("nimbusKeyframesEase")[0]
        self.assertEqual((e["style"], e["prop"]), ("in_out", "opacity"))
        self.assertAlmostEqual(e["fromSec"], 0.0)
        self.assertAlmostEqual(e["toSec"], keys[1]["time"])
        self.assertIn("slow start and finish", out)
        self.assertIn("6 extra keys", out)

    def test_single_key_ease_does_nothing_extra(self):
        out = kf.add_keyframes(self.ctx, "scale", "playhead", None, "ease")
        self.assertEqual(self.fake.called("nimbusKeyframesEase"), [])
        self.assertIn("needs two keys", out)

    def test_interp_modes_pass_through_and_unknown_is_an_error(self):
        out = kf.add_keyframes(self.ctx, "scale", "edges", None, "hold")
        self.assertEqual(self.fake.called("nimbusKeyframesSet")[0]["interp"], "hold")
        self.assertEqual(self.fake.called("nimbusKeyframesEase"), [])
        self.assertIn("(hold)", out)
        out = kf.add_keyframes(self.ctx, "scale", "edges", None, "bezier")
        self.assertIn("Premiere's default handles", out)
        with self.assertRaises(SkillError):
            kf.add_keyframes(self.ctx, "scale", "edges", None, "wobbly")

    def test_proof_note_goes_away_when_the_probe_shows_readback_is_proof(self):
        self.fake.on("nimbusKeyframesSet", lambda a: dict(set_ok(a), readbackProof=True))
        out = kf.add_keyframes(self.fake.context(), "scale", "start")
        self.assertNotIn("Effect Controls", out)

    def test_working_call_order_is_reported_to_the_capability_table(self):
        from unittest import mock
        from editing import capabilities
        with mock.patch.object(capabilities, "report") as rep:
            self.fake.on("nimbusKeyframesSet", lambda a: dict(set_ok(a), order="add_first"))
            kf.add_keyframes(self.fake.context(), "scale", "start")
            self.fake.on("nimbusKeyframesSet", lambda a: dict(set_ok(a), order="tv_first"))
            kf.add_keyframes(self.fake.context(), "scale", "start")
        self.assertEqual([c.args for c in rep.call_args_list],
                         [("time_varying_first", "native", False), ("time_varying_first", "native", True)])

    def test_playhead_off_the_clip(self):
        self.fake.timeline["playhead"] = 40.0
        with self.assertRaises(SkillError) as e:
            kf.add_keyframes(self.fake.context(), "scale", "playhead")
        self.assertIn("playhead", str(e.exception))

    def test_unverified_is_never_claimed(self):
        self.fake.on("nimbusKeyframesSet", lambda a: dict(set_ok(a), verified=False))
        with self.assertRaises(SkillError) as e:
            kf.add_keyframes(self.fake.context(), "scale", "start")
        self.assertIn("Nothing is claimed", str(e.exception))

    def test_volume_uses_audio_clips(self):
        self.fake.timeline["tracks"]["audio"][0]["clips"][0]["selected"] = True
        self.fake.timeline["tracks"]["video"][0]["clips"][0]["selected"] = False
        kf.add_keyframes(self.fake.context(), "volume", "start")
        self.assertEqual(self.fake.called("nimbusKeyframesSet")[0]["trackType"], "audio")

    def test_unknown_prop(self):
        with self.assertRaises(SkillError):
            kf.add_keyframes(self.ctx, None)

    def test_one_clip_failing_is_skipped_and_said(self):
        tl = make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], playhead=0.0, selected=("A", "B"))
        fake = FakePremiere(tl)
        fake.on("nimbusKeyframesSet", lambda a: set_ok(a) if a["clipIndex"] == 0 else (_ for _ in ()).throw(SkillError("This clip has no Opacity effect")))
        out = kf.add_keyframes(fake.context(), "scale", "start")
        self.assertIn("Added 1 scale keyframe", out)
        self.assertIn("Skipped 1 clip", out)


class Interp(unittest.TestCase):
    def setUp(self):
        self.fake = FakePremiere(one_clip(playhead=5.0, audio=False))
        self.fake.on("nimbusKeyframesInterp", lambda a: {"mode": a["mode"], "applied": 3, "properties": [], "ops": 3, "verified": True})
        self.fake.on("nimbusKeyframesEase", ease_ok)
        core.HISTORY.items = []

    def test_ease_all_is_a_sampled_curve_not_bezier(self):
        out = kf.set_interpolation(self.fake.context(), None, "ease", "both")
        a = self.fake.called("nimbusKeyframesEase")[0]
        self.assertEqual((a["prop"], a["style"], a["fromSec"], a["toSec"]), ("all", "in_out", -1, -1))
        self.assertEqual(self.fake.called("nimbusKeyframesInterp"), [])
        self.assertIn("Eased 1 move (slow start and finish)", out)
        self.assertIn("6 extra keys", out)
        self.assertIn("first and last keys unchanged", out)

    def test_side_in_out_and_smooth(self):
        kf.set_interpolation(self.fake.context(), "scale", "ease", "in")
        kf.set_interpolation(self.fake.context(), "scale", "ease", "out")
        kf.set_interpolation(self.fake.context(), "zoom", "smooth", "out", "after")
        styles = [(c["style"], c["fromSec"]) for c in self.fake.called("nimbusKeyframesEase")]
        self.assertEqual(styles, [("in", -1), ("out", -1), ("smooth", 5.0)])

    def test_linear_hold_bezier_use_the_codes(self):
        kf.set_interpolation(self.fake.context(), "scale", "hold", "in and out", "before")
        a = self.fake.called("nimbusKeyframesInterp")[0]
        self.assertEqual((a["mode"], a["side"], a["fromSec"], a["toSec"]), ("hold", "both", -1, 5.0))
        out = kf.set_interpolation(self.fake.context(), "scale", "bezier")
        self.assertIn("Premiere's default handles", out)
        self.assertEqual(self.fake.called("nimbusKeyframesInterp")[1]["mode"], "bezier")

    def test_nothing_animated(self):
        self.fake.on("nimbusKeyframesInterp", lambda a: {"applied": 0, "properties": [], "ops": 0, "verified": True})
        with self.assertRaises(SkillError) as e:
            kf.set_interpolation(self.fake.context(), None, "linear")
        self.assertIn("nothing is animated", str(e.exception))
        with self.assertRaises(SkillError) as e:
            kf.set_interpolation(self.fake.context(), None, "linear", part="after")
        self.assertIn("no keyframes in that range", str(e.exception))

    def test_nothing_to_ease_says_why(self):
        self.fake.on("nimbusKeyframesEase", lambda a: {"style": a["style"], "added": 0, "ops": 0, "verified": True,
                                                       "properties": [{"property": "Scale", "segments": 0, "added": 0, "skipped": "values do not change"}]})
        with self.assertRaises(SkillError) as e:
            kf.set_interpolation(self.fake.context(), "scale")
        self.assertIn("values do not change", str(e.exception))
        self.fake.on("nimbusKeyframesEase", lambda a: {"style": a["style"], "added": 0, "ops": 0, "verified": True,
                                                       "properties": [{"property": "Scale", "segments": 0, "added": 0, "skipped": ""}]})
        with self.assertRaises(SkillError) as e:
            kf.set_interpolation(self.fake.context(), "scale", part="after")
        self.assertIn("no moves between keyframes in that range", str(e.exception))

    def test_unconfirmable_interpolation_is_said(self):
        self.fake.on("nimbusKeyframesInterp", lambda a: {"applied": 2, "properties": [], "ops": 2, "verified": None})
        out = kf.set_interpolation(self.fake.context(), "scale", "linear")
        self.assertIn("cannot confirm", out)

    def test_failed_verification_raises(self):
        self.fake.on("nimbusKeyframesInterp", lambda a: {"applied": 2, "properties": [], "ops": 2, "verified": False})
        with self.assertRaises(SkillError):
            kf.set_interpolation(self.fake.context(), "scale", "linear")
        self.fake.on("nimbusKeyframesEase", lambda a: dict(ease_ok(a), verified=False))
        with self.assertRaises(SkillError):
            kf.set_interpolation(self.fake.context(), "scale")

    def test_bad_style_and_side(self):
        with self.assertRaises(SkillError):
            kf.set_interpolation(self.fake.context(), None, "wobbly")
        with self.assertRaises(SkillError):
            kf.set_interpolation(self.fake.context(), None, "continuous_bezier")
        with self.assertRaises(SkillError):
            kf.set_interpolation(self.fake.context(), None, "ease", "sideways")


class Clear(unittest.TestCase):
    def setUp(self):
        self.fake = FakePremiere(one_clip(playhead=5.0))
        self.fake.on("nimbusKeyframesClear", lambda a: {"removed": 3, "ops": 4, "verified": True,
                                                        "properties": [{"property": "Scale", "removed": 3, "remaining": 0, "errors": []}]})
        core.HISTORY.items = []

    def test_clear_one_property(self):
        out = kf.clear_keyframes(self.fake.context(), "scale")
        a = self.fake.called("nimbusKeyframesClear")[0]
        self.assertEqual((a["prop"], a["fromSec"], a["toSec"], a["atSec"]), ("scale", -1, -1, 5.0))
        self.assertIn("Removed 3 keyframes (scale 3)", out)
        self.assertEqual(core.HISTORY.items[-1][:2], ("Remove scale keyframes", 4))

    def test_part_of_the_clip(self):
        out = kf.clear_keyframes(self.fake.context(), None, "after")
        a = self.fake.called("nimbusKeyframesClear")[0]
        self.assertEqual((a["prop"], a["fromSec"], a["toSec"]), ("all", 5.0, -1))
        self.assertNotIn("Values stay", out)

    def test_many_clips_need_approval(self):
        fake = FakePremiere(make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], selected=("A", "B")))
        fake.on("nimbusKeyframesClear", lambda a: {"removed": 1, "ops": 2, "verified": True, "properties": []})
        with self.assertRaises(NeedsApproval) as e:
            kf.clear_keyframes(fake.context(), "scale")
        self.assertIn("2 clips", e.exception.summary)
        self.assertEqual(fake.called("nimbusKeyframesClear"), [])
        out = kf.clear_keyframes(fake.context(approved=True), "scale")
        self.assertIn("2 clips", out)

    def test_nothing_to_remove(self):
        self.fake.on("nimbusKeyframesClear", lambda a: {"removed": 0, "ops": 0, "verified": True, "properties": []})
        self.assertIn("no keyframes to remove", kf.clear_keyframes(self.fake.context(), None))
        self.assertEqual(core.HISTORY.items, [])

    def test_unverified_removal_raises(self):
        self.fake.on("nimbusKeyframesClear", lambda a: {"removed": 1, "ops": 1, "verified": False, "properties": []})
        with self.assertRaises(SkillError):
            kf.clear_keyframes(self.fake.context(), "scale")


class Animate(unittest.TestCase):
    def setUp(self):
        self.fake = FakePremiere(one_clip(playhead=1.0))
        self.fake.on("nimbusKeyframesSet", set_ok)
        self.fake.on("nimbusKeyframesEase", ease_ok)

    def test_push_in_is_two_linear_keys_then_a_sampled_ease_in_one_round_trip(self):
        out = kf.animate(self.fake.context(), "zoom", "x1.15", None, "clip")
        a = self.fake.called("nimbusKeyframesSet")[0]
        keys = json.loads(a["keysJson"])
        self.assertEqual(a["prop"], "scale")
        self.assertEqual((keys[0]["value"], keys[1]["value"]), (None, {"mul": 1.15}))
        self.assertEqual(a["interp"], "linear")
        e = self.fake.called("nimbusKeyframesEase")[0]
        self.assertEqual((e["style"], e["fromSec"], e["toSec"]), ("in_out", keys[0]["time"], keys[1]["time"]))
        self.assertIn("from the current value to x1.15", out)
        self.assertIn("slow start and finish", out)
        self.assertEqual([n for n, _ in self.fake.calls].count("nimbusBatch"), 1)

    def test_bezier_is_said_to_use_default_handles(self):
        out = kf.animate(self.fake.context(), "scale", 120, 100, "clip", None, "bezier")
        self.assertEqual(self.fake.called("nimbusKeyframesSet")[0]["interp"], "bezier")
        self.assertEqual(self.fake.called("nimbusKeyframesEase"), [])
        self.assertIn("default handles", out)

    def test_ease_failure_keeps_the_keys_and_says_so(self):
        self.fake.on("nimbusKeyframesEase", lambda a: (_ for _ in ()).throw(SkillError("Nothing is animated")))
        out = kf.animate(self.fake.context(), "scale", 120, 100)
        self.assertIn("not eased", out)

    def test_phrases(self):
        for text, (prop, a, b, over, secs) in {
                "zoom 110 percent over 2 seconds": ("scale", None, 110.0, "first", 2.0),
                "animate opacity from 0 to 100 over 1 second": ("opacity", 0.0, 100.0, "first", 1.0),
                "animate scale from 100 to 110 over the last 3 seconds": ("scale", 100.0, 110.0, "last", 3.0),
                "animate scale from 100 to 115": ("scale", 100.0, 115.0, "clip", None)}.items():
            fake = FakePremiere(one_clip(playhead=1.0))
            fake.on("nimbusKeyframesSet", set_ok)
            fake.on("nimbusKeyframesEase", ease_ok)
            out, name = say(text, fake.context())
            self.assertEqual(name, "keyframes_animate", text)
            s = fake.called("nimbusKeyframesSet")[0]
            keys = json.loads(s["keysJson"])
            self.assertEqual(s["prop"], prop, text)
            self.assertEqual(keys[0]["value"], a, text)
            self.assertEqual(keys[1]["value"], b, text)
            if over == "first":
                self.assertAlmostEqual(keys[1]["time"] - keys[0]["time"], secs, places=1)
            if over == "last":
                self.assertAlmostEqual(keys[1]["time"], 10 - 1 / 30, places=3)
                self.assertAlmostEqual(keys[1]["time"] - keys[0]["time"], secs, places=1)

    def test_transform_for_motion_blur_and_linear(self):
        kf.animate(self.fake.context(), "position", {"dx": 0.1}, [0.4, 0.5], "first", 2, "linear", "transform")
        a = self.fake.called("nimbusKeyframesSet")[0]
        self.assertEqual((a["prop"], a["interp"]), ("transform position", "linear"))
        self.assertEqual(json.loads(a["keysJson"])[0]["value"], [0.4, 0.5])

    def test_volume_is_refused_and_value_required(self):
        with self.assertRaises(SkillError):
            kf.animate(self.fake.context(), "volume", 1)
        with self.assertRaises(SkillError):
            kf.animate(self.fake.context(), "scale", None)


def remap_ok(a):
    pts = json.loads(a["pointsJson"])
    return {"available": True, "keys": pts, "failed": [], "verified": True, "ops": 1 + 2 * len(pts), "lengthBefore": 10.0, "lengthAfter": 10.0}


class Ramp(unittest.TestCase):
    remap_ok = staticmethod(remap_ok)

    def test_time_remap_path(self):
        fake = FakePremiere(one_clip(playhead=1.0))
        fake.on("nimbusKeyframesRemap", self.remap_ok)
        core.HISTORY.items = []
        out = kf.speed_ramp(fake.context(), "dip", 20)
        a = fake.called("nimbusKeyframesRemap")[0]
        pts = json.loads(a["pointsJson"])
        self.assertEqual((a["trackIndex"], a["clipIndex"], a["interp"]), (0, 0, "bezier"))
        self.assertEqual(pts[0], {"time": 0.0, "speed": 100.0})
        self.assertEqual(min(p["speed"] for p in pts), 20.0)
        self.assertLessEqual(pts[-1]["time"], 10.0 - 1 / 30 + 1e-6)         # last key sits on the clip's last frame
        times = [p["time"] for p in pts]
        self.assertEqual(times, sorted(set(times)))
        self.assertIn("Speed ramp on A", out)
        self.assertEqual(core.HISTORY.items[-1][0], "Speed ramp")

    def test_new_length_is_reported_and_footage_warning(self):
        fake = FakePremiere(one_clip(playhead=1.0, extra={"inPoint": 0.0, "outPoint": 10.0}))
        fake.on("nimbusKeyframesRemap", lambda a: dict(self.remap_ok(a), lengthAfter=14.0))
        out = kf.speed_ramp(fake.context(), "ramp_up", None, 400)
        self.assertIn("now 14 s (was 10 s)", out)
        self.assertIn("Heads up", out)                    # a 400% ramp plays more footage than the clip uses

    def test_unverified_keys_raise(self):
        fake = FakePremiere(one_clip(playhead=1.0))
        fake.on("nimbusKeyframesRemap", lambda a: dict(self.remap_ok(a), verified=False))
        with self.assertRaises(SkillError):
            kf.speed_ramp(fake.context())

    def test_one_clip_only_and_minimum_length(self):
        fake = FakePremiere(make_timeline(video=[[("A", 0, 5), ("B", 5, 9)]], selected=("A", "B")))
        with self.assertRaises(SkillError):
            kf.speed_ramp(fake.context())
        fake = FakePremiere(make_timeline(video=[[("A", 0, 0.5)]], selected=("A",)))
        with self.assertRaises(SkillError):
            kf.speed_ramp(fake.context())

    # ---- the cut-and-retime fallback, on a fake timeline that really splits and retimes clips
    def fallback_fake(self, set_speed_works=True):
        tl = make_timeline(video=[[("A", 0, 6), ("Next", 6, 8)]], playhead=1.0, selected=("A",))
        fake = FakePremiere(tl)
        fake.on("nimbusKeyframesRemap", {"available": False, "reason": "no remap"})

        def clips():
            return tl["tracks"]["video"][0]["clips"]

        def renumber():
            for i, c in enumerate(clips()):
                c["index"] = i

        def razor(a):
            for c in list(clips()):
                if c["start"] + 1e-6 < a["time"] < c["end"] - 1e-6:
                    right = dict(c, start=a["time"], name=c["name"] + "'")
                    c["end"] = a["time"]
                    clips().insert(clips().index(c) + 1, right)
            renumber()
            return {"cut": True}

        def set_speed(a):
            c = clips()[a["clipIndex"]]
            if set_speed_works:
                old = c["end"] - c["start"]
                c["speed"] = a["speed"]
                c["end"] = c["start"] + old / a["speed"]
                shift = c["end"] - (c["start"] + old)
                for later in clips()[a["clipIndex"] + 1:]:
                    later["start"] += shift
                    later["end"] += shift
            return {"ok": True}
        fake.on("razorClip", razor).on("setClipSpeed", set_speed)
        return fake

    def test_fallback_asks_first_and_changes_nothing(self):
        fake = self.fallback_fake()
        with self.assertRaises(NeedsApproval) as e:
            kf.speed_ramp(fake.context(), "dip", 25)
        self.assertIn("can't script Time Remapping", e.exception.summary)
        self.assertGreater(len(e.exception.details), 3)
        self.assertEqual(fake.called("razorClip"), [])
        self.assertEqual(fake.called("setClipSpeed"), [])

    def test_fallback_cuts_and_retimes_last_piece_first(self):
        fake = self.fallback_fake()
        core.HISTORY.items = []
        out = kf.speed_ramp(fake.context(approved=True), "dip", 25)
        cuts = fake.called("razorClip")
        speeds = fake.called("setClipSpeed")
        self.assertGreater(len(cuts), 3)
        self.assertTrue(all(c["trackType"] == "video" and c["trackIndex"] == 0 for c in cuts))
        self.assertTrue(all(s["ripple"] is True for s in speeds))
        idx = [s["clipIndex"] for s in speeds]
        self.assertEqual(idx, sorted(idx, reverse=True))                      # later pieces first
        self.assertIn("cut pieces on A", out)
        self.assertIn("Video only", out)
        label, steps, _ = core.HISTORY.items[-1]
        self.assertEqual((label, steps), ("Speed ramp", len(cuts) + len(speeds)))
        tl = fake.timeline["tracks"]["video"][0]["clips"]
        self.assertEqual(tl[-1]["name"], "Next")                              # the next clip rippled, not overwritten
        self.assertGreater(tl[-1]["start"], 6.0)

    def test_fallback_reports_a_speed_premiere_did_not_take(self):
        fake = self.fallback_fake(set_speed_works=False)
        with self.assertRaises(SkillError) as e:
            kf.speed_ramp(fake.context(approved=True), "dip", 25)
        self.assertIn("did not set the speed", str(e.exception))

    def test_clear_ramp(self):
        fake = FakePremiere(one_clip())
        fake.on("nimbusKeyframesClear", lambda a: {"removed": 4, "ops": 6, "verified": True, "properties": []})
        out = kf.clear_speed_ramp(fake.context())
        self.assertEqual(fake.called("nimbusKeyframesClear")[0]["prop"], "speed")
        self.assertIn("back to 100%", out)


class MotionBlur(unittest.TestCase):
    def shutter(self, animated=False, made=False, verified=True):
        return lambda a: {"angle": a["angle"], "requested": a["angle"], "createdTransform": made, "verified": verified,
                          "notes": [], "ops": 2, "animatedOnTransform": animated}

    def test_on_with_default_and_caveat(self):
        fake = FakePremiere(one_clip())
        fake.on("nimbusKeyframesShutter", self.shutter(made=True))
        out = kf.motion_blur(fake.context(), 180)
        self.assertEqual(fake.called("nimbusKeyframesShutter")[0], {"trackIndex": 0, "clipIndex": 0, "angle": 180.0})
        self.assertIn("added the Transform effect to 1 clip", out)
        self.assertIn("only blurs movement animated on the Transform effect", out)

    def test_no_caveat_when_transform_is_animated_and_off_mode(self):
        fake = FakePremiere(one_clip())
        fake.on("nimbusKeyframesShutter", self.shutter(animated=True))
        self.assertNotIn("only blurs", kf.motion_blur(fake.context(), 270))
        out = kf.motion_blur(fake.context(), 0)
        self.assertIn("Motion blur off", out)
        self.assertNotIn("only blurs", out)

    def test_range_and_verification(self):
        fake = FakePremiere(one_clip())
        fake.on("nimbusKeyframesShutter", self.shutter(verified=False))
        with self.assertRaises(SkillError):
            kf.motion_blur(fake.context(), 180)
        with self.assertRaises(SkillError):
            kf.motion_blur(fake.context(), 720)


class Inspect(unittest.TestCase):
    def test_summary(self):
        fake = FakePremiere(one_clip(audio=False))
        fake.on("nimbusKeyframesInspect", lambda a: {"clip": "A", "start": 0.0, "end": 10.0, "animated": [
            {"component": "Motion", "property": "Scale", "keyCount": 2, "keys": []}]} if a["prop"] == "all" else
                {"clip": "A", "start": 0.0, "end": 10.0, "property": "Scale", "value": 100,
                 "keys": [{"time": 0.0, "value": 100}, {"time": 4.5, "value": 120}]})
        self.assertEqual(kf.inspect(fake.context()), "A: Scale 2")
        self.assertIn("Scale has 2 keyframes (0 s, 4.5 s)", kf.inspect(fake.context(), "scale"))


class Commands(unittest.TestCase):
    def test_spoken_phrases_run_end_to_end(self):
        fake = FakePremiere(one_clip(playhead=3.0, audio=False))
        fake.on("nimbusKeyframesSet", set_ok)
        fake.on("nimbusKeyframesInterp", lambda a: {"applied": 2, "properties": [], "ops": 2, "verified": True})
        fake.on("nimbusKeyframesEase", ease_ok)
        fake.on("nimbusKeyframesClear", lambda a: {"removed": 2, "ops": 3, "verified": True,
                                                   "properties": [{"property": "Position", "removed": 2, "remaining": 0, "errors": []}]})
        fake.on("nimbusKeyframesShutter", lambda a: {"angle": a["angle"], "createdTransform": False, "verified": True, "ops": 1, "animatedOnTransform": True})
        out, name = say("add a scale keyframe at the start", fake.context())
        self.assertEqual(name, "keyframes_add")
        self.assertEqual(json.loads(fake.called("nimbusKeyframesSet")[0]["keysJson"])[0]["time"], 0.0)
        out, name = say("please keyframe the position", fake.context())
        self.assertEqual(json.loads(fake.called("nimbusKeyframesSet")[1]["keysJson"])[0]["time"], 3.0)
        out, name = say("ease out the scale keyframes", fake.context())
        a = fake.called("nimbusKeyframesEase")[0]
        self.assertEqual((name, a["prop"], a["style"]), ("keyframes_ease", "scale", "out"))
        say("smooth these keyframes", fake.context())
        self.assertEqual(fake.called("nimbusKeyframesEase")[1]["style"], "smooth")
        say("make the keyframes linear", fake.context())
        self.assertEqual(fake.called("nimbusKeyframesInterp")[0]["mode"], "linear")
        out, name = say("remove the position animation", fake.context())
        self.assertEqual((name, fake.called("nimbusKeyframesClear")[0]["prop"]), ("keyframes_clear", "position"))
        self.assertIn("Removed 2 keyframes", out)
        say("remove keyframes after the playhead", fake.context())
        self.assertEqual(fake.called("nimbusKeyframesClear")[1]["fromSec"], 3.0)
        say("animate scale from 100 to 120", fake.context())
        self.assertEqual(json.loads(fake.called("nimbusKeyframesSet")[2]["keysJson"])[1]["value"], 120.0)
        out, name = say("add motion blur at 90 degrees", fake.context())
        self.assertEqual(fake.called("nimbusKeyframesShutter")[0]["angle"], 90.0)
        out, name = say("turn off motion blur", fake.context())
        self.assertEqual((name, fake.called("nimbusKeyframesShutter")[1]["angle"]), ("keyframes_motion_blur_off", 0.0))

    def test_easing_phrases(self):
        cases = [("ease in the scale", "keyframes_ease", "Ease", {"prop": "scale", "style": "in"}),
                 ("ease out", "keyframes_ease", "Ease", {"prop": "all", "style": "out"}),
                 ("ease in and out", "keyframes_ease", "Ease", {"style": "in_out"}),
                 ("easy ease the position", "keyframes_ease", "Ease", {"prop": "position", "style": "in_out"}),
                 ("smooth these keyframes", "keyframes_smooth", "Ease", {"style": "smooth"}),
                 ("hold keyframes", "keyframes_interpolation", "Interp", {"mode": "hold", "prop": "all"}),
                 ("linear keyframes", "keyframes_interpolation", "Interp", {"mode": "linear"}),
                 ("hold the scale keyframes", "keyframes_interpolation", "Interp", {"mode": "hold", "prop": "scale"}),
                 ("set the keyframes to linear", "keyframes_interpolation", "Interp", {"mode": "linear"})]
        for text, want, host, args in cases:
            fake = FakePremiere(one_clip(playhead=3.0, audio=False))
            fake.on("nimbusKeyframesEase", ease_ok)
            fake.on("nimbusKeyframesInterp", lambda a: {"applied": 2, "properties": [], "ops": 2, "verified": True})
            out, name = say(text, fake.context())
            self.assertEqual(name, want, text)
            got = fake.called("nimbusKeyframes" + host)
            self.assertEqual(len(got), 1, text)
            for k, v in args.items():
                self.assertEqual(got[0][k], v, f"{text}: {k}")

    def test_speed_ramp_phrases_pick_styles(self):
        fake = FakePremiere(one_clip(playhead=1.0))
        fake.on("nimbusKeyframesRemap", remap_ok)
        for text, want_min, want_last in [("speed ramp", 25.0, 100.0), ("speed ramp up", 100.0, 300.0),
                                          ("speed ramp to 10 percent", 10.0, 100.0), ("slow motion at the end", 25.0, 25.0),
                                          ("ramp the speed down", 25.0, 25.0)]:
            fake.calls.clear()
            say(text, fake.context())
            pts = json.loads(fake.called("nimbusKeyframesRemap")[0]["pointsJson"])
            self.assertEqual((min(p["speed"] for p in pts), pts[-1]["speed"]), (want_min, want_last), text)

    def test_no_clip_gives_a_plain_reason(self):
        fake = FakePremiere(make_timeline(video=[[("A", 0, 5)]], playhead=20.0))
        with self.assertRaises(SkillError) as e:
            say("ease these keyframes", fake.context())
        self.assertIn("select a clip", str(e.exception))

    def test_commands_do_not_shadow_the_quick_commands(self):
        for c in core.COMMANDS:
            if c.module.endswith("keyframes"):
                for ex in c.examples:
                    self.assertIsNone(premiere.match_quick(ex), ex)

    def test_tools_are_registered_and_findable(self):
        for name in ("keyframes_add", "keyframes_animate", "keyframes_ease", "keyframes_clear", "keyframes_inspect",
                     "keyframes_speed_ramp", "keyframes_speed_ramp_clear", "keyframes_motion_blur"):
            self.assertIn(name, core.TOOLS)
        names = [h["name"] for h in core.find_tools("speed ramp slow motion time remap")]
        self.assertIn("keyframes_speed_ramp", names)
        names = [h["name"] for h in core.find_tools("add motion blur shutter angle")]
        self.assertIn("keyframes_motion_blur", names)
        fake = FakePremiere(one_clip(playhead=3.0))
        fake.on("nimbusKeyframesSet", set_ok)
        out = core.run_tool("keyframes_add", {"prop": "rotation", "when": "end", "bogus": 1}, ctx=fake.context())
        self.assertIn("rotation keyframe", out)


class Smoke(unittest.TestCase):
    """tools/smoke_checks/pr_keyframes.py is only run on the laptop; here its shape and its no-footage path are checked."""

    def load(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "smoke_checks", "pr_keyframes.py")
        spec = importlib.util.spec_from_file_location("pr_keyframes_smoke", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_checks_are_well_formed_and_skip_without_footage(self):
        mod = self.load()
        self.assertEqual(mod.APP, "premiere")
        self.assertGreaterEqual(len(mod.CHECKS), 4)
        empty = lambda fn, args=None, timeout=30: {"fps": 25, "tracks": {"video": [], "audio": []}}   # noqa: E731
        for name, fn, meta in mod.CHECKS:
            self.assertTrue(meta["mutates"], name)
            res = fn(empty)
            self.assertEqual(res[0], "skip", name)

    def test_scale_ease_check_passes_against_a_host_that_behaves(self):
        mod = self.load()
        clip = {"index": 0, "name": "Adjustment Layer", "start": 0.0, "end": 8.0, "inPoint": 3600.0, "outPoint": 3608.0, "mediaPath": ""}
        state = {"keys": []}

        def call(fn, args=None, timeout=30):
            if fn == "nimbusTimeline":
                return {"fps": 25, "tracks": {"video": [{"index": 0, "clips": [clip]}], "audio": []}}
            if fn == "nimbusKeyframesClear":
                state["keys"] = []
                return {"removed": 0}
            if fn == "nimbusKeyframesSet":
                state["keys"] = [{"time": k["time"], "value": k["value"]} for k in json.loads(args["keysJson"])]
                return {"verified": True, "order": "tv_first", "tried": [{}], "timeBase": "media", "readbackProof": None}
            if fn == "nimbusKeyframesEase":
                a, b = state["keys"][0], state["keys"][-1]
                n = 12
                state["keys"] = [{"time": a["time"] + (b["time"] - a["time"]) * i / n,
                                  "value": a["value"] + (b["value"] - a["value"]) * (i / n) ** 2 * (3 - 2 * i / n)} for i in range(n + 1)]
                return {"verified": True, "order": "tv_first"}
            if fn == "nimbusKeyframesInspect":
                return {"keys": state["keys"]}
            raise AssertionError(fn)
        out = mod.scale_ease_adjustment_layer(call)
        self.assertIn("generated media", out)
        self.assertIn("13 keys", out)
        # the footage variant has no plain clip here: skip with a reason
        self.assertEqual(mod.scale_ease_footage(call)[0], "skip")


if __name__ == "__main__":
    unittest.main()
