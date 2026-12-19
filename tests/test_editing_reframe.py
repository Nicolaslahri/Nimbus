"""Reframe skill: the path math, the commands and tools against a fake Premiere that stores Motion, the OpenCV worker with a
stand-in cv2, and (when ffmpeg exists) the real one-pass sampler on a synthetic video."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import editing  # noqa: E402,F401
from editing import reframe as rf  # noqa: E402
from editing.core import NeedsApproval, SkillError, match, run_command, run_tool  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402


# ---------------------------------------------------------------- a fake Motion store (what reframe.jsx would answer)

class FakeMotion:
    def __init__(self, fake, src=(1920, 1080), lie=False, scale=100.0, scale_animated=False):
        self.fake, self.src, self.lie = fake, src, lie
        self.clips = {}
        for tr in fake.timeline["tracks"]["video"]:
            for c in tr["clips"]:
                self.clips[(tr["index"], c["index"])] = {"scale": scale, "position": [0.5, 0.5], "anchor": [0.5, 0.5],
                                                         "keys": [], "scaleAnimated": scale_animated}
        fake.on("nimbusReframeRead", self.read)
        fake.on("nimbusReframeApply", self.apply)

    def read(self, args):
        rows = []
        for r in json.loads(args["specJson"])["clips"]:
            m = self.clips[(r["track"], r["clip"])]
            rows.append({"ok": True, "track": r["track"], "clip": r["clip"], "scale": m["scale"], "position": list(m["position"]),
                         "anchor": m["anchor"], "uniform": True, "scaleAnimated": m["scaleAnimated"],
                         "positionKeys": copy.deepcopy(m["keys"]),
                         "source": {"w": self.src[0], "h": self.src[1]} if self.src else None})
        return {"clips": rows}

    def apply(self, args):
        out = []
        for it in json.loads(args["specJson"])["clips"]:
            m = self.clips[(it["track"], it["clip"])]
            if it.get("clearPosition") or it.get("positionKeys"):
                m["keys"] = []
            if it.get("scale") is not None:
                assert not m["scaleAnimated"]
                m["scale"] = it["scale"] + (7 if self.lie else 0)
            if it.get("position"):
                m["position"] = list(it["position"])
            if it.get("positionKeys"):
                m["keys"] = [dict(k) for k in it["positionKeys"]]
                m["position"] = list(it["positionKeys"][0]["v"])
            out.append({"track": it["track"], "clip": it["clip"], "ok": True, "verified": not self.lie,
                        "notes": ["Scale: Premiere read back a different value"] if self.lie else [],
                        "after": {"scale": m["scale"], "position": m["position"], "positionAnimated": bool(m["keys"])}})
        return {"clips": out}


def setup(video=None, selected=("A",), playhead=1.0, seq=(1080, 1920), **kw):
    tl = make_timeline(video=video or [[("A", 0, 10), ("B", 10, 20)]], selected=selected, playhead=playhead,
                       width=seq[0], height=seq[1])
    fake = FakePremiere(tl)
    motion = FakeMotion(fake, **kw)
    return fake, motion, fake.context()


def say(ctx, text):
    got = match(text)
    assert got, f"no command for {text!r}"
    return run_command(*got, ctx=ctx)


def walk(x0, x1, seconds=10.0, rate=4.0, y=0.4, size=0.12):
    """A face walking from x0 to x1: an Analysis like analyze_range would return."""
    n = int(seconds * rate)
    times = [i / rate for i in range(n)]
    faces = [[(x0 + (x1 - x0) * i / (n - 1), y, size, size * 1.3)] for i in range(n)]
    return rf.Analysis(times, faces, [None] * n, [], "opencv", "", times)


def run_with(analysis, fn, *a, **kw):
    with mock.patch.object(rf, "analyze_range", return_value=analysis), \
         mock.patch("editing.reframe.os.path.exists", return_value=True):
        return fn(*a, **kw)


# ---------------------------------------------------------------- the math

class Math(unittest.TestCase):
    def test_parse_aspect(self):
        self.assertAlmostEqual(rf.parse_aspect("vertical"), 9 / 16)
        self.assertAlmostEqual(rf.parse_aspect("TikTok"), 9 / 16)
        self.assertAlmostEqual(rf.parse_aspect("4:5"), 0.8)
        self.assertAlmostEqual(rf.parse_aspect("square"), 1.0)
        self.assertIsNone(rf.parse_aspect(None))
        with self.assertRaises(SkillError):
            rf.parse_aspect("banana")

    def test_samples_capped_and_short_clips_still_looked_at(self):
        self.assertEqual(rf.plan_samples(10), (4.0, 40))
        rate, n = rf.plan_samples(1000)
        self.assertEqual(n, rf.MAX_SAMPLES)
        self.assertAlmostEqual(rate * 1000, rf.MAX_SAMPLES)
        self.assertGreaterEqual(rf.plan_samples(0.5)[1], 4)
        self.assertEqual(rf.plan_samples(0)[1], 1)

    def test_pick_subject_keeps_the_same_person(self):
        a, b = (0.3, 0.4, 0.10, 0.13), (0.7, 0.4, 0.12, 0.15)     # b is slightly bigger
        frames = [[a], [a, b], [a, b], [b, a]]
        got = rf.pick_subject(frames)
        self.assertEqual(got, [a, a, a, a])                       # sticks with a, who was there first
        self.assertEqual(rf.pick_subject([[a, b]], "right"), [b])
        self.assertEqual(rf.pick_subject([[a, b]], "left"), [a])
        self.assertEqual(rf.pick_subject([[a, b]]), [b])          # nobody to stick to: the biggest
        self.assertEqual(rf.pick_subject([[(0.5, 0.5, 0.01, 0.01)], []]), [None, None])   # too small

    def test_isolated_detection_is_dropped_but_short_evidence_is_kept(self):
        pts = [(0.5, 0.4, .1, .1)] * 5 + [None] * 3 + [(0.1, 0.9, .1, .1)] + [None] * 3 + [(0.5, 0.4, .1, .1)] * 5
        out = rf.reject_isolated(pts)
        self.assertIsNone(out[8])
        self.assertEqual(sum(1 for p in out if p), 10)
        few = [None, (0.2, 0.2, .1, .1), None, (0.8, 0.8, .1, .1)]
        self.assertEqual(rf.reject_isolated(few), few)

    def test_fill_path_bridges_short_gaps_and_falls_back(self):
        t = [i * 0.25 for i in range(8)]
        faces = [(0.2, 0.4, .1, .1), None, None, (0.5, 0.4, .1, .1), None, None, None, None]
        motion = [None] * 8
        motion[7] = (0.9, 0.5)
        path, labels, method = rf.fill_path(faces, motion, t)
        self.assertEqual(method, "faces")
        self.assertEqual(labels[:4], ["face", "interp", "interp", "face"])
        self.assertAlmostEqual(path[1][0], 0.3)
        self.assertEqual(labels[7], "motion")
        self.assertEqual(labels[5], "hold")
        # no face at all: movement; nothing at all: centre
        self.assertEqual(rf.fill_path([None] * 3, [(0.2, 0.2), None, (0.4, 0.4)], [0, 1, 2])[2], "motion")
        p, _, m = rf.fill_path([None] * 3, [None] * 3, [0, 1, 2])
        self.assertEqual((m, p[0]), ("center", (0.5, 0.5)))
        self.assertEqual(rf.fill_path([(0.1, 0.1, .1, .1)] * 3, [None] * 3, [0, 1, 2], mode="center")[2], "center")
        self.assertEqual(rf.fill_path([(0.1, 0.1, .1, .1)] * 3, [(0.9, 0.9)] * 3, [0, 1, 2], mode="motion")[0][0], (0.9, 0.9))

    def test_gauss_keeps_a_constant_and_flattens_a_spike(self):
        t = [i * 0.25 for i in range(20)]
        self.assertAlmostEqual(rf.gauss([0.4] * 20, t, 0.6)[10], 0.4)
        spike = [0.5] * 20
        spike[10] = 0.9
        self.assertLess(rf.gauss(spike, t, 0.6)[10], 0.7)

    def test_follow_has_a_dead_zone_and_a_speed_limit(self):
        t = [i * 0.25 for i in range(12)]
        wobble = [0.5, 0.52, 0.49, 0.51, 0.5, 0.52, 0.5, 0.5, 0.51, 0.5, 0.49, 0.5]
        self.assertTrue(all(abs(v - 0.5) < 1e-9 for v in rf.follow(wobble, t, 0.05, 1.0)))   # no twitching
        jump = [0.2] * 6 + [0.8] * 6
        out = rf.follow(jump, t, 0.02, 0.4)
        for a, b in zip(out, out[1:]):
            self.assertLessEqual(abs(b - a), 0.4 * 0.25 + 1e-9)      # never faster than the limit
        self.assertGreater(out[-1], 0.6)                              # but it does catch up

    def test_simplify_keeps_the_ends_and_the_corners(self):
        pts = [(i / 4, 0.5, 0.5) for i in range(9)] + [(2 + i / 4, 0.5 + 0.1 * (i + 1), 0.5) for i in range(8)]
        keys = rf.simplify(pts, 0.004, 60)
        self.assertEqual(keys[0], pts[0])
        self.assertEqual(keys[-1], pts[-1])
        self.assertIn(pts[8], keys)                                   # the corner where it starts to move
        self.assertLessEqual(len(keys), 4)
        noisy = [(i / 4, 0.5 + (0.01 if i % 2 else -0.01) * (i % 7), 0.5) for i in range(80)]
        self.assertLessEqual(len(rf.simplify(noisy, 0.001, 12)), 12)

    def test_framing_geometry(self):
        fr = rf.Framing((1920, 1080), (1080, 1920), rf.fill_scale((1920, 1080), (1080, 1920)))
        self.assertAlmostEqual(fr.scale, 177.7778, 3)
        self.assertAlmostEqual(fr.size[0], 3.1605, 3)
        self.assertAlmostEqual(fr.size[1], 1.0, 3)
        self.assertTrue(fr.has_room(0))
        self.assertFalse(fr.has_room(1))
        self.assertAlmostEqual(fr.position(0.5, 0, 0.5), 0.5)
        # the subject really lands at the target, and a subject at the picture's edge cannot pull an edge into frame
        for u in (0.3, 0.5, 0.65):
            self.assertAlmostEqual(fr.where(u, 0.5, [fr.position(u, 0, 0.5), 0.5])[0], 0.5, 6)
        lo, hi = fr.bounds(0)
        self.assertEqual(fr.position(0.0, 0, 0.5), hi)
        self.assertEqual(fr.position(1.0, 0, 0.5), lo)
        self.assertAlmostEqual(fr.centered(1), 0.5)
        # a smaller-than-frame axis is centred, never moved
        small = rf.Framing((1000, 1000), (1920, 1080), 50)
        self.assertFalse(small.has_room(0))

    def test_plan_keys_keeps_a_walking_subject_in_frame(self):
        an = walk(0.3, 0.7)
        fr = rf.Framing((1920, 1080), (1080, 1920), rf.fill_scale((1920, 1080), (1080, 1920)))
        pts = [(f[0][0], f[0][1]) for f in an.faces]
        keys = rf.plan_keys(an.clip_seconds, pts, [], fr, 30.0, rf.SMOOTHING["normal"])
        self.assertLessEqual(len(keys), rf.MAX_KEYS)
        self.assertEqual(keys[0][0], 0.0)
        self.assertGreater(keys[-1][0], 9.5)
        lo, hi = fr.bounds(0)
        for _, x, y in keys:
            self.assertTrue(lo - 1e-9 <= x <= hi + 1e-9)
            self.assertAlmostEqual(y, 0.5)                            # no vertical room: never moves up or down
        kd = [{"t": t, "v": [x, y]} for t, x, y in keys]
        for t, p in zip(an.clip_seconds, pts):
            frame_x = fr.where(p[0], p[1], rf.position_at(kd, [0.5, 0.5], t))[0]
            self.assertLess(abs(frame_x - 0.5), 0.22, (t, frame_x))   # the face stays near the middle of the frame
        # strictly increasing times, all on frames
        for a, b in zip(keys, keys[1:]):
            self.assertGreater(b[0], a[0])
        for t, _, _ in keys:
            self.assertAlmostEqual(t * 30, round(t * 30), 6)

    def test_still_subject_needs_no_keyframes(self):
        an = walk(0.4, 0.4)
        fr = rf.Framing((1920, 1080), (1080, 1920), 177.78)
        keys = rf.plan_keys(an.clip_seconds, [(0.4, 0.4)] * len(an.times), [], fr, 30.0, rf.SMOOTHING["normal"])
        self.assertTrue(rf.is_static(keys))

    def test_a_cut_is_a_jump_not_a_pan(self):
        t = [i * 0.25 for i in range(40)]
        path = [(0.25, 0.4)] * 20 + [(0.75, 0.4)] * 20
        fr = rf.Framing((1920, 1080), (1080, 1920), 177.78)
        keys = rf.plan_keys(t, path, [20], fr, 30.0, rf.SMOOTHING["normal"])
        kd = [{"t": a, "v": [x, y]} for a, x, y in keys]
        before = rf.position_at(kd, [0.5, 0.5], 4.9)[0]
        at_cut = rf.position_at(kd, [0.5, 0.5], 5.0)[0]
        self.assertAlmostEqual(before, rf.position_at(kd, [0.5, 0.5], 3.0)[0], 3)   # held right up to the cut
        self.assertGreater(abs(at_cut - before), 0.5)                               # then jumps
        self.assertLess(rf.plan_keys(t, path, [], fr, 30.0, rf.SMOOTHING["normal"])[0][0], 1e-9)

    def test_vertical_room_uses_headroom(self):
        fr = rf.Framing((1920, 1080), (1920, 1080), 150)             # zoomed in on a same-shape clip: room on both axes
        keys = rf.plan_keys([0, 1, 2], [(0.5, 0.45)] * 3, [], fr, 30.0, rf.SMOOTHING["normal"], headroom=0.42)
        self.assertAlmostEqual(fr.where(0.5, 0.45, [keys[0][1], keys[0][2]])[1], 0.42, 6)

    def test_cuts_and_motion_from_tiny_frames(self):
        w, h = 8, 4
        dark, bright = bytes([10] * 32), bytes([200] * 32)
        self.assertEqual(rf.cut_indices([dark, dark, bright, bright]), [2])
        still = [bytes([50] * 32)] * 3
        self.assertEqual(rf.motion_centroids(still, w, h), [None, None, None])
        moved = bytearray([50] * 32)
        for y in range(4):
            moved[y * 8 + 6] = 150                                    # a change at column 6
        m = rf.motion_centroids([bytes([50] * 32), bytes(moved)], w, h)
        self.assertAlmostEqual(m[1][0], 6.5 / 8)
        self.assertEqual(m[0], m[1])
        self.assertEqual(rf.motion_centroids([dark, bright], w, h, cuts={1})[1], None)   # a cut is not movement

    def test_caption_band_avoids_faces(self):
        face = {"x": 0.3, "y": 0.2, "w": 0.3, "h": 0.2, "cx": 0.45, "cy": 0.3}
        c = rf.caption_band([face])
        self.assertEqual(c["band"], "bottom")
        self.assertGreater(c["y"], 0.6)
        low = dict(face, y=0.6, cy=0.7)
        self.assertEqual(rf.caption_band([low])["band"], "top")
        self.assertEqual(rf.caption_band([])["band"], "bottom")

    def test_position_at(self):
        k = [{"t": 0, "v": [0.4, 0.5]}, {"t": 2, "v": [0.6, 0.5]}]
        self.assertEqual(rf.position_at(k, [0.5, 0.5], -1), [0.4, 0.5])
        self.assertAlmostEqual(rf.position_at(k, [0.5, 0.5], 1)[0], 0.5)
        self.assertEqual(rf.position_at(k, [0.5, 0.5], 9), [0.6, 0.5])
        self.assertEqual(rf.position_at([], [0.3, 0.3], 1), [0.3, 0.3])


# ---------------------------------------------------------------- commands and tools

class Handlers(unittest.TestCase):
    def setUp(self):
        rf._BEFORE.clear()

    def test_commands_route(self):
        for text, name in [("auto reframe", "reframe_auto"), ("reframe this clip", "reframe_auto"), ("reframe to vertical", "reframe_auto"),
                           ("follow the subject", "reframe_follow"), ("track my face", "reframe_follow"),
                           ("follow the person on the left", "reframe_side"), ("reset the reframe", "reframe_reset")]:
            self.assertEqual(match(text)[0].name, name, text)
        self.assertEqual(match("reframe for tiktok")[1], {"aspect": "tiktok"})
        self.assertEqual(match("follow the person on the right")[1], {"side": "right"})

    def test_reframe_a_walking_speaker(self):
        fake, motion, ctx = setup()
        msg = run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertIn("Reframed A", msg)
        self.assertIn("followed the face", msg)
        self.assertIn("100%", msg)
        m = motion.clips[(0, 0)]
        self.assertAlmostEqual(m["scale"], 177.778, 2)
        self.assertGreaterEqual(len(m["keys"]), 2)
        self.assertLessEqual(len(m["keys"]), rf.MAX_KEYS)
        self.assertEqual(len(fake.called("nimbusReframeApply")), 1)
        self.assertEqual(len(fake.called("nimbusReframeRead")), 1)
        item = json.loads(fake.called("nimbusReframeApply")[0]["specJson"])["clips"][0]
        self.assertEqual(item["origin"], rf.KEY_ORIGIN)
        self.assertTrue(item["clearPosition"])
        from editing.core import HISTORY
        self.assertEqual(HISTORY.items[-1][0], "Reframe")
        # the other clip is untouched
        self.assertEqual(motion.clips[(0, 1)]["scale"], 100.0)

    def test_still_subject_sets_a_plain_position(self):
        fake, motion, ctx = setup()
        msg = run_with(walk(0.4, 0.4), say, ctx, "follow the subject")
        m = motion.clips[(0, 0)]
        self.assertEqual(m["keys"], [])
        self.assertIn("no keyframes needed", msg)
        self.assertLess(m["position"][0], 0.5 + 1.6)       # a number, set directly
        self.assertNotEqual(m["position"], [0.5, 0.5])

    def test_no_detector_follows_movement_and_says_how_to_fix(self):
        an = walk(0.3, 0.7)
        an.faces = [[] for _ in an.faces]
        an.motion = [(0.3 + 0.4 * i / (len(an.times) - 1), 0.5) for i in range(len(an.times))]
        an.detector, an.note = "none", "OpenCV is not installed"
        fake, motion, ctx = setup()
        msg = run_with(an, say, ctx, "auto reframe")
        self.assertIn("followed the movement", msg)
        self.assertIn("install opencv", msg)
        self.assertGreaterEqual(len(motion.clips[(0, 0)]["keys"]), 2)

    def test_nothing_found_centres(self):
        an = walk(0.3, 0.7)
        an.faces = [[] for _ in an.faces]
        fake, motion, ctx = setup()
        msg = run_with(an, say, ctx, "auto reframe")
        self.assertIn("centred", msg)
        self.assertEqual(motion.clips[(0, 0)]["keys"], [])
        self.assertAlmostEqual(motion.clips[(0, 0)]["position"][0], 0.5)

    def test_wrong_shape_sequence_is_explained(self):
        fake, motion, ctx = setup(seq=(1920, 1080))
        with self.assertRaises(SkillError) as e:
            run_with(walk(0.3, 0.7), run_tool, "reframe_apply", {"aspect": "9:16"}, ctx)
        self.assertIn("1920x1080", str(e.exception))
        self.assertEqual(fake.called("nimbusReframeApply"), [])

    def test_same_shape_has_nothing_to_pan_unless_tightened(self):
        fake, motion, ctx = setup(seq=(1920, 1080))
        with self.assertRaises(SkillError) as e:
            run_with(walk(0.3, 0.7), run_tool, "reframe_apply", {}, ctx)
        self.assertIn("nothing to pan", str(e.exception))
        msg = run_with(walk(0.3, 0.7), run_tool, "reframe_apply", {"tighten": 1.3}, ctx)
        self.assertIn("scale 100 to 130", msg)

    def test_unverified_write_is_reported_not_claimed(self):
        fake, motion, ctx = setup(lie=True)
        with self.assertRaises(SkillError) as e:
            run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertIn("A:", str(e.exception))

    def test_animated_scale_is_refused(self):
        fake, motion, ctx = setup(scale_animated=True)
        with self.assertRaises(SkillError) as e:
            run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertIn("reset the zoom", str(e.exception))

    def test_unknown_source_size_and_missing_file(self):
        fake, motion, ctx = setup(src=None)
        with mock.patch("video.probe", return_value={"width": 0, "height": 0}), \
             self.assertRaises(SkillError) as e:
            run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertIn("picture size", str(e.exception))
        fake, motion, ctx = setup()
        with mock.patch.object(rf, "analyze_range", return_value=walk(0.3, 0.7)), self.assertRaises(SkillError) as e2:
            say(ctx, "reframe this clip")                 # /media/A.mp4 does not exist
        self.assertIn("media file", str(e2.exception))

    def test_many_clips_ask_first(self):
        clips = [(f"C{i}", i * 2, i * 2 + 2) for i in range(8)]
        fake, motion, ctx = setup(video=[clips], selected=[c[0] for c in clips])
        with self.assertRaises(NeedsApproval):
            run_with(walk(0.3, 0.7, 2), say, ctx, "reframe this clip")
        ctx.approved = True
        msg = run_with(walk(0.3, 0.7, 2), say, ctx, "reframe this clip")
        self.assertIn("8 clips", msg)
        self.assertEqual(len(fake.called("nimbusReframeApply")), 1)       # one round trip for all of them

    def test_left_and_right_person(self):
        n = 40
        times = [i / 4 for i in range(n)]
        two = rf.Analysis(times, [[(0.25, 0.4, .1, .13), (0.75, 0.4, .1, .13)] for _ in times], [None] * n, [], "opencv", "", times)
        fake, motion, ctx = setup()
        run_with(two, say, ctx, "follow the person on the left")
        left = motion.clips[(0, 0)]["position"][0]
        run_with(two, say, ctx, "follow the person on the right")
        right = motion.clips[(0, 0)]["position"][0]
        self.assertGreater(left, right)       # the picture moves right to show the left person

    def test_reset_restores_what_it_found(self):
        fake, motion, ctx = setup()
        motion.clips[(0, 0)]["scale"], motion.clips[(0, 0)]["position"] = 120.0, [0.45, 0.5]
        run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertNotEqual(motion.clips[(0, 0)]["scale"], 120.0)
        msg = say(ctx, "reset the reframe")
        m = motion.clips[(0, 0)]
        self.assertEqual((m["scale"], m["position"], m["keys"]), (120.0, [0.45, 0.5], []))
        self.assertIn("as it was", msg)
        msg2 = say(ctx, "reset the reframe")             # nothing remembered now: centre, scale untouched
        self.assertIn("Scale is unchanged", msg2)

    def test_reframe_twice_is_the_same(self):
        fake, motion, ctx = setup()
        run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        first = copy.deepcopy(motion.clips[(0, 0)])
        run_with(walk(0.3, 0.7), say, ctx, "reframe this clip")
        self.assertEqual(motion.clips[(0, 0)]["keys"], first["keys"])
        self.assertEqual(motion.clips[(0, 0)]["scale"], first["scale"])

    def test_face_boxes_for_other_skills(self):
        fake, motion, ctx = setup(playhead=1.0)
        an = rf.Analysis([0.25, 0.5, 0.75, 1.0, 1.25], [[(0.5, 0.4, 0.1, 0.13)]] * 5, [None] * 5, [], "opencv", "", [0.25, 0.5, 0.75, 1.0, 1.25])
        motion.clips[(0, 0)]["scale"] = 177.7778
        with mock.patch.object(rf, "analyze_range", return_value=an), mock.patch("editing.reframe.os.path.exists", return_value=True):
            r = run_tool("reframe_faces", {}, ctx)
        self.assertEqual(len(r["faces"]), 1)
        f = r["faces"][0]
        self.assertAlmostEqual(f["cx"], 0.5, 3)                    # centred picture, centred face
        self.assertAlmostEqual(f["w"], 0.1 * 3.1605, 3)            # a tenth of the picture is 32% of the vertical frame
        self.assertEqual(r["caption"]["band"], "bottom")
        self.assertEqual(r["source"][0]["cx"], 0.5)

    def test_tools_registered(self):
        for name in ("reframe_apply", "reframe_faces", "reframe_reset"):
            self.assertIn(name, editing.TOOLS)
        hits = [h["name"] for h in editing.find_tools("make this vertical and keep the face in frame")]
        self.assertIn("reframe_apply", hits)

    def test_bad_arguments(self):
        fake, motion, ctx = setup()
        for kw in ({"tighten": 9}, {"mode": "psychic"}, {"subject": "everyone"}, {"smoothing": "wavy"}, {"aspect": "banana"}):
            with self.assertRaises(SkillError, msg=str(kw)):
                run_with(walk(0.3, 0.7), run_tool, "reframe_apply", kw, ctx)


# ---------------------------------------------------------------- the OpenCV worker, with a stand-in cv2

FAKE_CV2 = '''
import os
class _Img:
    shape = (180, 320)
class _Cascade:
    def __init__(self, path): self.path = path
    def empty(self): return False
    def detectMultiScale(self, g, s, n, minSize=None):
        return [(120, 40, 80, 80)] if "frontal" in self.path else []
class data: haarcascades = "/x/"
def CascadeClassifier(p): return _Cascade(p)
def imread(f, flag): return _Img()
def equalizeHist(g): return g
def flip(g, c): return g
'''


class Worker(unittest.TestCase):
    def test_worker_reads_every_jpeg_and_reports_normalised_boxes(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "fake", "cv2"))
            with open(os.path.join(d, "fake", "cv2", "__init__.py"), "w") as fh:
                fh.write(FAKE_CV2)
            frames = os.path.join(d, "frames")
            os.makedirs(frames)
            for i in range(3):
                with open(os.path.join(frames, f"f{i + 1:05d}.jpg"), "wb") as fh:
                    fh.write(b"x")
            r = subprocess.run([sys.executable, "-c", rf.WORKER, json.dumps([os.path.join(d, "fake")]), frames],
                               capture_output=True, text=True, timeout=30)
            data = json.loads(r.stdout.strip().splitlines()[-1])
            self.assertEqual(len(data["frames"]), 3)
            cx, cy, w, h = data["frames"][0][0]
            self.assertAlmostEqual(cx, 160 / 320)
            self.assertAlmostEqual(cy, 80 / 180)
            self.assertAlmostEqual(w, 80 / 320)
        finally:
            shutil.rmtree(d)

    def test_worker_without_opencv_says_so(self):
        r = subprocess.run([sys.executable, "-c", "import sys; sys.modules['cv2']=None\n" + rf.WORKER, "[]", tempfile.gettempdir()],
                           capture_output=True, text=True, timeout=30)
        self.assertIn("OpenCV is not available", json.loads(r.stdout.strip().splitlines()[-1])["error"])

    def test_run_detector_tries_the_next_python_and_remembers_the_good_one(self):
        class R:
            def __init__(self, out): self.stdout, self.stderr, self.returncode = out, "", 0
        answers = iter([R(json.dumps({"error": "OpenCV is not available: x"})), R(json.dumps({"frames": [[[0.5, 0.5, 0.1, 0.1]]]}))])
        rf._PY.clear()
        with mock.patch.object(rf, "_python_candidates", return_value=["pyA", "pyB"]), \
             mock.patch.object(rf, "_opencv_paths", return_value=[]), \
             mock.patch("video._run", side_effect=lambda *a, **k: next(answers)):
            frames, why = rf.run_detector("/tmp/none")
        self.assertEqual(frames, [[[0.5, 0.5, 0.1, 0.1]]])
        self.assertEqual(rf._PY["py"], "pyB")
        rf._PY.clear()


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class RealSampler(unittest.TestCase):
    def test_one_pass_sampling_finds_the_cut(self):
        d = tempfile.mkdtemp()
        try:
            clip = os.path.join(d, "t.mp4")
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=3:size=320x180:rate=25",
                            "-f", "lavfi", "-i", "color=c=black:size=320x180:rate=25:d=1", "-filter_complex", "[0][1]concat=n=2:v=1:a=0", clip],
                           check=True, timeout=60)
            rf._PY["no_cv"] = ("test", __import__("time").time())          # skip the detector: only the sampler is under test
            rf._CACHE.clear()
            a = rf.analyze_range(clip, 0, 4.0)
            self.assertEqual(len(a.times), 16)
            self.assertEqual(a.breaks, [12])                                # 3 s at 4 per second
            self.assertEqual(a.detector, "none")
            self.assertEqual(len(a.motion), 16)
            self.assertIsNone(a.motion[12])                                 # the cut is not movement
            b = rf.analyze_range(clip, 0, 4.0)
            self.assertIs(a, b)                                             # second look comes from the cache
            rf._PY.clear()
        finally:
            rf._PY.clear()
            shutil.rmtree(d)


if __name__ == "__main__":
    unittest.main()
