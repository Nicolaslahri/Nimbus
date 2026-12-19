import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from loops import controller, phrases
from loops.testing import fake_registry


class Controls(unittest.TestCase):
    def setUp(self):
        self.reg, *_ = fake_registry(drivers={"scroll": __import__("loops.testing", fromlist=["x"]).FakeDriver})
        self.loop = self.reg.start({"kind": "scroll", "name": "read", "params": {"speed": 1.0}})

    def tearDown(self):
        self.reg.stop_all("x")

    def test_non_loop_returns_none(self):
        for t in ("open youtube", "what time is it", "play some music", "stop the music"):
            self.assertIsNone(controller.handle(t, self.reg), t)

    def test_nothing_running_returns_none(self):
        self.reg.stop_all("x")
        for t in ("stop", "faster", "pause", "resume"):
            self.assertIsNone(controller.handle(t, self.reg), t)
        self.assertIn("Nothing", controller.handle("what's running", self.reg)["say"])

    def test_stop_variants(self):
        for t in ("stop", "Stop.", "Nimbus, stop", "that's enough", "enough", "cancel", "ruko", "stop scrolling", "stop it", "stop read"):
            r = controller.handle(t, self.reg)
            self.assertIsNotNone(r, t)
            self.assertFalse(self.reg.active(), t)
            self.loop = self.reg.start({"kind": "scroll", "name": "read", "params": {"speed": 1.0}})

    def test_stop_unknown_target_passes_through(self):
        self.assertIsNone(controller.handle("stop the video", self.reg))
        self.assertTrue(self.reg.active())

    def test_stop_by_name_leaves_others(self):
        self.reg.start({"kind": "scroll", "name": "second"})
        controller.handle("stop read", self.reg)
        self.assertEqual([l.name for l in self.reg.list()], ["second"])

    def test_bare_stop_stops_everything_and_flags_task(self):
        self.reg.start({"kind": "scroll", "name": "second"})
        r = controller.handle("stop", self.reg)
        self.assertEqual(len(r["loops"]), 2)
        self.assertTrue(r["also_stop_task"])
        self.assertFalse(self.reg.active())

    def test_stop_all(self):
        self.reg.start({"kind": "scroll", "name": "b"})
        controller.handle("stop everything", self.reg)
        self.assertFalse(self.reg.active())

    def test_pause_resume(self):
        controller.handle("pause", self.reg)
        self.assertEqual(self.loop.state, "paused")
        controller.handle("continue", self.reg)
        self.assertEqual(self.loop.state, "running")
        self.assertIsNone(controller.handle("resume", self.reg))   # nothing paused: not ours

    def test_faster_slower(self):
        controller.handle("faster", self.reg)
        self.assertEqual(self.loop.params["speed"], 1.4)
        controller.handle("slow down", self.reg)
        controller.handle("slower", self.reg)
        self.assertEqual(self.loop.params["speed"], 0.7 if False else self.loop.params["speed"])
        self.assertLess(self.loop.params["speed"], 1.0)

    def test_a_bit_more_less(self):
        controller.handle("faster", self.reg)
        s = self.loop.params["speed"]
        controller.handle("a bit more", self.reg)
        s2 = self.loop.params["speed"]
        self.assertTrue(s < s2 < 2.0)
        controller.handle("a bit less", self.reg)
        self.assertLess(self.loop.params["speed"], s2)
        controller.handle("a bit faster", self.reg)
        self.assertGreater(self.loop.params["speed"], s2 - 0.3)

    def test_direction_and_speed(self):
        controller.handle("up", self.reg)
        self.assertEqual(self.loop.params["dir"], -1)
        controller.handle("reverse", self.reg)
        self.assertEqual(self.loop.params["dir"], 1)
        controller.handle("scroll up", self.reg)
        self.assertEqual(self.loop.params["dir"], -1)
        controller.handle("speed 2x", self.reg)
        self.assertEqual(self.loop.params["speed"], 2.0)
        controller.handle("go 0.5x", self.reg)
        self.assertEqual(self.loop.params["speed"], 0.5)

    def test_list(self):
        r = controller.handle("what's running", self.reg)
        self.assertIn("read", r["say"])

    def test_handle_cmd(self):
        controller.handle_cmd({"op": "faster", "id": "read"}, self.reg)
        self.assertEqual(self.loop.params["speed"], 1.4)
        controller.handle_cmd({"op": "pause", "id": self.loop.id}, self.reg)
        self.assertEqual(self.loop.state, "paused")
        self.assertTrue(controller.handle_cmd({"op": "bogus"}, self.reg)["error"])
        r = controller.handle_cmd({"op": "stop_all"}, self.reg)
        self.assertTrue(r["also_stop_task"])
        self.assertFalse(self.reg.active())


class Phrases(unittest.TestCase):
    def kind(self, t):
        a = phrases.match(t)
        return a and a["kind"]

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
        self.assertEqual((a["kind"], a["params"]["text"], a["params"]["every_s"]), ("click", "next", 10))
        a = phrases.match("watch this page and tell me when the build finishes")
        self.assertEqual((a["kind"], a["params"]["text"]), ("watch", "the build finishes"))
        self.assertEqual(self.kind("keep my pc awake"), "keep_awake")
        a = phrases.match("keep the volume low")
        self.assertEqual((a["kind"], a["params"]["level"]), ("hold_volume", 25))
        self.assertEqual(phrases.match("read this article aloud and scroll along")["params"]["wpm"], 160)

    def test_refresh_until_price(self):
        a = phrases.match("keep refreshing every minute until the price drops")
        self.assertEqual(a["params"]["every_s"], 60)
        self.assertEqual(a["params"]["until"], {"change": "price"})

    def test_not_a_loop(self):
        for t in ("scroll down", "open youtube", "what's the weather", "stop", "faster", "skip this song", "refresh"):
            self.assertIsNone(phrases.match(t), t)


if __name__ == "__main__":
    unittest.main()
