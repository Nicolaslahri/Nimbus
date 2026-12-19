import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import loops
from loops import action, nativescroll, safety, webdrv, hold
from loops.runtime import LoopRegistry, LoopError
from loops.testing import FakeBridge, FakeClock, FakeEmit, FakeInput


def mk(bridge=None, sink=None, **ctx):
    emit = FakeEmit()
    clock = FakeClock()
    reg = loops.install(emit=emit, bridge=bridge, sink_factory=(lambda: sink) if sink else None, clock=clock, **ctx)
    return reg, emit, clock


class Web(unittest.TestCase):
    def test_start_adjust_stop_go_through_bridge(self):
        b = FakeBridge()
        b.results["loop_start"] = {"tab": 7}
        reg, emit, _ = mk(b)
        l = reg.start({"kind": "scroll", "params": {"speed": "slowly"}, "limits": {"max_s": 60}})
        op, kw = b.calls[0]
        self.assertEqual(op, "loop_start")
        self.assertEqual((kw["kind"], kw["maxMs"], kw["tab"], kw["params"]["speed"]), ("scroll", 60000, None, 0.5))
        self.assertEqual(l.tab, 7)
        reg.adjust(None, "faster")
        self.assertEqual(b.calls[-1], ("loop_set", {"id": l.id, "patch": {"speed": 0.7}}))
        reg.pause(l)
        self.assertEqual(b.calls[-1][1]["patch"], {"paused": True})
        reg.resume(l)
        reg.stop(l, "stopped")
        self.assertEqual(b.calls[-1][0], "loop_stop")
        self.assertFalse(reg.active())

    def test_page_events(self):
        b = FakeBridge()
        reg, *_ = mk(b)
        l = reg.start({"kind": "scroll"})
        webdrv.on_event(reg, {"loop": {"id": l.id, "type": "tick", "stats": {"pct": 40}}})
        self.assertEqual(l.to_dict()["detail"], "40%")
        webdrv.on_event(reg, {"loop": {"id": l.id, "type": "ended", "why": "page end"}})
        self.assertEqual((l.state, l.why), ("done", "page end"))
        self.assertNotIn("loop_stop", b.ops())       # the page already ended it
        l2 = reg.start({"kind": "skip_ads"})
        webdrv.on_event(reg, {"loop": {"id": l2.id, "type": "takeover"}})
        self.assertEqual(l2.why, "you took over")
        l3 = reg.start({"kind": "scroll"})
        webdrv.on_event(reg, {"loop": {"id": l3.id, "type": "hidden"}})   # scroll defaults stop_on blur
        self.assertEqual(l3.why, "you switched away")
        l4 = reg.start({"kind": "skip_ads"})
        webdrv.on_event(reg, {"loop": {"id": l4.id, "type": "hidden"}})
        self.assertEqual(l4.state, "paused")
        reg.stop_all("x")

    def test_unknown_id_ignored(self):
        reg, *_ = mk(FakeBridge())
        webdrv.on_event(reg, {"loop": {"id": "nope", "type": "ended"}})

    def test_no_browser_non_scroll_fails_scroll_falls_back_native(self):
        b = FakeBridge(up=False)
        sink = FakeInput()
        reg, *_ = mk(b, sink=sink)
        with self.assertRaises(LoopError):
            reg.start({"kind": "skip_ads"})
        l = reg.start({"kind": "scroll", "params": {"speed": 1.0}})
        self.assertTrue(l.driver.injects_input)
        time.sleep(0.12)
        reg.stop_all("x")
        self.assertTrue(sink.deltas)
        self.assertTrue(sink.closed)

    def test_ping_notices_lost_page_loop(self):
        b = FakeBridge()
        reg, *_ = mk(b)
        l = reg.start({"kind": "scroll"})
        p = webdrv._pingers[id(b)]
        b.results["loop_list"] = {"loops": [{"id": l.id}]}
        p.tick()
        self.assertTrue(reg.active())
        b.results["loop_list"] = {"loops": []}
        p.tick()
        self.assertEqual(l.why, "the page closed")


class Native(unittest.TestCase):
    def test_accumulator_is_drift_free_and_signed(self):
        t = {"v": 0.0}
        sink = FakeInput()
        d = nativescroll.NativeScrollDriver(lambda: sink, monotonic=lambda: t["v"])
        from loops.runtime import Loop
        loop = Loop("L1", "scroll", "scroll", {"speed": 1.0}, {}, d, lambda: 0.0)
        d.start(loop)
        for _ in range(1000):          # 10 s at 100 Hz
            t["v"] += 0.01
            d.tick(loop)
        self.assertAlmostEqual(sink.total, 120 * 10, delta=1.0)    # 1 notch/s x 120 units, to within a unit
        self.assertTrue(all(abs(x) < 5 for x in sink.deltas))       # small steps, never a jump
        loop.params["dir"] = -1
        before = sink.total
        for _ in range(100):
            t["v"] += 0.01
            d.tick(loop)
        self.assertAlmostEqual(sink.total, before - 120, delta=1.0)

    def test_stall_does_not_jump(self):
        t = {"v": 0.0}
        sink = FakeInput()
        d = nativescroll.NativeScrollDriver(lambda: sink, monotonic=lambda: t["v"])
        from loops.runtime import Loop
        loop = Loop("L1", "scroll", "scroll", {"speed": 4.0}, {}, d, lambda: 0.0)
        d.start(loop)
        t["v"] += 30
        d.tick(loop)
        self.assertLess(sink.total, 4 * 120 * 0.3)

    def test_speed_change_applies_next_tick(self):
        t = {"v": 0.0}
        sink = FakeInput()
        d = nativescroll.NativeScrollDriver(lambda: sink, monotonic=lambda: t["v"])
        from loops.runtime import Loop
        loop = Loop("L1", "scroll", "scroll", {"speed": 1.0}, {}, d, lambda: 0.0)
        d.start(loop)
        loop.params.update(d.adjust(loop, "faster"))
        t["v"] += 0.2
        d.tick(loop)
        self.assertAlmostEqual(sink.total, 1.4 * 120 * 0.2, delta=1.0)


class Safe(unittest.TestCase):
    def test_takeover_stops_input_loop_but_not_after_own_input(self):
        pt = {"v": (100, 100)}
        sink = FakeInput()
        reg, emit, clock = mk(FakeBridge(up=False), sink=sink, pointer=lambda: pt["v"])
        reg.start({"kind": "scroll"})
        l = reg.list()[0]
        sf = reg.safety
        sf._takeover()
        clock.advance(0.2)
        sf.own_input()
        clock.advance(0.2)
        pt["v"] = (400, 300)
        reg.poll()
        self.assertTrue(reg.active())           # within the 1.5 s grace after Nimbus's own input
        clock.advance(2.0)
        reg.poll()
        pt["v"] = (700, 500)
        clock.advance(0.2)
        reg.poll()
        self.assertEqual(l.why, "you took the mouse")

    def test_game_mode_pauses_then_resumes_input_loops_only(self):
        game = {"v": True}
        sink = FakeInput()
        reg, emit, clock = mk(FakeBridge(up=False), sink=sink, game_mode=lambda: game["v"])
        l = reg.start({"kind": "scroll"})
        reg.poll()
        self.assertEqual((l.state, l.why), ("paused", "game mode"))
        game["v"] = False
        clock.advance(1.1)                       # the game probe is cached for 1 s
        reg.poll()
        self.assertEqual(l.state, "running")
        reg.stop_all("x")

    def test_blur_and_window_closed(self):
        cur = {"w": "0xa", "alive": True}
        sink = FakeInput()
        reg, emit, clock = mk(FakeBridge(up=False), sink=sink, active_window=lambda: cur["w"],
                              window_alive=lambda a: cur["alive"])
        l = reg.start({"kind": "scroll", "window": "0xa"})
        reg.poll()
        self.assertTrue(reg.active())
        cur["w"] = "0xb"
        clock.advance(0.3)                       # the focus probe is cached for 0.25 s
        reg.poll()
        self.assertTrue(reg.active())            # flicker grace
        clock.advance(1.0)
        reg.poll()
        self.assertEqual(l.why, "you switched away")
        l2 = reg.start({"kind": "scroll", "window": "0xa"})
        cur["alive"] = False
        clock.advance(0.6)                       # the window-alive probe is cached for 0.5 s
        reg.poll()
        self.assertEqual(l2.why, "the window closed")

    def test_kind_defaults(self):
        reg, *_ = mk(FakeBridge())
        l = reg.start({"kind": "watch", "params": {"text": "done"}})
        self.assertEqual(l.limits["max_s"], 28800)
        s = reg.start({"kind": "scroll"})
        self.assertIn("blur", s.limits["stop_on"])
        self.assertEqual(s.limits["max_s"], 1800)
        reg.stop_all("x")


class Hold(unittest.TestCase):
    def test_keep_awake_never_injects_and_releases(self):
        class P:
            terminated = False
            def terminate(self): P.terminated = True
        reg, *_ = mk(FakeBridge())
        reg.drivers["keep_awake"] = lambda: hold.KeepAwakeDriver(spawn=lambda: P(), platform="linux")
        l = reg.start({"kind": "keep_awake"})
        self.assertFalse(l.driver.injects_input)
        reg.stop(l)
        self.assertTrue(P.terminated)

    def test_hold_volume_restores(self):
        vol = {"v": 80}
        reg, *_ = mk(FakeBridge(), volume_get=lambda: vol["v"], volume_set=lambda x: vol.update(v=x))
        l = reg.start({"kind": "hold_volume", "params": {"level": 20}})
        time.sleep(0.05)
        self.assertEqual(vol["v"], 20)
        reg.stop(l)
        self.assertEqual(vol["v"], 80)


class Action(unittest.TestCase):
    def test_start_and_control(self):
        reg, *_ = mk(FakeBridge())
        r = action.run({"do": "loop", "kind": "scroll", "name": "read", "params": {"speed": "slow"}}, reg)
        self.assertIn("started read", r)
        self.assertIn("a loop named", action.run({"do": "loop", "kind": "scroll", "name": "read"}, reg))
        action.run({"do": "loop", "op": "faster", "id": "read"}, reg)
        self.assertEqual(reg.find("read").params["speed"], 0.7)
        self.assertIn("read", action.run({"do": "loop", "op": "list"}, reg))
        action.run({"do": "loop", "op": "stop", "id": "read"}, reg)
        self.assertFalse(reg.active())
        self.assertIn("could not", action.run({"do": "loop", "kind": "warp"}, reg))


if __name__ == "__main__":
    unittest.main()
