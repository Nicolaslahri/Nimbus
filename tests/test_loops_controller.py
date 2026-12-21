import os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from types import SimpleNamespace
from loops import controller, phrases
from loops.controller import Command, parse
from loops.testing import FakeDriver, fake_registry


class FakeReg:
    """Just the public registry API the controller may use; records every call."""
    def __init__(self, loops=(), adjustable=True):
        self._l = [SimpleNamespace(id=f"L{i+1}", name=n, kind=k, state=s, label=k, to_dict=lambda: {}) for i, (n, k, s) in enumerate(loops)]
        self.calls, self.notes, self.adj = [], [], adjustable

    def list(self): return list(self._l)
    def active(self): return bool(self._l)
    def recent_adjustable(self): return self._l[-1] if self._l and self.adj else None
    def note(self, text, id=None): self.notes.append(text)
    def _sel(self, sel): return [l for l in self._l if sel in (l.id, l.name)]
    def stop(self, sel=None, why=""): self.calls.append(("stop", sel)); return self._sel(sel)
    def stop_all(self, why=""): self.calls.append(("stop_all",)); return list(self._l)
    def pause(self, sel=None, why=""): self.calls.append(("pause", sel)); return [l for l in self._sel(sel) if l.state == "running"]
    def resume(self, sel=None): self.calls.append(("resume", sel)); return [l for l in self._sel(sel) if l.state == "paused"]
    def adjust(self, sel, op, amount=None): self.calls.append(("adjust", sel, op, amount)); return self._l[-1]


def one(state="running"): return FakeReg([("read", "scroll", state)])
def two(): return FakeReg([("read", "scroll", "running"), ("ads", "skip_ads", "running")])


class Parse(unittest.TestCase):
    def test_grammar(self):
        cases = {
            "stop": Command("stop"), "Stop!": Command("stop"), "nimbus stop": Command("stop"), "stop please": Command("stop"),
            "ok stop it": Command("stop"), "that's enough": Command("stop"), "enough": Command("stop"), "ruko": Command("stop"),
            "bas": Command("stop"), "bas karo": Command("stop"), "cancel": Command("stop"), "hey nimbus, stop": Command("stop"),
            "stop all": Command("stop", all=True), "stop everything": Command("stop", all=True), "please stop all loops": Command("stop", all=True),
            "stop the scrolling": Command("stop", target="scrolling"), "stop scrolling please": Command("stop", target="scrolling"),
            "stop read": Command("stop", target="read"), "stop the music": Command("stop", target="music"),
            "pause": Command("pause"), "pause it": Command("pause", target="it"), "pause the scrolling": Command("pause", target="scrolling"),
            "resume": Command("resume"), "continue": Command("resume"), "resume the scroll": Command("resume", target="scroll"),
            "faster": Command("faster"), "go faster": Command("faster"), "speed up": Command("faster"), "make it faster": Command("faster"),
            "scroll faster please": Command("faster"), "tez karo": Command("faster"),
            "slower": Command("slower"), "slow down": Command("slower"), "slow it down": Command("slower"), "dheere": Command("slower"),
            "a bit faster": Command("faster", amount="half"), "a little slower": Command("slower", amount="half"),
            "slower a bit": Command("slower", amount="half"),
            "reverse": Command("reverse"), "go back": Command("reverse"), "other way": Command("reverse"),
            "a bit more": Command("more"), "a little less": Command("less"), "bit more": Command("more"),
            "speed 2x": Command("set", amount=2.0), "2x": Command("set", amount=2.0), "go 1.5x": Command("set", amount=1.5),
            "up": Command("dir", amount=-1), "scroll down": Command("dir", amount=1),
            "what's running": Command("list"), "what is running": Command("list"), "list loops": Command("list"),
        }
        for t, want in cases.items():
            self.assertEqual(parse(t), want, t)

    def test_not_controls(self):
        for t in ("scroll down a bit", "open youtube", "what time is it", "play some music", "scroll down 3 times", "go to sleep",
                  "stop", "", None, "keep scrolling slowly", "skip this song", "I want it faster than last time because the page is long and boring",
                  "x" * 500, "what's the weather", "set a timer for 5 minutes", "continue reading the article from the top and summarise it"):
            if t == "stop":
                continue   # grammar-wise it IS a control; handle() decides
            self.assertIsNone(parse(t), t)

    def test_never_slow(self):
        s = "stop " + "the " * 28 + "scroll"
        t0 = time.perf_counter()
        for _ in range(200):
            parse(s); parse("a" * 119)
        self.assertLess((time.perf_counter() - t0) / 400, 0.005)


class Handle(unittest.TestCase):
    def test_not_ours_returns_false(self):
        for t in ("open youtube", "what time is it", "stop the music", "stop the video", "scroll down a bit", "play something"):
            r = one()
            self.assertIs(controller.handle(t, r), False, t)
            self.assertEqual(r.calls, [], t)

    def test_nothing_running_bare_words_fall_through(self):
        for t in ("stop", "ruko", "pause", "faster", "slower", "a bit more", "reverse", "resume", "stop all", "speed 2x"):
            self.assertIs(controller.handle(t, FakeReg([])), False, t)

    def test_stop_single(self):
        r = one()
        res = controller.handle("stop", r)
        self.assertTrue(res)
        self.assertEqual(r.calls, [("stop", "L1")])
        self.assertTrue(res["also_stop_task"])

    def test_stop_with_several_means_all(self):
        r = two()
        self.assertTrue(controller.handle("stop", r))
        self.assertEqual(r.calls, [("stop_all",)])
        r = two()
        self.assertTrue(controller.handle("stop all", r))
        self.assertEqual(r.calls, [("stop_all",)])

    def test_hinglish_stop(self):
        for t in ("ruko", "bas", "bas karo"):
            r = one()
            self.assertTrue(controller.handle(t, r), t)
            self.assertEqual(r.calls, [("stop", "L1")], t)

    def test_stop_by_kind_then_name(self):
        r = two()
        self.assertTrue(controller.handle("stop the scrolling", r))
        self.assertEqual(r.calls, [("stop", "L1")])
        r = two()
        self.assertTrue(controller.handle("stop ads", r))
        self.assertEqual(r.calls, [("stop", "L2")])
        r = two()
        self.assertTrue(controller.handle("stop read", r))
        self.assertEqual(r.calls, [("stop", "L1")])

    def test_kind_beats_name(self):
        r = FakeReg([("scroll", "skip_ads", "running"), ("x", "scroll", "running")])   # a skip_ads loop NAMED scroll
        controller.handle("stop scrolling", r)
        self.assertEqual(r.calls, [("stop", "L2")])

    def test_stop_music_only_if_named_music(self):
        r = FakeReg([("music", "watch", "running"), ("read", "scroll", "running")])
        self.assertTrue(controller.handle("stop the music", r))
        self.assertEqual(r.calls, [("stop", "L1")])
        self.assertIs(controller.handle("stop the music", two()), False)

    def test_stop_it_is_most_recent(self):
        r = two()
        self.assertTrue(controller.handle("pause it", r))
        self.assertEqual(r.calls, [("pause", "L2")])

    def test_pause_resume(self):
        r = one()
        self.assertTrue(controller.handle("pause", r))
        self.assertEqual(r.calls, [("pause", "L1")])
        self.assertIs(controller.handle("continue", one()), False)   # nothing paused
        r = one("paused")
        self.assertTrue(controller.handle("continue", r))
        self.assertEqual(r.calls, [("resume", "L1")])
        r = FakeReg([("read", "scroll", "paused"), ("ads", "skip_ads", "running")])
        self.assertTrue(controller.handle("resume the scrolling", r))
        self.assertEqual(r.calls, [("resume", "L1")])
        self.assertIs(controller.handle("pause the music", one()), False)

    def test_adjust_goes_to_registry_with_no_target(self):
        r = one()
        controller.handle("faster", r)
        controller.handle("please slow down", r)
        controller.handle("a bit faster", r)
        controller.handle("reverse", r)
        controller.handle("a bit more", r)
        controller.handle("a bit less", r)
        controller.handle("speed 2x", r)
        controller.handle("up", r)
        # a plain faster/slower is two ladder rungs (a doubling): one ~1.4x rung was too small to notice live
        self.assertEqual(r.calls, [("adjust", None, "faster", None), ("adjust", None, "faster", None),
                                   ("adjust", None, "slower", None), ("adjust", None, "slower", None),
                                   ("adjust", None, "faster", "half"), ("adjust", None, "reverse", None),
                                   ("adjust", None, "more", None), ("adjust", None, "less", None),
                                   ("adjust", None, "set", 2.0), ("adjust", None, "set", {"dir": -1})])

    def test_adjust_needs_adjustable_loop(self):
        r = FakeReg([("keep", "keep_awake", "running")], adjustable=False)
        for t in ("faster", "a bit more", "reverse", "speed 2x"):
            self.assertIs(controller.handle(t, r), False, t)

    def test_list_speaks(self):
        said = []
        r = two()
        self.assertTrue(controller.handle("what's running", r, speak=said.append))
        self.assertEqual(len(said), 1)
        self.assertIn("read", said[0])
        self.assertIn("ads", said[0])
        said.clear()
        self.assertTrue(controller.handle("what's running", FakeReg([]), speak=said.append))
        self.assertIn("Nothing", said[0])

    def test_no_model_import(self):
        with open(controller.__file__) as f:
            src = f.read()
        for bad in ("anthropic", "urllib", "requests", "subprocess", "socket"):
            self.assertNotIn("import " + bad, src)


class RealRegistry(unittest.TestCase):
    def setUp(self):
        self.reg, *_ = fake_registry(drivers={"scroll": FakeDriver})
        self.loop = self.reg.start({"kind": "scroll", "name": "read", "params": {"speed": 1.0}})

    def tearDown(self):
        self.reg.stop_all("x")

    def test_ladder_and_half_steps(self):
        controller.handle("faster", self.reg)
        self.assertEqual(self.loop.params["speed"], 2.0)      # doubles
        controller.handle("slow down", self.reg)
        controller.handle("slower", self.reg)
        self.assertEqual(self.loop.params["speed"], 0.5)
        controller.handle("faster", self.reg)
        controller.handle("a bit more", self.reg)   # repeats the last 'faster' at half size
        self.assertGreater(self.loop.params["speed"], 1.0)
        self.assertLess(self.loop.params["speed"], 1.4)
        v = self.loop.params["speed"]
        controller.handle("a bit less", self.reg)
        self.assertLess(self.loop.params["speed"], v)

    def test_direction_and_speed(self):
        controller.handle("up", self.reg)
        self.assertEqual(self.loop.params["dir"], -1)
        controller.handle("reverse", self.reg)
        self.assertEqual(self.loop.params["dir"], 1)
        controller.handle("speed 2x", self.reg)
        self.assertEqual(self.loop.params["speed"], 2.0)

    def test_stop_pause_resume_real(self):
        controller.handle("pause", self.reg)
        self.assertEqual(self.loop.state, "paused")
        controller.handle("resume", self.reg)
        self.assertEqual(self.loop.state, "running")
        self.assertTrue(controller.handle("ruko", self.reg))
        self.assertFalse(self.reg.active())
        self.assertIs(controller.handle("stop", self.reg), False)   # nothing left: the Task's stop

    def test_handle_cmd(self):
        controller.handle_cmd({"op": "faster", "id": "read"}, self.reg)
        self.assertEqual(self.loop.params["speed"], 1.4)
        controller.handle_cmd({"op": "pause", "id": self.loop.id}, self.reg)
        self.assertEqual(self.loop.state, "paused")
        self.assertTrue(controller.handle_cmd({"op": "bogus"}, self.reg)["error"])
        r = controller.handle_cmd({"op": "stop_all"}, self.reg)
        self.assertTrue(r["also_stop_task"])
        self.assertFalse(self.reg.active())

    def test_handle_cmd_list_and_fake(self):
        self.assertIn("read", controller.handle_cmd({"op": "list"}, self.reg)["say"])
        self.assertIn("Nothing", controller.handle_cmd({"op": "list"}, FakeReg([]))["say"])


class Phrases(unittest.TestCase):
    def kind(self, t):
        a = phrases.match(t)
        return a and a["actions"][0]["kind"]

    def test_scroll(self):
        a = phrases.match("keep scrolling slowly until I say stop")
        self.assertEqual((a["do"], a["kind"], a["params"]["speed"]), ("loop", "scroll", 0.5))
        self.assertEqual(self.kind("Nimbus keep scrolling"), "scroll")
        self.assertEqual(phrases.match("keep scrolling up fast")["params"]["dir"], -1)
        self.assertEqual(phrases.match("keep scrolling for 10 minutes")["limits"]["max_s"], 600)
        self.assertEqual(self.kind("scroll slowly"), "scroll")

    def test_other_kinds(self):
        self.assertEqual(self.kind("keep skipping ads"), "skip_ads")
        a = phrases.match("keep refreshing this page every 30 seconds")
        self.assertEqual((a["kind"], a["params"]["every_s"]), ("refresh", 30))
        a = phrases.match("keep clicking next every 10 seconds")
        self.assertEqual((a["kind"], a["params"]["text"], a["params"]["every_s"]), ("click_every", "next", 10))
        a = phrases.match("watch this page and tell me when the build finishes")
        self.assertEqual((a["kind"], a["params"]["regex"]), ("watch_page", phrases.DONE_RX))
        self.assertEqual(self.kind("keep my pc awake"), "keep_awake")
        a = phrases.match("keep the volume low")
        self.assertEqual((a["kind"], a["params"]["level"]), ("volume_guard", 25))
        self.assertEqual(phrases.match("read this article aloud and scroll along")["params"]["wpm"], 160)

    def test_refresh_until_price(self):
        a = phrases.match("keep refreshing every minute until the price drops")
        self.assertEqual(a["params"]["every_s"], 60)
        self.assertEqual(a["params"]["until"], {"change": "price"})

    def test_not_a_loop(self):
        for t in ("scroll down", "open youtube", "what's the weather", "stop", "faster", "skip this song", "refresh"):
            self.assertIsNone(phrases.match(t), t)


class Targets(unittest.TestCase):
    def test_every_kind_has_a_word_and_resolves(self):
        from loops.testing import fake_registry, FakeDriver
        drivers = {k: FakeDriver for k in ("scroll", "click_every", "read_along", "watch_page", "watch_download", "volume_guard",
                                           "sleep_timer", "refresh", "keep_awake")}
        reg, clock, emit = fake_registry(drivers=drivers, max_loops=20)
        for k in drivers:
            reg.start({"kind": k})
        for word, kind in (("scrolling", "scroll"), ("clicking", "click_every"), ("reading", "read_along"),
                           ("watching", "watch_page"), ("the download", "watch_download"), ("volume", "volume_guard"),
                           ("the timer", "sleep_timer"), ("refreshing", "refresh"), ("awake", "keep_awake")):
            self.assertIn(kind, [l.kind for l in controller._resolve(reg, word)], word)
        reg.stop_all("x")

    def test_bare_pause_leaves_background_watchers_alone(self):
        from loops.testing import fake_registry, FakeDriver

        class Watcher(FakeDriver):
            adjustable = False
        reg, clock, emit = fake_registry(drivers={"w": Watcher})
        reg.start({"kind": "w"})
        self.assertIs(controller.handle("pause", reg), False)   # 'pause' is for the video, not the watcher
        reg.stop_all("x")


if __name__ == "__main__":
    unittest.main()
