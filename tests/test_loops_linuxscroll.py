import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from loops import linuxscroll as ls  # noqa: E402
from loops.runtime import Loop, LoopError, LoopRegistry  # noqa: E402
from loops.testing import FakeClock  # noqa: E402


class FakeDev:
    def __init__(self):
        self.events = []     # (type, code, value) in write order
        self.syns = 0
        self.closed = False

    def write(self, t, c, v):
        self.events.append((t, c, v))

    def syn(self):
        self.syns += 1

    def close(self):
        self.closed = True

    def total(self, code):
        # "down is positive" like the driver's own accounting
        return -sum(v for t, c, v in self.events if c == code)


def make(params=None, dev=None, move=None, **kw):
    clk = FakeClock(100.0)
    dev = dev if dev is not None else FakeDev()
    drv = ls.LinuxScrollDriver(lambda: dev, move, monotonic=clk, **kw)
    loop = Loop("L1", "scroll_native", ls.KIND, params or {}, {}, drv, clk)
    drv.start(loop)
    return drv, loop, dev, clk


def run(drv, loop, clk, seconds, hz=60.0):
    n = int(round(seconds * hz))
    for _ in range(n):
        clk.advance(1.0 / hz)
        drv.tick(loop)


class LinuxScrollTests(unittest.TestCase):
    def test_total_matches_speed_times_time(self):
        drv, loop, dev, clk = make({"speed": 1.0})
        run(drv, loop, clk, 10.0)
        want = ls.BASE_NOTCHES_PER_S * 120 * 10.0
        got = dev.total(ls.REL_WHEEL_HI_RES)
        self.assertLess(abs(got - want) / want, 0.02)
        self.assertEqual(got, drv.sent_hires)

    def test_total_with_multiplier_and_jittery_ticks(self):
        drv, loop, dev, clk = make({"speed": 2.0, "multiplier": 1.5})
        t = 0.0
        for i in range(600):
            dt = 0.010 + 0.014 * ((i * 7) % 5) / 4      # 10..24 ms, uneven
            clk.advance(dt)
            t += dt
            drv.tick(loop)
        want = ls.BASE_NOTCHES_PER_S * 2.0 * 1.5 * 120 * t
        self.assertLess(abs(dev.total(ls.REL_WHEEL_HI_RES) - want) / want, 0.02)

    def test_hires_and_notch_consistent(self):
        drv, loop, dev, clk = make({"speed": 4.0})
        run(drv, loop, clk, 8.0)
        hi = dev.total(ls.REL_WHEEL_HI_RES)
        notches = dev.total(ls.REL_WHEEL)
        self.assertGreater(notches, 0)
        self.assertLess(abs(hi - notches * 120), 120)
        self.assertTrue(all(t == ls.EV_REL for t, c, v in dev.events))
        # down is a negative evdev value
        self.assertTrue(all(v < 0 for t, c, v in dev.events))
        self.assertEqual(dev.syns, sum(1 for e in dev.events if e[1] == ls.REL_WHEEL_HI_RES))

    def test_slow_speed_still_writes_small_steps(self):
        drv, loop, dev, clk = make({"speed": 0.25})
        run(drv, loop, clk, 2.0)
        hires = [v for t, c, v in dev.events if c == ls.REL_WHEEL_HI_RES]
        self.assertGreater(len(hires), 20)       # many small writes, not one notch jump
        self.assertTrue(all(abs(v) < 20 for v in hires))

    def test_pause_resume(self):
        drv, loop, dev, clk = make({"speed": 1.0})
        run(drv, loop, clk, 1.0)
        n = len(dev.events)
        drv.pause(loop)
        run(drv, loop, clk, 3.0)
        self.assertEqual(len(dev.events), n)
        drv.resume(loop)
        run(drv, loop, clk, 3.0)
        self.assertGreater(len(dev.events), n)
        # the paused three seconds did not turn into a jump afterwards
        sent = dev.total(ls.REL_WHEEL_HI_RES)
        self.assertLess(sent, ls.BASE_NOTCHES_PER_S * 120 * 7.5)

    def test_reverse_goes_through_rest_and_flips(self):
        drv, loop, dev, clk = make({"speed": 1.0})
        run(drv, loop, clk, 2.0)
        loop.params.update(drv.adjust(loop, "reverse"))
        self.assertEqual(loop.params["dir"], -1)
        run(drv, loop, clk, 0.1)
        n = len(dev.events)
        run(drv, loop, clk, 3.0)
        late = [v for t, c, v in dev.events[n:] if c == ls.REL_WHEEL_HI_RES]
        self.assertTrue(late and all(v > 0 for v in late))      # up = positive evdev
        # eased: the speed was not instantly negative
        self.assertLess(abs(drv.cur + ls.BASE_NOTCHES_PER_S), 0.01)

    def test_speed_ladder_adjust_and_ease(self):
        drv, loop, dev, clk = make({"speed": 1.0})
        run(drv, loop, clk, 1.0)
        loop.params.update(drv.adjust(loop, "faster"))
        self.assertEqual(loop.params["speed"], 1.4)
        clk.advance(1 / 60)
        drv.tick(loop)
        self.assertLess(drv.cur, ls.BASE_NOTCHES_PER_S * 1.4)        # still easing
        self.assertGreater(drv.cur, ls.BASE_NOTCHES_PER_S * 1.0)
        run(drv, loop, clk, 2.0)
        self.assertAlmostEqual(drv.cur, ls.BASE_NOTCHES_PER_S * 1.4, delta=0.002)
        loop.params.update(drv.adjust(loop, "slower"))
        self.assertEqual(loop.params["speed"], 1.0)
        self.assertEqual(drv.adjust(loop, "set", 2.0), {"speed": 2.0})

    def test_stop_closes_device_and_is_idempotent(self):
        drv, loop, dev, clk = make({})
        run(drv, loop, clk, 0.5)
        drv.stop(loop, "stopped")
        self.assertTrue(dev.closed)
        n = len(dev.events)
        drv.stop(loop, "again")
        run(drv, loop, clk, 1.0)
        self.assertEqual(len(dev.events), n)

    def test_tick_returns_60hz(self):
        drv, loop, dev, clk = make({})
        self.assertAlmostEqual(drv.tick(loop), 1 / 60)

    def test_pointer_moved_once_at_start(self):
        moves = []
        drv, loop, dev, clk = make({"at": [640, 360]}, move=lambda x, y: moves.append((x, y)))
        run(drv, loop, clk, 1.0)
        self.assertEqual(moves, [(640, 360)])
        drv2, loop2, *_ = make({"x": 5, "y": 7}, move=lambda x, y: moves.append((x, y)))
        self.assertEqual(moves[-1], (5, 7))
        make({}, move=lambda x, y: moves.append("no"))
        self.assertNotIn("no", moves)

    def test_ydotool_fallback(self):
        calls = []
        clk = FakeClock(0.0)
        drv = ls.LinuxScrollDriver(lambda: None, None, monotonic=clk, ydotool=calls.append,
                                   have_ydotool=lambda: True)
        loop = Loop("L1", "s", ls.KIND, {"speed": 4.0}, {}, drv, clk)
        drv.start(loop)
        self.assertEqual(drv.mode, "ydotool")
        total_t = 0.0
        for _ in range(100):
            clk.advance(0.1)
            total_t += 0.1
            self.assertAlmostEqual(drv.tick(loop), 0.1)
        want = ls.BASE_NOTCHES_PER_S * 4.0 * total_t
        notches = sum(-int(c[-1]) for c in calls)
        self.assertLessEqual(abs(notches - want), 1.0)
        self.assertTrue(all(c[:2] == ["mousemove", "-w"] for c in calls))

    def test_no_backend_raises_loop_error(self):
        drv = ls.LinuxScrollDriver(lambda: None, None, have_ydotool=lambda: False)
        loop = Loop("L1", "s", ls.KIND, {}, {}, drv, FakeClock())
        with self.assertRaises(LoopError):
            drv.start(loop)

    def test_registry_install_and_lifecycle(self):
        dev = FakeDev()
        reg = LoopRegistry(emit=lambda d: None, drivers={})
        ls.install(reg, device_factory=lambda: dev)
        self.assertIn(ls.KIND, reg.drivers)
        loop = reg.start({"kind": ls.KIND, "params": {"speed": "slowly"}})
        self.assertTrue(loop.adjustable)
        self.assertEqual(loop.to_dict()["speed"], 0.5)
        reg.stop(loop, "stopped")
        self.assertTrue(dev.closed)


if __name__ == "__main__":
    unittest.main()
