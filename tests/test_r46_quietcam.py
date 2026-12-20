"""Round 46: the camera features stay calm. A boot resume starts silently, a user start answers with one short line, and
the arming palm only shows progress for a real, steady, large, upright palm (a hand at rest that half-matches Open_Palm
does not make the orb freak out). No camera, no mediapipe, no sleeping: fake recognizer sequences on a FakeClock."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))),) if _p not in _sys.path]  # noqa: E402,E702
import unittest
from unittest import mock

from camera import features as feat
from camera import gesture_logic as gl
from camera import live, router
from camera.errors import CameraError
from camera.fakes import FakeClock
from camera.features import FeatureSpec, Result
from camera.features import gesture_keys as gk

BIG_UP = (0.30, True)       # hand height 30% of the frame, fingers up
SMALL = (0.05, True)        # a hand far away or at the frame edge
SIDEWAYS = (0.30, False)    # fingers not above the wrist


def landmarks(top_y, bottom_y, tip_x=0.5):
    """21 points: wrist at the bottom, middle fingertip (12) at the top."""
    pts = [(0.5, bottom_y, 0.0)] * 21
    pts[12] = (tip_x, top_y, 0.0)
    return pts


class Rig:
    def __init__(self):
        self.clock = FakeClock()
        self.m = gl.GestureMachine(self.clock())
        self.events = []

    def frame(self, label="Open_Palm", conf=0.9, hand=BIG_UP, dt=0.1):
        self.clock.advance(dt)
        ev = self.m.feed(label, conf, self.clock(), hand=hand)
        self.events += ev
        return ev

    def kinds(self):
        return [e.kind for e in self.events]


class HandShape(unittest.TestCase):
    def test_size_and_upright(self):
        h, up = gl.hand_shape(landmarks(0.2, 0.8))
        self.assertAlmostEqual(h, 0.6)
        self.assertTrue(up)
        self.assertFalse(gl.hand_shape(landmarks(0.8, 0.2))[1])           # fingers below the wrist
        self.assertFalse(gl.hand_shape(landmarks(0.7, 0.8, tip_x=0.9))[1])  # pointing sideways
        self.assertIsNone(gl.hand_shape([(0, 0)] * 5))
        self.assertIsNone(gl.hand_shape(None))


class ArmingIsCalm(unittest.TestCase):
    def test_hand_at_rest_flicker_emits_nothing(self):
        r = Rig()
        for i in range(120):   # 12 s of a resting hand: palm-ish now and then, never steady, low confidence, small
            if i % 3 == 0:
                r.frame("Open_Palm", 0.62, SMALL)
            elif i % 3 == 1:
                r.frame("Open_Palm", 0.9, SMALL)
            else:
                r.frame("None", 0.0, None)
        self.assertEqual(r.kinds(), [])

    def test_confident_but_small_or_sideways_hand_never_shows(self):
        for hand in (SMALL, SIDEWAYS):
            r = Rig()
            for _ in range(30):
                r.frame("Open_Palm", 0.95, hand)
            self.assertEqual(r.kinds(), [], hand)
            self.assertFalse(r.m.armed)

    def test_low_confidence_palm_never_shows(self):
        r = Rig()
        for _ in range(30):
            r.frame("Open_Palm", 0.7, BIG_UP)   # above the 0.6 gesture floor, below the 0.75 arming floor
        self.assertEqual(r.kinds(), [])

    def test_short_flicker_that_never_reaches_the_show_threshold_is_silent(self):
        r = Rig()
        for _ in range(3):   # 0.3 s of a good palm, then gone
            r.frame()
        for _ in range(5):
            r.frame("None", 0.0, None)
        self.assertEqual(r.kinds(), [])

    def test_real_palm_shows_few_progress_updates_then_arms(self):
        r = Rig()
        for _ in range(11):   # the hold starts on the first frame: 1.0 s of steady palm is 11 frames at 10 fps
            r.frame()
        k = r.kinds()
        self.assertEqual(k.count("armed"), 1)
        self.assertEqual(k[-1], "armed")
        prog = [e for e in r.events if e.kind == "progress"]
        self.assertTrue(1 <= len(prog) <= 4, len(prog))
        self.assertTrue(all(e.arming for e in prog))
        self.assertGreaterEqual(prog[0].progress, 0.35 - 1e-6)   # nothing before 0.35 s of steady palm
        self.assertNotIn("cancel", k)
        self.assertTrue(r.m.armed)

    def test_progress_is_not_per_frame_even_at_high_frame_rate(self):
        r = Rig()
        for _ in range(101):   # 100 fps for 1 s
            r.frame(dt=0.01)
        self.assertLessEqual(r.kinds().count("progress"), 4)
        self.assertTrue(r.m.armed)

    def test_cancel_only_when_a_progress_was_shown(self):
        r = Rig()
        for _ in range(6):     # 0.6 s: progress shown
            r.frame()
        r.frame("None", 0.0, None)
        r.frame("None", 0.0, None)
        k = r.kinds()
        self.assertIn("progress", k)
        self.assertEqual(k.count("cancel"), 1)
        self.assertFalse(r.m.armed)
        r2 = Rig()
        for _ in range(2):     # 0.2 s: never shown
            r2.frame()
        r2.frame("None", 0.0, None)
        r2.frame("None", 0.0, None)
        self.assertEqual(r2.kinds(), [])

    def test_a_new_attempt_gets_its_own_progress_budget(self):
        r = Rig()
        for _ in range(6):
            r.frame()
        r.frame("None", 0.0, None); r.frame("None", 0.0, None)
        before = r.kinds().count("progress")
        for _ in range(6):
            r.frame()
        self.assertGreater(r.kinds().count("progress"), before)

    def test_arming_still_needs_a_full_second(self):
        r = Rig()
        for _ in range(10):
            r.frame()
        self.assertFalse(r.m.armed)
        r.frame()
        self.assertTrue(r.m.armed)

    def test_unknown_hand_shape_does_not_block_a_3_tuple_recognizer(self):
        r = Rig()
        for _ in range(11):
            r.frame(hand=None)
        self.assertTrue(r.m.armed)

    def test_armed_gesture_still_fires_after_arming(self):
        r = Rig()
        for _ in range(11):
            r.frame()
        for _ in range(3):   # let the arming palm go
            r.frame("None", 0.0, None)
        for _ in range(9):
            r.frame("Closed_Fist", 0.9, None)
        self.assertIn("fire", r.kinds())


class QuietResume(unittest.TestCase):
    """live._run_phrase with quiet=True: the feature starts, nothing is said or carded; afterwards it is audible again."""

    def setUp(self):
        self.said, self.cards, self.late = [], [], []

        def run(ctx, text):
            ctx.say("Long start line.")
            ctx.card({"type": "info", "title": "On"})
            self.late.append(ctx)
            return Result(ok=True, text="Long start line.")

        self.spec = FeatureSpec(id="fake-quiet", title="Fake", icon="x", default_fps=1, phrases=[], needs_vision=False,
                                cloud_capable=False, run=run, description="")
        feat.registry["fake-quiet"] = self.spec
        self.addCleanup(feat.registry.pop, "fake-quiet", None)
        for name, store in (("_say", self.said), ("_out", None)):
            pass
        p = mock.patch.object(router, "_say", side_effect=lambda t: self.said.append(t))
        p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(router, "_out", side_effect=lambda ev, d: self.cards.append((ev, d)))
        p.start(); self.addCleanup(p.stop)

    def test_boot_resume_is_silent(self):
        ok, text = live._run_phrase("fake-quiet", "go", quiet=True)
        self.assertTrue(ok)
        self.assertEqual((self.said, self.cards), ([], []))
        self.late[0].say("A break reminder.")   # later speech from the running feature is heard
        self.assertEqual(self.said, ["A break reminder."])

    def test_user_start_still_answers(self):
        ok, text = live._run_phrase("fake-quiet", "go")
        self.assertTrue(ok)
        self.assertEqual(self.said, ["Long start line."])
        self.assertEqual(len(self.cards), 1)

    def test_failed_boot_start_is_still_told_aloud(self):
        self.spec.run = lambda ctx, text: (ctx.say("Fake could not start."), Result(ok=False, text="Fake could not start."))[1]
        with mock.patch.object(live.consent, "is_granted", return_value=True), mock.patch.object(live.kill, "is_tripped", return_value=False), \
                mock.patch.dict(live.TABLE, {"fake-quiet": ("x", "go", "stop", False)}):
            self.assertEqual(live._start("fake-quiet", True)[2], False)   # not "spoken": start_reporting says it itself
            self.assertEqual(live._start("fake-quiet", False)[2], True)

    def test_router_boot_asks_for_quiet(self):
        with mock.patch.object(live, "start_reporting") as sr, mock.patch.object(router, "_start_ledger"), \
                mock.patch.object(router.consent, "all_features", return_value={"gesture-keys": {"enabled": True}}), \
                mock.patch.object(router.consent, "migrate_defaults"), mock.patch.object(router.consent, "is_granted", return_value=True), \
                mock.patch.object(router.kill, "is_tripped", return_value=False), mock.patch.object(router.wanted, "ids", return_value=["gesture-keys"]), \
                mock.patch.object(live, "has_start", return_value=True), mock.patch.object(feat, "discover"), \
                mock.patch.dict(feat.registry, {"gesture-keys": self.spec}):
            self.assertEqual(router.boot(), ["gesture-keys"])
            import time
            for _ in range(100):
                if sr.called:
                    break
                time.sleep(0.02)
        self.assertTrue(sr.called)
        self.assertTrue(sr.call_args.args[2])   # quiet=True


class UserStartIsShort(unittest.TestCase):
    def test_gestures_start_line(self):
        class Rec:
            def recognize(self, f):
                return None, 0.0, None
        class Ctx:
            said = []
            def say(self, t): self.said.append(t)
        with mock.patch.object(gk, "recognizer_factory", return_value=Rec()), mock.patch.object(gk, "GestureLoop") as GL:
            GL.return_value.start.return_value = GL.return_value
            msg = gk.start(Ctx())
            gk.stop()
            gk._loop = None
        self.assertEqual(msg, "Gestures on.")
        self.assertLess(len(msg), 20)
        self.assertTrue(gk.HELP)   # the long explanation stays on "what gestures work"


class LoopWiring(unittest.TestCase):
    """The loop passes the recognizer's hand shape to the machine, and a 3-tuple recognizer still works."""

    def test_loop_with_4_tuple_and_3_tuple(self):
        for tup in ((("Open_Palm", 0.95, None, SMALL)), (("Open_Palm", 0.95, None))):
            m = mock.Mock()
            loop = gk.GestureLoop.__new__(gk.GestureLoop)
            seen = {}
            loop.running, loop._seq = True, -1
            loop.clock = lambda: 1.0
            loop.lease = mock.Mock()
            loop.lease.frame.return_value = mock.Mock(seq=1, data=None, ts=1.0)
            loop.rec = mock.Mock(recognize=mock.Mock(return_value=tup))
            loop.machine = mock.Mock(feed=mock.Mock(side_effect=lambda *a, **k: seen.update(k) or []))
            loop.actions = gk.Actions()
            self.assertTrue(loop.step())
            self.assertEqual(seen["hand"], SMALL if len(tup) > 3 else None)


if __name__ == "__main__":
    unittest.main()
