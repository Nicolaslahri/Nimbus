"""Reframe track: the path maths, the file reader with a stub detector on synthetic frames, consent and privacy, the
feature's cards and buttons, and the keyframes read back by editing/reframe.py.

No camera, no network, no model: the detector is a stub that finds the white ellipse in each synthetic frame. The
OpenCV file reader is exercised only when OpenCV is installed (a real VideoWriter file), and skipped otherwise.
"""
import json
import math
import os
import random
import socket
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import editing  # noqa: E402,F401
from editing import reframe as rf  # noqa: E402
from editing.core import SkillError  # noqa: E402
from editing.testing import FakePremiere, make_timeline  # noqa: E402

from camera import consent, kill, reframe_track as rt, router  # noqa: E402
from camera import features as feat  # noqa: E402
from camera.errors import CameraError  # noqa: E402
from camera.features import FeatureContext  # noqa: E402
from camera.features import reframe_track as feature  # noqa: E402
from camera_testkit import CamCase  # noqa: E402
from test_editing_reframe import FakeMotion  # noqa: E402

try:
    import cv2  # noqa: E402
except ImportError:  # the file reader test needs it; everything else does not
    cv2 = None

SRC_W, SRC_H = 1920, 1080
FW, FH = 320, 180                      # the synthetic frames are small: only the ellipse matters


def ellipse_frame(cx, cy, w=FW, h=FH):
    """Black frame with a white ellipse (the 'face') centred at shares (cx, cy)."""
    img = np.zeros((h, w, 3), np.uint8)
    yy, xx = np.mgrid[0:h, 0:w]
    a, b = w * 0.05, h * 0.12
    img[((xx - cx * w) / a) ** 2 + ((yy - cy * h) / b) ** 2 <= 1] = 255
    return img


class EllipseDetector:
    """Stands in for MediaPipe: reads the ellipse's centre and size from the pixels. None when there is no ellipse."""

    def detect(self, frame):
        mask = frame[:, :, 0] > 200
        if not mask.any():
            return None
        ys, xs = np.nonzero(mask)
        h, w = frame.shape[:2]
        return ((xs.min() + xs.max() + 1) / 2 / w, (ys.min() + ys.max() + 1) / 2 / h,
                (xs.max() - xs.min() + 1) / w, (ys.max() - ys.min() + 1) / h)


class FakeSource:
    """What VideoFile is: a context manager with .info and .samples(). pos(t) -> (cx, cy) or None (no face)."""

    def __init__(self, pos, seconds=20.0, rate=5.0):
        self.pos, self.seconds, self.rate = pos, seconds, rate
        self.info = {"width": SRC_W, "height": SRC_H, "fps": 30.0, "duration": seconds}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def samples(self, rate=5.0):
        for i in range(int(self.seconds * self.rate)):
            t = i / self.rate
            p = self.pos(t)
            yield t, ellipse_frame(*p) if p else np.zeros((FH, FW, 3), np.uint8)


def inside(keys, cw, ch):
    for k in keys:
        z = k["zoom"]
        assert k["cx"] - cw / z / 2 >= -1e-9 and k["cx"] + cw / z / 2 <= 1 + 1e-9, k
        assert k["cy"] - ch / z / 2 >= -1e-9 and k["cy"] + ch / z / 2 <= 1 + 1e-9, k
    return True


def at(keys, t, field="cx"):
    """The path value at time t (linear between keyframes)."""
    if t <= keys[0]["t"]:
        return keys[0][field]
    for a, b in zip(keys, keys[1:]):
        if t <= b["t"]:
            u = (t - a["t"]) / (b["t"] - a["t"]) if b["t"] > a["t"] else 1.0
            return a[field] + (b[field] - a[field]) * u
    return keys[-1][field]


def walk(t):
    return 0.5 + 0.25 * math.sin(2 * math.pi * t / 20.0), 0.45


# ================================================================ pure maths

class Maths(unittest.TestCase):
    def test_crop_sizes_for_each_shape(self):
        w, h = crop_wh = rt.crop_size(SRC_W, SRC_H, 9 / 16)
        self.assertAlmostEqual(h, 1.0)
        self.assertAlmostEqual(w * SRC_W / (h * SRC_H), 9 / 16)
        self.assertAlmostEqual(rt.crop_size(SRC_W, SRC_H, 1.0)[0] * SRC_W, SRC_H)
        self.assertAlmostEqual(rt.crop_size(SRC_W, SRC_H, 4 / 5)[0] * SRC_W, SRC_H * 0.8)
        # a source narrower than the shape is limited by its width instead
        cw, ch = rt.crop_size(1080, 1920, 1.0)
        self.assertAlmostEqual(cw, 1.0)
        self.assertLess(ch, 1.0)
        self.assertIsNotNone(crop_wh)

    def test_clamp_centre_keeps_the_window_inside_and_centres_when_there_is_no_room(self):
        self.assertAlmostEqual(rt.clamp_centre(0.99, 0.3), 1 - 0.15 - rt.SAFE_MARGIN)
        self.assertAlmostEqual(rt.clamp_centre(0.0, 0.3), 0.15 + rt.SAFE_MARGIN)
        self.assertEqual(rt.clamp_centre(0.9, 1.0), 0.5)

    def test_one_euro_cuts_jitter_velocity_by_more_than_half(self):
        rnd = random.Random(7)
        times = [i * 0.2 for i in range(100)]
        raw = [0.5 + rnd.uniform(-0.012, 0.012) for _ in times]
        out = rt.one_euro(raw, times)
        self.assertLess(rt.std(rt.velocities(out, times)), 0.5 * rt.std(rt.velocities(raw, times)))

    def test_one_euro_still_follows_a_real_move(self):
        times = [i * 0.2 for i in range(100)]
        raw = [0.2 if t < 10 else 0.7 for t in times]
        out = rt.one_euro(raw, times)
        self.assertGreater(out[-1], 0.68)

    def test_dead_zone_ignores_small_movement_and_follows_large(self):
        wiggle = [0.5 + 0.01 * math.sin(i) for i in range(50)]
        self.assertEqual(len(set(rt.dead_zone(wiggle, 0.02))), 1)
        out = rt.dead_zone([0.5] * 5 + [0.8] * 5, 0.02)
        self.assertAlmostEqual(out[0], 0.5)
        self.assertAlmostEqual(out[-1], 0.78)           # trails the target by the zone

    def test_gap_holds_then_eases_to_the_centre(self):
        times = [i * 0.2 for i in range(40)]
        faces = [(0.8, 0.4, 0.1, 0.2) if t <= 3.0 else None for t in times]
        out = rt.fill_gaps(times, faces)
        xs = {round(t, 1): o[0] for t, o in zip(times, out)}
        for t in (3.2, 3.6, 4.0):                         # within one second of the last face: held
            self.assertAlmostEqual(xs[t], 0.8)
        self.assertTrue(0.5 < xs[4.4] < 0.8)               # easing
        self.assertAlmostEqual(xs[5.4], 0.5)               # arrived
        after = [o[0] for t, o in zip(times, out) if t >= 4.0]
        self.assertTrue(all(a >= b - 1e-9 for a, b in zip(after, after[1:])))   # eases one way, no overshoot

    def test_short_gap_never_leaves_the_place(self):
        times = [i * 0.2 for i in range(20)]
        faces = [None if 1.0 <= t <= 1.6 else (0.3, 0.5, 0.1, 0.2) for t in times]
        self.assertTrue(all(abs(o[0] - 0.3) < 1e-9 for o in rt.fill_gaps(times, faces)))

    def test_leading_gap_uses_the_first_face_when_close_else_centre(self):
        times = [i * 0.2 for i in range(30)]
        near = [None] * 3 + [(0.2, 0.5, 0.1, 0.2)] * 27
        self.assertAlmostEqual(rt.fill_gaps(times, near)[0][0], 0.2)
        far = [None] * 15 + [(0.2, 0.5, 0.1, 0.2)] * 15
        self.assertAlmostEqual(rt.fill_gaps(times, far)[0][0], 0.5)

    def test_no_face_at_all_means_a_centred_static_crop(self):
        times = [i * 0.2 for i in range(50)]
        keys = rt.plan_track(times, [None] * 50, SRC_W, SRC_H, 9 / 16)
        self.assertTrue(all(abs(k["cx"] - 0.5) < 1e-6 for k in keys))
        self.assertLessEqual(len(keys), 2)


# ================================================================ whole tracks from synthetic video

class Tracks(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(rt.FEATURE_ID)

    def track(self, pos, aspects=("9:16", "1:1", "4:5"), mode="follow", seconds=20.0):
        return rt.track_file("/clips/me.mp4", aspects, mode, detector=EllipseDetector(), source=FakeSource(pos, seconds))

    def test_keyframes_stay_inside_the_frame_for_each_aspect(self):
        edge = lambda t: (0.02 if (t // 4) % 2 == 0 else 0.98, 0.03 if (t // 6) % 2 == 0 else 0.97)  # noqa: E731
        for name, pos in (("walk", walk), ("edge", edge)):
            for mode in ("follow", "zoom"):
                res = self.track(pos, mode=mode)
                for asp, tr in res["tracks"].items():
                    with self.subTest(path=name, mode=mode, aspect=asp):
                        self.assertTrue(tr["keyframes"])
                        self.assertTrue(inside(tr["keyframes"], tr["crop"]["w"], tr["crop"]["h"]))
        self.assertEqual(set(res["tracks"]), {"9:16", "1:1", "4:5"})

    def test_it_follows_the_face(self):
        res = self.track(lambda t: (0.3, 0.5) if t < 10 else (0.7, 0.5))
        keys = res["tracks"]["9:16"]["keyframes"]
        self.assertAlmostEqual(at(keys, 5.0), 0.3, delta=0.03)
        self.assertAlmostEqual(at(keys, 19.0), 0.7, delta=0.03)
        self.assertEqual(res["coverage"], 1.0)

    def test_smoothing_cuts_velocity_jitter_by_more_than_half(self):
        rnd = random.Random(3)
        noisy = {}

        def pos(t):
            noisy.setdefault(t, 0.5 + 0.1 * math.sin(2 * math.pi * t / 20.0) + rnd.uniform(-0.012, 0.012))
            return noisy[t], 0.5
        res = self.track(pos)
        keys = res["tracks"]["9:16"]["keyframes"]
        times = sorted(noisy)
        raw = [noisy[t] for t in times]
        smooth = [at(keys, t) for t in times]
        self.assertLess(rt.std(rt.velocities(smooth, times)), 0.5 * rt.std(rt.velocities(raw, times)))

    def test_dead_zone_suppresses_sub_threshold_motion(self):
        cw = rt.crop_size(SRC_W, SRC_H, 9 / 16)[0]
        amp = 0.4 * rt.DEAD_ZONE * cw                       # well inside the zone
        res = self.track(lambda t: (0.5 + amp * math.sin(t * 3.1), 0.5))
        xs = {round(k["cx"], 4) for k in res["tracks"]["9:16"]["keyframes"]}
        self.assertEqual(len(xs), 1)
        big = self.track(lambda t: (0.5 + 4 * amp * 10 * math.sin(t * 0.5), 0.5))
        self.assertGreater(len({round(k["cx"], 3) for k in big["tracks"]["9:16"]["keyframes"]}), 3)

    def test_gap_holds_then_eases_to_the_centre(self):
        res = self.track(lambda t: (0.8, 0.5) if t < 5.0 else None, seconds=14.0)
        keys = res["tracks"]["9:16"]["keyframes"]
        self.assertAlmostEqual(at(keys, 5.9), 0.8, delta=0.03)        # held during the first second of the gap
        self.assertTrue(0.55 < at(keys, 6.4) < 0.8)                    # on its way
        self.assertAlmostEqual(at(keys, 13.0), 0.5, delta=0.03)       # home
        self.assertAlmostEqual(res["coverage"], 25 / 70, places=2)

    def test_zoom_mode_zooms_on_a_small_face_and_stays_in_range(self):
        res = self.track(walk, mode="zoom")
        zs = [k["zoom"] for k in res["tracks"]["1:1"]["keyframes"]]
        self.assertTrue(all(1.0 <= z <= rt.MAX_ZOOM + 1e-9 for z in zs))
        self.assertGreater(max(zs), 1.05)
        follow = self.track(walk, mode="follow")
        self.assertTrue(all(k["zoom"] == 1.0 for k in follow["tracks"]["1:1"]["keyframes"]))

    def test_keyframes_are_thinned_and_ordered(self):
        res = self.track(walk)
        for tr in res["tracks"].values():
            ts = [k["t"] for k in tr["keyframes"]]
            self.assertEqual(ts, sorted(ts))
            self.assertLessEqual(len(ts), rt.MAX_KEYS)
            self.assertLess(len(ts), 100)
        s = rt.summary(res["tracks"]["9:16"])
        self.assertEqual(s["keys"], len(res["tracks"]["9:16"]["keyframes"]))
        self.assertEqual(s["start"], 0.0)

    def test_result_is_numbers_only(self):
        res = self.track(walk)

        def walk_json(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    self.assertIsInstance(k, str)
                    walk_json(v)
            elif isinstance(x, (list, tuple)):
                for v in x:
                    walk_json(v)
            else:
                self.assertIsInstance(x, (str, int, float, bool, type(None)))
        walk_json(res)
        self.assertEqual(res, json.loads(json.dumps(res)))
        banned = {"frame", "frames", "image", "images", "pixels", "jpeg", "png", "data"}

        def keys_of(x):
            if isinstance(x, dict):
                for k, v in x.items():
                    yield k
                    yield from keys_of(v)
            elif isinstance(x, list):
                for v in x:
                    yield from keys_of(v)
        self.assertFalse(banned & set(keys_of(res)))


# ================================================================ output equals what editing/reframe.py reads

class Schema(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(rt.FEATURE_ID)
        self.res = rt.track_file("/clips/me.mp4", mode="follow", detector=EllipseDetector(), source=FakeSource(walk))

    def test_every_keyframe_has_the_fields_reframe_and_zoom_speak(self):
        for tr in self.res["tracks"].values():
            for k in tr["keyframes"]:
                self.assertEqual(set(k), {"t", "cx", "cy", "zoom", "scale", "v"})
                self.assertEqual(len(k["v"]), 2)
                self.assertGreaterEqual(k["scale"], 100.0 - 1e-6)

    def test_reframe_position_at_reads_them(self):
        keys = self.res["tracks"]["9:16"]["keyframes"]
        pk = [{"t": k["t"], "v": k["v"]} for k in keys]
        static = keys[0]["v"]
        for k in keys:
            for g, w in zip(rf.position_at(pk, static, k["t"]), k["v"]):
                self.assertAlmostEqual(g, w, places=9)
        mid = (keys[1]["t"] + keys[2]["t"]) / 2
        got = rf.position_at(pk, static, mid)
        want = [(keys[1]["v"][i] + keys[2]["v"][i]) / 2 for i in (0, 1)]
        for g, w in zip(got, want):
            self.assertAlmostEqual(g, w, places=6)
        # the keys can be passed as they are: position_at only needs "t" and "v"
        self.assertEqual(rf.position_at(keys, static, keys[0]["t"]), list(keys[0]["v"]))
        for v in res_floats(self.res):
            self.assertIn(type(v), (float, int, str, bool, type(None)))       # plain Python numbers, not numpy scalars

    def test_position_matches_reframe_framing_for_real_sequences(self):
        for name, seq in (("9:16", (1080, 1920)), ("1:1", (1080, 1080)), ("4:5", (1080, 1350))):
            tr = self.res["tracks"][name]
            fr = rf.Framing((SRC_W, SRC_H), seq, rf.fill_scale((SRC_W, SRC_H), seq))
            for k in tr["keyframes"]:
                with self.subTest(aspect=name, t=k["t"]):
                    self.assertAlmostEqual(k["v"][0], fr.position(k["cx"], 0, 0.5), delta=2e-5)
                    self.assertAlmostEqual(k["v"][1], fr.position(k["cy"], 1, 0.5), delta=2e-5)

    def test_window_keys_cover_a_trimmed_clip(self):
        keys = self.res["tracks"]["9:16"]["keyframes"]
        w = rt.window_keys(keys, 4.0, 6.0, 1.0)
        self.assertEqual(w[0]["t"], 0.0)
        self.assertAlmostEqual(w[-1]["t"], 6.0)
        self.assertAlmostEqual(w[0]["cx"], at(keys, 4.0), places=5)
        self.assertAlmostEqual(w[-1]["cx"], at(keys, 10.0), places=5)
        fast = rt.window_keys(keys, 4.0, 6.0, 2.0)                 # 2x speed: half as long on the timeline
        self.assertAlmostEqual(fast[-1]["t"], 3.0)


# ================================================================ consent, kill, privacy

class Privacy(CamCase):
    def test_needs_consent_and_the_kill_switch(self):
        with self.assertRaisesRegex(CameraError, "no consent"):
            rt.track_file("/clips/me.mp4", detector=EllipseDetector(), source=FakeSource(walk, 2))
        consent.grant(rt.FEATURE_ID)
        rt.track_file("/clips/me.mp4", detector=EllipseDetector(), source=FakeSource(walk, 2))
        kill.trip("test")
        with self.assertRaisesRegex(CameraError, "killed"):
            rt.track_file("/clips/me.mp4", detector=EllipseDetector(), source=FakeSource(walk, 2))

    def test_kill_switch_stops_a_running_analysis(self):
        consent.grant(rt.FEATURE_ID)

        class Killer(EllipseDetector):
            n = 0

            def detect(self, frame):
                self.n += 1
                if self.n == 5:
                    kill.trip("test")
                return super().detect(frame)
        with self.assertRaisesRegex(CameraError, "killed"):
            rt.track_file("/clips/me.mp4", detector=Killer(), source=FakeSource(walk, 20))

    def test_no_network_is_touched(self):
        consent.grant(rt.FEATURE_ID)

        def boom(*a, **k):
            raise AssertionError("network used")
        with mock.patch.object(socket.socket, "connect", boom), mock.patch.object(socket, "create_connection", boom), \
                mock.patch.object(socket, "getaddrinfo", boom):
            rt.track_file("/clips/me.mp4", detector=EllipseDetector(), source=FakeSource(walk, 6))

    def test_save_json_refuses_without_confirmation_and_writes_nothing(self):
        consent.grant(rt.FEATURE_ID)
        res = rt.track_file("/clips/me.mp4", detector=EllipseDetector(), source=FakeSource(walk, 4))
        target = os.path.join(self.tmp, "out.json")
        for bad in (False, None, 1, "yes"):
            with self.assertRaises(CameraError):
                rt.save_json(res, target, confirmed=bad)
        with self.assertRaises(CameraError):
            rt.save_json(res, target)
        self.assertFalse(os.path.exists(target))
        before = set(os.listdir(self.tmp))
        rt.save_json(res, target, confirmed=True)
        self.assertEqual(set(os.listdir(self.tmp)) - before, {"out.json"})
        with open(target) as f:
            self.assertEqual(json.load(f), json.loads(json.dumps(res)))

    def test_json_goes_next_to_the_clip(self):
        self.assertEqual(rt.json_path_for("/a/b/take 1.mp4"), "/a/b/take 1.reframe-track.json")


# ================================================================ the feature: phrases, card, buttons

class Feature(CamCase):
    def setUp(self):
        super().setUp()
        self.cards, self.said, self.statuses = [], [], []
        self.clip = os.path.join(self.tmp, "me.mp4")
        with open(self.clip, "wb") as f:
            f.write(b"not a real video")
        self.ctx = FeatureContext(broker=None, vision=None, say=self.said.append, card=self.cards.append, draw=lambda d: None,
                                  status=self.statuses.append, confirm=lambda q: False, settings=lambda k, d=None: d)
        for p in (mock.patch.object(rt, "ready", lambda: rt.ReadyCheck(True)),
                  mock.patch.object(rt, "FaceDetector", EllipseDetector),
                  mock.patch.object(rt, "VideoFile", lambda path: FakeSource(walk, 20.0))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(feature._cleanup)
        feature._STORE.clear()

    def files(self):
        return sorted(os.listdir(self.tmp))

    def test_phrases_route_to_the_feature(self):
        feat.register_feature(feature.SPEC)
        for text in ("track my face in this clip", "auto reframe this for vertical", "follow me in take2.mp4",
                     "smooth zoom on my face", "Track my face", "track the face in /home/me/a.mov"):
            with self.subTest(text=text):
                hit = feat.match_phrase(text)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0].id, "reframe-track")
        for text in ("auto reframe", "reframe this clip", "follow the subject", "what do you see"):
            with self.subTest(text=text):
                self.assertTrue(feat.match_phrase(text) is None or feat.match_phrase(text)[0].id != "reframe-track")

    def test_phrase_parsing(self):
        self.assertEqual(feature.parse_aspect("auto reframe this for vertical"), "9:16")
        self.assertEqual(feature.parse_aspect("follow me in a.mp4 for square"), "1:1")
        self.assertEqual(feature.parse_aspect("track my face for 4:5"), "4:5")
        self.assertEqual(feature.parse_aspect("track my face"), "9:16")
        self.assertEqual(feature.parse_mode("smooth zoom on my face"), "zoom")
        self.assertEqual(feature.parse_mode("follow me in a.mp4"), "follow")
        self.assertEqual(feature.parse_file("follow me in take 2.mp4"), "take 2.mp4")
        self.assertEqual(feature.parse_file('track my face in "My Clip.mov"'), "My Clip.mov")
        self.assertIsNone(feature.parse_file("track my face in this clip"))
        self.assertIsNone(feature.parse_file("auto reframe this for vertical"))

    def test_unconsented_phrase_falls_through_to_the_editing_skills(self):
        feat.register_feature(feature.SPEC)
        self.addCleanup(feat.unregister_feature, "reframe-track")
        self.assertFalse(router.route("track my face in this clip", sync=True))
        consent.grant("reframe-track")
        ran = []
        with mock.patch.object(feature.SPEC, "run", lambda ctx, text: ran.append(text) or feat.Result()):
            self.assertTrue(router.route("track my face in this clip", sync=True))
        self.assertEqual(ran, ["track my face in this clip"])

    def test_run_gives_a_card_and_writes_nothing(self):
        consent.grant("reframe-track")
        before = self.files()
        res = feature.run(self.ctx, f'follow me in "{self.clip}" for vertical')
        self.assertTrue(res.ok, res.text)
        self.assertEqual(self.files(), before)
        card = self.cards[-1]
        self.assertEqual((card["type"], card["icon"], card["tone"]), ("reframe", "crop_portrait", "#91e7c0"))
        self.assertEqual(card["state"], "ready")
        self.assertEqual(card["aspect"], "9:16")
        tr = _STORE_RESULT(card["id"])["tracks"]["9:16"]
        self.assertEqual(card["keys"], len(tr["keyframes"]))
        self.assertEqual((card["start"], card["end"]), (tr["keyframes"][0]["t"], tr["keyframes"][-1]["t"]))
        self.assertTrue(card["path"] and all(len(p) == 3 for p in card["path"]))
        self.assertIn("keyframes", self.said[-1])

    def test_run_needs_the_deps_it_names_and_does_not_install_them(self):
        with mock.patch.object(rt, "ready", lambda: rt.ReadyCheck(False, rt.INSTALL_HINT)):
            res = feature.run(self.ctx, f'follow me in "{self.clip}"')
        self.assertFalse(res.ok)
        self.assertIn("pip install", self.said[-1])
        self.assertEqual(self.cards, [])

    def test_missing_file_and_missing_clip_are_said_plainly(self):
        res = feature.run(self.ctx, "follow me in nothing-here.mp4")
        self.assertFalse(res.ok)
        self.assertIn("cannot find", self.said[-1])
        with mock.patch.object(feature, "selected_clip_path", lambda: None):
            res = feature.run(self.ctx, "track my face in this clip")
        self.assertFalse(res.ok)
        self.assertIn("Which clip", self.said[-1])

    def test_apply_in_premiere_sets_verified_keyframes(self):
        consent.grant("reframe-track")
        feature.run(self.ctx, f'follow me in "{self.clip}" for vertical')
        rid = self.cards[-1]["id"]
        tl = make_timeline(video=[[{"name": "A", "start": 0.0, "end": 20.0, "inPoint": 0.0, "outPoint": 20.0, "mediaPath": self.clip}]],
                           selected=("A",), width=1080, height=1920)
        fake = FakePremiere(tl)
        motion = FakeMotion(fake)
        ectx = fake.context()
        res = _STORE_RESULT(rid)
        msg = feature.apply_to_premiere(res, "9:16", ectx)
        self.assertIn("keyframes", msg)
        m = motion.clips[(0, 0)]
        self.assertTrue(m["keys"])
        self.assertAlmostEqual(m["scale"], rf.fill_scale((SRC_W, SRC_H), (1080, 1920)), places=1)
        lo, hi = 1 - 0.5 * 3.1640625, 0.5 * 3.1640625          # Position range that keeps the picture covering the frame
        for k in m["keys"]:
            self.assertTrue(lo - 1e-6 <= k["v"][0] <= hi + 1e-6)
        self.assertEqual(m["keys"][0]["t"], 0.0)
        self.assertAlmostEqual(m["keys"][-1]["t"], 20.0)

    def test_apply_with_the_wrong_clip_selected_offers_the_json_and_writes_nothing(self):
        consent.grant("reframe-track")
        feature.run(self.ctx, f'follow me in "{self.clip}"')
        rid = self.cards[-1]["id"]
        tl = make_timeline(video=[[("Other", 0, 10)]], selected=("Other",), width=1080, height=1920)
        fake = FakePremiere(tl)
        FakeMotion(fake)
        before = self.files()
        with mock.patch("editing.Context", lambda progress=None, **kw: fake.context(progress=progress)):
            feature.on_apply(self.ctx, rid)
        self.assertEqual(self.files(), before)
        card = self.cards[-1]
        self.assertEqual(card["state"], "confirm_save")
        self.assertIn("select the clip made from me.mp4", card["text"])
        self.assertTrue(card["json_path"].endswith("me.reframe-track.json"))

    def test_apply_without_premiere_offers_the_json_and_writes_nothing(self):
        consent.grant("reframe-track")
        feature.run(self.ctx, f'follow me in "{self.clip}"')
        rid = self.cards[-1]["id"]
        before = self.files()
        with mock.patch("editing.Context", side_effect=SkillError("Premiere is not connected")):
            feature.on_apply(self.ctx, rid)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.cards[-1]["state"], "confirm_save")
        self.assertIn("Premiere is not connected", self.cards[-1]["text"])

    def test_json_is_written_only_by_the_confirm_button(self):
        consent.grant("reframe-track")
        feature.run(self.ctx, f'follow me in "{self.clip}"')
        rid = self.cards[-1]["id"]
        before = self.files()
        with mock.patch("editing.Context", side_effect=SkillError("no premiere")):
            feature.on_apply(self.ctx, rid)
        self.assertEqual(self.files(), before)
        feature.on_save(self.ctx, rid)
        self.assertEqual(set(self.files()) - set(before), {"me.reframe-track.json"})
        card = self.cards[-1]
        self.assertEqual(card["state"], "saved")
        with open(os.path.join(self.tmp, "me.reframe-track.json")) as f:
            data = json.load(f)
        self.assertEqual(data["kind"], "nimbus-reframe-track")
        self.assertEqual(set(data["tracks"]), {"9:16", "1:1", "4:5"})

    def test_buttons_are_refused_when_off_or_killed(self):
        feat.register_feature(feature.SPEC)
        self.addCleanup(feat.unregister_feature, "reframe-track")
        cards = []
        saved = dict(router._env)
        router._env.update(emit=lambda ev, d: cards.append((ev, d)), confirm=None, broker=None, vision=None)
        self.addCleanup(router._env.update, saved)
        with mock.patch.dict(feat.card_actions, {"reframe_save": ("reframe-track", mock.Mock())}) as ca:
            self.assertTrue(router.card_action("reframe_save", "rt1"))          # not granted
            ca["reframe_save"][1].assert_not_called()
            consent.grant("reframe-track")
            kill.trip("test")
            self.assertTrue(router.card_action("reframe_save", "rt1"))          # killed
            ca["reframe_save"][1].assert_not_called()
            kill.clear(confirmed=True)
            consent.grant("reframe-track")
            self.assertTrue(router.card_action("reframe_save", "rt1"))
            ca["reframe_save"][1].assert_called_once()
        self.assertFalse(router.card_action("not-ours", None))
        self.assertTrue(any("not turned on" in d["text"] for ev, d in cards if ev == "card"))

    def test_a_forgotten_track_is_an_error_not_a_write(self):
        with self.assertRaisesRegex(CameraError, "gone"):
            feature.on_save(self.ctx, "rt-nope")
        self.assertEqual(self.files(), ["me.mp4"])

    def test_discover_finds_the_feature(self):
        name = "camera.features.reframe_track"
        old_mod, old_actions = sys.modules.pop(name), dict(feat.card_actions)
        self.addCleanup(sys.modules.__setitem__, name, old_mod)
        self.addCleanup(lambda: (feat.card_actions.clear(), feat.card_actions.update(old_actions)))
        feat.registry.pop("reframe-track", None)
        failed = feat.discover()
        self.assertNotIn("reframe_track", [n for n, _ in failed])
        self.assertIn("reframe-track", feat.registry)
        self.assertFalse(feat.registry["reframe-track"].cloud_capable)
        self.assertEqual(feat.registry["reframe-track"].icon, "crop_portrait")

    def test_store_keeps_numbers_only_and_few(self):
        consent.grant("reframe-track")
        for _ in range(feature._KEEP + 3):
            feature.run(self.ctx, f'follow me in "{self.clip}"')
        self.assertEqual(len(feature._STORE), feature._KEEP)
        for e in feature._STORE.values():
            json.dumps(e["result"])                      # plain data: no arrays, no bytes


def res_floats(x):
    if isinstance(x, dict):
        for v in x.values():
            yield from res_floats(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from res_floats(v)
    else:
        yield x


def _STORE_RESULT(rid):
    return feature._STORE[rid]["result"]


# ================================================================ the OpenCV reader (only where OpenCV is installed)

@unittest.skipIf(cv2 is None, "OpenCV is not installed")
class RealFile(CamCase):
    def test_a_written_video_is_read_and_tracked(self):
        consent.grant(rt.FEATURE_ID)
        path = os.path.join(self.tmp, "ellipse.avi")
        w, h, fps = 320, 180, 15.0
        vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))
        self.assertTrue(vw.isOpened())
        for i in range(int(8 * fps)):
            t = i / fps
            cx = 0.25 + 0.5 * t / 8
            frame = np.zeros((h, w, 3), np.uint8)
            cv2.ellipse(frame, (int(cx * w), int(0.5 * h)), (16, 22), 0, 0, 360, (255, 255, 255), -1)
            vw.write(frame)
        vw.release()
        res = rt.track_file(path, ("9:16",), detector=EllipseDetector())
        self.assertEqual((res["source"]["width"], res["source"]["height"]), (w, h))
        keys = res["tracks"]["9:16"]["keyframes"]
        self.assertTrue(inside(keys, res["tracks"]["9:16"]["crop"]["w"], res["tracks"]["9:16"]["crop"]["h"]))
        self.assertLess(at(keys, 1.0), at(keys, 7.0))
        # the preview draws on a scaled still and is the only picture ever made
        out = os.path.join(self.tmp, "preview.png")
        rt.preview_still(path, res, "9:16", out)
        self.assertTrue(os.path.getsize(out) > 0)


class NoOpenCV(CamCase):
    def test_reader_says_how_to_install_it(self):
        if cv2 is not None:
            self.skipTest("OpenCV is installed")
        with self.assertRaisesRegex(CameraError, "pip install opencv-python mediapipe"):
            with rt.VideoFile("/nope.mp4"):
                pass


if __name__ == "__main__":
    unittest.main()
