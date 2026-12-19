import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops.runtime import LoopError, ladder_step, speed_value, Driver, SPEED_LADDER
from loops.testing import FakeDriver, fake_registry


def wait(cond, t=0.3):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


class Ladder(unittest.TestCase):
    def test_steps(self):
        self.assertEqual(ladder_step(1.0, +1), 1.4)
        self.assertEqual(ladder_step(1.0, -1), 0.7)
        self.assertEqual(ladder_step(4.0, +1), 4.0)
        self.assertEqual(ladder_step(0.25, -1), 0.25)
        self.assertEqual(ladder_step(0.6, +1), 0.7)

    def test_half(self):
        h = ladder_step(1.0, +1, half=True)
        self.assertTrue(1.0 < h < 1.4)
        self.assertAlmostEqual(h, 1.183, places=2)

    def test_speed_value(self):
        self.assertEqual(speed_value("slowly"), 0.5)
        self.assertEqual(speed_value("2x"), 2.0)
        self.assertEqual(speed_value(99), SPEED_LADDER[-1])


class Registry(unittest.TestCase):
    def test_start_stop_and_snapshot(self):
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake", "params": {"speed": 1.0}})
        self.assertEqual(l.name, "fake")
        self.assertTrue(wait(lambda: l.ticks > 2))
        snap = emit.last
        self.assertEqual(snap["ev"], "loops")
        self.assertEqual(snap["loops"][0]["kind"], "fake")
        reg.stop(None, "stopped")
        self.assertFalse(reg.active())
        self.assertIn("stop:stopped", l.driver.log)
        self.assertEqual(l.state, "done")
        self.assertEqual(emit.last["loops"], [])
        self.assertIn("stopped", emit.last["note"]["text"])

    def test_unknown_kind_dup_name_and_max(self):
        reg, *_ = fake_registry(max_loops=2)
        with self.assertRaises(LoopError):
            reg.start({"kind": "nope"})
        reg.start({"kind": "fake", "name": "a"})
        with self.assertRaises(LoopError):
            reg.start({"kind": "fake", "name": "a"})
        b = reg.start({"kind": "fake"})
        self.assertEqual(b.name, "fake")
        with self.assertRaises(LoopError):
            reg.start({"kind": "fake"})
        reg.stop_all("x")

    def test_default_names_unique(self):
        reg, *_ = fake_registry()
        a, b = reg.start({"kind": "fake"}), reg.start({"kind": "fake"})
        self.assertEqual((a.name, b.name), ("fake", "fake-2"))
        reg.stop_all("x")

    def test_start_failure_registers_nothing(self):
        reg, *_ = fake_registry(drivers={"bad": lambda: FakeDriver(fail_on="start")})
        with self.assertRaises(LoopError):
            reg.start({"kind": "bad"})
        self.assertFalse(reg.active())

    def test_select_by_name_kind_id(self):
        reg, *_ = fake_registry()
        a = reg.start({"kind": "fake", "name": "read"})
        b = reg.start({"kind": "fake", "name": "other"})
        self.assertIs(reg.find("read"), a)
        self.assertIs(reg.find(b.id), b)
        self.assertIs(reg.find(None), b)
        reg.stop("read")
        self.assertEqual([l.name for l in reg.list()], ["other"])
        reg.stop_all("x")

    def test_pause_resume_elapsed_excludes_pause(self):
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake"})
        clock.advance(10)
        reg.pause(l)
        n = l.ticks
        clock.advance(100)
        self.assertEqual(round(l.elapsed_s), 10)
        time.sleep(0.05)
        self.assertLessEqual(l.ticks - n, 1)
        reg.resume(l)
        clock.advance(5)
        self.assertEqual(round(l.elapsed_s), 15)
        self.assertEqual(l.driver.log.count("pause"), 1)
        self.assertEqual(l.driver.log.count("resume"), 1)
        reg.stop_all("x")

    def test_driver_error_stops_only_that_loop(self):
        reg, *_ = fake_registry(drivers={"bad": lambda: FakeDriver(fail_on="tick")})
        good = reg.start({"kind": "fake"})
        bad = reg.start({"kind": "bad"})
        self.assertTrue(wait(lambda: bad.state == "done"))
        self.assertTrue(bad.why.startswith("error: "))
        self.assertEqual(good.state, "running")
        reg.stop_all("x")

    def test_time_limit_and_warning(self):
        reg, clock, emit = fake_registry()
        warns = []
        reg.on_event(lambda e: warns.append(e) if e["type"] == "warn" else None)
        l = reg.start({"kind": "fake", "limits": {"max_s": 100}})
        clock.advance(91)
        reg.poll()
        self.assertEqual(len(warns), 1)
        reg.poll()
        self.assertEqual(len(warns), 1)
        clock.advance(10)
        reg.poll()
        self.assertEqual(l.state, "done")
        self.assertEqual(l.why, "time limit")

    def test_guard_stop_and_pause(self):
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake"})
        flag = {"v": None}
        reg.add_guard(lambda loop: flag["v"])
        flag["v"] = "pause:game mode"
        reg.poll()
        self.assertEqual(l.state, "paused")
        flag["v"] = None
        reg.resume(l)
        flag["v"] = "the window closed"
        reg.poll()
        self.assertEqual(l.why, "the window closed")

    def test_adjust_ladder_last_adjust_and_more_less(self):
        reg, *_ = fake_registry()
        l = reg.start({"kind": "fake", "params": {"speed": 1.0}})
        reg.adjust(None, "faster")
        self.assertEqual(l.params["speed"], 1.4)
        self.assertEqual(l.last_adjust, ("faster", None))
        reg.adjust(None, "more")
        self.assertTrue(1.4 < l.params["speed"] < 2.0)
        reg.adjust(None, "less")
        self.assertTrue(l.params["speed"] < 1.7)
        reg.adjust(None, "reverse")
        self.assertEqual(l.params["dir"], -1)
        reg.adjust(None, "set", 2.0)
        self.assertEqual(l.params["speed"], 2.0)
        reg.stop_all("x")

    def test_adjust_none_when_not_adjustable(self):
        class Fixed(FakeDriver):
            adjustable = False
        reg, *_ = fake_registry(drivers={"fixed": Fixed})
        reg.start({"kind": "fixed"})
        self.assertIsNone(reg.adjust(None, "faster"))
        reg.stop_all("x")

    def test_tick_rate_capped(self):
        reg, *_ = fake_registry(drivers={"hot": lambda: FakeDriver(delay=0)})
        l = reg.start({"kind": "hot"})
        time.sleep(0.2)
        reg.stop_all("x")
        self.assertLess(l.ticks, 0.2 * 200 + 10)

    def test_stop_idempotent(self):
        reg, *_ = fake_registry()
        l = reg.start({"kind": "fake"})
        reg.stop(l, "a")
        reg.stop(l, "b")
        self.assertEqual(sum(1 for x in l.driver.log if x.startswith("stop:")), 1)

    def test_self_driven_loop_does_not_tick(self):
        class InPage(FakeDriver):
            def tick(self, loop):
                self.log.append("tick")
                return None
        reg, *_ = fake_registry(drivers={"page": InPage})
        l = reg.start({"kind": "page"})
        time.sleep(0.1)
        self.assertEqual(l.driver.log.count("tick"), 1)
        reg.stop_all("x")

    def test_recent_adjustable_prefers_latest_adjustable(self):
        class Fixed(FakeDriver):
            adjustable = False
        reg, *_ = fake_registry(drivers={"fixed": Fixed})
        a = reg.start({"kind": "fake"})
        b = reg.start({"kind": "fake"})
        reg.start({"kind": "fixed"})
        self.assertIs(reg.recent_adjustable(), b)
        reg.stop(b, "x")
        self.assertIs(reg.recent_adjustable(), a)
        reg.stop_all("x")
        self.assertIsNone(reg.recent_adjustable())

    def test_no_thread_leak_after_stop_all(self):
        import threading
        before = threading.active_count()
        reg, *_ = fake_registry()
        for _ in range(3):
            reg.start({"kind": "fake"})
        reg.stop_all("x")
        self.assertTrue(wait(lambda: threading.active_count() <= before, 1.5))


class Responsiveness(unittest.TestCase):
    """A loop must stay stoppable whatever its driver is doing."""

    def test_stop_does_not_wait_behind_a_slow_start(self):
        import threading
        gate = threading.Event()

        class SlowStart(FakeDriver):
            def start(self, loop):
                gate.wait(2)
        reg, clock, emit = fake_registry(drivers={"slow": SlowStart})
        other = reg.start({"kind": "fake"})
        def start_slow():
            try:
                reg.start({"kind": "slow"})
            except LoopError:                  # 'stopped before it started' is the right answer here
                pass
        t = threading.Thread(target=start_slow, daemon=True)
        t.start()
        time.sleep(0.05)                       # slow start is now waiting on its "browser"
        t0 = time.time()
        reg.stop_all("stop")                   # must not queue behind the start
        self.assertLess(time.time() - t0, 0.2)
        self.assertEqual(other.state, "done")
        gate.set()
        t.join(1)

    def test_blocking_driver_stop_does_not_block_stop(self):
        import threading
        gate = threading.Event()

        class SlowStop(FakeDriver):
            def stop(self, loop, why):
                gate.wait(2)
        reg, clock, emit = fake_registry(drivers={"slow": SlowStop})
        l = reg.start({"kind": "slow"})
        t0 = time.time()
        reg.stop(l.id)
        self.assertLess(time.time() - t0, 0.4)
        self.assertEqual(l.state, "done")
        self.assertFalse(reg.active())
        gate.set()

    def test_stop_lands_within_200ms_mid_wait(self):
        reg, clock, emit = fake_registry(drivers={"lazy": lambda: FakeDriver(delay=30)})
        l = reg.start({"kind": "lazy"})
        self.assertTrue(wait(lambda: l.ticks >= 1))
        t0 = time.time()
        reg.stop(l.id)
        self.assertLess(time.time() - t0, 0.2)
        self.assertTrue(wait(lambda: not l.thread.is_alive(), 0.5))   # the thread really ended, not left sleeping

    def test_failed_start_frees_the_slot_and_name(self):
        reg, clock, emit = fake_registry(drivers={"bad": lambda: FakeDriver(fail_on="start")})
        for _ in range(3):
            with self.assertRaises(LoopError):
                reg.start({"kind": "bad", "name": "x"})
        self.assertEqual(reg.list(), [])

    def test_watchdog_restarts_after_it_exited(self):
        reg, clock, emit = fake_registry(watchdog_hz=200)
        a = reg.start({"kind": "fake"})
        reg.stop(a.id)
        self.assertTrue(wait(lambda: reg._watch is None, 1.0))
        b = reg.start({"kind": "fake", "limits": {"max_s": 5}})
        clock.advance(10)                      # only the watchdog can notice this: the loop sleeps between ticks
        self.assertTrue(wait(lambda: b.state == "done", 1.0))
        self.assertEqual(b.why, "time limit")

    def test_bad_limits_and_delays_are_clamped(self):
        reg, clock, emit = fake_registry(drivers={"inf": lambda: FakeDriver(delay=float("inf"))})
        for bad in (None, -5, 0, float("nan"), "soon"):
            l = reg.start({"kind": "fake", "limits": {"max_s": bad}})
            self.assertGreater(l.limits["max_s"], 0)
            reg.stop(l.id)
        l = reg.start({"kind": "fake", "limits": {"max_s": 10 ** 9}})
        self.assertLessEqual(l.limits["max_s"], 24 * 3600)
        reg.stop(l.id)
        l = reg.start({"kind": "inf"})
        self.assertTrue(wait(lambda: l.ticks >= 1))
        reg.stop(l.id)                          # an infinite delay must not hang the thread or raise
        self.assertTrue(wait(lambda: not l.thread.is_alive(), 0.5))

    def test_paused_forever_is_stopped(self):
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake", "limits": {"max_pause_s": 60}})
        reg.pause(l.id)
        clock.advance(30)
        reg.poll()
        self.assertEqual(l.state, "paused")
        clock.advance(40)
        reg.poll()
        self.assertEqual((l.state, l.why), ("done", "paused too long"))

    def test_paused_loop_does_not_tick_or_burn_cpu(self):
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake"})
        self.assertTrue(wait(lambda: l.ticks >= 2))
        reg.pause(l.id)
        time.sleep(0.05)
        n = l.ticks
        time.sleep(0.15)
        self.assertLessEqual(l.ticks - n, 1)    # at most the tick that was already in flight
        reg.stop(l.id)

    def test_concurrent_pause_and_resume_leave_a_consistent_loop(self):
        import threading
        reg, clock, emit = fake_registry()
        l = reg.start({"kind": "fake"})
        def hammer(fn):
            for _ in range(200):
                fn(l.id)
        ts = [threading.Thread(target=hammer, args=(f,)) for f in (reg.pause, reg.resume, reg.pause, reg.resume)]
        [t.start() for t in ts]
        [t.join(2) for t in ts]
        reg.resume(l.id)
        self.assertEqual(l.state, "running")
        self.assertIsNone(l._paused_at)
        reg.stop(l.id)


if __name__ == "__main__":
    unittest.main()
