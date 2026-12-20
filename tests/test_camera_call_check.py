import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import builtins
import itertools
import json
import os
import re
import unittest
from unittest import mock

import numpy as np

from camera import consent, framing_metrics as fm, kill, router
from camera import features as feat
from camera.errors import CameraError
from camera.fakes import FakeCapture, FakeVision
from camera.features import FeatureContext, call_check as cc
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

W, H = 320, 240
GOOD = (128, 50, 64, 84)     # centred, 21% headroom, 35% of the frame height


def scene(box=GOOD, face=150, bg=120, noise=0.0, extra=(), seed=1):
    """A grey picture with a lighter or darker rectangle for the face, plus optional extra rectangles (more faces)."""
    img = np.full((H, W, 3), bg, np.float32)
    for b in (box, *extra):
        x, y, w, h = b
        img[y:y + h, x:x + w] = face
    if noise:
        img += np.random.RandomState(seed).normal(0, noise, img.shape)
    return np.clip(img, 0, 255).astype(np.uint8)


def codes_for(img, boxes):
    return fm.tip_codes(fm.analyse(img, boxes))


class Metrics(unittest.TestCase):
    def test_all_good(self):
        self.assertEqual(codes_for(scene(), [GOOD]), [])

    def test_backlit(self):
        self.assertEqual(codes_for(scene(face=60, bg=200), [GOOD]), ["backlit"])

    def test_dim_face(self):
        self.assertEqual(codes_for(scene(face=40, bg=45), [GOOD]), ["too_dim"])

    def test_dark_room_is_dim_not_backlit(self):
        # background is 2.5x brighter than the face, but still a dark room
        self.assertEqual(codes_for(scene(face=20, bg=50), [GOOD]), ["too_dim"])

    def test_overexposed(self):
        self.assertEqual(codes_for(scene(face=255, bg=140), [GOOD]), ["overexposed"])

    def test_off_centre(self):
        box = (10, 50, 64, 84)
        self.assertEqual(codes_for(scene(box), [box]), ["off_centre"])

    def test_tiny_face(self):
        box = (140, 50, 30, 40)
        self.assertEqual(codes_for(scene(box), [box]), ["too_small"])

    def test_huge_face(self):
        box = (80, 20, 160, 130)
        self.assertEqual(codes_for(scene(box), [box]), ["too_big"])

    def test_camera_too_low_and_too_high(self):
        low, high = (128, 2, 64, 84), (128, 120, 64, 84)
        self.assertEqual(codes_for(scene(low), [low]), ["camera_low"])
        self.assertEqual(codes_for(scene(high), [high]), ["camera_high"])

    def test_two_faces_is_only_a_count(self):
        second = (10, 120, 40, 55)
        img = scene(extra=[second])
        m = fm.analyse(img, [GOOD, second])
        self.assertEqual(m["faces"], 2)
        self.assertEqual(m["box"], GOOD)   # the biggest face is "you"
        self.assertEqual(fm.tip_codes(m), ["others"])
        self.assertEqual(fm.TIP_TEXT["others"], "Someone else is in frame.")

    def test_noise_in_a_dark_picture(self):
        img = scene(face=150, bg=30, noise=12)
        self.assertGreater(fm.noise_level(img), fm.NOISE_LIMIT)
        self.assertEqual(codes_for(img, [GOOD]), ["noisy"])
        self.assertLess(fm.noise_level(scene(face=150, bg=30)), 0.5)

    def test_noise_tip_is_dropped_when_dim_already_covers_it(self):
        self.assertEqual(codes_for(scene(face=40, bg=30, noise=12), [GOOD]), ["too_dim"])

    def test_no_face(self):
        m = fm.analyse(scene(), [])
        self.assertEqual(fm.tip_codes(m), ["no_face"])
        self.assertEqual([r["ok"] for r in fm.status_rows(m)], [False])

    def test_ranked_and_capped_at_three(self):
        # backlit, camera too low, tiny, off centre, grainy-free, plus a second face: five problems
        box = (5, 2, 30, 40)
        second = (200, 100, 20, 25)
        img = scene(box, face=60, bg=200, extra=[second])
        m = fm.analyse(img, [box, second])
        self.assertEqual(fm.tip_codes(m), ["backlit", "camera_low", "too_small"])

    def test_priority_order_is_the_documented_one(self):
        m = {"faces": 2, "frame": (W, H), "noise": 9.0, "offset_pct": 40, "headroom_pct": 1, "size_pct": 10,
             "face_luma": 100, "bg_luma": 100, "bg_ratio": 1.0, "over_pct": 50}
        self.assertEqual(fm.tip_codes(m), ["overexposed", "camera_low", "too_small"])
        m.update(over_pct=0, headroom_pct=20, size_pct=30)
        self.assertEqual(fm.tip_codes(m), ["off_centre", "noisy", "others"])

    def test_rows_cover_every_metric(self):
        rows = fm.status_rows(fm.analyse(scene(), [GOOD]))
        self.assertEqual([r["id"] for r in rows], ["centre", "headroom", "size", "light", "exposure", "noise", "people"])
        self.assertTrue(all(r["ok"] for r in rows))
        bad = fm.status_rows(fm.analyse(scene(face=60, bg=200), [GOOD]))
        self.assertEqual([r["id"] for r in bad if not r["ok"]], ["light"])

    def test_median_frame_drops_a_one_frame_glitch(self):
        base = scene()
        flash = np.full_like(base, 255)
        med = fm.median_frame([base, base, flash, base, base])
        self.assertTrue((med == base).all())
        self.assertTrue((fm.median_frame([base]) == base).all())

    def test_pure_numpy(self):
        import camera.framing_metrics as mod
        with open(mod.__file__) as fh:
            src = fh.read()
        self.assertNotRegex(src, r"import (cv2|mediapipe|PIL|scipy)")


class CallCheck(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(cc.FEATURE_ID)
        self.img = scene()
        self.boxes = [GOOD]
        self.det_calls = []
        self.cards, self.said, self.statuses = [], [], []
        self.broker = None
        self.cap_frames = None
        for target, val in (("_clock", self.clock), ("_sleep", self._sleep), ("DETECTOR", self._detect)):
            p = mock.patch.object(cc, target, val)
            p.start()
            self.addCleanup(p.stop)
        cc._stop.clear()
        cc._last.update(card=None, at=0.0)
        p = mock.patch("camera.vision.encode_jpeg", lambda im: b"jpeg-bytes")
        p.start()
        self.addCleanup(p.stop)
        self.on_sleep = None

    def _detect(self, img):
        self.det_calls.append(img.shape)
        return list(self.boxes)

    def _sleep(self, dt):
        self.clock.advance(dt)
        if self.broker is not None:
            self.broker.step()
        if self.on_sleep:
            self.on_sleep()

    def cap_factory(self, w=640, h=480, fps=15):
        self.factory_calls += 1
        self.events.append(("factory", None))
        cap = FakeCapture(frames=itertools.repeat(self.img))
        self.caps.append(cap)
        return cap

    def make(self):
        self.broker = self.make_broker(factory=self.cap_factory)
        self.vision = FakeVision()
        return FeatureContext(broker=self.broker, vision=self.vision, say=self.said.append, card=self.cards.append,
                              draw=lambda d: None, status=self.statuses.append, confirm=lambda q: False,
                              settings=lambda k, d=None: d)

    def release_check(self):
        """The camera must be let go of within 1.5 s of the answer."""
        for _ in range(150):
            self.clock.advance(0.01)
            self.broker.step()
        self.assertTrue(self.caps[-1].closed)
        last = self.camera_events()[-1]
        self.assertFalse(last["active"])
        self.assertEqual(last["level"], "off")

    # ------------------------------------------------------------------ the check
    def test_all_good_path(self):
        ctx = self.make()
        t0 = self.clock()
        res = cc.run(ctx, "check my camera")
        self.assertLess(abs((self.clock() - t0) - cc.CHECK_S), 0.3)   # 3 seconds
        self.assertTrue(res.ok)
        self.assertEqual(res.data["codes"], [])
        card = self.cards[-1]
        self.assertEqual((card["type"], card["icon"], card["title"]), ("camcheck", "videocam", "Camera check"))
        self.assertTrue(card["ok"])
        self.assertEqual(card["tips"], [])
        self.assertEqual(len(card["rows"]), 7)
        self.assertTrue(all(r["ok"] for r in card["rows"]))
        self.assertEqual(self.said, ["Your camera looks good. You are ready for the call."])
        self.assertEqual(self.det_calls, [(H, W, 3)])   # one detection, on the median frame
        self.assertEqual(self.vision.calls, [])        # no model ever sees a frame
        json.dumps(card)                               # plain data, no pixels

    def test_lease_is_5fps_for_3s_with_the_indicator_up_first(self):
        ctx = self.make()
        cc.run(ctx, "check my camera")
        evs = self.camera_events()
        self.assertTrue(evs[0]["active"])
        self.assertEqual(evs[0]["features"], [cc.FEATURE_ID])
        self.assertEqual(evs[0]["level"], "local")
        self.assertEqual(evs[0]["fps"], 5)
        order = [e[0] for e in self.events]
        self.assertLess(order.index("camera"), order.index("factory"))   # the indicator went out before the device opened

    def test_camera_released_within_1_5s_of_the_answer(self):
        ctx = self.make()
        cc.run(ctx, "check my camera")
        self.assertEqual(self.broker.active_leases(), [])
        self.release_check()

    def test_median_over_many_frames_ignores_a_flash(self):
        frames = [scene() for _ in range(40)]
        frames[7] = np.full((H, W, 3), 255, np.uint8)
        self.img = None
        it = iter(itertools.cycle(frames))
        def factory(w=640, h=480, fps=15):
            self.factory_calls += 1
            cap = FakeCapture(frames=it)
            self.caps.append(cap)
            return cap
        self.broker = self.make_broker(factory=factory)
        ctx = FeatureContext(broker=self.broker, vision=FakeVision(), say=self.said.append, card=self.cards.append,
                             draw=lambda d: None, status=self.statuses.append, confirm=lambda q: False,
                             settings=lambda k, d=None: d)
        seen = []
        orig = fm.median_frame
        with mock.patch.object(fm, "median_frame", lambda fr: (seen.append(len(fr)), orig(fr))[1]):
            cc.run(ctx, "check my camera")
        self.assertGreaterEqual(seen[0], 10)   # a real burst, not one picture
        self.assertTrue(self.cards[-1]["ok"])

    def test_backlit_card_and_speech(self):
        self.img = scene(face=60, bg=200)
        ctx = self.make()
        res = cc.run(ctx, "how do I look on camera")
        self.assertEqual(res.data["codes"], ["backlit"])
        card = self.cards[-1]
        self.assertEqual([t["code"] for t in card["tips"]], ["backlit"])
        self.assertEqual(self.said, ["There is a bright window behind you, turn toward it or close the blinds."])
        self.assertEqual([r["id"] for r in card["rows"] if not r["ok"]], ["light"])
        self.assertFalse(card["ok"])

    def test_synthetic_cases_give_exact_tip_codes(self):
        cases = [
            (scene(face=40, bg=45), GOOD, ["too_dim"]),
            (scene((10, 50, 64, 84)), (10, 50, 64, 84), ["off_centre"]),
            (scene((140, 50, 30, 40)), (140, 50, 30, 40), ["too_small"]),
            (scene((128, 2, 64, 84)), (128, 2, 64, 84), ["camera_low"]),
        ]
        for img, box, want in cases:
            with self.subTest(want=want):
                self.img, self.boxes = img, [box]
                self.clock.t = 1000.0
                ctx = self.make()
                res = cc.run(ctx, "check my lighting")
                self.assertEqual(res.data["codes"], want)
                self.release_check()

    def test_two_faces_reports_only_the_count(self):
        second = (10, 120, 40, 55)
        self.img, self.boxes = scene(extra=[second]), [GOOD, second]
        ctx = self.make()
        res = cc.run(ctx, "check my framing")
        self.assertEqual(res.data["codes"], ["others"])
        self.assertEqual(self.said, ["Someone else is in frame."])
        people = [r for r in self.cards[-1]["rows"] if r["id"] == "people"][0]
        self.assertEqual((people["value"], people["ok"]), ("2", False))
        self.assertNotRegex(json.dumps(self.cards[-1]), r"(?i)identif|recogni|name")

    def test_at_most_three_tips_are_spoken_and_shown(self):
        box, second = (5, 2, 30, 40), (200, 100, 20, 25)
        self.img, self.boxes = scene(box, face=60, bg=200, extra=[second]), [box, second]
        ctx = self.make()
        res = cc.run(ctx, "am I ready for the call")
        self.assertEqual(res.data["codes"], ["backlit", "camera_low", "too_small"])
        self.assertEqual(len(self.cards[-1]["tips"]), 3)
        self.assertEqual(len(re.findall(r"\.", self.said[0])), 3)

    def test_no_face(self):
        self.boxes = []
        ctx = self.make()
        res = cc.run(ctx, "check my camera")
        self.assertEqual(res.data["codes"], ["no_face"])
        self.assertIn("cannot see your face", self.said[0])
        self.release_check()

    def test_check_writes_nothing_to_disk(self):
        ctx = self.make()
        boom = mock.Mock(side_effect=AssertionError("something was written"))
        with mock.patch.object(builtins, "open", boom), mock.patch.object(os, "write", boom):
            cc.run(ctx, "check my camera")
        boom.assert_not_called()

    def test_missing_detector_is_reported_before_the_camera_opens(self):
        ctx = self.make()
        with mock.patch.object(cc, "DETECTOR", None), mock.patch.dict("sys.modules", {"cv2": None}):
            with self.assertRaisesRegex(CameraError, "pip install opencv"):
                cc.run(ctx, "check my camera")
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.events, [])

    def test_no_preview_unless_asked(self):
        ctx = self.make()
        cc.run(ctx, "check my camera")
        self.assertTrue(all(c["preview"] == "" and not c["previewing"] for c in self.cards))

    def test_not_cloud_capable_and_never_asks_a_model(self):
        self.assertFalse(cc.SPEC.cloud_capable)
        self.assertFalse(cc.SPEC.needs_vision)

    # ------------------------------------------------------------------ the preview
    def test_preview_auto_stops_at_15s(self):
        ctx = self.make()
        t0 = self.clock()
        res = cc.run(ctx, "show me")
        elapsed = self.clock() - t0
        self.assertGreaterEqual(elapsed, cc.PREVIEW_S)
        self.assertLess(elapsed, cc.PREVIEW_S + 0.2)
        live = [c for c in self.cards if c["previewing"]]
        self.assertTrue(all(c["preview"].startswith("data:image/jpeg;base64,") for c in live))
        self.assertGreaterEqual(len(live), 60)
        self.assertLessEqual(len(live), 76)   # 5 fps for 15 s
        self.assertEqual(res.data["frames_shown"], len(live))
        self.assertFalse(self.cards[-1]["previewing"])
        self.assertEqual(self.cards[-1]["preview"], "")
        self.assertEqual(self.broker.active_leases(), [])
        self.assertEqual(self.camera_events()[0]["fps"], 5)
        self.release_check()

    def test_preview_stops_early_on_the_stop_phrase(self):
        ctx = self.make()
        self.on_sleep = lambda: cc.run(ctx, "stop the preview") if self.clock() - 1000 > 2 and not cc._stop.is_set() else None
        t0 = self.clock()
        cc.run(ctx, "show me")
        self.assertLess(self.clock() - t0, 3)
        self.assertFalse(self.cards[-1]["previewing"])
        self.release_check()

    def test_camera_off_during_the_preview_ends_it_and_clears_the_tile(self):
        ctx = self.make()
        def trip():
            if self.clock() - 1000 > 2 and not kill.is_tripped():
                kill.trip("test")
        self.on_sleep = trip
        with self.assertRaises(CameraError):
            cc.run(ctx, "show me")
        self.assertFalse(self.cards[-1]["previewing"])
        self.assertEqual(self.cards[-1]["preview"], "")
        self.assertTrue(self.caps[-1].closed)

    def test_preview_keeps_the_last_checks_rows(self):
        self.img = scene(face=60, bg=200)
        ctx = self.make()
        cc.run(ctx, "check my camera")
        n = len(self.cards)
        self.clock.advance(5)
        cc.run(ctx, "show me")
        self.assertEqual([t["code"] for t in self.cards[n]["tips"]], ["backlit"])
        self.assertEqual(len(self.cards[n]["rows"]), 7)

    def test_preview_does_not_store_pixels_in_the_remembered_card(self):
        ctx = self.make()
        cc.run(ctx, "check my camera")
        cc.run(ctx, "show me")
        self.assertNotIn("preview", cc._last["card"])

    def test_a_second_request_while_running_is_refused(self):
        ctx = self.make()
        self.assertTrue(cc._busy.acquire(blocking=False))
        try:
            res = cc.run(ctx, "check my camera")
        finally:
            cc._busy.release()
        self.assertFalse(res.ok)
        self.assertEqual(self.factory_calls, 0)


class Routing(CamCase):
    def test_phrases(self):
        cc_spec = cc.SPEC
        feat.register_feature(cc_spec)
        yes = ["check my camera", "Check my camera.", "how do I look on camera?", "am I ready for the call",
               "am I ready for my meeting", "check my lighting", "check my framing", "show me", "Show me.",
               "nimbus show me", "stop the preview", "hide my self-view"]
        no = ["show me how to rename files", "show me the weather", "check my email", "what is the weather",
              "how do I look up a word"]
        for t in yes:
            with self.subTest(t=t):
                hit = feat.match_phrase(t)
                self.assertIsNotNone(hit)
                self.assertEqual(hit[0].id, cc.FEATURE_ID)
        for t in no:
            with self.subTest(t=t):
                hit = feat.match_phrase(t)
                self.assertTrue(hit is None or hit[0].id != cc.FEATURE_ID)

    def test_discover_finds_it(self):
        feat.unregister_feature(cc.FEATURE_ID)
        import importlib
        import sys
        sys.modules.pop("camera.features.call_check", None)
        failed = feat.discover()
        self.assertNotIn("call_check", [n for n, _ in failed])
        self.assertIn(cc.FEATURE_ID, feat.registry)
        importlib.invalidate_caches()

    def test_without_consent_the_camera_stays_shut(self):
        feat.register_feature(cc.SPEC)
        out = []
        self.addCleanup(lambda: router._env.update(emit=None, broker=None, vision=None))
        b = self.make_broker()
        router.configure(emit=lambda ev, d: out.append((ev, d)), broker=b, vision=FakeVision())
        self.assertTrue(router.route("check my camera", sync=True))
        self.assertEqual(self.factory_calls, 0)
        self.assertEqual(self.camera_events(), [])
        self.assertTrue(any("Settings" in str(d) for ev, d in out))

    def test_camera_off_wins_over_a_check(self):
        feat.register_feature(cc.SPEC)
        consent.grant(cc.FEATURE_ID)
        self.addCleanup(lambda: router._env.update(emit=None, broker=None, vision=None))
        b = self.make_broker()
        router.configure(emit=lambda ev, d: None, broker=b, vision=FakeVision())
        self.assertTrue(router.route("camera off", sync=True))
        self.assertTrue(kill.is_tripped())
        router.route("check my camera", sync=True)
        self.assertEqual(self.factory_calls, 0)


if __name__ == "__main__":
    unittest.main()
