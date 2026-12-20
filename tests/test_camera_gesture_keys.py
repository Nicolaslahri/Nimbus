"""Gestures: the pure state machine on a FakeClock, then the loop on a fake camera with a stubbed recognizer.

No real camera, no mediapipe, no sleeping: every second here is the FakeClock's.
"""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import os
import sys
import unittest
from unittest import mock

from camera import consent, kill, router
from camera import features as feat
from camera import gesture_logic as gl
from camera.errors import CameraError
from camera.fakes import FakeClock, FakeVision
from camera.features import gesture_keys as gk
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

PROMPT = gl.Prompt("c1", False)
DANGER = gl.Prompt("c2", True)


class Rig:
    """Feeds a machine one frame per 0.1 s (10 fps) from a FakeClock and collects every event."""

    def __init__(self, prompt=None):
        self.clock = FakeClock()
        self.m = gl.GestureMachine(self.clock())
        self.events = []
        self.prompt = prompt

    def frame(self, label, conf=0.9, facing=True, dt=0.1):
        self.clock.advance(dt)
        ev = self.m.feed(label, conf, self.clock(), facing=facing, prompt=self.prompt)
        self.events += ev
        return ev

    def hold(self, label, secs, conf=0.9, facing=True):
        """The sign is shown for `secs` seconds: the first frame starts the clock, so that is secs*10 + 1 frames."""
        out = []
        for _ in range(round(secs * 10) + 1):
            out += self.frame(label, conf, facing)
        return out

    def quiet(self, secs):
        return self.hold("None", secs, conf=0.0)

    def arm(self):
        self.hold("Open_Palm", 1.0)
        self.quiet(0.2)
        assert self.m.armed

    def kinds(self, ev=None):
        return [e.kind for e in (self.events if ev is None else ev)]

    def fired(self):
        return [e for e in self.events if e.kind == "fire"]


class Arming(unittest.TestCase):
    def test_nothing_fires_before_arming(self):
        for label in ("Thumb_Up", "Thumb_Down", "Closed_Fist", "Pointing_Up", "Victory"):
            r = Rig(PROMPT)
            r.hold(label, 6.0)
            with self.subTest(label=label):
                self.assertEqual(r.kinds(), [], "a gesture did something before it was armed")
                self.assertEqual(r.m.counts, {})

    def test_palm_held_under_a_second_does_not_arm(self):
        r = Rig()
        r.hold("Open_Palm", 0.9)
        self.assertFalse(r.m.armed)
        self.assertNotIn("armed", r.kinds())

    def test_palm_held_one_second_arms_for_eight(self):
        r = Rig()
        ev = r.hold("Open_Palm", 1.0)
        self.assertEqual([e.kind for e in ev if e.kind == "armed"], ["armed"])
        self.assertTrue(r.m.armed)
        self.assertAlmostEqual(r.m.armed_until - r.clock(), gl.ARMED_S, places=6)

    def test_open_palm_arms_whatever_the_facing_test_says(self):
        # live 2026-12-21: on the real webcam every open palm read facing=False, so gestures never armed
        r = Rig()
        r.hold("Open_Palm", 1.2, facing=False)
        self.assertTrue(r.m.armed)

    def test_unknown_facing_still_arms(self):
        r = Rig()
        r.hold("Open_Palm", 1.0, facing=None)
        self.assertTrue(r.m.armed)

    def test_low_confidence_palm_does_not_arm(self):
        r = Rig()
        r.hold("Open_Palm", 3.0, conf=0.4)
        self.assertFalse(r.m.armed)

    def test_arming_expires_after_eight_seconds_and_gestures_stop_firing(self):
        r = Rig(PROMPT)
        r.arm()
        r.quiet(8.0)
        self.assertFalse(r.m.armed)
        self.assertIn("disarmed", r.kinds())
        r.hold("Thumb_Up", 3.0)
        self.assertEqual(r.fired(), [])

    def test_gesture_held_before_arming_needs_a_fresh_hold_after(self):
        r = Rig(PROMPT)
        r.hold("Thumb_Up", 2.0)          # unarmed: ignored
        r.hold("Open_Palm", 1.0)         # armed now
        r.hold("Thumb_Up", 0.7)
        self.assertEqual(r.fired(), [])

    def test_the_arming_palm_does_not_also_stop_speech(self):
        r = Rig()
        r.hold("Open_Palm", 4.0)         # keep holding the arming palm
        self.assertEqual(r.fired(), [])
        r.quiet(0.2)
        ev = r.hold("Open_Palm", 0.8)    # held again while armed
        self.assertEqual([e.action for e in ev if e.kind == "fire"], ["stop_speech"])


class Firing(unittest.TestCase):
    def setUp(self):
        self.r = Rig(PROMPT)
        self.r.arm()

    def test_hold_threshold_is_eight_tenths_of_a_second(self):
        r = self.r
        r.hold("Thumb_Up", 0.7)
        self.assertEqual(r.fired(), [])
        r.frame("Thumb_Up")
        self.assertEqual([e.action for e in r.fired()], ["confirm"])
        self.assertEqual(r.fired()[0].prompt_id, "c1")
        self.assertEqual(r.fired()[0].caption, "Thumbs up: confirmed")

    def test_progress_fills_up_to_one(self):
        r = self.r
        ev = r.hold("Closed_Fist", 0.8)
        p = [e.progress for e in ev if e.kind == "progress"]
        self.assertEqual(p, sorted(p))
        self.assertTrue(p[0] <= 0.2 and p[-1] > 0.8)
        self.assertEqual(r.fired()[0].caption, "Closed fist: mute toggled")

    def test_every_gesture_maps_to_its_action(self):
        want = {"Thumb_Up": "confirm", "Open_Palm": "stop_speech", "Closed_Fist": "toggle_mute",
                "Pointing_Up": "next_track", "Victory": "prev_track", "Thumb_Down": "deny"}
        for label, action in want.items():
            r = Rig(PROMPT)
            r.arm()
            if label == "Open_Palm":
                r.quiet(0.2)
            r.hold(label, 0.8)
            with self.subTest(label=label):
                self.assertEqual([e.action for e in r.fired()], [action])

    def test_lowering_the_hand_cancels(self):
        r = self.r
        r.hold("Thumb_Up", 0.5)
        ev = r.quiet(0.5)
        self.assertIn("cancel", r.kinds(ev))
        r.hold("Thumb_Up", 0.5)
        self.assertEqual(r.fired(), [])    # the first half-second did not carry over

    def test_cooldown_blocks_the_next_gesture_for_a_second_and_a_half(self):
        r = self.r
        r.hold("Pointing_Up", 0.8)
        t_fire = r.clock()
        self.assertEqual(len(r.fired()), 1)
        # a different sign straight away: the cooldown ignores it until t_fire + 1.5, then it still needs its own 0.8 s
        while len(r.fired()) < 2 and r.clock() < t_fire + 6:
            r.frame("Victory")
        self.assertEqual([e.action for e in r.fired()], ["next_track", "prev_track"])
        self.assertGreaterEqual(r.clock() - t_fire, gl.COOLDOWN_S + gl.HOLD_S - 1e-6)
        self.assertLess(r.clock() - t_fire, gl.COOLDOWN_S + gl.HOLD_S + 0.35)

    def test_a_held_sign_fires_once_not_again_and_again(self):
        r = self.r
        r.hold("Closed_Fist", 10.0)
        self.assertEqual(len(r.fired()), 1)

    def test_let_go_and_hold_again_after_the_cooldown_fires_again(self):
        r = self.r
        r.hold("Closed_Fist", 0.8)
        r.quiet(1.6)
        r.hold("Closed_Fist", 0.8)
        self.assertEqual(len(r.fired()), 2)

    def test_counts_are_in_memory_and_reset(self):
        r = self.r
        r.hold("Closed_Fist", 0.8)
        self.assertEqual(r.m.counts, {"toggle_mute": 1})
        r.m.reset(r.clock())
        self.assertEqual(r.m.counts, {})


class Flicker(unittest.TestCase):
    def setUp(self):
        self.r = Rig(PROMPT)
        self.r.arm()

    def test_one_dropped_frame_does_not_reset_the_hold(self):
        r = self.r
        r.hold("Thumb_Up", 0.4)
        r.frame("None", conf=0.0)
        r.hold("Thumb_Up", 0.3)
        self.assertEqual(len(r.fired()), 1)

    def test_one_wrong_frame_does_not_reset_the_hold(self):
        r = self.r
        r.hold("Thumb_Up", 0.4)
        r.frame("Closed_Fist")
        r.hold("Thumb_Up", 0.3)
        self.assertEqual([e.action for e in r.fired()], ["confirm"])

    def test_one_low_confidence_frame_does_not_reset_the_hold(self):
        r = self.r
        r.hold("Thumb_Up", 0.4)
        r.frame("Thumb_Up", conf=0.3)
        r.hold("Thumb_Up", 0.3)
        self.assertEqual(len(r.fired()), 1)

    def test_two_dropped_frames_in_a_row_reset_it(self):
        r = self.r
        r.hold("Thumb_Up", 0.4)
        r.frame("None", conf=0.0)
        r.frame("None", conf=0.0)
        r.hold("Thumb_Up", 0.7)
        self.assertEqual(r.fired(), [])
        r.frame("Thumb_Up")
        self.assertEqual(len(r.fired()), 1)

    def test_a_missing_frame_gap_is_tolerated_once_but_not_twice(self):
        r = self.r
        r.hold("Thumb_Up", 0.4)
        r.clock.advance(0.1)             # one frame never arrived
        r.hold("Thumb_Up", 0.4)
        self.assertEqual(len(r.fired()), 1)
        r2 = Rig(PROMPT)
        r2.arm()
        r2.hold("Thumb_Up", 0.4)
        r2.clock.advance(0.3)            # a third of a second of nothing
        r2.hold("Thumb_Up", 0.5)
        self.assertEqual(r2.fired(), [])


class Destructive(unittest.TestCase):
    def test_a_destructive_confirm_is_refused_and_says_why(self):
        r = Rig(DANGER)
        r.arm()
        ev = r.hold("Thumb_Up", 1.0)
        self.assertEqual(r.fired(), [])
        refused = [e for e in ev if e.kind == "refused"]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0].caption, "Use your voice or keyboard for this")
        self.assertEqual(r.m.counts, {})

    def test_deny_is_always_allowed(self):
        r = Rig(DANGER)
        r.arm()
        r.hold("Thumb_Down", 0.8)
        self.assertEqual([e.action for e in r.fired()], ["deny"])

    def test_confirm_and_deny_with_nothing_waiting_do_nothing(self):
        for label in ("Thumb_Up", "Thumb_Down"):
            r = Rig(None)
            r.arm()
            r.hold(label, 0.8)
            with self.subTest(label=label):
                self.assertEqual(r.fired(), [])
                self.assertIn("skipped", r.kinds())

    def test_which_prompts_count_as_destructive(self):
        yes = ["Delete 3 files from Downloads", "Move report.docx to the trash", "Pay Rs 500 to Acme Traders",
               "Buy the 4K monitor for $329", "Send 2,000 rupees to Ravi", "Uninstall Spotify", "Wipe the SD card",
               "Place the order", "Transfer funds", "Press Shift+Del", "Empty the recycle bin", "Pay ₹1,200"]
        no = ["Open Chrome and search for the weather", "Switch to the browser window", "Click the Play button",
              "Type hello in the search box", "Press Ctrl+T"]
        for s in yes:
            with self.subTest(s=s):
                self.assertTrue(gl.is_destructive(s), s)
        for s in no:
            with self.subTest(s=s):
                self.assertFalse(gl.is_destructive(s), s)
        self.assertTrue(gl.is_destructive("Click the button", flagged=True))


class Idle(unittest.TestCase):
    def test_stops_after_fifteen_minutes_without_a_gesture(self):
        r = Rig(PROMPT)
        ev = r.m.tick(r.clock() + 14 * 60 + 59)
        self.assertEqual(ev, [])
        ev = r.m.tick(r.clock() + 15 * 60)
        self.assertEqual([e.kind for e in ev], ["idle_stop"])
        self.assertTrue(r.m.stopped)
        self.assertEqual(r.m.feed("Open_Palm", 0.9, r.clock() + 15 * 60 + 1), [])

    def test_a_fired_gesture_restarts_the_idle_timer(self):
        r = Rig(PROMPT)
        r.clock.advance(10 * 60)
        r.arm()
        r.hold("Closed_Fist", 0.8)
        t = r.clock()
        self.assertNotIn("idle_stop", [e.kind for e in r.m.tick(t + 14 * 60)])
        self.assertIn("idle_stop", [e.kind for e in r.m.tick(t + 15 * 60)])

    def test_arming_alone_does_not_count_as_use(self):
        r = Rig()
        r.clock.advance(14 * 60 + 50)
        r.arm()
        ev = r.m.tick(r.clock() + 20)
        self.assertIn("idle_stop", [e.kind for e in ev])


class Helpers(unittest.TestCase):
    def test_labels_and_confidence(self):
        self.assertEqual(gl.canonical("Thumb_Up", 0.9), "thumbs_up")
        self.assertIsNone(gl.canonical("Thumb_Up", 0.59))
        self.assertIsNone(gl.canonical("ILoveYou", 0.99))
        self.assertIsNone(gl.canonical("None", 0.99))
        self.assertIsNone(gl.canonical(None, 0.99))
        self.assertIsNone(gl.canonical("Thumb_Up", "x"))

    def test_palm_faces_camera(self):
        def hand(thumb_side):   # wrist at the bottom, index and pinky knuckles above it
            lm = [(0.5, 0.9, 0)] * 21
            lm[5] = (0.5 + thumb_side * 0.1, 0.5, 0)
            lm[17] = (0.5 - thumb_side * 0.1, 0.55, 0)
            return lm
        # MediaPipe 'Left' on a raw frame is the person's right hand: palm to the camera puts the thumb side on the right
        self.assertTrue(gl.palm_faces_camera(hand(+1), "Left"))
        self.assertFalse(gl.palm_faces_camera(hand(-1), "Left"))
        self.assertTrue(gl.palm_faces_camera(hand(-1), "Right"))
        self.assertFalse(gl.palm_faces_camera(hand(+1), "Right"))
        self.assertIsNone(gl.palm_faces_camera(hand(+1), ""))
        self.assertIsNone(gl.palm_faces_camera([], "Left"))
        self.assertIsNone(gl.palm_faces_camera(None, "Left"))

    def test_the_state_machine_does_not_import_mediapipe_or_log(self):
        with open(gl.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertNotRegex(src, r"(?m)^\s*(import|from)\s+mediapipe")
        self.assertNotIn("import logging", src)
        self.assertNotIn("print(", src)
        self.assertNotIn("open(", src)
        with self.assertNoLogs():
            r = Rig(PROMPT)
            r.arm()
            r.hold("Thumb_Up", 1.0)


# ---------------------------------------------------------------- the loop on a fake camera

class StubRecognizer:
    """Answers per frame from a function of the frame number; counts frames; never touches pixels."""

    def __init__(self, fn):
        self.fn, self.n, self.closed, self.shapes = fn, 0, False, []

    def recognize(self, bgr):
        self.shapes.append(getattr(bgr, "shape", None))
        self.n += 1
        return self.fn(self.n)

    def close(self):
        self.closed = True


class FakeCtx:
    def __init__(self, broker):
        self.broker, self.vision, self.said, self.cards = broker, FakeVision(), [], []
        self.say, self.card = self.said.append, self.cards.append
        self.draw = self.status = lambda *_: None
        self.confirm = lambda q: False
        self.settings = lambda k, d=None: d


class LoopCase(CamCase):
    def setUp(self):
        super().setUp()
        consent.grant(gk.FEATURE_ID)
        self.broker = self.make_broker()
        self.ctx = FakeCtx(self.broker)
        self.ui = []
        self.answers = []
        self.pending = [PROMPT]
        self.media = []
        self.actions = gk.Actions(
            pending_prompt=lambda: self.pending[0] if self.pending else None,
            answer_prompt=lambda pid, ok: (self.answers.append((pid, ok)), True)[1],
            stop_speech=lambda: self.media.append("stop_speech"), toggle_mute=lambda: self.media.append("mute") or "m",
            media=lambda a: self.media.append(a) or a, emit=lambda ev, d: self.ui.append((ev, d)))

    def loop(self, fn, **kw):
        self.rec = StubRecognizer(fn)
        lp = gk.GestureLoop(self.ctx, self.rec, clock=self.clock, actions=self.actions, **kw)
        self.addCleanup(lp.stop)
        return lp

    def drive(self, lp, seconds):
        """Capture and poll at 10 fps for `seconds` of fake time."""
        for _ in range(round(seconds * 10)):
            self.pump(self.broker, 0.1)
            lp.step()

    def gestures(self):
        return [d for ev, d in self.ui if ev == "gesture"]


def script(*parts):
    """script(("Open_Palm", 11), (None, 3)) -> a recognizer fn: label per frame number."""
    seq = []
    for label, n in parts:
        seq += [label] * n

    def fn(i):
        label = seq[i - 1] if i - 1 < len(seq) else None
        return (label, 0.95 if label else 0.0, True)
    return fn


class Loop(LoopCase):
    def test_the_lease_runs_at_ten_fps_and_the_count_returns_to_zero(self):
        lp = self.loop(script()).open()
        leases = self.broker.active_leases()
        self.assertEqual([(l["feature_id"], l["fps"], l["cloud"]) for l in leases], [(gk.FEATURE_ID, 10, False)])
        self.assertEqual(self.broker.stats()["leases"], 1)
        self.drive(lp, 2.0)
        self.assertGreaterEqual(lp.lease.received, 18)
        self.assertLessEqual(lp.lease.received, 22)
        self.assertEqual(self.rec.n, lp.lease.received)
        self.assertEqual(self.rec.shapes[0], (240, 320, 3))
        lp.stop("done")
        self.assertEqual(self.broker.active_leases(), [])
        self.assertEqual(self.broker.stats()["leases"], 0)
        self.assertTrue(self.rec.closed)

    def test_arm_then_confirm_answers_the_prompt(self):
        lp = self.loop(script(("Open_Palm", 12), (None, 2), ("Thumb_Up", 10))).open()
        self.drive(lp, 2.5)
        states = [g["state"] for g in self.gestures()]
        self.assertIn("armed", states)
        self.assertEqual(self.answers, [("c1", True)])
        flash = [g for g in self.gestures() if g["state"] == "flash"]
        self.assertEqual([f["caption"] for f in flash], ["Thumbs up: confirmed"])
        self.assertTrue(any(g["state"] == "progress" and 0 < g["progress"] <= 1 for g in self.gestures()))

    def test_nothing_happens_before_arming(self):
        lp = self.loop(script(("Thumb_Up", 60), ("Closed_Fist", 60), ("Pointing_Up", 60))).open()
        self.drive(lp, 18.0)
        self.assertEqual(self.answers, [])
        self.assertEqual(self.media, [])
        self.assertEqual([g for g in self.gestures() if g["state"] not in ("on",)], [])

    def test_a_destructive_prompt_is_never_confirmed_even_if_it_appears_late(self):
        self.pending[:] = [PROMPT]
        lp = self.loop(script(("Open_Palm", 12), (None, 2), ("Thumb_Up", 20))).open()
        self.drive(lp, 1.7)
        self.pending[:] = [gl.Prompt("c1", True)]      # the prompt turns out to be a delete
        self.drive(lp, 1.5)
        self.assertEqual(self.answers, [])
        flash = [g for g in self.gestures() if g["state"] == "flash"]
        self.assertEqual([f["caption"] for f in flash], ["Use your voice or keyboard for this"])
        self.assertEqual(flash[0]["tone"], "danger")

    def test_a_prompt_swapped_for_a_destructive_one_during_the_hold_is_not_confirmed(self):
        lp = self.loop(script(("Open_Palm", 12), (None, 2), ("Thumb_Up", 20))).open()
        self.drive(lp, 1.9)
        self.pending[:] = [gl.Prompt("c9", True)]      # swapped after the hold started, before it ended
        self.drive(lp, 1.0)
        self.assertEqual(self.answers, [])

    def test_fist_next_and_previous_reach_the_daemon(self):
        parts = [("Open_Palm", 12), (None, 2)]
        for lab in ("Closed_Fist", "Pointing_Up", "Victory"):
            parts += [(lab, 9), (None, 17)]
        lp = self.loop(script(*parts)).open()
        self.drive(lp, 11.0)
        self.assertEqual(self.media, ["mute", "next", "previous"])

    def test_open_palm_while_armed_stops_speech(self):
        lp = self.loop(script(("Open_Palm", 12), (None, 3), ("Open_Palm", 10))).open()
        self.drive(lp, 3.0)
        self.assertEqual(self.media, ["stop_speech"])

    def test_a_failing_action_flashes_and_the_loop_lives_on(self):
        def boom(a):
            raise RuntimeError("no media player is running")
        self.actions.media = boom
        lp = self.loop(script(("Open_Palm", 12), (None, 2), ("Pointing_Up", 10))).open()
        self.drive(lp, 2.5)
        self.assertTrue(lp.running)
        self.assertEqual([g["caption"] for g in self.gestures() if g["state"] == "flash"], ["Pointing up: could not do that"])

    def test_kill_switch_stops_it_and_releases_the_camera(self):
        lp = self.loop(script()).open()
        self.drive(lp, 0.5)
        kill.trip("test")
        self.assertFalse(lp.running)
        self.assertEqual(self.broker.active_leases(), [])
        self.assertFalse(lp.step())
        self.assertIn("off", [g["state"] for g in self.gestures()])
        self.assertTrue(self.rec.closed)

    def test_revoking_the_feature_stops_it(self):
        lp = self.loop(script()).open()
        consent.revoke(gk.FEATURE_ID)
        self.assertFalse(lp.running)
        self.assertEqual(self.broker.stats()["leases"], 0)
        self.assertIn("Settings", lp.reason)

    def test_fifteen_idle_minutes_stop_it_and_say_so(self):
        lp = self.loop(script()).open()
        self.drive(lp, 1.0)
        self.clock.advance(15 * 60)
        self.assertFalse(lp.step())
        self.assertFalse(lp.running)
        self.assertEqual(self.broker.stats()["leases"], 0)
        self.assertEqual(len(self.ctx.said), 1)
        self.assertIn("15 minutes", self.ctx.said[0])

    def test_nothing_is_logged_stored_or_left_behind(self):
        before = set(os.listdir(self.tmp))
        with self.assertNoLogs():
            lp = self.loop(script(("Open_Palm", 12), (None, 2), ("Thumb_Up", 10))).open()
            self.drive(lp, 2.5)
            lp.stop("done")
        self.assertEqual(lp.machine.counts, {})
        self.assertEqual(set(os.listdir(self.tmp)) - before, set())
        for ev, d in self.ui:
            self.assertNotIn("ndarray", repr(d))
            self.assertNotIn("landmark", repr(d))

    def test_a_crashing_recognizer_stops_the_loop_cleanly(self):
        def bad(i):
            raise ValueError("x")
        lp = self.loop(bad).open()
        self.drive(lp, 0.3)
        self.assertFalse(lp.running)
        self.assertEqual(self.broker.stats()["leases"], 0)


class Feature(LoopCase):
    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        gk.register()
        self.said, self.cards = [], []
        saved_env = dict(router._env)
        router._env.update(emit=lambda ev, d: {"say": self.said, "card": self.cards}.get(ev, []).append(d), confirm=None,
                           broker=self.broker, vision=FakeVision())
        self.addCleanup(router._env.update, saved_env)
        p = mock.patch.object(gk, "recognizer_factory", lambda: StubRecognizer(script()))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(gk, "clock", self.clock)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(gk, "_actions", self.actions)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(gk.stop)

    def go(self, text):
        return router.route(text, sync=True)

    def test_it_is_off_by_default_and_needs_the_setting(self):
        consent.revoke(gk.FEATURE_ID)
        self.assertTrue(self.go("enable gestures"))
        self.assertIn("Settings", self.said[-1])
        self.assertEqual(self.factory_calls, 0)
        self.assertFalse(gk.is_running())

    def test_enable_and_off_phrases(self):
        for p in ("enable gestures", "Nimbus, turn on gestures", "start hand gestures", "gestures on"):
            with self.subTest(p=p):
                self.assertTrue(self.go(p))
                self.assertTrue(gk.is_running())
                self.assertIn("Gestures are", self.said[-1])
                self.assertEqual(self.broker.active_leases()[0]["fps"], 10)
                self.assertTrue(self.go("gestures off"))
                self.assertFalse(gk.is_running())
                self.assertEqual(self.said[-1], "Gestures are off.")
                self.assertEqual(self.broker.stats()["leases"], 0)

    def test_turning_off_and_asking_work_without_the_camera_setting(self):
        consent.revoke(gk.FEATURE_ID)
        self.assertTrue(self.go("gestures off"))
        self.assertEqual(self.said[-1], "Gestures were not on.")
        self.assertTrue(self.go("what gestures work"))
        self.assertIn("open palm", self.said[-1].lower())
        self.assertEqual(self.cards[-1]["title"], "Gestures")
        self.assertEqual(self.factory_calls, 0)

    def test_other_off_phrases_and_the_camera_kill_phrase_still_win(self):
        self.go("enable gestures")
        for p in ("disable gestures", "turn off the gestures", "stop gestures", "Nimbus gestures off"):
            with self.subTest(p=p):
                self.go("enable gestures")
                self.go(p)
                self.assertFalse(gk.is_running())
        self.go("enable gestures")
        self.assertTrue(self.go("camera off"))
        self.assertFalse(gk.is_running())
        self.assertEqual(self.broker.stats()["leases"], 0)

    def test_enable_twice_does_not_open_a_second_lease(self):
        self.go("enable gestures")
        self.go("enable gestures")
        self.assertEqual(self.said[-1], "Gestures are already on.")
        self.assertEqual(self.broker.stats()["leases"], 1)

    def test_missing_mediapipe_is_a_setup_message_and_the_camera_stays_shut(self):
        with mock.patch.object(gk, "recognizer_factory", gk.default_recognizer), mock.patch.dict(sys.modules, {"mediapipe": None}):
            self.assertTrue(self.go("enable gestures"))
        self.assertIn("pip install mediapipe", self.said[-1])
        self.assertEqual(self.factory_calls, 0)
        self.assertFalse(gk.is_running())

    def test_missing_model_file_names_the_file_and_the_folder(self):
        fake = mock.MagicMock()
        with mock.patch.object(gk, "recognizer_factory", gk.default_recognizer), \
                mock.patch.dict(sys.modules, {"mediapipe": fake, "mediapipe.tasks": fake, "mediapipe.tasks.python": fake,
                                              "mediapipe.tasks.python.vision": fake}):
            self.go("enable gestures")
        self.assertIn("gesture_recognizer.task", self.said[-1])
        self.assertEqual(self.factory_calls, 0)

    def test_only_this_feature_has_no_cloud_path(self):
        self.assertFalse(gk.SPEC.cloud_capable)
        self.assertFalse(gk.SPEC.needs_vision)
        self.assertEqual(gk.SPEC.default_fps, 10)
        self.assertEqual(gk.SPEC.title, "Gestures")

    def test_registered_without_a_boot_hook_and_nothing_starts_at_import(self):
        self.assertIsNone(feat.registry[gk.FEATURE_ID].start_loop)  # the camera never starts by itself at boot
        self.assertEqual(self.factory_calls, 0)


class DaemonWiring(CamCase):
    def test_real_actions_read_and_answer_the_daemon_prompt(self):
        class Task:
            def __init__(self):
                self.got = []

            def answer(self, cid, ok):
                self.got.append((cid, ok))

        class D:
            task = Task()
            pending_confirm = {"id": "c5", "summary": "Open the settings", "destructive": False}
        sent = []
        a = gk.daemon_actions(D, lambda ev, d: sent.append((ev, d)), lambda act: act, lambda: "m")
        self.assertEqual(a.pending_prompt(), gl.Prompt("c5", False))
        self.assertFalse(a.answer_prompt("other", True))
        self.assertTrue(a.answer_prompt("c5", True))
        self.assertEqual(D.task.got, [("c5", True)])
        self.assertEqual(sent, [("confirm_done", {"id": "c5"})])
        D.pending_confirm = {"id": "c6", "summary": "Delete 4 files", "destructive": False}
        self.assertTrue(a.pending_prompt().destructive)
        D.pending_confirm = {"id": "c7", "summary": "Click it", "destructive": True}
        self.assertTrue(a.pending_prompt().destructive)
        D.pending_confirm = None
        self.assertIsNone(a.pending_prompt())

    def test_the_daemon_never_writes_gesture_events_to_its_log(self):
        import nimbusd
        out = io.StringIO()
        with mock.patch.object(nimbusd, "log_line") as log, mock.patch.object(nimbusd, "listen_cmd"), mock.patch.object(sys, "stdout", out):
            nimbusd.emit("gesture", {"state": "flash", "caption": "Thumbs up: confirmed"})
            self.assertEqual(log.call_count, 0)
            nimbusd.emit("say", "hello")
            self.assertEqual(log.call_count, 1)
        self.assertIn("Thumbs up", out.getvalue())


if __name__ == "__main__":
    unittest.main()
