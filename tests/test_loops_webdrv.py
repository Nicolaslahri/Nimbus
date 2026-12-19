import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import webdrv
from loops.runtime import LoopError, LoopRegistry, SPEED_LADDER
from loops.testing import FakeBridge, FakeClock, FakeEmit, FakeInput


def mk(bridge, native_factory=None):
    clock = FakeClock()
    reg = LoopRegistry(emit=FakeEmit(), clock=clock, drivers={})
    webdrv.register(reg, bridge, native_factory)
    return reg, clock


class FakeRegistry:
    """Just what on_event touches."""
    def __init__(self, loop):
        self.loop, self.calls, self.notes = loop, [], []

    def find(self, sel):
        return self.loop if sel == self.loop.id else None

    def stop(self, loop, why="stopped"):
        self.calls.append(("stop", why))

    def pause(self, loop, why="paused"):
        self.calls.append(("pause", why))
        loop.state, loop.why = "paused", why

    def resume(self, loop):
        self.calls.append(("resume",))
        loop.state, loop.why = "running", ""

    def note(self, text, id=None):
        self.notes.append(text)

    def _event(self, *a, **k):
        self.calls.append(("event", a[0]))


class Start(unittest.TestCase):
    def test_all_kinds_registered_with_wire_names(self):
        b = FakeBridge()
        reg, _ = mk(b)
        self.assertTrue({"scroll", "skip_ads", "refresh", "click_every", "watch_page", "click", "watch"} <= set(reg.drivers))
        for kind, wire in (("click_every", "click"), ("watch_page", "watch"), ("scroll", "scroll"), ("refresh", "refresh")):
            b.calls.clear()
            l = reg.start({"kind": kind})
            self.assertEqual(b.calls[0][1]["kind"], wire)
            reg.stop(l)

    def test_start_sends_params_maxms_and_pins_tab(self):
        b = FakeBridge()
        b.results["loop_start"] = {"tab": 42}
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll", "params": {"speed": "slowly"}, "limits": {"max_s": 90}})
        op, kw = b.calls[0]
        self.assertEqual(op, "loop_start")
        self.assertEqual((kw["id"], kw["maxMs"], kw["params"]["speed"], kw["tab"]), (l.id, 90000, 0.5, None))
        self.assertEqual(l.tab, 42)
        reg.stop(l)

    def test_provided_tab_is_sent(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "skip_ads", "tab": 9})
        self.assertEqual(b.calls[0][1]["tab"], 9)
        reg.stop(l)

    def test_px_per_s_converted(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll", "params": {"speedPxPerSec": webdrv.SLOW_PX_PER_S}})
        self.assertAlmostEqual(b.calls[0][1]["params"]["speed"], 40 / 120, places=5)
        self.assertNotIn("speedPxPerSec", b.calls[0][1]["params"])
        self.assertEqual(webdrv.px_to_speed(webdrv.NORMAL_PX_PER_S), 1.0)
        self.assertEqual(webdrv.px_to_speed(webdrv.FAST_PX_PER_S), 400 / 120)
        reg.stop(l)

    def test_extension_error_reply_is_a_loop_error(self):
        b = FakeBridge()
        b.results["loop_start"] = {"error": "no active tab"}
        reg, _ = mk(b)
        with self.assertRaises(LoopError):
            reg.start({"kind": "skip_ads"})
        self.assertFalse(reg.active())


class Errors(unittest.TestCase):
    def test_not_connected_says_so(self):
        reg, _ = mk(FakeBridge(up=False))
        with self.assertRaises(LoopError) as c:
            reg.start({"kind": "refresh"})
        self.assertEqual(str(c.exception), "browser extension not connected")

    def test_not_connected_raised_by_call(self):
        b = FakeBridge()
        b.fail["loop_start"] = RuntimeError("the browser extension is not connected")
        reg, _ = mk(b)
        with self.assertRaises(LoopError) as c:
            reg.start({"kind": "click_every"})
        self.assertIn("browser extension not connected", str(c.exception))

    def test_scroll_falls_back_to_native(self):
        sink = FakeInput()

        class Nat:
            label, icon, adjustable = "scrolling", "scroll", True
            started = False

            def start(self, loop): Nat.started = True
            def tick(self, loop): return 1.0
            def stop(self, loop, why): sink.close()
        reg, _ = mk(FakeBridge(up=False), Nat)
        l = reg.start({"kind": "scroll"})
        self.assertTrue(Nat.started and l.driver.injects_input)
        reg.stop(l)
        self.assertTrue(sink.closed)

    def test_start_timeout_is_a_loop_error_and_cleans_up(self):
        b = FakeBridge()
        b.fail["loop_start"] = TimeoutError("the browser did not answer loop_start")
        reg, _ = mk(b)
        with self.assertRaises(LoopError):
            reg.start({"kind": "scroll"})
        self.assertIn("loop_stop", b.ops())
        self.assertFalse(reg.active())

    def test_timeout_on_adjust_stops_loop(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll"})
        b.fail["loop_set"] = TimeoutError("slow")
        reg.adjust(None, "faster")
        self.assertEqual((l.state, l.why), ("done", "the browser stopped answering"))
        self.assertNotIn("loop_stop", b.ops())

    def test_timeout_on_pause_stops_loop(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "click_every"})
        b.fail["loop_set"] = TimeoutError("slow")
        reg.pause(l)
        self.assertEqual(l.state, "done")

    def test_browser_vanishing_mid_loop_stops_it(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll"})
        b.fail["loop_set"] = RuntimeError("the browser extension is not connected")
        reg.adjust(None, "slower")
        self.assertEqual(l.why, "browser extension not connected")


class Control(unittest.TestCase):
    def setUp(self):
        self.b = FakeBridge()
        self.reg, _ = mk(self.b)
        self.l = self.reg.start({"kind": "scroll", "params": {"speed": 1.0}})
        self.b.calls.clear()

    def tearDown(self):
        self.reg.stop_all("x")

    def last_patch(self):
        op, kw = self.b.calls[-1]
        self.assertEqual((op, kw["id"]), ("loop_set", self.l.id))
        return kw["patch"]

    def test_faster_slower_follow_the_ladder_immediately(self):
        self.reg.adjust(None, "faster")
        self.assertEqual(self.last_patch(), {"speed": 1.4})
        self.reg.adjust(None, "slower")
        self.reg.adjust(None, "slower")
        self.assertEqual(self.last_patch(), {"speed": 0.7})
        self.assertEqual(self.l.params["speed"], 0.7)

    def test_ladder_clamps(self):
        self.l.params["speed"] = SPEED_LADDER[-1]
        self.reg.adjust(None, "faster")
        self.assertEqual(self.last_patch(), {"speed": SPEED_LADDER[-1]})

    def test_reverse_flips_dir(self):
        self.reg.adjust(None, "reverse")
        self.assertEqual(self.last_patch(), {"dir": -1})
        self.reg.adjust(None, "reverse")
        self.assertEqual(self.last_patch(), {"dir": 1})

    def test_more_less_are_half_steps(self):
        self.reg.adjust(None, "faster")
        self.reg.adjust(None, "more")
        sp = self.last_patch()["speed"]
        self.assertTrue(1.4 < sp < 2.0)
        self.reg.adjust(None, "less")
        self.assertLess(self.last_patch()["speed"], sp)

    def test_set_number_word_and_px(self):
        self.reg.adjust(None, "set", 2.0)
        self.assertEqual(self.last_patch(), {"speed": 2.0})
        self.reg.adjust(None, "set", "slow")
        self.assertEqual(self.last_patch(), {"speed": 0.5})
        self.reg.adjust(None, "set", {"speedPxPerSec": 60})
        self.assertEqual(self.last_patch(), {"speed": 0.5})

    def test_no_model_and_no_extra_round_trips(self):
        self.reg.adjust(None, "faster")
        self.assertEqual(self.b.ops(), ["loop_set"])

    def test_pause_resume_stop_map(self):
        self.reg.pause(self.l)
        self.assertEqual(self.last_patch(), {"paused": True})
        self.reg.resume(self.l)
        self.assertEqual(self.last_patch(), {"paused": False})
        self.reg.stop(self.l, "enough")
        op, kw = self.b.calls[-1]
        self.assertEqual((op, kw["id"], kw["why"]), ("loop_stop", self.l.id, "enough"))

    def test_non_adjustable_kind_ignores_adjust(self):
        l = self.reg.start({"kind": "skip_ads"})
        self.b.calls.clear()
        self.assertIsNone(self.reg.adjust(l.id, "faster"))
        self.assertEqual(self.b.calls, [])

    def test_click_every_speeds_up(self):
        l = self.reg.start({"kind": "click_every", "params": {"every_s": 10}})
        self.b.calls.clear()
        self.reg.adjust(l.id, "faster")
        self.assertEqual(self.b.calls[-1][1]["patch"], {"speed": 1.4})

    def test_reverse_not_sent_for_non_scroll(self):
        l = self.reg.start({"kind": "refresh"})
        self.b.calls.clear()
        self.reg.adjust(l.id, "reverse")
        self.assertEqual(self.b.calls, [])


class Keepalive(unittest.TestCase):
    def test_tick_is_quiet_until_20s(self):
        b = FakeBridge()
        reg, clock = mk(b)
        l = reg.start({"kind": "scroll"})
        b.calls.clear()
        d = l.driver.tick(l)
        self.assertEqual(b.calls, [])
        self.assertTrue(0 < d <= webdrv.PING_S)
        clock.advance(10)
        l.driver.tick(l)
        self.assertEqual(b.calls, [])
        reg.stop(l)

    def test_tick_pings_after_20s_and_keeps_loop(self):
        b = FakeBridge()
        reg, clock = mk(b)
        l = reg.start({"kind": "scroll"})
        b.results["loop_list"] = {"loops": [{"id": l.id}]}
        clock.advance(21)
        self.assertEqual(l.driver.tick(l), webdrv.PING_S)
        self.assertIn("loop_list", b.ops())
        self.assertEqual(l.state, "running")
        reg.stop(l)

    def test_lost_page_stops_loop(self):
        b = FakeBridge()
        reg, clock = mk(b)
        l = reg.start({"kind": "scroll"})
        b.results["loop_list"] = {"loops": []}
        clock.advance(21)
        l.driver.tick(l)
        self.assertEqual((l.state, l.why), ("done", "the page closed"))
        self.assertNotIn("loop_stop", b.ops())

    def test_unanswered_ping_is_not_a_loss(self):
        b = FakeBridge()
        reg, clock = mk(b)
        l = reg.start({"kind": "scroll"})
        b.fail["loop_list"] = TimeoutError("x")
        clock.advance(21)
        l.driver.tick(l)
        self.assertEqual(l.state, "running")
        reg.stop(l)

    def test_pinger_handle_checks_all(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll"})
        b.results["loop_list"] = {"loops": []}
        webdrv._pingers[id(b)].tick()
        self.assertEqual(l.why, "the page closed")


class Events(unittest.TestCase):
    def setUp(self):
        self.b = FakeBridge()
        self.reg, _ = mk(self.b)

    def tearDown(self):
        self.reg.stop_all("x")

    def test_ended_page_end(self):
        l = self.reg.start({"kind": "scroll"})
        webdrv.on_event(self.reg, {"loop": {"id": l.id, "type": "ended", "why": "page end"}})
        self.assertEqual((l.state, l.why), ("done", "page end"))
        self.assertNotIn("loop_stop", self.b.ops())

    def test_tab_closed_reason_kept(self):
        l = self.reg.start({"kind": "scroll"})
        webdrv.on_event(self.reg, {"loop": {"id": l.id, "type": "ended", "why": "the tab closed"}})
        self.assertEqual(l.why, "the tab closed")

    def test_takeover(self):
        l = self.reg.start({"kind": "scroll"})
        webdrv.on_event(self.reg, {"loop": {"id": l.id, "type": "takeover"}})
        self.assertEqual(l.why, "you took over")

    def test_hidden_stops_if_blur_else_pauses_without_echo(self):
        a = self.reg.start({"kind": "scroll", "limits": {"stop_on": ["blur"]}})
        webdrv.on_event(self.reg, {"loop": {"id": a.id, "type": "hidden"}})
        self.assertEqual(a.why, "you switched away")
        s = self.reg.start({"kind": "skip_ads", "limits": {"stop_on": []}})
        self.b.calls.clear()
        webdrv.on_event(self.reg, {"loop": {"id": s.id, "type": "hidden"}})
        self.assertEqual((s.state, s.why), ("paused", "tab hidden"))
        self.assertEqual(self.b.calls, [])         # the page paused itself, no loop_set sent back
        webdrv.on_event(self.reg, {"loop": {"id": s.id, "type": "visible"}})
        self.assertEqual(s.state, "running")
        self.assertEqual(self.b.calls, [])
        self.reg.pause(s)                           # a normal pause is sent
        self.assertEqual(self.b.calls[-1][0], "loop_set")

    def test_error_and_stats_and_match(self):
        l = self.reg.start({"kind": "refresh"})
        webdrv.on_event(self.reg, {"loop": {"id": l.id, "type": "tick", "stats": {"reloads": 3, "ticks": 3}}})
        self.assertEqual(l.to_dict()["detail"], "3 refreshes")
        self.assertEqual(l.ticks, 3)
        webdrv.on_event(self.reg, {"loop": {"id": l.id, "type": "error", "why": "boom"}})
        self.assertEqual(l.why, "error: boom")

    def test_unknown_or_missing_id_ignored(self):
        l = self.reg.start({"kind": "scroll"})
        webdrv.on_event(self.reg, {"loop": {"id": "nope", "type": "ended"}})
        webdrv.on_event(self.reg, {"loop": {"type": "ended"}})      # no id must not hit the newest loop
        webdrv.on_event(self.reg, {"nonsense": 1})
        webdrv.on_event(self.reg, {"loop": "x"})
        self.assertEqual(l.state, "running")

    def test_with_fake_registry(self):
        class L:
            id, limits, stats, ticks, state, why = "L1", {"stop_on": []}, {}, 0, "running", ""
            driver = webdrv.PageDriver(FakeBridge(), "scroll")
        fr = FakeRegistry(L())
        webdrv.on_event(fr, {"loop": {"id": "L1", "type": "ended", "why": "page end"}})
        webdrv.on_event(fr, {"loop": {"id": "L1", "type": "takeover"}})
        webdrv.on_event(fr, {"loop": {"id": "L1", "type": "hidden"}})
        webdrv.on_event(fr, {"loop": {"id": "L1", "type": "match", "why": "Found: sale"}})
        self.assertEqual(fr.calls[0], ("stop", "page end"))
        self.assertEqual(fr.calls[1], ("stop", "you took over"))
        self.assertEqual(fr.calls[2], ("pause", "tab hidden"))
        self.assertEqual(fr.notes, ["Found: sale"])


class Status(unittest.TestCase):
    def test_scroll_detail_shows_px_per_s(self):
        b = FakeBridge()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll", "params": {"speed": 1.0}})
        self.assertEqual(l.to_dict()["detail"], "120 px/s")
        reg.stop(l)


if __name__ == "__main__":
    unittest.main()


class Timeouts(unittest.TestCase):
    def test_stop_and_set_never_wait_long_on_the_browser(self):
        seen = {}

        class B(FakeBridge):
            def call(self, op, timeout=12, **kw):
                seen[op] = timeout
                return super().call(op, timeout=timeout, **kw)
        b = B()
        reg, _ = mk(b)
        l = reg.start({"kind": "scroll", "params": {"speed": 1.0}})
        reg.adjust(l, "faster")
        reg.stop(l, "x")
        self.assertLessEqual(seen["loop_stop"], 0.2)       # stoppable within 200 ms even if the browser hangs
        self.assertLessEqual(seen["loop_set"], 3.0)
        self.assertLessEqual(seen["loop_start"], 6.0)       # the registry lock is held while starting
