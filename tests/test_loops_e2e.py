"""End to end, no model: phrase -> action -> registry -> controller, with the real parts installed over a fake
browser bridge, fake clock and fake pointer."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import loops
from loops import action, controller, phrases
from loops.testing import FakeBridge, FakeClock, FakeEmit


def boot(pointer=None):
    clock, emit, bridge = FakeClock(), FakeEmit(), FakeBridge()
    pt = {"v": (100, 100)}
    reg = loops.install(emit=emit, bridge=bridge, clock=clock, pointer=pointer or (lambda: pt["v"]),
                        active_window=lambda: "0x1", window_alive=lambda w: True,
                        volume_get=lambda: 60, volume_set=lambda v: None)
    return reg, clock, emit, bridge, pt


def say(reg, text):
    a = phrases.match(text)
    assert a, text
    return action.run(a["actions"][0] if "actions" in a else a, reg)


def last_loop_state(emit):
    snaps = [e for e in emit.events if e.get("ev") == "loops"]
    return snaps[-1]["loops"] if snaps else []


class EndToEnd(unittest.TestCase):
    def tearDown(self):
        getattr(self, "reg", None) and self.reg.stop_all("test over")

    def start(self, **kw):
        self.reg, self.clock, self.emit, self.bridge, self.pt = boot(**kw)
        return self.reg

    def test_scroll_faster_stop(self):
        reg = self.start()
        r = say(reg, "keep scrolling slowly")
        self.assertTrue(r["ok"], r)
        (l,) = reg.list()
        self.assertEqual(l.kind, "scroll")
        self.assertIn("loop_start", self.bridge.ops())   # the page runs it; the daemon is not in the loop
        slow = l.params["speed"]
        self.assertTrue(controller.handle("faster", reg))
        self.assertGreater(l.params["speed"], slow)       # instant, model-free
        n_before = len(self.bridge.calls)
        self.assertTrue(controller.handle("stop", reg))
        self.assertEqual(reg.list(), [])
        self.assertIn("loop_stop", self.bridge.ops()[n_before - 1:])
        self.assertEqual(last_loop_state(self.emit), [])  # the pill empties

    def test_pill_snapshot_while_running(self):
        reg = self.start()
        say(reg, "keep scrolling slowly")
        snap = last_loop_state(self.emit)
        self.assertEqual(len(snap), 1)
        for k in ("id", "name", "kind", "state"):
            self.assertIn(k, snap[0])

    def test_two_loops_at_once(self):
        reg = self.start()
        self.assertTrue(say(reg, "keep scrolling slowly")["ok"])
        self.assertTrue(say(reg, "keep skipping ads")["ok"])
        self.assertEqual({l.kind for l in reg.list()}, {"scroll", "skip_ads"})
        self.assertEqual(len({l.name for l in reg.list()}), 2)   # named apart
        self.assertEqual(len(last_loop_state(self.emit)), 2)
        self.assertTrue(controller.handle("stop", reg))           # bare stop with two = the brake for both
        self.assertEqual(reg.list(), [])

    def test_pill_command_stops_one(self):
        reg = self.start()
        say(reg, "keep scrolling slowly")
        say(reg, "keep skipping ads")
        a, b = reg.list()
        controller.handle_cmd({"cmd": "loop", "op": "stop", "id": a.id}, reg)
        self.assertEqual([l.id for l in reg.list()], [b.id])
        controller.handle_cmd({"cmd": "loop", "op": "stop_all"}, reg)
        self.assertEqual(reg.list(), [])

    def test_user_takes_mouse_stops_scroll(self):
        reg = self.start()
        say(reg, "keep scrolling slowly")
        reg.poll()
        self.clock.advance(0.5)
        self.pt["v"] = (400, 300)
        reg.poll()
        self.assertEqual(reg.list(), [])

    def test_ordinary_commands_pass_through(self):
        reg = self.start()
        self.assertFalse(controller.handle("faster", reg))   # nothing running: the model's, not ours
        self.assertFalse(controller.handle("open spotify", reg))

    def test_phrases_all_start(self):
        for t in ["keep scrolling slowly", "keep skipping ads", "keep clicking next every 10 seconds",
                  "keep refreshing this page every 30 seconds until the price drops", "keep my pc awake",
                  "keep the volume low while I'm on a call", "tell me when ffmpeg finishes"]:
            reg = self.start()
            r = say(reg, t)
            self.assertTrue(r["ok"], (t, r))
            reg.stop_all("test over")


if __name__ == "__main__":
    unittest.main()
