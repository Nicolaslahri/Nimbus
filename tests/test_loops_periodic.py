import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import periodic
from loops.runtime import LoopError, LoopRegistry
from loops.testing import FakeClock, FakeEmit


def mk(run=None, press=None, probe=None, rng=None):
    clock = FakeClock(0.0)
    reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
    periodic.register(reg, run, press, probe, rng)
    return reg, clock


def drive(reg, loop, clock, until_t, step=0.25):
    """Advance the fake clock in small steps, ticking the loop whenever it is due."""
    while clock.t < until_t and loop.id in {l.id for l in reg.list()}:
        clock.advance(step)
        reg.step(loop)


class Timing(unittest.TestCase):
    def test_no_drift_with_slow_actions(self):
        fired = []
        clock_box = {}

        def run(act):
            fired.append(clock_box["c"].t)
            clock_box["c"].advance(0.4)         # the action itself takes time
            return True
        reg, clock = mk(run)
        clock_box["c"] = clock
        l = reg.start({"kind": "tick_action", "params": {"every": 2, "action": {"do": "x"}}})
        drive(reg, l, clock, 20.2, step=0.1)
        self.assertGreaterEqual(len(fired), 9)
        for n, t in enumerate(fired, 1):
            self.assertLess(t - 2 * n, 0.15, (n, t))   # never drifts later than one poll step
        self.reg_stop(reg)

    def reg_stop(self, reg):
        reg.stop_all()

    def test_every_floor_and_ceiling(self):
        reg, _ = mk(lambda a: True)
        l = reg.start({"kind": "tick_action", "params": {"every": 0.1, "action": {"do": "x"}}})
        self.assertEqual(l.params["every"], 1.0)
        with self.assertRaises(LoopError) as cm:
            reg.start({"kind": "tick_action", "params": {"every": 301, "action": {"do": "x"}}})
        self.assertIn("use scheduler", str(cm.exception))
        reg.stop_all()

    def test_tick_returns_time_until_deadline(self):
        reg, clock = mk(lambda a: True)
        l = reg.start({"kind": "tick_action", "params": {"every": 5, "action": {"do": "x"}}})
        clock.advance(1)
        self.assertAlmostEqual(reg.step(l), 4.0)
        reg.stop_all()

    def test_skips_missed_beats_after_sleep(self):
        fired = []
        reg, clock = mk(lambda a: fired.append(clock.t) or True)
        l = reg.start({"kind": "tick_action", "params": {"every": 2, "action": {"do": "x"}}})
        clock.advance(100)
        reg.step(l)
        self.assertEqual(len(fired), 1)                # no burst of 50
        d = reg.step(l)
        self.assertGreater(d, 0)
        self.assertLessEqual(d, 2.0)
        reg.stop_all()

    def test_jitter_does_not_accumulate(self):
        vals = iter([1.0, 0.0] * 50)
        reg, clock = mk(lambda a: True, rng=lambda: next(vals))
        l = reg.start({"kind": "tick_action", "params": {"every": 10, "jitter_pct": 10, "action": {"do": "x"}}})
        d = l.driver
        self.assertAlmostEqual(d.deadline(), 10 + 1.0)       # +10% of 10
        clock.t = d.deadline()
        reg.step(l)
        self.assertAlmostEqual(d.deadline(), 20 - 1.0)       # -10%, anchored to 2*every, not to the last fire
        reg.stop_all()


class Limits(unittest.TestCase):
    def test_count_stops_with_done(self):
        n = []
        reg, clock = mk(lambda a: n.append(1) or True)
        l = reg.start({"kind": "tick_action", "params": {"every": 1, "count": 3, "action": {"do": "x"}}})
        drive(reg, l, clock, 30)
        self.assertEqual(len(n), 3)
        self.assertEqual((l.state, l.why), ("done", "done"))

    def test_until_text_stops_before_firing(self):
        screen = {"t": "building"}
        n = []
        reg, clock = mk(lambda a: n.append(1) or True, probe=lambda: screen["t"])
        l = reg.start({"kind": "tick_action", "params": {
            "every": 1, "until": {"type": "text", "value": "Price Drop"}, "action": {"do": "x"}}})
        drive(reg, l, clock, 3.1)
        self.assertEqual(len(n), 3)
        screen["t"] = "big price drop today"
        drive(reg, l, clock, 10)
        self.assertEqual(len(n), 3)
        self.assertEqual(l.why, "condition met")

    def test_until_needs_probe_and_valid_shape(self):
        reg, _ = mk(lambda a: True)
        with self.assertRaises(LoopError):
            reg.start({"kind": "tick_action", "params": {"every": 1, "until": {"type": "text", "value": "x"}, "action": {"do": "x"}}})
        reg2, _ = mk(lambda a: True, probe=lambda: "")
        with self.assertRaises(LoopError):
            reg2.start({"kind": "tick_action", "params": {"every": 1, "until": {"type": "nope"}, "action": {"do": "x"}}})

    def test_consecutive_failures_stop_but_success_resets(self):
        results = iter([False, False, True, False, False, False])
        reg, clock = mk(lambda a: next(results))
        l = reg.start({"kind": "tick_action", "params": {"every": 1, "action": {"do": "x"}}})
        drive(reg, l, clock, 30)
        self.assertEqual(l.state, "done")
        self.assertIn("failed 3 times", l.why)
        self.assertEqual(l.driver.fires, 6)

    def test_exception_counts_as_failure(self):
        def boom(a):
            raise RuntimeError("no")
        reg, clock = mk(boom)
        l = reg.start({"kind": "tick_action", "params": {"every": 1, "max_failures": 2, "action": {"do": "x"}}})
        drive(reg, l, clock, 10)
        self.assertIn("failed 2 times", l.why)


class Native(unittest.TestCase):
    def test_click_every_presses_in_pinned_window_only(self):
        calls = []
        reg, clock = mk(press=lambda k, w: calls.append((k, w)) or True)
        with self.assertRaises(LoopError):
            reg.start({"kind": "click_every", "params": {"every": 1}})      # nothing pinned
        l = reg.start({"kind": "click_every", "window": "0x1a", "params": {"every": 1, "count": 2, "key": "next"}})
        drive(reg, l, clock, 10)
        self.assertEqual(calls, [("Next", "0x1a")] * 2)

    def test_refresh_native_default_key(self):
        calls = []
        reg, clock = mk(press=lambda k, w: calls.append(k) or True)
        l = reg.start({"kind": "refresh_native", "window": "w", "params": {"every": 2, "count": 1}})
        drive(reg, l, clock, 10)
        self.assertEqual(calls, ["F5"])

    def test_refresh_alias_does_not_override_page_driver(self):
        clock = FakeClock(0.0)
        page = lambda: None
        reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={"refresh": page})
        periodic.register(reg, None, lambda k, w: True)
        self.assertIs(reg.drivers["refresh"], page)

    def test_press_false_is_a_failure(self):
        reg, clock = mk(press=lambda k, w: False)
        l = reg.start({"kind": "click_every", "window": "w", "params": {"every": 1}})
        drive(reg, l, clock, 10)
        self.assertIn("failed", l.why)

    def test_injects_input_flags(self):
        reg, _ = mk(press=lambda k, w: True, run=lambda a: True)
        a = reg.start({"kind": "click_every", "window": "w", "params": {"every": 5}})
        b = reg.start({"kind": "tick_action", "params": {"every": 5, "action": {"do": "x"}}})
        self.assertTrue(a.driver.injects_input)
        self.assertFalse(b.driver.injects_input)
        reg.stop_all()


class Adjust(unittest.TestCase):
    def test_faster_shrinks_every_slower_grows_and_floor(self):
        reg, clock = mk(lambda a: True)
        l = reg.start({"kind": "tick_action", "params": {"every": 10, "action": {"do": "x"}}})
        reg.adjust(l, "faster")
        e1 = l.params["every"]
        self.assertLess(e1, 10)
        reg.adjust(l, "slower")
        reg.adjust(l, "slower")
        self.assertGreater(l.params["every"], 10)
        for _ in range(20):
            reg.adjust(l, "faster")
        self.assertGreaterEqual(l.params["every"], 1.0)
        reg.stop_all()

    def test_faster_never_slows_down_when_every_is_far_from_base(self):
        reg, clock = mk(lambda a: True)
        l = reg.start({"kind": "tick_action", "params": {"every": 10, "action": {"do": "x"}}})
        l.params["every"] = 1.5          # set far below base: speed ratio is past the ladder end
        reg.adjust(l, "faster")
        self.assertLessEqual(l.params["every"], 1.5)
        l.params["every"] = 200.0
        reg.adjust(l, "slower")
        self.assertGreaterEqual(l.params["every"], 200.0)
        reg.stop_all()

    def test_adjust_reanchors_without_burst(self):
        fired = []
        reg, clock = mk(lambda a: fired.append(clock.t) or True)
        l = reg.start({"kind": "tick_action", "params": {"every": 10, "action": {"do": "x"}}})
        clock.t = 10
        reg.step(l)
        clock.t = 12
        reg.adjust(l, "faster")                       # every ~7.1
        d = reg.step(l)
        self.assertEqual(len(fired), 1)
        self.assertAlmostEqual(d, 10 + l.params["every"] - 12, places=2)
        reg.stop_all()

    def test_resume_reanchors(self):
        fired = []
        reg, clock = mk(lambda a: fired.append(clock.t) or True)
        l = reg.start({"kind": "tick_action", "params": {"every": 5, "action": {"do": "x"}}})
        reg.pause(l)
        clock.advance(100)
        reg.resume(l)
        d = reg.step(l)
        self.assertEqual(fired, [])
        self.assertAlmostEqual(d, 5.0)
        reg.stop_all()


class Plan(unittest.TestCase):
    def test_action_job_becomes_tick_action(self):
        s = periodic.plan_from_scheduler_job({"name": "ping", "every": 60, "count": 5, "action": {"do": "say", "text": "hi"}, "max_s": 600})
        self.assertEqual(s["kind"], "tick_action")
        self.assertEqual(s["params"]["action"], {"do": "say", "text": "hi"})
        self.assertEqual((s["params"]["every"], s["params"]["count"], s["limits"]["max_s"], s["name"]), (60.0, 5, 600, "ping"))

    def test_loop_job_passthrough_and_window(self):
        s = periodic.plan_from_scheduler_job({"do": "loop", "kind": "click_every", "params": {"every": 10}, "window": "w1"})
        self.assertEqual((s["kind"], s["window"], s["params"]["every"]), ("click_every", "w1", 10.0))

    def test_too_long_goes_to_scheduler(self):
        with self.assertRaises(LoopError) as cm:
            periodic.plan_from_scheduler_job({"every": 3600, "action": {"do": "x"}})
        self.assertIn("use scheduler", str(cm.exception))
        with self.assertRaises(LoopError):
            periodic.plan_from_scheduler_job({"action": {"do": "x"}})        # no every
        with self.assertRaises(LoopError):
            periodic.plan_from_scheduler_job({"every": 5})                   # nothing to repeat

    def test_plan_starts_a_loop(self):
        reg, _ = mk(lambda a: True)
        l = reg.start(periodic.plan_from_scheduler_job({"every": 5, "action": {"do": "x"}, "name": "job"}))
        self.assertEqual(l.name, "job")
        reg.stop_all()


if __name__ == "__main__":
    unittest.main()
