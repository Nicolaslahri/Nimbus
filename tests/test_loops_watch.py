import os, sys, tempfile, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import watch
from loops.runtime import Loop, LoopError, LoopRegistry
from loops.testing import FakeClock, FakeEmit


class Spy:
    """Stands in for the registry when a driver is ticked by hand."""
    def __init__(self):
        self.stopped = []

    def stop(self, loop, why):
        self.stopped.append(why)


def seq(*vals):
    it = iter(vals)
    last = [vals[-1]]
    def f(*a, **k):
        try:
            last[0] = next(it)
        except StopIteration:
            pass
        return last[0]
    return f


def mkloop(cls, params, probe, **kw):
    spy, said = Spy(), []
    d = cls(spy, said.append, probe, **kw)
    loop = Loop("L1", "w", d.kind, params, {}, d, FakeClock())
    d.start(loop)
    return d, loop, spy, said


def dl(size, partial=False, exists=True):
    return {"exists": exists, "size": size, "partial": partial}


class Download(unittest.TestCase):
    def test_stable_for_three_checks_then_hit_and_stop(self):
        d, l, spy, said = mkloop(watch.WatchDownload, {"path": "/x/file.iso"}, seq(dl(10), dl(20), dl(20), dl(20), dl(20), dl(20)))
        for _ in range(4):
            d.tick(l)
        self.assertEqual(spy.stopped, [])      # 20,20,20 = only 2 stable repeats so far
        d.tick(l)
        self.assertEqual(len(spy.stopped), 1)
        self.assertTrue(spy.stopped[0].startswith("done: file.iso"))
        self.assertIn("finished downloading", said[0])

    def test_growth_and_partial_files_reset_stability(self):
        d, l, spy, said = mkloop(watch.WatchDownload, {"path": "/d"}, seq(dl(5), dl(5), dl(5), dl(5, partial=True), dl(5), dl(5), dl(5)))
        for _ in range(3):
            d.tick(l)
        self.assertEqual(d.stable, 2)
        d.tick(l)                               # a .crdownload appears
        self.assertEqual((d.stable, spy.stopped), (0, []))
        for _ in range(3):
            d.tick(l)
        self.assertEqual(len(spy.stopped), 1)

    def test_missing_path_waits_and_empty_never_hits(self):
        d, l, spy, said = mkloop(watch.WatchDownload, {"path": "/d"}, seq(dl(0, exists=False), dl(0), dl(0), dl(0), dl(0)))
        for _ in range(5):
            d.tick(l)
        self.assertEqual((spy.stopped, said), ([], []))

    def test_needs_a_path(self):
        with self.assertRaises(LoopError):
            mkloop(watch.WatchDownload, {}, None)

    def test_default_probe_ignores_partial_files(self):
        with tempfile.TemporaryDirectory() as t:
            for n, b in (("a.bin", b"x" * 100), ("b.crdownload", b"y" * 999)):
                with open(os.path.join(t, n), "wb") as f:
                    f.write(b)
            r = watch.probe_path(t)
            self.assertEqual((r["size"], r["partial"], r["exists"]), (100, True, True))
            os.remove(os.path.join(t, "b.crdownload"))
            self.assertFalse(watch.probe_path(t)["partial"])
            self.assertFalse(watch.probe_path(os.path.join(t, "nope"))["exists"])


class Backoff(unittest.TestCase):
    def test_grows_to_cap_and_resets_on_change(self):
        probe = seq(*([dl(1)] * 30 + [dl(2)] + [dl(2)] * 5))
        d, l, _, _ = mkloop(watch.WatchDownload, {"path": "/d", "interval": 2, "max_interval": 60, "stable_checks": 999}, probe)
        delays = [d.tick(l) for _ in range(30)]
        self.assertTrue(all(b >= a for a, b in zip(delays, delays[1:])))
        self.assertEqual(delays[-1], 60.0)
        self.assertLessEqual(max(delays), 60.0)
        self.assertEqual(d.tick(l), 2)          # size changed: back to the base
        self.assertGreater(d.tick(l), 2)

    def test_download_and_process_cap_defaults_keep_news_fresh(self):
        d, l, _, _ = mkloop(watch.WatchDownload, {"path": "/d", "stable_checks": 999}, lambda p: dl(1))
        self.assertEqual(max(d.tick(l) for _ in range(30)), 5.0)

    def test_custom_cap(self):
        d, l, _, _ = mkloop(watch.WatchDownload, {"path": "/d", "interval": 1, "max_interval": 4, "stable_checks": 99}, lambda p: dl(1))
        self.assertEqual(max(d.tick(l) for _ in range(20)), 4)


class Process(unittest.TestCase):
    def test_pid_exit_with_code(self):
        states = seq({"alive": True}, {"alive": True}, {"alive": False, "code": 2})
        d, l, spy, said = mkloop(watch.WatchProcess, {"pid": 42}, lambda pid, name: states())
        d.tick(l); d.tick(l)
        self.assertEqual(spy.stopped, [])
        d.tick(l)
        self.assertIn("exit code 2", said[0])
        self.assertTrue(spy.stopped[0].startswith("done:"))

    def test_zero_code_and_unknown_code(self):
        d, l, spy, said = mkloop(watch.WatchProcess, {"pid": 1}, lambda pid, name: {"alive": False, "code": 0})
        d.tick(l)
        self.assertIn("successfully", said[0])
        d, l, spy, said = mkloop(watch.WatchProcess, {"pid": 1}, lambda pid, name: {"alive": False})
        d.tick(l)
        self.assertNotIn("code", said[0])

    def test_name_waits_to_appear_then_vanishes(self):
        states = seq({"alive": False}, {"alive": False}, {"alive": True}, {"alive": False})
        d, l, spy, said = mkloop(watch.WatchProcess, {"name": "make"}, lambda pid, name: states())
        d.tick(l); d.tick(l); d.tick(l)
        self.assertEqual(spy.stopped, [])
        d.tick(l)
        self.assertEqual(len(spy.stopped), 1)

    def test_log_regex_hit_while_process_still_runs(self):
        chunks = seq(("compiling\n", 10), ("still going\n", 22), ("[INFO] BUILD SUCCESS\n", 44))
        d, l, spy, said = mkloop(watch.WatchProcess, {"pid": 7, "log": "/tmp/b.log", "pattern": "BUILD (SUCCESS|FAILURE)"},
                                 lambda pid, name: {"alive": True}, log_probe=lambda p, off: chunks())
        d.tick(l); d.tick(l)
        self.assertEqual(spy.stopped, [])
        d.tick(l)
        self.assertIn("BUILD SUCCESS", said[0])
        self.assertEqual(len(spy.stopped), 1)

    def test_bad_regex_and_nothing_to_watch(self):
        with self.assertRaises(LoopError):
            mkloop(watch.WatchProcess, {"pid": 1, "log": "x", "pattern": "("}, None)
        with self.assertRaises(LoopError):
            mkloop(watch.WatchProcess, {}, None)

    def test_default_log_probe_reads_only_new_text(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False, newline="\n") as f:
            f.write("old\n")
        try:
            text, off = watch.probe_log(f.name, 0)
            self.assertEqual(text, "old\n")
            with open(f.name, "a", newline="\n") as g:
                g.write("new\n")
            self.assertEqual(watch.probe_log(f.name, off)[0], "new\n")
        finally:
            os.remove(f.name)

    def test_default_probe_sees_own_pid(self):
        self.assertTrue(watch.probe_process(os.getpid())["alive"])


class Battery(unittest.TestCase):
    def run_levels(self, levels, params=None):
        probe = seq(*[{"percent": p, "charging": c} for p, c in levels])
        d, l, spy, said = mkloop(watch.WatchBattery, {"threshold": 20, "hysteresis": 5, "repeat": True, **(params or {})}, probe)
        for _ in levels[1:]:
            d.tick(l)
        return d, said

    def test_fires_once_at_threshold_then_needs_rearm(self):
        d, said = self.run_levels([(40, False), (21, False), (19, False), (18, False), (21, False), (24, False), (19, False)])
        self.assertEqual(len(said), 1)          # 21 and 24 are inside the band: still disarmed
        self.assertFalse(d.armed)

    def test_rearms_after_clearing_band(self):
        d, said = self.run_levels([(40, False), (19, False), (26, False), (19, False)])
        self.assertEqual(len(said), 2)

    def test_charging_does_not_trigger_low_alert(self):
        d, said = self.run_levels([(40, False), (15, True), (14, True)])
        self.assertEqual(said, [])

    def test_above_direction(self):
        d, said = self.run_levels([(70, True), (91, True), (89, True), (84, True), (92, True)],
                                  {"direction": "above", "threshold": 90})
        self.assertEqual(len(said), 2)

    def test_one_shot_stops(self):
        probe = seq({"percent": 40}, {"percent": 10})
        d, l, spy, said = mkloop(watch.WatchBattery, {"threshold": 20}, probe)
        d.tick(l); d.tick(l)
        self.assertEqual(len(spy.stopped), 1)

    def test_no_battery(self):
        with self.assertRaises(LoopError):
            mkloop(watch.WatchBattery, {}, lambda: None)


class Net(unittest.TestCase):
    def test_baseline_then_change(self):
        probe = seq(True, True, False, False, True)
        d, l, spy, said = mkloop(watch.WatchNet, {"repeat": True}, lambda t: probe())
        for _ in range(5):
            d.tick(l)
        self.assertEqual(said, ["the connection went down", "the connection is back"])
        self.assertEqual(spy.stopped, [])       # repeat: keeps running

    def test_until_up_ignores_going_down(self):
        probe = seq(False, True)
        d, l, spy, said = mkloop(watch.WatchNet, {"until": "up"}, lambda t: probe())
        d.tick(l)
        self.assertEqual(spy.stopped, [])
        d.tick(l)
        self.assertEqual(said, ["the connection is back"])
        self.assertEqual(len(spy.stopped), 1)

    def test_default_probe_fails_closed(self):
        self.assertFalse(watch.probe_net("127.0.0.1:1", timeout=0.2))


class Registry(unittest.TestCase):
    def mk(self):
        said = []
        clock = FakeClock()
        reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
        watch.register(reg, said.append, probes={"watch_download": seq(dl(5), dl(5), dl(5), dl(5))})
        return reg, said, clock

    def test_registered_and_default_max(self):
        reg, _, _ = self.mk()
        self.assertEqual(set(watch.WATCH_KINDS) <= set(reg.drivers), True)
        self.assertEqual(reg.kind_defaults["watch_net"]["max_s"], 28800)

    def test_hit_then_stop_end_to_end(self):
        reg, said, _ = self.mk()
        l = reg.start({"kind": "watch_download", "params": {"path": "/x/big.zip", "interval": 0.05}})
        deadline = time.time() + 5
        while reg.list() and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(reg.list(), [])
        self.assertEqual(l.why, "done: big.zip has finished downloading")
        self.assertEqual(len(said), 1)

    def test_timeout(self):
        reg, said, clock = self.mk()
        l = reg.start({"kind": "watch_net", "params": {"interval": 3600}, "limits": {"max_s": 100}})
        clock.advance(101)
        reg.poll()
        self.assertEqual(reg.list(), [])
        self.assertEqual(l.why, "time limit")
        self.assertEqual(said, [])

    def test_default_timeout_is_eight_hours(self):
        reg, _, clock = self.mk()
        l = reg.start({"kind": "watch_net", "params": {"interval": 3600, "target": "127.0.0.1:1"}})
        self.assertEqual(l.limits["max_s"], 28800)
        clock.advance(28801)
        reg.poll()
        self.assertEqual(l.why, "time limit")


if __name__ == "__main__":
    unittest.main()
