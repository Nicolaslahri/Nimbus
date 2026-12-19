"""hold.py: keep_awake, volume_guard, sleep_timer with fake backends and a fake clock. Loops are driven by hand
(driver.start/tick/stop on a bare Loop) so no thread races the test; a few tests go through a real registry."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from loops import hold
from loops.runtime import Loop, LoopError
from loops.testing import FakeClock, fake_registry


class Proc:
    def __init__(self, die=False):
        self.terminated = self.killed = False
        self.dead = die

    def terminate(self): self.terminated = True
    def kill(self): self.killed = True
    def wait(self, timeout=None): return 0
    def poll(self): return 1 if self.dead else None


class Vol:
    """Master volume + per-app volumes + call flag + media state, recording every write."""
    def __init__(self, master=80, apps=None):
        self.master = master
        self.apps = dict(apps or {})
        self.call = False
        self.playing = True
        self.paused = 0
        self.writes = []
        self.app_writes = []

    def be(self, **extra):
        d = {"get_volume": lambda: self.master, "set_volume": self.set_master, "call_active": lambda: self.call,
             "list_apps": lambda: dict(self.apps), "set_app_volume": self.set_app,
             "pause_media": self.pause_media, "media_playing": lambda: self.playing}
        d.update(extra)
        return d

    def set_master(self, v):
        self.writes.append(v)
        self.master = v

    def set_app(self, a, v):
        if a not in self.apps:
            raise KeyError(a)
        self.app_writes.append((a, v))
        self.apps[a] = v

    def pause_media(self):
        self.paused += 1
        self.playing = False


def mkloop(driver, kind, params=None, limits=None, clock=None):
    clock = clock or FakeClock()
    l = Loop("L1", kind, kind, params or {}, limits or {}, driver, clock)
    return l, clock


# ------------------------------------------------------------------ keep_awake
class KeepAwake(unittest.TestCase):
    def test_inhibitor_lifecycle(self):
        spawned = []
        def spawn():
            spawned.append(Proc())
            return spawned[-1]
        d = hold.KeepAwakeDriver(spawn=spawn, platform="linux")
        l, _ = mkloop(d, "keep_awake")
        self.assertFalse(d.injects_input)
        d.start(l)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(d.tick(l), 10.0)          # liveness check only, not a busy loop
        d.stop(l, "stopped")
        self.assertTrue(spawned[0].terminated)
        d.stop(l, "again")                         # idempotent
        self.assertEqual(len(spawned), 1)

    def test_pause_releases_resume_reacquires(self):
        spawned = []
        d = hold.KeepAwakeDriver(spawn=lambda: spawned.append(Proc()) or spawned[-1], platform="linux")
        l, _ = mkloop(d, "keep_awake")
        d.start(l)
        d.pause(l)
        self.assertTrue(spawned[0].terminated)
        d.resume(l)
        self.assertEqual(len(spawned), 2)
        self.assertFalse(spawned[1].terminated)
        d.stop(l, "x")
        self.assertTrue(spawned[1].terminated)

    def test_spawn_failure_is_a_loop_error(self):
        def boom():
            raise OSError("no systemd")
        d = hold.KeepAwakeDriver(spawn=boom, platform="linux")
        l, _ = mkloop(d, "keep_awake")
        with self.assertRaises(LoopError):
            d.start(l)

    def test_dead_inhibitor_ends_the_loop(self):
        d = hold.KeepAwakeDriver(spawn=lambda: Proc(die=True), platform="linux")
        l, _ = mkloop(d, "keep_awake")
        d.start(l)
        with self.assertRaises(RuntimeError):
            d.tick(l)

    def test_for_s_sets_the_time_limit(self):
        d = hold.KeepAwakeDriver(spawn=lambda: Proc(), platform="linux")
        l, _ = mkloop(d, "keep_awake", {"for_s": 600})
        d.start(l)
        self.assertEqual(l.limits["max_s"], 600)

    def test_windows_uses_injected_callables(self):
        calls = []
        d = hold.KeepAwakeDriver(awake_start=lambda: calls.append("on"), awake_stop=lambda: calls.append("off"),
                                 platform="win32", spawn=lambda: self.fail("must not spawn on Windows"))
        l, _ = mkloop(d, "keep_awake")
        d.start(l)
        d.stop(l, "x")
        d.stop(l, "x")
        self.assertEqual(calls, ["on", "off"])

    def test_until_loop_stops_when_the_other_loop_ends(self):
        reg, clock, _ = fake_registry()
        hold.register(reg, {"spawn": lambda: Proc(), "platform": "linux"})
        other = reg.start({"kind": "fake", "name": "reading"})
        awake = reg.start({"kind": "keep_awake", "params": {"until_loop": "reading"}})
        awake.thread.join(0)
        reg.stop(other, "done")
        deadline = time.time() + 3
        while reg.find(awake) is not None and awake.id in [x.id for x in reg.list()] and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual([x.id for x in reg.list()], [])
        self.assertIn("ended", awake.why)

    def test_until_unknown_loop_refuses(self):
        reg, *_ = fake_registry()
        hold.register(reg, {"spawn": lambda: Proc(), "platform": "linux"})
        with self.assertRaises(LoopError):
            reg.start({"kind": "keep_awake", "params": {"until_loop": "nothing"}})
        self.assertEqual(reg.list(), [])


# ------------------------------------------------------------------ volume_guard clamp
class Guard(unittest.TestCase):
    def mk(self, v, **params):
        d = hold.VolumeGuardDriver(v.be())
        l, clock = mkloop(d, "volume_guard", params)
        d.start(l)
        return d, l, clock

    def test_needs_volume_control(self):
        with self.assertRaises(LoopError):
            hold.VolumeGuardDriver({}).start(Loop("L", "v", "volume_guard", {}, {}, hold.VolumeGuardDriver({}), FakeClock()))

    def test_clamps_to_ceiling_at_2hz(self):
        v = Vol(80)
        d, l, _ = self.mk(v, ceiling=40)
        self.assertEqual(d.tick(l), 0.5)
        self.assertEqual(v.master, 40)
        v.master = 30
        d.tick(l)
        self.assertEqual(v.writes, [40])          # below the ceiling is left alone

    def test_stop_restores_the_level_it_clamped(self):
        v = Vol(80)
        d, l, _ = self.mk(v, ceiling=40)
        d.tick(l)
        v.master = 90                              # something raised it, we clamp again
        d.tick(l)
        self.assertEqual(v.master, 40)
        d.stop(l, "stopped")
        self.assertEqual(v.master, 80)             # the first level before our clamp
        d.stop(l, "again")
        self.assertEqual(v.writes.count(80), 1)

    def test_stop_respects_a_level_the_user_chose_since(self):
        v = Vol(80)
        d, l, _ = self.mk(v, ceiling=40)
        d.tick(l)
        v.master = 20                              # the user turned it down themselves
        d.stop(l, "x")
        self.assertEqual(v.master, 20)

    def test_never_touched_is_never_restored(self):
        v = Vol(10)
        d, l, _ = self.mk(v, ceiling=40)
        d.tick(l)
        d.stop(l, "x")
        self.assertEqual(v.writes, [])

    def test_adjust_moves_the_ceiling(self):
        v = Vol(80)
        d, l, _ = self.mk(v, ceiling=40)
        self.assertEqual(d.adjust(l, "faster"), {"ceiling": 50})
        self.assertEqual(d.adjust(l, "slower", "half"), {"ceiling": 35})
        self.assertEqual(d.adjust(l, "set", 15), {"ceiling": 15})

    def test_restore_even_when_a_tick_errors(self):
        v = Vol(80, {"a": 70})
        d, l, _ = self.mk(v, ceiling=40)
        d.tick(l)
        # a driver that raised mid-tick is still stop()ed by the registry; that must restore
        d2 = hold.VolumeGuardDriver(v.be(set_volume=lambda x: (_ for _ in ()).throw(RuntimeError("x")) if x == 40 else v.set_master(x)))
        l2, _c = mkloop(d2, "volume_guard", {"ceiling": 40})
        v.master = 80
        d2.start(l2)
        with self.assertRaises(RuntimeError):
            d2.tick(l2)
        d2.stop(l2, "error: x")
        self.assertEqual(v.master, 80)


# ------------------------------------------------------------------ ducking
class Ducking(unittest.TestCase):
    def mk(self, apps, **params):
        v = Vol(50, apps)
        d = hold.VolumeGuardDriver(v.be())
        l, clock = mkloop(d, "volume_guard", {"ceiling": 100, "duck": True, "duck_to": 20, **params})
        d.start(l)
        return v, d, l, clock

    def test_duck_needs_backends(self):
        d = hold.VolumeGuardDriver({"get_volume": lambda: 1, "set_volume": lambda x: None})
        l, _ = mkloop(d, "volume_guard", {"duck": True})
        with self.assertRaises(LoopError):
            d.start(l)

    def test_ducks_during_call_and_restores_exact_levels(self):
        v, d, l, clock = self.mk({"music": 73, "yt": 55, "quiet": 10})
        d.tick(l)
        self.assertEqual(v.apps["music"], 73)      # no call, nothing happens
        v.call = True
        d.tick(l)
        self.assertEqual(v.apps, {"music": 20, "yt": 20, "quiet": 10})   # the already-quiet app is not touched
        v.call = False
        d.tick(l)
        self.assertEqual(v.apps["music"], 20)      # grace: a brief drop of the call flag does not un-duck
        clock.advance(2)
        d.tick(l)
        self.assertEqual(v.apps, {"music": 73, "yt": 55, "quiet": 10})

    def test_call_flapping_within_grace_keeps_ducking(self):
        v, d, l, clock = self.mk({"music": 60})
        v.call = True
        d.tick(l)
        v.call = False
        d.tick(l)
        clock.advance(1.0)
        v.call = True
        d.tick(l)
        clock.advance(5)
        v.call = False
        d.tick(l)
        self.assertEqual(v.apps["music"], 20)      # the grace timer restarted
        clock.advance(2)
        d.tick(l)
        self.assertEqual(v.apps["music"], 60)
        self.assertEqual(v.app_writes, [("music", 20), ("music", 60)])

    def test_stop_during_call_restores_immediately(self):
        v, d, l, _ = self.mk({"music": 73})
        v.call = True
        d.tick(l)
        d.stop(l, "stopped")
        self.assertEqual(v.apps["music"], 73)

    def test_app_that_closes_mid_call_is_skipped(self):
        v, d, l, clock = self.mk({"music": 73, "yt": 40})
        v.call = True
        d.tick(l)
        del v.apps["music"]
        v.call = False
        d.tick(l)
        clock.advance(2)
        d.tick(l)
        self.assertEqual(v.apps, {"yt": 40})

    def test_app_started_mid_call_is_ducked_too(self):
        v, d, l, clock = self.mk({"music": 73})
        v.call = True
        d.tick(l)
        v.apps["game"] = 90
        d.tick(l)
        self.assertEqual(v.apps["game"], 20)
        d.stop(l, "x")
        self.assertEqual(v.apps, {"music": 73, "game": 90})

    def test_user_changed_app_during_duck_is_respected(self):
        v, d, l, clock = self.mk({"music": 73})
        v.call = True
        d.tick(l)
        v.apps["music"] = 5                        # the user turned it down further
        d.stop(l, "x")
        self.assertEqual(v.apps["music"], 5)

    def test_excluded_app_is_never_ducked(self):
        v, d, l, _ = self.mk({"zoom": 80, "music": 80}, exclude=["zoom"])
        v.call = True
        d.tick(l)
        self.assertEqual(v.apps, {"zoom": 80, "music": 20})

    def test_restore_survives_one_app_failing(self):
        v, d, l, _ = self.mk({"a": 70, "b": 60})
        v.call = True
        d.tick(l)
        real = v.set_app
        def flaky(a, x):
            if a == "a":
                raise OSError("gone")
            real(a, x)
        d.set_app = flaky
        d.stop(l, "x")
        self.assertEqual(v.apps["b"], 60)

    def test_status_mentions_ducked_apps(self):
        v, d, l, _ = self.mk({"a": 70})
        v.call = True
        d.tick(l)
        self.assertIn("1 app", d.status(l)["detail"])


# ------------------------------------------------------------------ sleep_timer
class Sleep(unittest.TestCase):
    def mk(self, minutes=5, **be):
        v = Vol(80)
        reg, clock, _ = fake_registry()
        d = hold.SleepTimerDriver(v.be(**be), reg)
        l = Loop("L1", "sleep", "sleep_timer", {"for_s": minutes * 60}, {"max_s": 1800}, d, clock)
        reg._loops[l.id] = l
        reg._order.append(l.id)
        d.start(l)
        return v, d, l, clock, reg

    def test_fade_math_is_linear(self):
        self.assertEqual(hold.fade_level(80, 60, 60), 80)
        self.assertEqual(hold.fade_level(80, 30, 60), 40)
        self.assertEqual(hold.fade_level(80, 15, 60), 20)
        self.assertEqual(hold.fade_level(80, 0, 60), 0)
        self.assertEqual(hold.fade_level(80, -5, 60), 0)
        self.assertEqual(hold.fade_level(80, 120, 60), 80)
        self.assertEqual(hold.fade_level(0.8, 30, 60), 0.4)

    def test_nothing_happens_before_the_last_minute(self):
        v, d, l, clock, _ = self.mk(5)
        clock.advance(200)
        delay = d.tick(l)
        self.assertEqual(v.writes, [])
        self.assertTrue(0.2 <= delay <= 5.0)

    def test_fade_pause_then_restore_to_pre_fade_level(self):
        v, d, l, clock, reg = self.mk(5)
        clock.advance(240)                          # 60 s left: fade starts at the full level
        d.tick(l)
        self.assertEqual(v.master, 80)
        clock.advance(30)
        d.tick(l)
        self.assertEqual(v.master, 40)
        clock.advance(15)
        d.tick(l)
        self.assertEqual(v.master, 20)
        self.assertEqual(v.paused, 0)
        clock.advance(15)
        d.tick(l)
        self.assertEqual(v.paused, 1)
        self.assertEqual(v.master, 80)              # restored AFTER pausing, to the level before the fade
        self.assertEqual(v.writes[-2:], [20, 80])
        self.assertEqual(reg.list(), [])
        self.assertEqual(l.why, "sleep timer finished")

    def test_pause_happens_before_volume_comes_back(self):
        order = []
        v = Vol(80)
        v.pause_media = lambda: order.append("pause")
        v.set_master = lambda x: order.append(("vol", x))
        v.master = 80
        reg, clock, _ = fake_registry()
        d = hold.SleepTimerDriver(v.be(set_volume=v.set_master, pause_media=v.pause_media), reg)
        l = Loop("L1", "s", "sleep_timer", {"for_s": 30}, {"max_s": 1800}, d, clock)
        reg._loops[l.id] = l
        reg._order.append(l.id)
        d.start(l)
        d.tick(l)                                    # whole timer is shorter than 60 s: fade over 30 s
        clock.advance(30)
        d.tick(l)
        self.assertEqual(order[-2:], ["pause", ("vol", 80)])

    def test_each_level_written_once(self):
        v, d, l, clock, _ = self.mk(1)
        d.tick(l)
        d.tick(l)
        d.tick(l)
        self.assertEqual(v.writes, [80])

    def test_early_stop_mid_fade_restores_volume(self):
        v, d, l, clock, reg = self.mk(5)
        clock.advance(270)
        d.tick(l)
        self.assertLess(v.master, 80)
        reg.stop(l, "stopped")
        self.assertEqual(v.master, 80)
        self.assertEqual(v.paused, 0)

    def test_stop_before_fade_touches_nothing(self):
        v, d, l, clock, reg = self.mk(5)
        d.tick(l)
        reg.stop(l, "stopped")
        self.assertEqual(v.writes, [])

    def test_stop_on_error_still_restores(self):
        v, d, l, clock, reg = self.mk(5)
        clock.advance(270)
        d.tick(l)
        d.stop(l, "error: boom")
        self.assertEqual(v.master, 80)

    def test_pause_media_failing_still_restores_volume(self):
        def bad():
            raise OSError("no player")
        v, d, l, clock, reg = self.mk(1, pause_media=bad)
        clock.advance(59.9)
        d.tick(l)
        clock.advance(1)
        with self.assertRaises(OSError):
            d.tick(l)
        self.assertEqual(v.master, 80)

    def test_slower_adds_and_faster_removes_five_minutes(self):
        v, d, l, clock, _ = self.mk(10)
        self.assertEqual(d.adjust(l, "slower"), {"for_s": 900})
        self.assertEqual(d.adjust(l, "faster"), {"for_s": 300})
        clock.advance(100)
        self.assertEqual(d.adjust(l, "faster"), {"for_s": 300})
        l.params["for_s"] = 330
        clock.advance(200)
        self.assertEqual(d.adjust(l, "faster"), {"for_s": 310})     # never below now + 10 s
        self.assertEqual(d.adjust(l, "set", 20), {"for_s": 1200})

    def test_adding_time_during_the_fade_brings_the_volume_back(self):
        v, d, l, clock, _ = self.mk(5)
        clock.advance(270)
        d.tick(l)
        self.assertLess(v.master, 80)
        l.params.update(d.adjust(l, "slower"))
        d.tick(l)
        self.assertEqual(v.master, 80)
        clock.advance(270)                           # a fresh fade starts from the same level
        d.tick(l)
        self.assertEqual(v.master, 80)

    def test_time_limit_grows_with_the_timer(self):
        v, d, l, clock, _ = self.mk(60)
        self.assertGreaterEqual(l.limits["max_s"], 3600)
        l.params.update(d.adjust(l, "slower"))
        d.tick(l)
        self.assertGreaterEqual(l.limits["max_s"], 3900)

    def test_stops_early_when_the_user_plays_media_again(self):
        v, d, l, clock, reg = self.mk(5)
        d.tick(l)                                    # playing
        v.playing = False
        d.tick(l)                                    # the user paused it
        v.playing = True
        d.tick(l)                                    # ... and pressed play
        self.assertEqual(reg.list(), [])
        self.assertEqual(v.paused, 0)
        self.assertIn("playing", l.why)

    def test_media_that_starts_after_the_timer_was_set_while_idle_does_not_cancel(self):
        v = Vol(80)
        v.playing = False
        reg, clock, _ = fake_registry()
        d = hold.SleepTimerDriver(v.be(), reg)
        l = Loop("L1", "s", "sleep_timer", {"for_s": 600}, {"max_s": 1800}, d, clock)
        reg._loops[l.id] = l
        reg._order.append(l.id)
        d.start(l)
        d.tick(l)
        v.playing = True
        d.tick(l)
        self.assertEqual(len(reg.list()), 1)

    def test_media_play_during_fade_restores_volume(self):
        v, d, l, clock, reg = self.mk(5)
        d.tick(l)
        clock.advance(270)
        d.tick(l)
        self.assertLess(v.master, 80)
        v.playing = False
        d.tick(l)
        v.playing = True
        d.tick(l)
        self.assertEqual(v.master, 80)
        self.assertEqual(reg.list(), [])

    def test_pausing_the_loop_restores_the_volume(self):
        v, d, l, clock, _ = self.mk(5)
        clock.advance(270)
        d.tick(l)
        d.pause(l)
        self.assertEqual(v.master, 80)

    def test_start_validates(self):
        v = Vol()
        reg, clock, _ = fake_registry()
        for params in ({}, {"for_s": 0}, {"for_s": "soon"}):
            d = hold.SleepTimerDriver(v.be(), reg)
            with self.assertRaises(LoopError):
                d.start(Loop("L", "s", "sleep_timer", params, {}, d, clock))
        d = hold.SleepTimerDriver(v.be(pause_media=None), reg)
        with self.assertRaises(LoopError):
            d.start(Loop("L", "s", "sleep_timer", {"for_s": 60}, {}, d, clock))

    def test_minutes_param_and_status(self):
        v = Vol()
        reg, clock, _ = fake_registry()
        d = hold.SleepTimerDriver(v.be(), reg)
        l = Loop("L", "s", "sleep_timer", {"minutes": 30}, {"max_s": 1800}, d, clock)
        d.start(l)
        self.assertEqual(l.params["for_s"], 1800)
        self.assertEqual(d.status(l)["detail"], "30:00 left")
        clock.advance(90)
        self.assertEqual(d.status(l)["detail"], "28:30 left")


# ------------------------------------------------------------------ registration + real registry
class Hardening(unittest.TestCase):
    def test_windows_state_is_held_by_a_keeper_thread_not_the_caller(self):
        import threading
        calls = []
        orig = hold._win_execution_state
        hold._win_execution_state = lambda on: calls.append((on, threading.current_thread().name))
        try:
            d = hold.KeepAwakeDriver(platform="win32")
            l, _ = mkloop(d, "keep_awake")
            d.start(l)
            self.assertEqual(calls, [(True, "nimbus-awake")], "set on the keeper, not on the starting thread")
            d.stop(l, "x")
            self.assertEqual(calls[-1], (False, "nimbus-awake"), "cleared on the same thread that set it")
        finally:
            hold._win_execution_state = orig

    def test_default_inhibitor_is_bounded(self):
        import subprocess
        seen = []
        real_popen, real_which = subprocess.Popen, hold.shutil.which
        subprocess.Popen = lambda cmd, **k: seen.append(cmd) or Proc()
        hold.shutil.which = lambda n: "/usr/bin/" + n
        try:
            d = hold.KeepAwakeDriver(platform="linux")
            l, _ = mkloop(d, "keep_awake", limits={"max_s": 600})
            d.start(l)
        finally:
            subprocess.Popen, hold.shutil.which = real_popen, real_which
        self.assertNotIn("infinity", seen[0])
        self.assertLessEqual(int(seen[0][-1]), 700)

    def test_pause_gives_apps_back_their_volume(self):
        v = Vol(master=30, apps={"a": 90})
        v.call = True
        d = hold.VolumeGuardDriver(v.be())
        l, _ = mkloop(d, "volume_guard", {"ceiling": 50, "duck": True, "duck_to": 20})
        d.start(l)
        d.tick(l)
        self.assertEqual(v.apps["a"], 20)
        d.pause(l)
        self.assertEqual(v.apps["a"], 90)

    def test_sleep_timer_leaves_a_volume_the_user_moved_alone(self):
        v = Vol(master=80)
        d = hold.SleepTimerDriver(v.be())
        l, clock = mkloop(d, "sleep_timer", {"for_s": 100}, {"max_s": 400})
        d.start(l)
        clock.advance(70)
        d.tick(l)
        self.assertLess(v.master, 80)
        v.master = 65                 # the user turned it up during the fade
        clock.advance(40)
        d.tick(l)
        self.assertEqual(v.master, 65, "the finished timer must not yank it back to 80")


class Register(unittest.TestCase):
    def test_register_adds_all_kinds(self):
        reg, *_ = fake_registry()
        hold.register(reg, {})
        for k in ("keep_awake", "hold_volume", "volume_guard", "sleep_timer"):
            self.assertIn(k, reg.drivers)

    def test_core_install_signature_still_works(self):
        reg, *_ = fake_registry()
        v = Vol(80)
        hold.install(reg, v.be()["get_volume"], v.set_master)
        l = reg.start({"kind": "volume_guard", "params": {"ceiling": 30}})
        deadline = time.time() + 3
        while v.master != 30 and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(v.master, 30)
        reg.stop(l, "x")
        self.assertEqual(v.master, 80)

    def test_missing_volume_backend_refuses_to_start(self):
        reg, *_ = fake_registry()
        hold.register(reg, {})
        with self.assertRaises(LoopError):
            reg.start({"kind": "volume_guard"})
        self.assertEqual(reg.list(), [])

    def test_real_registry_sleep_timer_runs_to_the_end(self):
        v = Vol(80)
        reg, clock, _ = fake_registry()
        hold.register(reg, v.be())
        l = reg.start({"kind": "sleep_timer", "params": {"for_s": 40}})
        clock.advance(41)
        l._wake.set()
        deadline = time.time() + 3
        while reg.list() and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(reg.list(), [])
        self.assertEqual(v.paused, 1)
        self.assertEqual(v.master, 80)

    def test_nothing_in_here_injects_input(self):
        for cls in (hold.KeepAwakeDriver, hold.HoldVolumeDriver, hold.VolumeGuardDriver, hold.SleepTimerDriver):
            self.assertFalse(cls.injects_input)


if __name__ == "__main__":
    unittest.main()
