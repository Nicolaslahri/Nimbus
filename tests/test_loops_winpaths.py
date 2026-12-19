import os, sys, unittest
from types import SimpleNamespace
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import winpaths as wp
from loops.runtime import LoopRegistry, LoopError
from loops.testing import FakeClock, FakeEmit


class Mono:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


def drive(d, loop, seconds, mono, step=None):
    """Run d.tick for `seconds` of fake time, honouring the interval it asks for."""
    end = mono.t + seconds
    n = 0
    while mono.t < end:
        wait = d.tick(loop)
        mono.t += step if step else (wait or 0.016)
        n += 1
    return n


def mk(params=None, **be):
    sent, legacy = [], []
    backends = {"send_wheel": lambda x: (sent.append(x) or 1), "send_wheel_legacy": lambda x: legacy.append(x)}
    backends.update(be)
    mono = Mono()
    d = wp.WinWheelDriver(backends, monotonic=mono)
    loop = SimpleNamespace(params=dict(params or {}))
    d.start(loop)
    return d, loop, mono, sent, legacy


class Wheel(unittest.TestCase):
    def test_accumulator_matches_rate_without_drift(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0})
        drive(d, loop, 10.0, mono)
        total = -sum(sent)           # windows positive = up, so down is negative
        d.tick(loop)                  # integrate the time since the last tick
        total = -sum(sent)
        self.assertAlmostEqual(total + d.acc, 120 * (mono.t - 100.0), delta=1)   # 120 units/s
        self.assertEqual(total, d.sent)

    def test_sub_notch_deltas_and_frequency(self):
        for sp in (0.25, 1.0, 4.0, 16.0):
            d, loop, mono, sent, _ = mk({"speed": sp})
            rate = abs(d.rate(loop))
            n = drive(d, loop, 5.0, mono)
            self.assertTrue(sent)
            self.assertTrue(all(wp.MIN_DELTA <= abs(x) <= wp.MAX_DELTA for x in sent), (sp, sent[:5]))
            hz = 1.0 / d.smooth_interval(rate)
            self.assertTrue(wp.MIN_HZ <= hz <= wp.MAX_HZ)
            d.tick(loop)
            self.assertAlmostEqual(-sum(sent) + d.acc, rate * (mono.t - 100.0), delta=2)

    def test_speed_change_applies_next_tick(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0})
        drive(d, loop, 2.0, mono)
        first = -sum(sent)
        loop.params["speed"] = 2.0
        drive(d, loop, 2.0, mono)
        self.assertAlmostEqual(-sum(sent) - first, 480, delta=40)

    def test_slow_speed_sleeps_instead_of_spinning(self):
        d, loop, mono, sent, _ = mk({"speed": 0.25})
        n = drive(d, loop, 5.0, mono)
        self.assertLess(n, 40)                   # ~0.27 s per 8-unit delta, not 60 wakeups a second
        self.assertTrue(sent)

    def test_reverse_mid_run_drops_owed_backlog(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0})
        mono.t += 0.2; d.tick(loop); d.acc = 5.0
        loop.params["dir"] = -1
        mono.t += 0.001; d.tick(loop)
        self.assertLessEqual(d.acc, 0)

    def test_no_input_after_stop(self):
        d, loop, mono, sent, _ = mk({"speed": 4.0})
        d.stop(loop, "x")
        mono.t += 1.0
        d.tick(loop)
        self.assertEqual(sent, [])

    def test_reverse_direction(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0, "dir": -1})
        drive(d, loop, 2.0, mono)
        self.assertGreater(sum(sent), 0)   # positive = up

    def test_stall_cannot_jump(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0})
        mono.t += 30
        d.tick(loop)
        self.assertLessEqual(abs(sum(sent)), wp.MAX_DELTA)
        self.assertLess(abs(d.acc), 4 * wp.MAX_DELTA + 1)

    def test_pause_resume_do_not_catch_up(self):
        d, loop, mono, sent, _ = mk({"speed": 1.0})
        d.pause(loop); mono.t += 20; d.resume(loop)
        d.tick(loop)
        self.assertEqual(sent, [])

    def test_fallback_to_whole_notches_when_nothing_moves(self):
        d, loop, mono, sent, legacy = mk({"speed": 1.0}, send_wheel=lambda x: 0)
        drive(d, loop, 3.0, mono)
        self.assertEqual(d.mode, "notch")
        sent_before = len(legacy)
        drive(d, loop, 5.0, mono)
        self.assertGreater(len(legacy), sent_before)
        self.assertTrue(all(abs(x) == wp.WHEEL_DELTA for x in legacy))
        self.assertGreaterEqual(d.tick(loop), wp.FALLBACK_MIN_S)
        self.assertAlmostEqual(abs(d.sent), 120 * len(legacy), delta=0)

    def test_send_exception_counts_as_failure(self):
        def boom(x): raise OSError("blocked")
        d, loop, mono, *_ = mk({"speed": 1.0}, send_wheel=boom)
        drive(d, loop, 3.0, mono)
        self.assertEqual(d.mode, "notch")

    def test_success_resets_failure_count(self):
        results = iter([0, 0, 1] + [1] * 1000)
        d, loop, mono, *_ = mk({"speed": 1.0}, send_wheel=lambda x: next(results))
        drive(d, loop, 3.0, mono)
        self.assertEqual(d.mode, "smooth")

    def test_timer_resolution_restored_on_stop(self):
        calls = []
        d, loop, mono, *_ = mk({"speed": 1.0}, time_begin=lambda ms: calls.append(("b", ms)),
                               time_end=lambda ms: calls.append(("e", ms)))
        self.assertEqual(calls, [("b", 1)])
        d.stop(loop, "stopped")
        self.assertEqual(calls, [("b", 1), ("e", 1)])
        d.stop(loop, "stopped")   # idempotent
        self.assertEqual(len(calls), 2)

    def test_stop_clears_state(self):
        d, loop, mono, *_ = mk({"speed": 1.0})
        drive(d, loop, 1.0, mono)
        d.stop(loop, "x")
        self.assertIsNone(d.send)
        self.assertEqual(d.acc, 0.0)


class Helpers(unittest.TestCase):
    def test_timer_context_manager(self):
        calls = []
        be = {"time_begin": lambda m: calls.append("b"), "time_end": lambda m: calls.append("e")}
        with self.assertRaises(RuntimeError):
            with wp.timer_resolution(1, be):
                raise RuntimeError
        self.assertEqual(calls, ["b", "e"])

    def test_keep_awake_holds_and_releases_on_same_thread(self):
        import threading
        calls = []
        def fn(flags):
            calls.append((flags, threading.get_ident()))
            return flags
        a = wp.KeepAwake({"exec_state": fn})
        a.start()
        self.assertTrue(a.active)
        self.assertEqual(calls[0][0], wp.ES_CONTINUOUS | wp.ES_SYSTEM_REQUIRED | wp.ES_DISPLAY_REQUIRED)
        a.stop()
        self.assertFalse(a.active)
        self.assertEqual(calls[1][0], wp.ES_CONTINUOUS)
        self.assertEqual(calls[0][1], calls[1][1])
        self.assertNotEqual(calls[0][1], threading.get_ident())

    def test_keep_awake_failure_raises(self):
        with self.assertRaises(LoopError):
            wp.KeepAwake({"exec_state": lambda f: 0}).start()

    def test_module_keep_awake_start_stop(self):
        calls = []
        a = wp.keep_awake_start({"exec_state": lambda f: calls.append(f) or 1})
        self.assertIs(wp.keep_awake_start({"exec_state": lambda f: 1}), a)
        wp.keep_awake_stop()
        self.assertFalse(a.active)
        self.assertEqual(calls[-1], wp.ES_CONTINUOUS)
        wp.keep_awake_stop()

    def test_idle_ms_wraps(self):
        self.assertEqual(wp.idle_ms({"last_input_tick": lambda: 1000, "tick_count": lambda: 4500}), 3500)
        self.assertEqual(wp.idle_ms({"last_input_tick": lambda: 0xFFFFFF00, "tick_count": lambda: 0x100}), 0x200)

    def test_windows(self):
        self.assertEqual(wp.foreground_window({"foreground": lambda: 77}), 77)
        self.assertEqual(wp.foreground_window({"foreground": lambda: None}), 0)
        be = {"is_window": lambda h: h == 5}
        self.assertTrue(wp.window_alive(5, be))
        self.assertFalse(wp.window_alive(6, be))
        self.assertFalse(wp.window_alive(0, be))

    def test_volume_injected_and_clamped(self):
        v = {"x": 40}
        be = {"volume_get": lambda: v["x"], "volume_set": lambda n: v.update(x=n)}
        self.assertEqual(wp.master_volume_get(be), 40)
        wp.master_volume_set(150, be)
        self.assertEqual(v["x"], 100)
        wp.master_volume_set(-5, be)
        self.assertEqual(v["x"], 0)

    def test_fullscreen_heuristic(self):
        mon = (0, 0, 1920, 1080)
        game = {"rect": mon, "monitor": mon, "style": 0, "cls": "UnityWndClass"}
        self.assertTrue(wp.is_fullscreen_game({"fullscreen_info": lambda: game}))
        self.assertFalse(wp.fullscreen_heuristic({**game, "style": wp.WS_CAPTION}))
        self.assertFalse(wp.fullscreen_heuristic({**game, "cls": "Progman"}))
        self.assertFalse(wp.fullscreen_heuristic({**game, "rect": (0, 0, 800, 600)}))
        self.assertFalse(wp.fullscreen_heuristic(None))
        self.assertFalse(wp.is_fullscreen_game({"fullscreen_info": lambda: (_ for _ in ()).throw(OSError())}))

    def test_hooks_use_backends(self):
        h = wp.hooks({"foreground": lambda: 9, "is_window": lambda x: True, "fullscreen_info": lambda: None,
                      "volume_get": lambda: 3, "volume_set": lambda v: None})
        self.assertEqual(h["active_window"](), 9)
        self.assertTrue(h["window_alive"](9))
        self.assertFalse(h["game_mode"]())
        self.assertEqual(h["volume_get"](), 3)


@unittest.skipIf(wp.IS_WIN, "non-Windows behaviour")
class NotWindows(unittest.TestCase):
    def test_everything_raises_loop_error(self):
        for fn in (wp.idle_ms, wp.foreground_window, wp.master_volume_get, wp.is_fullscreen_game, wp.keep_awake_start):
            with self.assertRaises(LoopError, msg=fn.__name__):
                fn()
        with self.assertRaises(LoopError):
            wp.window_alive(5)
        with self.assertRaises(LoopError):
            wp.master_volume_set(10)
        with self.assertRaises(LoopError):
            with wp.timer_resolution():
                pass
        with self.assertRaises(LoopError):
            wp.WinWheelDriver().start(SimpleNamespace(params={}))
        wp.keep_awake_stop()   # harmless

    def test_register_is_noop_without_backends(self):
        reg = LoopRegistry(emit=FakeEmit(), clock=FakeClock(), drivers={})
        self.assertEqual(wp.register(reg), [])
        self.assertNotIn("scroll_native", reg.drivers)


class Register(unittest.TestCase):
    def test_register_with_backends_runs_a_loop_and_restores(self):
        sent, calls, awake = [], [], []
        be = {"send_wheel": lambda x: sent.append(x) or 1, "time_begin": lambda m: calls.append("b"),
              "time_end": lambda m: calls.append("e"), "exec_state": lambda f: awake.append(f) or 1}
        reg = LoopRegistry(emit=FakeEmit(), clock=FakeClock(), drivers={})
        self.assertEqual(wp.register(reg, be), ["scroll_native", "keep_awake"])
        l = reg.start({"kind": "scroll_native", "params": {"speed": 1.0}})
        self.assertEqual(calls, ["b"])
        reg.stop(l, "stopped")
        self.assertEqual(calls, ["b", "e"])
        k = reg.start({"kind": "keep_awake"})
        reg.stop(k, "stopped")
        self.assertEqual(awake[0] & wp.ES_DISPLAY_REQUIRED, wp.ES_DISPLAY_REQUIRED)
        self.assertEqual(awake[-1], wp.ES_CONTINUOUS)


if __name__ == "__main__":
    unittest.main()
