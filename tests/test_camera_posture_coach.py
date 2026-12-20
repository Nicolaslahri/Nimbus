import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import builtins
import io
import os
import re
import sys
import unittest
import json
import time
from unittest import mock

from camera import consent, kill, router
from camera import features as feat
from camera import posture_math as pm
from camera.errors import CameraError
from camera.fakes import FakeVision
from camera.features import FeatureContext, posture_coach as pc
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

ASPECT = 4 / 3


# --------------------------------------------------------------------------- synthetic landmarks
def pose_points(tilt_deg=0.0, ear_z=0.0, shoulder_z=0.0, with_z=True):
    """33 pose points. Shoulders 0.2 apart in x; the right one is lower by the amount that gives tilt_deg."""
    import math
    pts = [(0.5, 0.5, 0.0)] * 33
    dy = math.tan(math.radians(tilt_deg)) * 0.2 * ASPECT
    z = (lambda v: v) if with_z else (lambda v: None)
    pts = list(pts)
    pts[pm.POSE_LEFT_SHOULDER] = (0.6, 0.7, z(shoulder_z))
    pts[pm.POSE_RIGHT_SHOULDER] = (0.4, 0.7 + dy, z(shoulder_z))
    pts[pm.POSE_LEFT_EAR] = (0.55, 0.45, z(ear_z))
    pts[pm.POSE_RIGHT_EAR] = (0.45, 0.45, z(ear_z))
    return pts


def eye_points(cx, cy, open_amount):
    """Six eye points (corner, upper, upper, corner, lower, lower), 0.03 wide."""
    w, h = 0.03, open_amount
    return [(cx - w / 2, cy), (cx - w / 6, cy - h / 2), (cx + w / 6, cy - h / 2), (cx + w / 2, cy),
            (cx + w / 6, cy + h / 2), (cx - w / 6, cy + h / 2)]


def face_points(width=0.25, nose_dx=0.0, eye_open=0.012):
    pts = [(0.5, 0.5, 0.0)] * 478
    pts = list(pts)
    pts[pm.FACE_RIGHT_CHEEK] = (0.5 - width / 2, 0.5, 0.0)
    pts[pm.FACE_LEFT_CHEEK] = (0.5 + width / 2, 0.5, 0.0)
    pts[pm.FACE_NOSE_TIP] = (0.5 + nose_dx * width, 0.5, 0.0)
    for idx, p in zip(pm.FACE_RIGHT_EYE, eye_points(0.44, 0.42, eye_open)):
        pts[idx] = p
    for idx, p in zip(pm.FACE_LEFT_EYE, eye_points(0.56, 0.42, eye_open)):
        pts[idx] = p
    return pts


GOOD = pm.Observation(present=True, tilt=2.0, forward=0.1, face=0.25, turn=0.0, ear=0.3)
SLOUCH = pm.Observation(present=True, tilt=14.0, forward=0.1, face=0.25, turn=0.0, ear=0.3)
CLOSE = pm.Observation(present=True, tilt=2.0, forward=0.1, face=0.50, turn=0.0, ear=0.3)
AWAY = pm.Observation(present=True, tilt=2.0, forward=0.1, face=0.25, turn=0.5, ear=0.3)
GONE = pm.Observation(present=False)


# --------------------------------------------------------------------------- pure geometry
class PostureMath(unittest.TestCase):
    def test_shoulder_tilt_degrees(self):
        self.assertAlmostEqual(pm.shoulder_tilt_deg((0.4, 0.5), (0.6, 0.5), ASPECT), 0.0)
        for deg in (5, 10, 25):
            dy = 0.2 * ASPECT * __import__("math").tan(__import__("math").radians(deg))
            self.assertAlmostEqual(pm.shoulder_tilt_deg((0.4, 0.5), (0.6, 0.5 + dy), ASPECT), deg, places=6)
            self.assertAlmostEqual(pm.shoulder_tilt_deg((0.6, 0.5 + dy), (0.4, 0.5), ASPECT), deg, places=6)  # order does not matter
        self.assertAlmostEqual(pm.shoulder_tilt_deg((0.5, 0.3), (0.5, 0.6)), 90.0)

    def test_forward_offset_ratio(self):
        sh = ((0.6, 0.7, 0.0), (0.4, 0.7, 0.0))
        for ear_z, want in ((0.0, 0.0), (-0.1, 0.5), (-0.2, 1.0), (0.1, -0.5)):
            got = pm.head_forward_offset((0.55, 0.45, ear_z), (0.45, 0.45, ear_z), sh[0], sh[1], ASPECT)
            self.assertAlmostEqual(got, want, places=6)

    def test_forward_offset_needs_depth_and_width(self):
        self.assertIsNone(pm.head_forward_offset((0.5, 0.4), (0.5, 0.4), (0.6, 0.7), (0.4, 0.7)))
        self.assertIsNone(pm.head_forward_offset((0.5, 0.4, 0), (0.5, 0.4, 0), (0.5, 0.7, 0), (0.5, 0.7, 0)))

    def test_eye_aspect_ratio_open_and_closed(self):
        self.assertAlmostEqual(pm.eye_aspect_ratio([(0, 0), (1, 0.5), (2, 0.5), (3, 0), (2, -0.5), (1, -0.5)]), 1 / 3)
        closed = pm.eye_aspect_ratio([(0, 0), (1, 0.05), (2, 0.05), (3, 0), (2, -0.05), (1, -0.05)])
        self.assertLess(closed, pm.BLINK_CLOSED)
        self.assertEqual(pm.eye_aspect_ratio([(1, 1)] * 6), 0.0)

    def test_blink_detection_counts_closed_then_open(self):
        b = pm.BlinkDetector(window_s=300)
        seq = [0.30, 0.30, 0.10, 0.10, 0.30, 0.30, 0.09, 0.30]
        got = [b.feed(e, 2.0 * i) for i, e in enumerate(seq)]
        self.assertEqual(got, [False, False, False, False, True, False, False, True])
        self.assertAlmostEqual(b.rate_per_min(20.0), 2 * 60 / 300)

    def test_blink_hysteresis_ignores_wobble_and_old_blinks_expire(self):
        b = pm.BlinkDetector(window_s=60)
        for i, e in enumerate([0.30, 0.23, 0.24, 0.30]):     # between the two thresholds: nothing
            self.assertFalse(b.feed(e, i))
        b.feed(0.1, 5)
        self.assertTrue(b.feed(0.3, 7))
        self.assertAlmostEqual(b.rate_per_min(8), 1.0)
        self.assertEqual(b.rate_per_min(100), 0.0)
        self.assertFalse(b.feed(None, 101))

    def test_observe_from_landmark_sets(self):
        obs = pm.observe(pose_points(tilt_deg=0, ear_z=-0.1), face_points(width=0.3, nose_dx=0.1, eye_open=0.012), ASPECT)
        self.assertTrue(obs.present)
        self.assertAlmostEqual(obs.tilt, 0.0, places=5)
        self.assertAlmostEqual(obs.forward, 0.5, places=5)
        self.assertAlmostEqual(obs.face, 0.3)
        self.assertAlmostEqual(abs(obs.turn), 0.1)
        self.assertGreater(obs.ear, 0.25)
        self.assertAlmostEqual(pm.observe(pose_points(tilt_deg=10), None, ASPECT).tilt, 10.0, places=5)
        closed = pm.observe(None, face_points(eye_open=0.001))
        self.assertLess(closed.ear, pm.BLINK_CLOSED)
        self.assertIsNone(closed.tilt)
        self.assertFalse(pm.observe(None, None).present)

    def test_thresholds_default_and_baseline_shift(self):
        d = pm.thresholds_for(None)
        self.assertEqual((d.tilt, d.forward, d.close), (pm.DEFAULT_TILT_DEG, pm.DEFAULT_FORWARD, pm.DEFAULT_CLOSE_FACE))
        t = pm.thresholds_for(pm.Baseline(tilt=12.0, forward=0.4, face=0.30))
        self.assertAlmostEqual(t.tilt, 12.0 + pm.TILT_MARGIN_DEG)
        self.assertAlmostEqual(t.forward, 0.4 + pm.FORWARD_MARGIN)
        self.assertAlmostEqual(t.close, 0.30 * pm.CLOSE_FACTOR)
        self.assertTrue(pm.is_slouching(SLOUCH, d))
        self.assertFalse(pm.is_slouching(SLOUCH, t))

    def test_baseline_from_median_needs_three_looks(self):
        mk = lambda tilt: pm.Observation(present=True, tilt=tilt, forward=0.2, face=0.3)  # noqa: E731
        self.assertIsNone(pm.baseline_from([mk(1), mk(2)]))
        self.assertIsNone(pm.baseline_from([GONE] * 5))
        b = pm.baseline_from([mk(1), mk(50), mk(3), mk(2), GONE])
        self.assertAlmostEqual(b.tilt, 2.5)

    def test_looking_away(self):
        self.assertFalse(pm.is_looking_away(GOOD))
        self.assertTrue(pm.is_looking_away(AWAY))
        self.assertTrue(pm.is_looking_away(GONE))


# --------------------------------------------------------------------------- the rules
def feed(engine, obs, seconds, t, step=2.0):
    """Feed one look every 2 s; returns (kinds shown with their time, new t)."""
    hits = []
    end = t + seconds
    while t < end - 1e-9:
        k = engine.update(t, obs)
        if k:
            hits.append((round(t - 1000.0), k))
        t += step
    return hits, t


class Rules(unittest.TestCase):
    def setUp(self):
        self.t0 = 1000.0

    def eng(self, baseline=None):
        return pc.Engine(self.t0, baseline)

    def test_nothing_before_three_minutes_then_one_nudge(self):
        e = self.eng()
        hits, _ = feed(e, SLOUCH, 178, self.t0)
        self.assertEqual(hits, [])
        e = self.eng()
        hits, _ = feed(e, SLOUCH, 200, self.t0)
        self.assertEqual(hits, [(180, "slouch")])

    def test_getting_back_to_good_posture_resets_the_three_minutes(self):
        e = self.eng()
        h1, t = feed(e, SLOUCH, 170, self.t0)
        h2, t = feed(e, GOOD, 12, t)
        h3, t = feed(e, SLOUCH, 170, t)
        self.assertEqual(h1 + h2 + h3, [])

    def test_one_good_look_in_the_middle_does_not_reset(self):
        e = self.eng()
        h1, t = feed(e, SLOUCH, 100, self.t0)
        h2, t = feed(e, GOOD, 2, t)
        h3, t = feed(e, SLOUCH, 100, t)
        self.assertEqual(h1 + h2, [])
        self.assertEqual([k for _, k in h3], ["slouch"])

    def test_too_close_nudge(self):
        hits, _ = feed(self.eng(), CLOSE, 200, self.t0)
        self.assertEqual(hits, [(180, "close")])

    def test_at_most_one_nudge_every_thirty_minutes(self):
        hits, _ = feed(self.eng(), SLOUCH, 3600, self.t0)
        self.assertEqual(hits, [(180, "slouch"), (1980, "slouch")])
        for (a, _), (b, _) in zip(hits, hits[1:]):
            self.assertGreaterEqual(b - a, 1800)

    def test_snooze_holds_nudges_back_until_it_ends(self):
        e = self.eng()
        e.snooze(self.t0, 3600)
        hits, _ = feed(e, SLOUCH, 3000, self.t0)
        self.assertEqual(hits, [])
        hits, _ = feed(e, SLOUCH, 1000, self.t0 + 3000)
        self.assertEqual(len(hits), 1)
        self.assertGreaterEqual(hits[0][0], 3600)

    def test_twenty_twenty_twenty_after_twenty_minutes_without_looking_away(self):
        hits, _ = feed(self.eng(), GOOD, 1300, self.t0)
        self.assertEqual(hits, [(1200, "eyes")])

    def test_a_twenty_second_look_away_resets_the_twenty_minutes(self):
        e = self.eng()
        h1, t = feed(e, GOOD, 600, self.t0)
        h2, t = feed(e, AWAY, 24, t)
        h3, t = feed(e, GOOD, 1100, t)
        self.assertEqual(h1 + h2 + h3, [])
        h4, _ = feed(e, GOOD, 300, t)
        self.assertEqual([k for _, k in h4], ["eyes"])

    def test_a_short_glance_away_does_not_count(self):
        e = self.eng()
        _, t = feed(e, GOOD, 600, self.t0)
        _, t = feed(e, AWAY, 10, t)
        hits, _ = feed(e, GOOD, 700, t)
        self.assertEqual([k for _, k in hits], ["eyes"])

    def test_walking_away_counts_as_looking_away_and_never_nudges_nobody(self):
        e = self.eng()
        _, t = feed(e, GOOD, 1000, self.t0)
        hits, t = feed(e, GONE, 600, t)
        self.assertEqual(hits, [])
        hits, _ = feed(e, GOOD, 1000, t)
        self.assertEqual(hits, [])

    def test_calibrated_baseline_moves_the_limits(self):
        hits, _ = feed(self.eng(), pm.Observation(present=True, tilt=12.0, forward=0.1, face=0.25, turn=0), 400, self.t0)
        self.assertEqual(len(hits), 1)
        base = pm.Baseline(tilt=11.0, forward=0.1, face=0.25)
        hits, _ = feed(self.eng(base), pm.Observation(present=True, tilt=12.0, forward=0.1, face=0.25, turn=0), 400, self.t0)
        self.assertEqual(hits, [])
        hits, _ = feed(self.eng(base), pm.Observation(present=True, tilt=18.0, forward=0.1, face=0.25, turn=0), 400, self.t0)
        self.assertEqual(len(hits), 1)

    def test_pressing_done_starts_every_timer_again(self):
        e = self.eng()
        _, t = feed(e, SLOUCH, 150, self.t0)
        e.mark_break(t)
        hits, _ = feed(e, SLOUCH, 150, t)
        self.assertEqual(hits, [])


# --------------------------------------------------------------------------- the running coach
class CoachCase(CamCase):
    def setUp(self):
        super().setUp()
        pc._reset_for_tests()
        self.addCleanup(pc._reset_for_tests)
        env = mock.patch.dict(os.environ, {"NIMBUS_POSTURE_STATS": os.path.join(self.tmp, "stats", "breaks.json")})
        env.start()
        self.addCleanup(env.stop)
        self.cards, self.said = [], []
        self.obs = GOOD
        self.day = "2026-12-19"
        consent.grant(pc.FEATURE_ID)
        self.broker = self.make_broker()
        self.ctx = FeatureContext(
            broker=self.broker, vision=FakeVision(), say=self.said.append, card=self.cards.append, draw=lambda d: None,
            status=lambda t: None, confirm=lambda q: False, settings=lambda k, default=None: default)

    def sleep(self, dt):
        for _ in range(max(1, round(dt / 0.05))):
            self.clock.advance(dt / max(1, round(dt / 0.05)))
            self.broker.step()

    def coach(self):
        c = pc.Coach(self.ctx, analyze=lambda img: self.obs, clock=self.clock, today=lambda: self.day,
                     sleep=self.sleep, threaded=False)
        pc._current["coach"] = c
        return c

    def run_for(self, c, seconds, obs=None):
        """One look every 2 s of fake time."""
        if obs is not None:
            self.obs = obs
        for _ in range(int(seconds // 2)):
            self.sleep(2.0)
            if not c.step_once():
                return False
        return True

    def break_cards(self):
        return [c for c in self.cards if c.get("type") == "break"]


class Coaching(CoachCase):
    def test_start_takes_one_slow_lease_and_shows_the_pill(self):
        c = self.coach()
        c.start()
        leases = self.broker.active_leases()
        self.assertEqual([(l["feature_id"], l["fps"], l["cloud"]) for l in leases], [(pc.FEATURE_ID, 0.5, False)])
        pill = self.cards[0]
        self.assertEqual((pill["type"], pill["label"], pill["quiet"]), ("posture", "Posture", True))
        c.stop()
        self.assertEqual(self.broker.active_leases(), [])
        self.assertEqual(self.cards[-1], {"type": "cancelled", "id": "posture"})

    def test_needs_the_feature_to_be_turned_on(self):
        consent.revoke(pc.FEATURE_ID)
        with self.assertRaisesRegex(CameraError, "no consent"):
            self.coach().start()

    def test_looks_once_every_two_seconds(self):
        looks = []
        c = pc.Coach(self.ctx, analyze=lambda img: looks.append(1) or GOOD, clock=self.clock, today=lambda: self.day,
                     sleep=self.sleep, threaded=False)
        c.start()
        for _ in range(100):
            self.sleep(0.25)
            c.step_once()
        self.assertTrue(12 <= len(looks) <= 14, len(looks))     # 25 s at 0.5 fps
        c.stop()

    def test_bad_posture_for_three_minutes_shows_the_break_card(self):
        c = self.coach()
        c.start()
        self.run_for(c, 170, SLOUCH)
        self.assertEqual(self.break_cards(), [])
        self.run_for(c, 30)
        (card,) = self.break_cards()
        self.assertEqual((card["icon"], card["title"]), ("self_improvement", "Time for a break"))
        self.assertIn("stretch might help", card["text"])
        self.assertNotRegex(card["text"].lower(), r"bad posture|you have bad|unhealthy|pain|injur|disease|ill\b")
        self.assertEqual([(b["label"], bool(b.get("primary")), bool(b.get("quiet"))) for b in card["buttons"]],
                         [("Snooze 30 min", False, True), ("Done", True, False)])
        self.assertEqual(self.said, [])    # voice nudges are off by default

    def test_voice_nudge_only_when_the_user_turned_it_on(self):
        c = self.coach()
        pc.run(self.ctx, "turn on voice nudges")
        self.said.clear()
        c.start()
        self.run_for(c, 200, SLOUCH)
        self.assertEqual(len(self.break_cards()), 1)
        self.assertEqual(self.said, [pc.COPY["slouch"]])

    def test_snooze_button_holds_the_next_nudge(self):
        c = self.coach()
        c.start()
        self.run_for(c, 200, SLOUCH)
        pc.card_action("posture_snooze")
        self.run_for(c, 1500)
        self.assertEqual(len(self.break_cards()), 1)
        self.run_for(c, 800)
        self.assertEqual(len(self.break_cards()), 2)

    def test_snooze_phrase_parses_the_amount(self):
        self.assertEqual(pc.parse_snooze("snooze breaks 1 hour"), 3600)
        self.assertEqual(pc.parse_snooze("Snooze breaks for 45 minutes"), 2700)
        self.assertEqual(pc.parse_snooze("snooze breaks for an hour"), 3600)
        self.assertEqual(pc.parse_snooze("snooze breaks"), 1800)
        self.assertEqual(pc.parse_snooze("snooze breaks 99 hours"), pc.MAX_SNOOZE_S)
        c = self.coach()
        c.start()
        r = pc.run(self.ctx, "snooze breaks 1 hour")
        self.assertIn("60 min", r.text)
        self.run_for(c, 3000, SLOUCH)
        self.assertEqual(self.break_cards(), [])
        self.run_for(c, 700)
        self.assertEqual(len(self.break_cards()), 1)

    def test_snooze_when_not_running_says_so(self):
        self.assertIn("off", pc.run(self.ctx, "snooze breaks 1 hour").text)

    def test_done_counts_a_break_and_starts_over(self):
        c = self.coach()
        c.start()
        self.run_for(c, 200, SLOUCH)
        pc.card_action("posture_done")
        self.assertIn("1 nudge shown, 1 break taken", c.status_text())
        self.run_for(c, 100)
        self.assertEqual(len(self.break_cards()), 1)

    def test_calibration_learns_the_users_own_baseline(self):
        c = self.coach()
        self.obs = pm.Observation(present=True, tilt=11.0, forward=0.3, face=0.28, turn=0.0, ear=0.3)
        self.assertTrue(c.calibrate())
        self.assertEqual(self.broker.active_leases(), [])
        self.assertAlmostEqual(pc._mem.baseline.tilt, 11.0)
        c.start()
        self.run_for(c, 400, pm.Observation(present=True, tilt=14.0, forward=0.3, face=0.28, turn=0.0, ear=0.3))
        self.assertEqual(self.break_cards(), [])                       # 14 degrees is fine for this user (limit 17)
        self.run_for(c, 400, pm.Observation(present=True, tilt=19.0, forward=0.3, face=0.28, turn=0.0, ear=0.3))
        self.assertEqual(len(self.break_cards()), 1)
        self.assertIn("calibrated", c.status_text())

    def test_calibration_keeps_numbers_not_pictures(self):
        c = self.coach()
        self.assertTrue(c.calibrate())
        self.assertEqual(set(vars(pc._mem.baseline)), {"tilt", "forward", "face"})
        self.assertNotIn("frame", " ".join(vars(c)))

    def test_calibration_fails_politely_when_nobody_is_in_view(self):
        c = self.coach()
        self.obs = GONE
        self.assertFalse(c.calibrate())
        self.assertIsNone(pc._mem.baseline)
        self.assertEqual(self.broker.active_leases(), [])

    def test_kill_switch_ends_it_and_the_lease_count_is_zero(self):
        c = self.coach()
        c.start()
        self.run_for(c, 20)
        kill.trip("test")
        self.assertEqual(self.broker.active_leases(), [])
        self.assertFalse(c.step_once())
        self.assertFalse(c.running)
        self.assertEqual(self.cards[-1]["type"], "info")
        self.assertIn("switched off", self.said[-1])
        self.assertEqual(self.broker.stats()["leases_opened"], 1)
        with self.assertRaisesRegex(CameraError, "killed"):
            self.coach().start()

    def test_turning_the_feature_off_in_settings_ends_it(self):
        c = self.coach()
        c.start()
        consent.revoke(pc.FEATURE_ID)
        self.assertEqual(self.broker.active_leases(), [])
        self.assertFalse(c.step_once())
        self.assertIn("turned off in Settings", self.said[-1])

    def test_never_stops_by_itself(self):
        # the user: "nothing stops if it's on until I turn it off myself" (2026-12-21)
        c = self.coach()
        c.start()
        self.assertTrue(self.run_for(c, 7000))
        self.assertTrue(self.run_for(c, 4000))
        self.assertTrue(c.running)

    def test_daily_counters_are_cleared_at_midnight(self):
        c = self.coach()
        c.start()
        self.run_for(c, 200, SLOUCH)
        pc.card_action("posture_done")
        self.assertIn("1 nudge shown, 1 break taken", c.status_text())
        self.day = "2026-12-20"
        self.assertIn("0 nudges shown, 0 breaks taken", c.status_text())

    def test_missing_mediapipe_stops_with_an_install_hint_and_no_install(self):
        c = pc.Coach(self.ctx, analyze=mock.Mock(side_effect=CameraError("mediapipe is not installed: pip install mediapipe")),
                     clock=self.clock, today=lambda: self.day, sleep=self.sleep, threaded=False)
        c.start()
        self.sleep(2.0)
        self.assertFalse(c.step_once())
        self.assertIn("pip install mediapipe", self.said[-1])
        self.assertIn("Tell me if you want me to install", self.said[-1])
        self.assertEqual(self.broker.active_leases(), [])

    def test_repeated_analysis_failures_stop_it(self):
        c = pc.Coach(self.ctx, analyze=mock.Mock(side_effect=ValueError("x")), clock=self.clock, today=lambda: self.day,
                     sleep=self.sleep, threaded=False)
        c.start()
        self.assertFalse(self.run_for(c, 20))
        self.assertEqual(self.broker.active_leases(), [])

    def test_status_text_is_plain(self):
        c = self.coach()
        c.start()
        self.run_for(c, 310, GOOD)
        t = c.status_text()
        self.assertIn("5 min in", t)
        self.assertIn("Using standard limits", t)


class Phrases(CoachCase):
    def setUp(self):
        super().setUp()
        saved = dict(feat.registry)
        self.addCleanup(lambda: (feat.registry.clear(), feat.registry.update(saved)))
        feat.registry.clear()
        feat.register_feature(pc.SPEC)
        saved_env = dict(router._env)
        router._env.update(emit=lambda ev, d: None, confirm=None, broker=self.broker, vision=FakeVision())
        self.addCleanup(router._env.update, saved_env)
        real = pc.Coach
        p = mock.patch.object(pc, "Coach", lambda ctx: real(ctx, analyze=lambda img: self.obs, clock=self.clock,
                                                           today=lambda: self.day, sleep=self.sleep, threaded=False))
        p.start()
        self.addCleanup(p.stop)

    def go(self, text):
        return router.route(text, sync=True)

    def test_every_phrase_routes_to_the_feature(self):
        for p in ("start posture coach", "watch my posture", "stop posture coach", "posture status", "snooze breaks 1 hour",
                  "calibrate posture", "save my break stats", "turn on voice nudges", "Hey Nimbus, start posture coach."):
            with self.subTest(p=p):
                self.assertEqual(feat.match_phrase(p)[0].id, pc.FEATURE_ID)
        for p in ("posture", "start posture", "what is good posture", "snooze my alarm", "stop the music"):
            with self.subTest(p=p):
                self.assertIsNone(feat.match_phrase(p))

    def test_start_status_stop_by_phrase(self):
        self.assertTrue(self.go("start posture coach"))
        self.assertTrue(pc._current["coach"].running)
        self.assertEqual(len(self.broker.active_leases()), 1)
        self.go("start posture coach")
        self.assertEqual(len(self.broker.active_leases()), 1)       # a second start does not take a second lease
        self.go("posture status")
        self.go("stop posture coach")
        self.assertFalse(pc._current["coach"].running)
        self.assertEqual(self.broker.active_leases(), [])

    def test_watch_my_posture_starts_it(self):
        self.go("watch my posture")
        self.assertTrue(pc._current["coach"].running)

    def test_without_consent_the_camera_stays_shut(self):
        consent.revoke(pc.FEATURE_ID)
        self.assertTrue(self.go("start posture coach"))
        self.assertIsNone(pc._current["coach"])
        self.assertEqual(self.factory_calls, 0)

    def test_calibrate_by_phrase(self):
        self.obs = pm.Observation(present=True, tilt=5.0, forward=0.2, face=0.25, turn=0)
        self.go("calibrate posture")
        self.assertIsNotNone(pc._mem.baseline)
        self.assertEqual(self.broker.active_leases(), [])


# --------------------------------------------------------------------------- privacy
class Privacy(CoachCase):
    def test_no_emotion_or_mood_anywhere_in_the_modules(self):
        for mod in (pc, pm):
            src = open(mod.__file__, encoding="utf-8").read().lower()
            for word in ("emotion", "mood", "sentiment", "expression", "feeling"):
                with self.subTest(mod=mod.__name__, word=word):
                    self.assertNotIn(word, src)
        self.assertFalse([m for m in sys.modules if "emotion" in m.lower()])
        self.assertFalse([n for n in dir(pc) + dir(pm) if "emotion" in n.lower()])

    def test_no_logging_and_no_cloud_in_the_module(self):
        src = open(pc.__file__, encoding="utf-8").read()
        self.assertNotRegex(src, r"\blogging\b|log_error|\.mark_cloud|\.ask\(")
        self.assertFalse(pc.SPEC.cloud_capable)
        self.assertFalse(pc.SPEC.needs_vision)

    def test_a_one_hour_session_writes_nothing_to_disk(self):
        writes = []
        real_open = builtins.open

        def spy_open(file, mode="r", *a, **k):
            if any(ch in str(mode) for ch in "wax+"):
                writes.append(("open", str(file), mode))
            return real_open(file, mode, *a, **k)

        def spy(name):
            return lambda *a, **k: writes.append((name, a)) or None

        before = sorted(os.listdir(self.tmp))
        c = self.coach()
        with mock.patch.object(builtins, "open", spy_open), mock.patch.object(os, "replace", spy("replace")), \
                mock.patch.object(os, "rename", spy("rename")), mock.patch.object(os, "makedirs", spy("makedirs")), \
                mock.patch.object(io, "open", spy_open):
            c.start()
            for obs, secs in ((GOOD, 600), (SLOUCH, 900), (GOOD, 300), (CLOSE, 900), (AWAY, 300), (GOOD, 600)):
                self.run_for(c, secs, obs)
            pc.card_action("posture_snooze")
            pc.card_action("posture_done")
            c.status_text()
            c.stop()
        # the one allowed write: the time of the last nudge (so the 30-minute gap survives a restart), nothing about the person
        gap = os.path.basename(pc._gap_path())
        writes = [w for w in writes if not (gap in str(w[1]) or (w[0] == "replace" and any(gap in str(x) for x in w[1])))]
        self.assertEqual(writes, [])
        self.assertEqual([f for f in sorted(os.listdir(self.tmp)) if f != gap], before)
        if os.path.exists(pc._gap_path()):
            with open(pc._gap_path()) as f:
                self.assertEqual(set(json.load(f)), {"at"})
        self.assertFalse(os.path.exists(pc.stats_path()))
        self.assertGreaterEqual(len(self.break_cards()), 1)
        self.assertLessEqual(len(self.break_cards()), 2)
        self.assertEqual(self.broker.active_leases(), [])

    def test_always_bad_for_an_hour_gives_exactly_two_nudges(self):
        c = self.coach()
        c.start()
        self.run_for(c, 3600, SLOUCH)
        self.assertEqual(len(self.break_cards()), 2)

    def test_save_my_break_stats_is_the_only_thing_that_writes(self):
        c = self.coach()
        c.start()
        self.run_for(c, 200, SLOUCH)
        pc.card_action("posture_done")
        self.assertFalse(os.path.exists(pc.stats_path()))
        r = pc.run(self.ctx, "save my break stats")
        self.assertIn("1 nudges shown, 1 breaks taken", r.text)
        import json
        with open(pc.stats_path(), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"2026-12-19": {"nudges_shown": 1, "breaks_taken": 1}})
        self.assertEqual(os.listdir(os.path.dirname(pc.stats_path())), ["breaks.json"])

    def test_frames_are_not_kept_by_the_coach(self):
        c = self.coach()
        c.start()
        self.run_for(c, 20)
        for v in vars(c).values():
            self.assertFalse(hasattr(v, "shape"), v)
        self.assertFalse(any(re.search(r"frame|image|pixel", k) for k in vars(c) if k != "_last_seq"))
        c.stop()

    def test_the_break_card_names_nobody_and_infers_nothing(self):
        self.assertEqual(set(pc.COPY), {"slouch", "close", "eyes"})
        for text in pc.COPY.values():
            self.assertIn("stretch might help", text)


if __name__ == "__main__":
    unittest.main()


class GapSurvivesRestart(unittest.TestCase):
    """Live 2026-12-21: each daemon restart started a fresh engine, so the 30-minute gap did not hold."""

    def test_a_recent_nudge_before_a_restart_still_counts(self):
        import tempfile
        from unittest import mock
        from camera.features import posture_coach as pc
        with tempfile.TemporaryDirectory() as d, mock.patch.object(pc.paths, "config_dir", return_value=d):
            pc._save_last_nudge_wall(time.time() - 600)          # nudged 10 minutes ago, then Nimbus restarted
            last = pc._load_last_nudge_wall()
            eng = pc.Engine(1000.0)
            eng.last_nudge = 1000.0 - (time.time() - last)
            self.assertLess(1000.0 - eng.last_nudge, pc.MIN_GAP_S)  # the engine still waits out the 30 minutes
