"""Air draw: mapping, smoothing, gestures and timing (all on a fake clock), the draw payload against a recorded nimbusd
fixture, and the camera lease coming back to zero. No camera is opened and no model is loaded."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import json
import os
import sys
import types
import unittest
from unittest import mock

from camera import airdraw_map as M
from camera import consent, kill
from camera import features as feat
from camera.errors import CameraError
from camera.fakes import FakeCapture, FakeClock
from camera.features import air_draw as AD
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))  # noqa: E702  (camera_testkit sits beside this file)
from camera_testkit import CamCase

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "nimbusd_draw_payloads.json")
W, H = 1920.0, 1080.0
DT = 1 / 15


def load_fixture():
    with open(FIXTURE) as f:
        return json.load(f)["payloads"]


def hand(idx=(0.5, 0.4), pinch=None, fingers=("out", "curled", "curled", "curled")):
    """21 landmarks for a hand. Wrist (0.5, 0.85), middle knuckle (0.5, 0.65): palm size 0.2. `pinch` is the thumb-to-index
    ratio in palm sizes. fingers say index, middle, ring, pinky: 'out' or 'curled'."""
    wr = (0.5, 0.85)
    lm = [wr] * 21
    lm[9] = (0.5, 0.65)
    if fingers[0] == "out":
        lm[8] = idx
        lm[6] = (wr[0] + 0.55 * (idx[0] - wr[0]), wr[1] + 0.55 * (idx[1] - wr[1]))
    else:
        lm[6], lm[8] = (0.44, 0.58), (0.44, 0.70)
    for k, (pip, tip, x) in enumerate(((10, 12, 0.5), (14, 16, 0.56), (18, 20, 0.62)), 1):
        if fingers[k] == "out":
            lm[pip], lm[tip] = (x, 0.55), (x, 0.35)
        else:
            lm[pip], lm[tip] = (x, 0.58), (x, 0.70)
    t = lm[8]
    lm[4] = (t[0] + (pinch if pinch is not None else 1.2) * 0.2, t[1])
    return lm


PINCHING = dict(pinch=0.15)
PALM = dict(fingers=("out", "out", "out", "out"))
FIST = dict(fingers=("curled",) * 4, pinch=1.0)


class FakeTracker:
    def __init__(self):
        self.closed = False
        self.seen = 0

    def track(self, img):
        self.seen += 1
        return None

    def close(self):
        self.closed = True


class Ctx:
    def __init__(self, broker=None):
        self.broker = broker
        self.said, self.cards, self.statuses = [], [], []
        self.say = self.said.append
        self.card = self.cards.append
        self.status = self.statuses.append
        self.settings = lambda key, default=None: default


class Mapping(unittest.TestCase):
    def test_mirror_and_default_box(self):
        box = M.CalibBox()
        self.assertEqual(M.mirror_x(0.25), 0.75)
        x, y = M.map_point(0.5, 0.5, box, W, H)
        self.assertAlmostEqual(x, (W - 1) / 2)
        self.assertAlmostEqual(y, (H - 1) / 2)
        # my right hand moves right on the screen: the camera sees it on its left (x smaller)
        self.assertGreater(M.map_point(0.4, 0.5, box, W, H)[0], M.map_point(0.6, 0.5, box, W, H)[0])
        self.assertAlmostEqual(M.map_point(0.8, 0.2, box, W, H)[0], 0.0)           # mirrored 0.2 = left edge of the box
        self.assertAlmostEqual(M.map_point(0.2, 0.8, box, W, H)[0], W - 1)         # mirrored 0.8 = right edge
        self.assertAlmostEqual(M.map_point(0.5, 0.8, box, W, H)[1], H - 1)

    def test_calibration_box_scales(self):
        box = M.CalibBox(0.1, 0.1, 0.5, 0.9)
        x, y = M.map_point(0.7, 0.5, box, 1000, 500)   # mirrored 0.3: halfway across 0.1..0.5
        self.assertAlmostEqual(x, 999 / 2)
        self.assertAlmostEqual(y, 499 / 2)
        self.assertEqual(M.CalibBox.from_setting([0.1, 0.1, 0.5, 0.9]), box)
        self.assertEqual(M.CalibBox.from_setting("junk"), M.CalibBox())
        self.assertEqual(M.CalibBox.from_setting([0.9, 0.1, 0.1, 0.9]), M.CalibBox())   # inverted box: default
        with self.assertRaises(ValueError):
            M.CalibBox(0.5, 0.5, 0.5, 0.9)
        c = M.CalibBox.from_points([(0.3, 0.3), (0.7, 0.6)], margin=0.05)
        self.assertEqual((c.x0, c.y0, c.x1, c.y1), (0.25, 0.25, 0.75, 0.65))

    def test_clamped_to_the_screen(self):
        box = M.CalibBox()
        for nx, ny in ((-3, 0.5), (4, 0.5), (0.5, -2), (0.5, 9), (-1, -1), (2, 2)):
            x, y = M.map_point(nx, ny, box, W, H)
            self.assertTrue(0 <= x <= W - 1 and 0 <= y <= H - 1, (nx, ny, x, y))
        self.assertEqual(M.map_point(0.5, 0.5, box, W, H, mirror=False)[0], M.map_point(0.5, 0.5, box, W, H)[0])
        self.assertEqual(M.map_point(0.0, 0.5, box, W, H, mirror=False)[0], 0.0)


class Smoothing(unittest.TestCase):
    def test_step_response(self):
        f = M.OneEuro()
        t = 0.0
        for _ in range(10):
            f(0.0, t)
            t += DT
        out = []
        for _ in range(30):
            out.append(f(1.0, t))
            t += DT
        self.assertLess(out[0], 0.95)                             # no jump
        self.assertGreater(out[0], 0.0)                           # but it starts moving at once
        self.assertTrue(all(b > a for a, b in zip(out, out[1:])))  # monotone, no overshoot
        self.assertLessEqual(max(out), 1.0 + 1e-9)
        self.assertGreater(out[-1], 0.97)                         # and arrives

    def test_jitter_is_damped_but_fast_moves_follow(self):
        f = M.OneEuro()
        t, outs = 0.0, []
        for i in range(60):
            outs.append(f(0.5 + (0.004 if i % 2 else -0.004), t))
            t += DT
        self.assertLess(max(outs[20:]) - min(outs[20:]), 0.004)   # raw swing is 0.008
        g = M.OneEuro()
        t = 0.0
        for i in range(30):
            y = g(i * 0.03, t)
            t += DT
        self.assertLess(abs(y - 29 * 0.03), 0.06)                 # a steady fast sweep is followed closely

    def test_2d_and_reset(self):
        s = M.Smoother2D()
        self.assertEqual(s(0.2, 0.9, 0.0), (0.2, 0.9))
        s(0.8, 0.1, 0.1)
        s.reset()
        self.assertEqual(s(0.5, 0.5, 5.0), (0.5, 0.5))


class Gestures(unittest.TestCase):
    def test_pinch_hysteresis(self):
        p = M.Pinch()
        seq = [(0.40, False), (0.30, False), (0.26, False), (0.24, True), (0.30, True), (0.349, True), (0.351, False),
               (0.30, False), (0.251, False), (0.249, True)]
        for ratio, want in seq:
            self.assertEqual(p.update(ratio), want, ratio)

    def test_pinch_ratio_ignores_distance_from_camera(self):
        near = hand(pinch=0.2)
        far = [(0.5 + (x - 0.5) * 0.5, 0.5 + (y - 0.5) * 0.5) for x, y in near]
        self.assertAlmostEqual(M.pinch_ratio(near), M.pinch_ratio(far), places=6)
        self.assertAlmostEqual(M.pinch_ratio(near), 0.2, places=6)

    def test_classify_hand_shapes(self):
        self.assertTrue(M.is_open_palm(hand(**PALM)))
        self.assertFalse(M.is_fist(hand(**PALM)))
        self.assertTrue(M.is_fist(hand(**FIST)))
        self.assertFalse(M.is_open_palm(hand(**FIST)))
        point = hand()
        self.assertFalse(M.is_fist(point) or M.is_open_palm(point))
        self.assertFalse(M.is_open_palm(hand(pinch=0.1, fingers=("out",) * 4)))   # a pinch with fingers out is not a palm

    def test_hold_fires_once_after_a_second_and_needs_release(self):
        h, c = M.Hold(), FakeClock(0)
        fired = []
        for _ in range(45):
            fired.append(h.update(True, c()))
            c.advance(DT)
        self.assertEqual(fired.index(True), 15)       # 15 frames at 15 fps = 1.0 s
        self.assertEqual(sum(fired), 1)
        h.update(False, c())
        self.assertFalse(h.update(True, c()))          # starts over after a release
        self.assertAlmostEqual(h.progress(c() + 0.5), 0.5)

    def test_strokes_split_on_pen_up_and_skip_tiny_moves(self):
        s = M.Strokes()
        self.assertEqual(s.update(True, (10, 10)), "start")
        self.assertIsNone(s.update(True, (11, 11)))
        self.assertEqual(s.update(True, (30, 10)), "point")
        self.assertEqual(s.update(False, (30, 10)), "end")
        self.assertIsNone(s.update(False, (40, 40)))
        self.assertEqual(s.update(True, (60, 60)), "start")
        self.assertEqual(s.update(False, (60, 60)), "end")
        self.assertEqual(s.done, [[[10.0, 10.0], [30.0, 10.0]], [[60.0, 60.0]]])

    def test_phrases(self):
        for t in ("air draw", "Air-draw", "draw in the air", "let me draw", "Hey Nimbus, air draw", "start air draw"):
            self.assertEqual(M.classify(t)[0], "start", t)
        self.assertEqual(M.classify("let me draw a cat")[0], None)       # an ordinary drawing request is not ours
        self.assertEqual(M.classify("stop drawing")[0], "stop")
        self.assertEqual(M.classify("clear drawing")[0], "clear")
        self.assertEqual(M.classify("keep it"), ("keep", None))
        self.assertEqual(M.classify("blue pen"), ("pen", "#83e4fa"))
        self.assertEqual(M.classify("green pen"), ("pen", "#9debd0"))
        self.assertEqual(M.classify("red pen"), ("pen", "#ff4d4d"))
        self.assertEqual(M.classify("open spotify"), (None, None))


class Session(CamCase):
    def setUp(self):
        super().setUp()
        self.out = []
        self.emit = lambda ev, d: self.out.append((ev, d))
        self.ov = AD.Overlay(self.emit, clock=self.clock)
        self.ctx = Ctx()
        self.tr = FakeTracker()
        self.s = AD.AirDrawSession(self.ctx, self.tr, self.ov, clock=self.clock, screen=(W, H), emit=self.emit)

    def feed(self, lm, n=1):
        for _ in range(n):
            self.s.process(lm, self.clock())
            self.s.tick(self.clock())
            self.clock.advance(DT)

    def draws(self):
        return [d for ev, d in self.out if ev == "draw"]

    def clears(self):
        return [d for d in self.draws() if d.get("clear")]

    def paths(self):
        return [d for d in self.draws() if d.get("shape") == "path"]

    def test_pinch_draws_one_stroke_and_open_ends_it(self):
        self.feed(hand((0.4, 0.4)), 3)
        self.assertEqual(self.paths(), [])                               # hovering draws nothing
        for i in range(8):
            self.feed(hand((0.4 + 0.02 * i, 0.4), **PINCHING))
        self.feed(hand((0.55, 0.4)), 2)                                   # open: pen up
        ids = {d["id"] for d in self.paths()}
        self.assertEqual(len(ids), 1)
        last = self.paths()[-1]
        self.assertGreaterEqual(len(last["points"]), 3)
        xs = [p[0] for p in last["points"]]
        self.assertEqual(xs, sorted(xs, reverse=True))   # the camera sees the fingertip move right; mirrored it moves left
        self.assertEqual(last["color"], "#ff4d4d")
        self.assertEqual(len(self.ov.strokes.done), 1)

    def test_pen_up_break_makes_two_strokes_with_two_ids(self):
        for _ in range(5):
            self.feed(hand((0.45, 0.4), **PINCHING))
            self.feed(hand((0.50, 0.45), **PINCHING))
        self.feed(hand((0.5, 0.5)), 2)
        for i in range(5):
            self.feed(hand((0.6, 0.5 + 0.02 * i), **PINCHING))
        self.feed(hand((0.6, 0.6)), 2)
        self.assertEqual(len(self.ov.strokes.done), 2)
        self.assertEqual(len({d["id"] for d in self.paths()}), 2)

    def test_hand_lost_ends_the_stroke_and_hides_the_pointer(self):
        for i in range(5):
            self.feed(hand((0.4 + 0.03 * i, 0.4), **PINCHING))
        self.assertIsNotNone(self.ov.strokes.cur)
        for _ in range(8):
            self.s.process(None, self.clock())
            self.s.tick(self.clock())
            self.clock.advance(DT)
        self.assertIsNone(self.ov.strokes.cur)
        self.assertEqual(len(self.ov.strokes.done), 1)
        self.assertIn(("airpointer", {"on": False}), self.out)

    def test_palm_hold_clears_after_one_second(self):
        for i in range(6):
            self.feed(hand((0.4 + 0.03 * i, 0.4), **PINCHING))
        self.feed(hand(), 2)
        self.assertEqual(self.clears(), [])
        t0 = self.clock()
        n = 0
        while not self.clears() and n < 40:
            self.feed(hand(**PALM))
            n += 1
        self.assertEqual(self.clears(), [{"clear": True}])
        self.assertAlmostEqual(self.clock() - DT - t0, 1.0, delta=DT * 1.01)
        self.feed(hand(**PALM), 20)                                       # holding on does not clear again
        self.assertEqual(len(self.clears()), 1)
        self.assertEqual(self.ov.strokes.done, [])
        self.assertFalse(self.s.stopped.is_set())

    def test_palm_that_flickers_does_not_clear(self):
        for _ in range(4):
            self.feed(hand(**PALM), 10)
            self.feed(hand(), 1)
        self.assertEqual(self.clears(), [])

    def test_fist_hold_exits_after_one_second(self):
        t0 = self.clock()
        n = 0
        while not self.s.stopped.is_set() and n < 40:
            self.feed(hand(**FIST))
            n += 1
        self.assertTrue(self.s.stopped.is_set())
        self.assertEqual(self.s.reason, "fist")
        self.assertAlmostEqual(self.clock() - DT - t0, 1.0, delta=DT * 1.01)

    def test_short_fist_does_not_exit(self):
        self.feed(hand(**FIST), 10)
        self.feed(hand())
        self.feed(hand(**FIST), 10)
        self.assertFalse(self.s.stopped.is_set())

    def test_fist_never_draws_even_though_thumb_is_near_the_index(self):
        self.feed(hand(**dict(FIST, pinch=0.1)), 10)
        self.assertEqual(self.paths(), [])

    def test_idle_exit_after_five_minutes(self):
        self.feed(hand(), 3)
        self.clock.advance(299)
        self.s.tick(self.clock())
        self.assertFalse(self.s.stopped.is_set())
        self.clock.advance(2)
        self.s.tick(self.clock())
        self.assertTrue(self.s.stopped.is_set())
        self.assertEqual(self.s.reason, "idle")

    def test_drawing_keeps_the_session_awake(self):
        for k in range(8):
            self.clock.advance(60)
            self.feed(hand((0.4, 0.4 + 0.01 * k), **PINCHING))
            self.feed(hand())
        self.assertFalse(self.s.stopped.is_set())

    def test_pen_colours(self):
        self.s.command("pen", "#83e4fa")
        for i in range(5):
            self.feed(hand((0.4 + 0.03 * i, 0.4), **PINCHING))
        self.feed(hand(), 2)
        self.assertEqual({d["color"] for d in self.paths()}, {"#83e4fa"})
        self.s.command("pen", "#9debd0")
        for i in range(5):
            self.feed(hand((0.4 + 0.03 * i, 0.5), **PINCHING))
        self.feed(hand(), 2)
        self.assertEqual(self.paths()[-1]["color"], "#9debd0")

    def test_pointer_events_are_throttled_and_carry_pen_state(self):
        self.feed(hand((0.5, 0.5)), 15)
        ptr = [d for ev, d in self.out if ev == "airpointer"]
        self.assertTrue(0 < len(ptr) <= 11, len(ptr))
        self.assertTrue(all(p["on"] and not p["down"] for p in ptr))
        self.feed(hand((0.5, 0.5), **PINCHING), 3)
        self.assertTrue([d for ev, d in self.out if ev == "airpointer"][-1]["down"])

    def test_commands(self):
        self.assertEqual(self.s.command("keep"), "There is nothing drawn yet.")
        for i in range(5):
            self.feed(hand((0.4 + 0.03 * i, 0.4), **PINCHING))
        self.feed(hand(), 2)
        self.assertEqual(self.s.command("keep"), "Keeping the drawing.")
        self.assertTrue(self.ov.kept)
        self.assertEqual(self.s.command("clear"), "Cleared.")
        self.assertEqual(self.clears(), [{"clear": True}])
        self.assertFalse(self.ov.kept)
        self.assertEqual(self.s.command("stop"), "Air draw is off.")
        self.assertTrue(self.s.stopped.is_set())


class Fade(CamCase):
    def setUp(self):
        super().setUp()
        self.out = []
        self.ov = AD.Overlay(lambda ev, d: self.out.append((ev, d)), clock=self.clock)

    def drawn(self):
        self.ov.strokes.update(True, (10, 10))
        self.ov.touch(self.clock(), new_stroke=True)
        self.ov.strokes.update(False, (10, 10))
        self.ov.touch(self.clock())

    def test_strokes_fade_twenty_seconds_after_the_last_one(self):
        self.drawn()
        self.clock.advance(19.9)
        self.assertFalse(self.ov.expire(self.clock()))
        self.drawn()                                # a new stroke restarts the wait
        self.clock.advance(19.9)
        self.assertFalse(self.ov.expire(self.clock()))
        self.clock.advance(0.2)
        self.assertTrue(self.ov.expire(self.clock()))
        self.assertEqual(self.out, [("draw", {"clear": True})])
        self.assertFalse(self.ov.expire(self.clock()))   # nothing left to clear

    def test_keep_it_stops_the_fade_and_clear_still_works(self):
        self.drawn()
        self.assertTrue(self.ov.keep())
        self.clock.advance(3600)
        self.assertFalse(self.ov.expire(self.clock()))
        self.assertTrue(self.ov.live())                  # still voice-clearable after the session ends
        self.ov.clear()
        self.assertEqual(self.out, [("draw", {"clear": True})])
        self.assertFalse(self.ov.live())

    def test_nothing_drawn_nothing_emitted(self):
        self.ov.clear()
        self.assertFalse(self.ov.keep())
        self.assertEqual(self.out, [])

    def test_does_not_fade_while_the_pen_is_down(self):
        self.ov.strokes.update(True, (10, 10))
        self.ov.touch(self.clock(), new_stroke=True)
        self.clock.advance(60)
        self.assertFalse(self.ov.expire(self.clock()))

    def test_timer_is_armed_on_a_stroke(self):
        armed = []
        cancelled = []

        class T:
            def cancel(self):
                cancelled.append(1)
        ov = AD.Overlay(lambda *a: None, clock=self.clock, schedule=lambda d, fn: armed.append(d) or T())
        ov.touch(0.0, new_stroke=True)
        ov.touch(1.0)
        self.assertEqual(len(armed), 2)
        self.assertEqual(len(cancelled), 1)
        self.assertAlmostEqual(armed[0], 20.05)
        ov.keep()
        self.assertEqual(len(cancelled), 2)


class Payload(CamCase):
    def test_stroke_payload_matches_the_nimbusd_draw_shape(self):
        rec = load_fixture()
        base = {"shape", "color", "width", "seconds", "id"}
        for name in ("circle", "line", "arrow"):
            self.assertTrue(base <= set(rec[name]), name)    # what the recording says every draw payload carries
        mine = M.stroke_payload("air1", [(1, 2), (3.5, 4)])
        self.assertEqual(set(mine) - {"points"}, base)
        for k in base:                                       # same value types as the real ones
            self.assertIs(type(mine[k]), type(rec["circle"][k]), k)
        self.assertEqual(mine["shape"], "path")
        self.assertEqual(mine["color"], rec["circle"]["color"])   # the default pen is nimbusd's default red
        self.assertEqual(mine["seconds"], 0.0)                 # until cleared: the overlay does the fading
        self.assertEqual(mine["points"], [[1.0, 2.0], [3.5, 4.0]])
        json.dumps(mine)
        self.assertEqual(M.stroke_payload("a", [(5, 5)])["points"], [[5.0, 5.0], [5.0, 5.0]])   # a tap is a dot

    def test_emitted_events_are_exactly_those_payloads(self):
        out = []
        ov = AD.Overlay(lambda ev, d: out.append((ev, d)), clock=self.clock)
        s = AD.AirDrawSession(Ctx(), FakeTracker(), ov, clock=self.clock, screen=(W, H), emit=lambda ev, d: out.append((ev, d)))
        for i in range(6):
            s.process(hand((0.4 + 0.03 * i, 0.4), **PINCHING), self.clock())
            self.clock.advance(DT)
        s.process(hand((0.7, 0.4)), self.clock())
        rec = load_fixture()
        draws = [d for ev, d in out if ev == "draw"]
        self.assertTrue(draws)
        for d in draws:
            self.assertEqual(set(d), {"shape", "color", "width", "seconds", "id", "points"})
            for x, y in d["points"]:
                self.assertTrue(0 <= x <= W - 1 and 0 <= y <= H - 1)
        ov.clear()
        self.assertEqual(out[-1], ("draw", rec["clear"]))     # the clear event is nimbusd's own {'clear': True}


class Lifecycle(CamCase):
    def make(self):
        consent.grant(AD.FEATURE_ID)
        broker = self.make_broker()
        ctx = Ctx(broker)
        out = []
        ov = AD.Overlay(lambda ev, d: out.append((ev, d)), clock=self.clock)
        s = AD.AirDrawSession(ctx, FakeTracker(), ov, clock=self.clock, screen=(W, H), emit=lambda ev, d: out.append((ev, d)))
        return broker, ctx, s, out

    def test_lease_count_returns_to_zero_on_exit(self):
        broker, ctx, s, out = self.make()
        self.assertEqual(broker.active_leases(), [])
        s.begin()
        leases = broker.active_leases()
        self.assertEqual([l["feature_id"] for l in leases], [AD.FEATURE_ID])
        self.assertEqual(leases[0]["cloud"], False)
        self.assertEqual(leases[0]["fps"], 15)
        self.pump(broker, 0.5)
        s.step()
        self.assertGreater(s.tracker.seen, 0)
        self.assertEqual(self.camera_events()[-1]["active"], True)
        s.end("stopped")
        self.assertEqual(broker.active_leases(), [])
        self.assertTrue(s.tracker.closed)
        self.assertIn(("card", {"type": "airdraw", "id": "airdraw", "state": "removed"}), out)
        s.end("stopped")                                  # ending twice is harmless
        self.assertEqual(broker.active_leases(), [])
        self.pump(broker, 2.0)
        self.assertFalse(broker.is_active())              # the device closes after the grace period

    def test_pill_and_caption(self):
        broker, ctx, s, out = self.make()
        s.begin()
        pill = [d for ev, d in out if ev == "card"][0]
        self.assertEqual((pill["type"], pill["label"], pill["caption"]), ("airdraw", "Air draw", "Pinch to draw, palm to clear"))
        self.assertTrue(pill["quiet"])
        self.assertEqual(ctx.statuses, ["Pinch to draw, palm to clear"])
        s.end()

    def test_no_frame_is_kept(self):
        broker, ctx, s, out = self.make()
        s.begin()
        self.pump(broker, 0.5)
        s.step()
        import numpy
        holds = [k for k, v in vars(s).items() if isinstance(v, numpy.ndarray) or type(v).__name__ == "Frame"]
        self.assertEqual(holds, [])
        s.end()

    def test_each_frame_is_read_once(self):
        broker, ctx, s, out = self.make()
        s.begin()
        self.pump(broker, 0.5)
        self.assertTrue(s.step())
        self.assertFalse(s.step())                         # same frame again: not tracked twice
        s.end()

    def test_kill_ends_the_session_and_releases_the_camera(self):
        broker, ctx, s, out = self.make()
        s.begin()
        kill.trip("test")
        self.assertEqual(broker.active_leases(), [])
        with self.assertRaises(CameraError):
            s.step()
        s.end("killed")
        self.assertEqual(broker.active_leases(), [])

    def test_run_exits_on_kill_and_idle(self):
        broker, ctx, s, out = self.make()
        kill.trip("test")
        self.assertEqual(s.run(), "killed")        # the lease is refused: nothing opens
        self.assertEqual(broker.active_leases(), [])
        kill.clear(confirmed=True)
        broker, ctx, s2, out = self.make()
        s2.idle_s = 0.0
        self.assertEqual(s2.run(), "idle")
        self.assertEqual(broker.active_leases(), [])
        self.assertTrue(s2.tracker.closed)

    def test_no_consent_no_camera(self):
        broker = self.make_broker()
        s = AD.AirDrawSession(Ctx(broker), FakeTracker(), AD.Overlay(lambda *a: None, clock=self.clock), clock=self.clock,
                              screen=(W, H), emit=lambda *a: None)
        with self.assertRaises(CameraError):
            s.begin()
        self.assertEqual(broker.active_leases(), [])


class Feature(CamCase):
    def setUp(self):
        super().setUp()
        feat.register_feature(AD.SPEC)
        self.addCleanup(feat.unregister_feature, AD.FEATURE_ID)
        self.mgr = AD._Manager()
        self.out = []
        self.mgr.overlay = AD.Overlay(lambda ev, d: self.out.append((ev, d)), clock=self.clock)

    def test_registered_with_no_cloud_and_no_vision(self):
        self.assertIs(feat.registry[AD.FEATURE_ID], AD.SPEC)
        self.assertFalse(AD.SPEC.cloud_capable)
        self.assertFalse(AD.SPEC.needs_vision)
        self.assertEqual(AD.SPEC.default_fps, 15)

    def test_phrase_routing_only_while_live(self):
        self.assertEqual(feat.match_phrase("air draw")[0].id, AD.FEATURE_ID)
        self.assertEqual(feat.match_phrase("draw in the air")[0].id, AD.FEATURE_ID)
        self.assertEqual(feat.match_phrase("let me draw")[0].id, AD.FEATURE_ID)
        for p in ("stop drawing", "clear drawing", "blue pen", "green pen", "keep it"):
            self.assertIsNone(feat.match_phrase(p), p)             # not ours when Air draw is off: other handlers get it
        with mock.patch.object(AD._manager, "live", return_value=True), mock.patch.object(AD.SPEC, "is_live", lambda: True):
            for p in ("stop drawing", "clear drawing", "blue pen", "green pen", "keep it"):
                self.assertEqual(feat.match_phrase(p)[0].id, AD.FEATURE_ID, p)

    def test_missing_mediapipe_says_how_to_install_and_opens_nothing(self):
        broker = self.make_broker()
        consent.grant(AD.FEATURE_ID)
        ctx = Ctx(broker)
        with mock.patch.dict(sys.modules, {"mediapipe": None}):
            res = AD.run(ctx, "air draw", self.mgr)
        self.assertFalse(res.ok)
        self.assertIn("pip install mediapipe", ctx.said[0])
        self.assertEqual(broker.active_leases(), [])
        self.assertEqual(self.factory_calls, 0)

    def test_start_then_voice_commands_then_stop(self):
        broker = self.make_broker()
        consent.grant(AD.FEATURE_ID)
        ctx = Ctx(broker)
        tr = FakeTracker()
        res = {}
        with mock.patch.object(AD, "tracker_factory", lambda: tr), mock.patch.object(AD, "screen_size", lambda c=None: (W, H)):
            import threading
            t = threading.Thread(target=lambda: res.setdefault("r", AD.run(ctx, "air draw", self.mgr)))
            t.start()
            for _ in range(200):
                if self.mgr.session is not None and self.mgr.session.lease is not None:
                    break
                threading.Event().wait(0.01)
            self.assertTrue(self.mgr.live())
            self.assertEqual(AD.run(ctx, "air draw", self.mgr).text, "already on")
            AD.run(ctx, "blue pen", self.mgr)
            self.assertEqual(self.mgr.session.color, "#83e4fa")
            self.assertEqual(len(broker.active_leases()), 1)
            AD.run(ctx, "stop drawing", self.mgr)
            t.join(5)
        self.assertFalse(t.is_alive())
        self.assertTrue(res["r"].ok)
        self.assertEqual(broker.active_leases(), [])
        self.assertIsNone(self.mgr.session)
        self.assertTrue(tr.closed)
        self.assertFalse(self.mgr.live())

    def test_commands_when_not_running(self):
        ctx = Ctx(self.make_broker())
        self.assertEqual(AD.run(ctx, "stop drawing", self.mgr).text, "Air draw is not on.")
        self.assertIn("not on", AD.run(ctx, "blue pen", self.mgr).text)
        self.mgr.overlay.on_screen, self.mgr.overlay.kept = 2, True
        self.assertTrue(self.mgr.live())                       # kept strokes can still be cleared by voice
        AD.run(ctx, "clear drawing", self.mgr)
        self.assertEqual(self.out, [("draw", {"clear": True})])

    def test_discover_imports_the_feature_without_opening_anything(self):
        feat.unregister_feature(AD.FEATURE_ID)
        sys.modules.pop("camera.features.air_draw", None)
        failed = feat.discover()
        self.assertEqual([f for f in failed if f[0] == "air_draw"], [])
        self.assertIn(AD.FEATURE_ID, feat.registry)
        self.assertEqual(self.factory_calls, 0)


if __name__ == "__main__":
    unittest.main()
