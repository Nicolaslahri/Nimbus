"""Zoom skill: pure framing math, then every command and tool against a fake Premiere that stores Motion values."""
import copy
import os
from unittest import mock
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402,F401
from editing import zoom  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


class FakeMotion:
    """Motion values for each clip, answering nimbusZoomRead / nimbusZoomApply like zoom.jsx would."""

    def __init__(self, fake, src=(1920, 1080), scale=100.0, position=(0.5, 0.5), lie=False):
        self.fake, self.lie, self.src = fake, lie, src
        self.clips = {}
        for kind_t in fake.timeline["tracks"]["video"]:
            for c in kind_t["clips"]:
                self.clips[(kind_t["index"], c["index"])] = {"scale": scale, "position": list(position), "anchor": [0.5, 0.5],
                                                             "scaleKeys": [], "positionKeys": []}
        fake.on("nimbusZoomRead", self.read)
        fake.on("nimbusZoomApply", self.apply)

    def read(self, args):
        import json
        rows = []
        for r in json.loads(args["specJson"])["clips"]:
            m = self.clips[(r["track"], r["clip"])]
            rows.append(dict(copy.deepcopy(m), ok=True, track=r["track"], clip=r["clip"], uniform=True,
                             source={"w": self.src[0], "h": self.src[1]} if self.src else None))
        return {"clips": rows}

    def apply(self, args):
        import json
        out = []
        for it in json.loads(args["specJson"])["clips"]:
            m = self.clips[(it["track"], it["clip"])]
            if it.get("clear") in (True, "all", "scale"):
                m["scaleKeys"] = []
            if it.get("clear") in (True, "all", "position"):
                m["positionKeys"] = []
            if it.get("scale") is not None:
                assert not m["scaleKeys"], "scale set while animated"
                m["scale"] = it["scale"] + (5 if self.lie else 0)
            if it.get("position") is not None:
                assert not m["positionKeys"], "position set while animated"
                m["position"] = list(it["position"])
            if it.get("scaleKeys"):
                m["scaleKeys"] = [dict(k) for k in it["scaleKeys"]]
                m["scale"] = it["scaleKeys"][0]["v"]
            if it.get("positionKeys"):
                m["positionKeys"] = [dict(k) for k in it["positionKeys"]]
            out.append({"track": it["track"], "clip": it["clip"], "ok": True, "verified": not self.lie,
                        "after": {"scale": m["scale"], "position": m["position"], "scaleAnimated": bool(m["scaleKeys"]),
                                  "positionAnimated": bool(m["positionKeys"])},
                        "notes": ["Scale: Premiere read back a different value"] if self.lie else []})
        return {"clips": out}


def setup(video=None, selected=("A",), playhead=1.0, **kw):
    tl = make_timeline(video=video or [[("A", 0, 10), ("B", 10, 20)]], selected=selected, playhead=playhead)
    fake = FakePremiere(tl)
    motion = FakeMotion(fake, **kw)
    return fake, motion, fake.context()


def say(ctx, text):
    got = match(text)
    assert got, f"no command for {text!r}"
    return run_command(*got, ctx=ctx)


class Math(unittest.TestCase):
    def test_ease_endpoints_and_order(self):
        for kind in ("linear", "ease", "in", "out"):
            self.assertAlmostEqual(zoom.ease(0, kind), 0)
            self.assertAlmostEqual(zoom.ease(1, kind), 1)
            vals = [zoom.ease(i / 20, kind) for i in range(21)]
            self.assertEqual(vals, sorted(vals), kind)
        self.assertLess(zoom.ease(0.25, "ease"), 0.25)       # slow start
        self.assertGreater(zoom.ease(0.75, "ease"), 0.75)    # slow finish

    def test_samples_are_frames_and_capped(self):
        s = zoom.ease_samples(10, 30, "ease")
        self.assertEqual(s[0], (0.0, 0.0))
        self.assertAlmostEqual(s[-1][0], 299 / 30)           # the last shown frame, not the clip end
        self.assertAlmostEqual(s[-1][1], 1.0)
        self.assertEqual(len(s), zoom.MAX_SEGMENTS + 1)
        self.assertEqual(len(zoom.ease_samples(10, 30, "linear")), 2)
        for t, _ in s:
            self.assertAlmostEqual(t * 30, round(t * 30), 6)  # every key sits on a frame
        self.assertEqual(len(zoom.ease_samples(0.2, 30, "ease")), 6)   # a 6-frame clip cannot have 17 keys
        with self.assertRaises(SkillError):
            zoom.ease_samples(1 / 30, 30)

    def test_fill_and_fit(self):
        self.assertAlmostEqual(zoom.fill_scale((4000, 3000), (1920, 1080)), 48.0)
        self.assertAlmostEqual(zoom.fit_scale((4000, 3000), (1920, 1080)), 36.0)
        self.assertAlmostEqual(zoom.fill_scale((1080, 1920), (1920, 1080)), 177.7778, 3)

    def test_clamp_keeps_frame_covered(self):
        pos, moved = zoom.clamp_position([0.9, 0.5], [0.5, 0.5], (1.15, 1.15))
        self.assertTrue(moved)
        self.assertAlmostEqual(pos[0], 0.575)                # 0.5 + (1.15 - 1) / 2
        pos, moved = zoom.clamp_position([0.52, 0.5], [0.5, 0.5], (1.15, 1.15))
        self.assertFalse(moved)
        # a clip smaller than the frame is not clamped; a clip that already missed the frame is left alone
        self.assertFalse(zoom.clamp_position([0.9, 0.5], [0.5, 0.5], (0.5, 0.5))[1])
        self.assertFalse(zoom.clamp_position([0.9, 0.5], [0.5, 0.5], (1.15, 1.15), [0.9, 0.5], (1.2, 1.0))[1])

    def test_pose_without_focus_keeps_position(self):
        self.assertEqual(zoom.zoom_pose([0.5, 0.5], [0.5, 0.5], (1, 1), 1.15)[0], [0.5, 0.5])

    def test_pose_moves_subject_toward_centre_without_exposing_edges(self):
        for focus in [(0.28, 0.5), (0.72, 0.28), (0.9, 0.9), (0.1, 0.1)]:
            for k in (1.1, 1.3, 2.0):
                pos, _ = zoom.zoom_pose([0.5, 0.5], [0.5, 0.5], (1.0, 1.0), k, focus)
                for i in (0, 1):
                    self.assertLessEqual(abs(pos[i] - 0.5), (k - 1) / 2 + 1e-9, (focus, k))
        # with room to spare the subject lands on the centre: a 2x zoom on a point at 0.7
        pos, clamped = zoom.zoom_pose([0.5, 0.5], [0.5, 0.5], (1.0, 1.0), 2.0, (0.6, 0.5))
        self.assertFalse(clamped)
        # the subject's screen position is target = focus -> centre; check by projecting it back
        subject = pos[0] + (0.6 - 0.5) * 2.0
        self.assertAlmostEqual(subject, 0.5, 6)

    def test_kenburns_never_exposes_an_edge(self):
        seq = (1920, 1080)
        for src in [(4000, 3000), (6000, 2000), (1080, 1920), (1920, 1080)]:
            base = zoom.fill_scale(src, seq)
            cb = zoom.cover(src, seq, base)
            for style in ("zoom_in", "zoom_out", "pan_left", "pan_right", "pan_up", "pan_down"):
                try:
                    mv = zoom.kenburns_plan(style, base, [0.5, 0.5], cb, [0.5, 0.5], 1.2)
                except SkillError:
                    self.assertTrue(style.startswith("pan"), (src, style))   # only a pan can run out of room
                    continue
                for s, p in (mv["start"], mv["end"]):
                    c = zoom.cover(src, seq, s)
                    _, moved = zoom.clamp_position(p, [0.5, 0.5], c)
                    self.assertFalse(moved, (src, style, s, p))

    def test_pan_direction(self):
        cb = (1.5, 1.0)
        mv = zoom.kenburns_plan("pan_right", 100, [0.5, 0.5], cb, [0.5, 0.5], 1.0)
        self.assertGreater(mv["start"][1][0], mv["end"][1][0])    # camera right: the picture slides left
        mv = zoom.kenburns_plan("pan_left", 100, [0.5, 0.5], cb, [0.5, 0.5], 1.0)
        self.assertLess(mv["start"][1][0], mv["end"][1][0])

    def test_style_pick(self):
        self.assertEqual(zoom.kenburns_styles((6000, 2000), (1920, 1080), 0), "pan_right")
        self.assertEqual(zoom.kenburns_styles((6000, 2000), (1920, 1080), 1), "pan_left")
        self.assertEqual(zoom.kenburns_styles((4000, 3000), (1920, 1080), 0), "zoom_in")
        self.assertEqual(zoom.kenburns_styles((4000, 3000), (1920, 1080), 1), "zoom_out")

    def test_words(self):
        self.assertEqual(zoom.amount_factor("slightly"), 1.10)
        self.assertEqual(zoom.amount_factor("a lot"), 1.30)
        self.assertEqual(zoom.amount_factor(None), 1.15)
        self.assertAlmostEqual(zoom.percent_factor("20"), 1.2)
        self.assertEqual(zoom.parse_easing("ease in and out"), "ease")
        self.assertEqual(zoom.parse_easing("linear"), "linear")
        self.assertEqual(zoom.parse_easing("Ease_Out"), "out")
        self.assertEqual(zoom.parse_focus("top right"), (0.72, 0.28))
        self.assertEqual(zoom.parse_focus(x=70, y=0.4), (0.7, 0.4))
        with self.assertRaises(SkillError):
            zoom.parse_focus("the moon")
        with self.assertRaises(SkillError):
            zoom.check_factor(9)
        self.assertEqual(zoom.nudge_delta("left", 0.05), (-0.05, 0))
        self.assertEqual(zoom.nudge_delta("down", 0.05), (0, 0.05))


class Commands(unittest.TestCase):
    def setUp(self):
        zoom._BASE.clear()

    def test_zoom_in_slightly(self):
        fake, mo, ctx = setup()
        msg = say(ctx, "zoom in slightly")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 110.0)
        self.assertEqual(mo.clips[(0, 1)]["scale"], 100.0)                 # only the selected clip
        self.assertEqual(mo.clips[(0, 0)]["position"], [0.5, 0.5])
        self.assertIn("Zoomed in 10%", msg)
        self.assertIn("100 to 110", msg)
        self.assertEqual([f for f, _ in fake.calls].count("nimbusZoomApply"), 1)

    def test_round_trips(self):
        fake, mo, ctx = setup()
        say(ctx, "punch in")
        self.assertEqual([f for f, _ in fake.calls], ["nimbusTimeline", "nimbusZoomRead", "nimbusZoomApply"])

    def test_default_is_15_percent_and_pct_forms(self):
        fake, mo, ctx = setup()
        say(ctx, "punch in")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 115.0)
        say(fake.context(), "zoom in 20 percent")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 138.0)           # compounds on the current framing
        zoom._BASE.clear()
        fake, mo, ctx = setup()
        say(ctx, "zoom in to 130%")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 130.0)

    def test_playhead_clip_when_nothing_selected(self):
        fake, mo, ctx = setup(selected=(), playhead=12.0)
        say(ctx, "zoom in a bit")
        self.assertEqual(mo.clips[(0, 0)]["scale"], 100.0)
        self.assertAlmostEqual(mo.clips[(0, 1)]["scale"], 110.0)

    def test_no_clip_to_act_on(self):
        fake, mo, ctx = setup(selected=(), playhead=99.0)
        with self.assertRaises(SkillError) as e:
            say(ctx, "zoom in")
        self.assertIn("select a clip", str(e.exception))

    def test_zoom_in_on_the_left_moves_position_within_the_clip(self):
        fake, mo, ctx = setup()
        msg = say(ctx, "zoom in on the left")
        pos = mo.clips[(0, 0)]["position"]
        self.assertGreater(pos[0], 0.5)                                    # picture shifts right to bring the left side in
        self.assertLessEqual(pos[0], 0.5 + 0.15 / 2 + 1e-6)                # but never past the edge
        self.assertAlmostEqual(pos[1], 0.5)
        self.assertIn("edges allow", msg)

    def test_zoom_out_and_reset_restore_original_framing(self):
        fake, mo, ctx = setup(scale=57.5, position=(0.5, 0.5))
        say(ctx, "zoom in slightly")
        say(fake.context(), "zoom in on the right")
        self.assertGreater(mo.clips[(0, 0)]["scale"], 57.5)
        msg = say(fake.context(), "reset the zoom")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 57.5)            # its own framing, not 100
        self.assertEqual(mo.clips[(0, 0)]["position"], [0.5, 0.5])
        self.assertIn("Reset the zoom", msg)
        self.assertEqual(zoom._BASE, {})

    def test_reset_without_memory_is_premieres_default(self):
        fake, mo, ctx = setup(scale=140.0, position=(0.4, 0.6))
        msg = say(ctx, "reset the zoom")
        self.assertEqual(mo.clips[(0, 0)]["scale"], 100.0)
        self.assertEqual(mo.clips[(0, 0)]["position"], [0.5, 0.5])
        self.assertIn("100% and centred", msg)

    def test_reset_when_already_base(self):
        fake, mo, ctx = setup()
        self.assertIn("already at the base", say(ctx, "reset the zoom"))
        self.assertEqual([f for f, _ in fake.calls].count("nimbusZoomApply"), 0)

    def test_reset_position_only(self):
        fake, mo, ctx = setup(scale=120.0, position=(0.4, 0.6))
        run_tool("zoom_reset", {"what": "position"}, ctx)
        self.assertEqual(mo.clips[(0, 0)]["scale"], 120.0)
        self.assertEqual(mo.clips[(0, 0)]["position"], [0.5, 0.5])

    def test_zoom_out(self):
        fake, mo, ctx = setup(scale=100.0)
        say(ctx, "zoom out a bit")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 100 / 1.10, 3)

    def test_push_in_keys(self):
        fake, mo, ctx = setup()
        msg = say(ctx, "slow push in")
        m = mo.clips[(0, 0)]
        keys = m["scaleKeys"]
        self.assertAlmostEqual(keys[0]["v"], 100.0)
        self.assertAlmostEqual(keys[-1]["v"], 110.0)                        # slow = subtle
        self.assertEqual([k["t"] for k in keys], sorted(k["t"] for k in keys))
        self.assertAlmostEqual(keys[-1]["t"], 299 / 30, 4)
        self.assertEqual(m["positionKeys"], [])
        self.assertIn("Pushed in 10%", msg)
        apply_args = fake.called("nimbusZoomApply")[0]
        import json
        item = json.loads(apply_args["specJson"])["clips"][0]
        self.assertTrue(item["clear"])
        self.assertEqual(item["origin"], zoom.KEY_ORIGIN)
        self.assertLess(keys[1]["v"] - keys[0]["v"], keys[8]["v"] - keys[7]["v"])   # eased: starts slowly

    def test_pull_out_runs_backwards(self):
        fake, mo, ctx = setup()
        say(ctx, "pull out")
        keys = mo.clips[(0, 0)]["scaleKeys"]
        self.assertAlmostEqual(keys[0]["v"], 115.0)
        self.assertAlmostEqual(keys[-1]["v"], 100.0)

    def test_push_replaces_old_animation_and_keeps_base(self):
        fake, mo, ctx = setup(scale=80.0)
        say(ctx, "push in")
        say(fake.context(), "push in 30 percent")
        keys = mo.clips[(0, 0)]["scaleKeys"]
        self.assertAlmostEqual(keys[0]["v"], 80.0)                          # from the base, not from 92
        self.assertAlmostEqual(keys[-1]["v"], 104.0)
        say(fake.context(), "reset the zoom")
        self.assertEqual(mo.clips[(0, 0)]["scaleKeys"], [])
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 80.0)

    def test_reset_of_animation_with_no_memory_uses_least_zoomed_key(self):
        fake, mo, ctx = setup()
        mo.clips[(0, 0)].update(scale=118.0, scaleKeys=[{"t": 0, "v": 90.0}, {"t": 5, "v": 118.0}], positionKeys=[])
        say(ctx, "reset the zoom")
        self.assertEqual(mo.clips[(0, 0)]["scaleKeys"], [])
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 90.0)

    def test_punch_refuses_animated_clip(self):
        fake, mo, ctx = setup()
        mo.clips[(0, 0)].update(scaleKeys=[{"t": 0, "v": 100.0}, {"t": 5, "v": 110.0}])
        with self.assertRaises(SkillError) as e:
            say(ctx, "zoom in")
        self.assertIn("keyframes", str(e.exception))
        self.assertEqual(fake.called("nimbusZoomApply"), [])

    def test_push_with_focus_keys_position_too(self):
        fake, mo, ctx = setup()
        run_tool("zoom_motion", {"direction": "in", "percent": 30, "focus": "left", "easing": "linear"}, ctx)
        m = mo.clips[(0, 0)]
        self.assertEqual(len(m["scaleKeys"]), 2)
        self.assertEqual(len(m["positionKeys"]), 2)
        self.assertEqual(m["positionKeys"][0]["v"], [0.5, 0.5])
        self.assertGreater(m["positionKeys"][1]["v"][0], 0.5)

    def test_seconds_limits_the_move(self):
        fake, mo, ctx = setup()
        run_tool("zoom_motion", {"direction": "in", "seconds": 2, "easing": "linear"}, ctx)
        self.assertAlmostEqual(mo.clips[(0, 0)]["scaleKeys"][-1]["t"], 59 / 30, 4)

    def test_nudge(self):
        fake, mo, ctx = setup()
        say(ctx, "nudge it left")
        self.assertAlmostEqual(mo.clips[(0, 0)]["position"][0], 0.45)
        say(fake.context(), "move this up a bit")
        self.assertAlmostEqual(mo.clips[(0, 0)]["position"][1], 0.48)
        say(fake.context(), "nudge the clip right by 192 pixels")
        self.assertAlmostEqual(mo.clips[(0, 0)]["position"][0], 0.55)       # 192 of 1920 px = 10%
        say(fake.context(), "shift it down 5 percent")
        self.assertAlmostEqual(mo.clips[(0, 0)]["position"][1], 0.53)

    def test_nudge_warns_when_edge_shows(self):
        fake, mo, ctx = setup()
        msg = say(ctx, "nudge it left")        # a 100% clip that exactly fills the frame
        self.assertNotIn("edge", msg)          # cover == 1 means nothing to expose by this check
        fake, mo, ctx = setup(src=(2000, 1080))
        mo.clips[(0, 0)]["scale"] = 100.0
        msg = say(ctx, "nudge it left by 10 percent")
        self.assertIn("edge now shows", msg)

    def test_fill_and_fit(self):
        fake, mo, ctx = setup(src=(4000, 3000), scale=100.0)
        msg = run_tool("zoom_fit", {"mode": "fill"}, ctx)
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 48.0)
        self.assertIn("cropped", msg)
        msg = run_tool("zoom_fit", {"mode": "fit"}, fake.context())
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 36.0)
        self.assertIn("bars", msg)
        say(fake.context(), "reset the zoom")
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 100.0)

    def test_fill_needs_the_source_size(self):
        fake, mo, ctx = setup(src=None)
        with mock.patch.object(zoom, "_media_size", lambda p: None), self.assertRaises(SkillError) as e:
            run_tool("zoom_fit", {}, ctx)
        self.assertIn("cannot read the size", str(e.exception))

    def test_set(self):
        fake, mo, ctx = setup()
        say(ctx, "set scale to 125")
        self.assertEqual(mo.clips[(0, 0)]["scale"], 125.0)
        run_tool("zoom_set", {"x": 0.4, "y": 0.6}, ctx)
        self.assertEqual(mo.clips[(0, 0)]["position"], [0.4, 0.6])
        self.assertEqual(mo.clips[(0, 0)]["scale"], 125.0)
        with self.assertRaises(SkillError):
            run_tool("zoom_set", {}, ctx)

    def test_kenburns_on_stills_alternates(self):
        fake, mo, ctx = setup(video=[[("P1.jpg", 0, 5), ("P2.jpg", 5, 10)]], selected=("P1.jpg", "P2.jpg"), src=(4000, 3000))
        msg = say(ctx, "ken burns")
        a, b = mo.clips[(0, 0)], mo.clips[(0, 1)]
        self.assertAlmostEqual(a["scaleKeys"][0]["v"], 48.0)                # starts filling the frame
        self.assertAlmostEqual(a["scaleKeys"][-1]["v"], 48.0 * 1.15, 3)
        self.assertAlmostEqual(b["scaleKeys"][0]["v"], 48.0 * 1.15, 3)      # second one pulls out
        self.assertAlmostEqual(b["scaleKeys"][-1]["v"], 48.0)
        self.assertIn("zoom in", msg)
        self.assertIn("zoom out", msg)

    def test_kenburns_pan_on_a_wide_picture(self):
        fake, mo, ctx = setup(video=[[("P.jpg", 0, 6)]], selected=("P.jpg",), src=(6000, 2000))
        run_tool("zoom_kenburns", {"style": "pan_left", "percent": 10, "easing": "linear"}, ctx)
        m = mo.clips[(0, 0)]
        self.assertEqual(len(m["positionKeys"]), 2)
        self.assertLess(m["positionKeys"][0]["v"][0], m["positionKeys"][1]["v"][0])
        self.assertAlmostEqual(m["scaleKeys"][0]["v"], m["scaleKeys"][1]["v"])

    def test_alternate(self):
        vid = [[("A", 0, 5), ("B", 5, 10), ("C", 10, 15), ("D", 15, 20)]]
        fake, mo, ctx = setup(video=vid, selected=("A", "B", "C", "D"))
        msg = say(ctx, "punch in on every other clip")
        self.assertEqual([mo.clips[(0, i)]["scale"] for i in range(4)], [100.0, 115.0, 100.0, 115.0])
        self.assertIn("2 of 4", msg)
        say(fake.context(), "punch in on every other clip")             # idempotent: from the base, not compounding
        self.assertEqual([mo.clips[(0, i)]["scale"] for i in range(4)], [100.0, 115.0, 100.0, 115.0])
        run_tool("zoom_alternate", {"start_with": "first", "percent": 10}, ctx)
        self.assertEqual([round(mo.clips[(0, i)]["scale"], 1) for i in range(4)], [110.0, 115.0, 110.0, 115.0])

    def test_alternate_whole_track_asks_first(self):
        vid = [[("A", 0, 5), ("B", 5, 10), ("C", 10, 15)]]
        fake, mo, ctx = setup(video=vid, selected=())
        with self.assertRaises(NeedsApproval):
            say(ctx, "alternate the zoom")
        ctx2 = fake.context(approved=True)
        say(ctx2, "alternate the zoom")
        self.assertEqual([mo.clips[(0, i)]["scale"] for i in range(3)], [100.0, 115.0, 100.0])

    def test_many_clips_ask_first(self):
        vid = [[(f"C{i}", i * 2, i * 2 + 2) for i in range(10)]]
        names = tuple(f"C{i}" for i in range(10))
        fake, mo, ctx = setup(video=vid, selected=names)
        with self.assertRaises(NeedsApproval) as e:
            say(ctx, "zoom in slightly")
        self.assertIn("10 clips", e.exception.summary)
        say(fake.context(approved=True), "zoom in slightly")
        self.assertTrue(all(abs(mo.clips[(0, i)]["scale"] - 110.0) < 1e-6 for i in range(10)))

    def test_unverified_change_is_not_claimed(self):
        fake, mo, ctx = setup(lie=True)
        with self.assertRaises(SkillError) as e:
            say(ctx, "zoom in slightly")
        self.assertIn("read back", str(e.exception))

    def test_locked_track(self):
        fake, mo, ctx = setup()
        fake.timeline["tracks"]["video"][0]["locked"] = True
        with self.assertRaises(SkillError) as e:
            say(ctx, "zoom in")
        self.assertIn("locked", str(e.exception))

    def test_track_argument_and_selection_on_v2(self):
        vid = [[("A", 0, 10)], [("B", 0, 10)]]
        fake, mo, ctx = setup(video=vid, selected=(), playhead=1.0)
        run_tool("zoom_punch", {"percent": 20, "track": "V1"}, ctx)
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 120.0)
        self.assertEqual(mo.clips[(1, 0)]["scale"], 100.0)
        run_tool("zoom_punch", {"percent": 20}, ctx)                          # topmost clip under the playhead is V2
        self.assertAlmostEqual(mo.clips[(1, 0)]["scale"], 120.0)
        with self.assertRaises(SkillError):
            run_tool("zoom_punch", {"track": "A1"}, ctx)

    def test_punch_to_percent_is_absolute_from_base(self):
        fake, mo, ctx = setup()
        run_tool("zoom_punch", {"percent": 20}, ctx)
        run_tool("zoom_punch", {"to_percent": 130}, fake.context())
        self.assertAlmostEqual(mo.clips[(0, 0)]["scale"], 130.0)

    def test_scale_out_of_range_refused(self):
        fake, mo, ctx = setup(scale=900.0)
        with self.assertRaises(SkillError):
            run_tool("zoom_punch", {"percent": 100}, ctx)

    def test_undo_is_counted(self):
        from editing.core import HISTORY
        fake, mo, ctx = setup()
        before = len(HISTORY.items)
        say(ctx, "zoom in")
        self.assertEqual(len(HISTORY.items), min(50, before + 1))
        self.assertEqual(HISTORY.items[-1][0], "Zoom")
        self.assertEqual(HISTORY.items[-1][1], 1)                             # one Scale write

    def test_info(self):
        fake, mo, ctx = setup(scale=120.0)
        self.assertIn("scale 120%", say(ctx, "what's the zoom on this clip"))
        run_tool("zoom_motion", {}, ctx)
        self.assertIn("animated", run_tool("zoom_info", {}, fake.context()))


class Registry(unittest.TestCase):
    def test_examples_route_here(self):
        for c in [c for c in editing.COMMANDS if c.module.endswith("zoom")]:
            self.assertGreaterEqual(len(c.examples), 2, c.name)
            for ex in c.examples:
                got = match(ex)
                self.assertIsNotNone(got, ex)
                self.assertEqual(got[0].name, c.name, ex)

    def test_names_are_prefixed(self):
        for c in editing.COMMANDS:
            if c.module.endswith("zoom"):
                self.assertTrue(c.name.startswith("zoom_"), c.name)
        for t in editing.TOOLS.values():
            if t.module.endswith("zoom"):
                self.assertTrue(t.name.startswith("zoom_"), t.name)

    def test_slow_zoom_words_go_to_push_not_punch(self):
        self.assertEqual(match("zoom in slowly")[0].name, "zoom_push")
        self.assertEqual(match("zoom in slightly")[0].name, "zoom_in")
        self.assertEqual(match("zoom out slowly")[0].name, "zoom_pull")
        self.assertEqual(match("zoom out a bit")[0].name, "zoom_out")

    def test_find_tools(self):
        names = [h["name"] for h in editing.find_tools("slow push in on the clip with keyframes")]
        self.assertIn("zoom_motion", names)
        names = [h["name"] for h in editing.find_tools("ken burns on a photo")]
        self.assertIn("zoom_kenburns", names)


if __name__ == "__main__":
    unittest.main()
