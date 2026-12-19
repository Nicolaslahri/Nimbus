import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import tutor  # noqa: E402


def step(caption, x=100, y=100, label="Control"):
    return {"label": label, "caption": caption, "x": x, "y": y, "r": 40}


class StubBrain:
    """Replies from a script; records what it was asked."""
    def __init__(self, replies):
        self.replies, self.asked, self.closed = list(replies), [], False

    def ask(self, content, on_action=None):
        self.asked.append(content[-1]["text"])
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def close(self):
        self.closed = True


class StubHost:
    def __init__(self, brain, fingerprints=None, can_see=True):
        self.b, self.shown, self.cleared, self.agent_calls = brain, [], 0, []
        self.fp = 0
        self.can_see = can_see
        self.settles = 0

    def size(self): return (1920, 1080)
    def shot(self): return "jpg"
    def brain(self): return self.b
    def show(self, s, sid): self.shown.append(s["caption"])
    def clear(self): self.cleared += 1
    def fingerprint(self): return self.fp if self.can_see else None
    def changed(self, a, b): return a != b
    def settle(self): self.settles += 1
    def agent(self, text): self.agent_calls.append(text); self.fp += 1

    def screen_changes(self):
        self.fp += 1


class Events:
    def __init__(self):
        self.log, self.cv = [], threading.Condition()

    def __call__(self, ev, data):
        with self.cv:
            self.log.append((ev, data))
            self.cv.notify_all()

    def wait(self, pred, timeout=5):
        end = time.time() + timeout
        with self.cv:
            while not any(pred(e) for e in self.log):
                left = end - time.time()
                if left <= 0:
                    raise AssertionError(f"timed out; events: {self.log}")
                self.cv.wait(left)

    def says(self):
        return [d for e, d in self.log if e == "say"]

    def exits(self):
        return [d for e, d in self.log if e == "exit"]


def make(replies, **kw):
    brain = StubBrain(replies)
    host = StubHost(brain, can_see=kw.pop("can_see", True))
    ev = Events()
    w = tutor.Walkthrough(host, ev, "export this as a GIF", poll=0.01, **kw)
    return w, host, brain, ev


def shown(host, n, timeout=5):
    end = time.time() + timeout
    while len(host.shown) < n:
        assert time.time() < end, host.shown
        time.sleep(0.005)


class Parsing(unittest.TestCase):
    def test_start(self):
        self.assertEqual(tutor.match_start("Show me how to export this as a GIF"), "export this as a GIF")
        self.assertEqual(tutor.match_start("hey nimbus, show me how to crop an image."), "crop an image")
        self.assertEqual(tutor.match_start("walk me through setting up a VPN"), "setting up a VPN")
        self.assertIsNone(tutor.match_start("show me the weather"))
        self.assertIsNone(tutor.match_start("show me how to"))
        self.assertIsNone(tutor.match_start("how do I export"))

    def test_commands(self):
        for text, cmd in [("next", "next"), ("Nimbus, next step", "next"), ("done", "next"), ("go back", "back"),
                          ("repeat that", "repeat"), ("say that again", "repeat"), ("Do it for me!", "do_it"),
                          ("nimbus you do it", "do_it"), ("stop", "stop"), ("stop the walkthrough", "stop"),
                          ("I'm done", "stop")]:
            self.assertEqual(tutor.match_command(text), cmd, text)
        for text in ["open spotify", "next time remind me to call mum", "what is the weather in the next town today", ""]:
            self.assertIsNone(tutor.match_command(text), text)

    def test_caption_position_stays_on_screen(self):
        x, y = tutor.caption_pos(960, 500, 40, 1920, 1080)
        self.assertGreater(y, 500)
        x, y = tutor.caption_pos(960, 1050, 40, 1920, 1080)  # no room below: above the ring
        self.assertLess(y, 1050)
        x, y = tutor.caption_pos(5, 5, 40, 1920, 1080)
        self.assertGreaterEqual(x, 1920 * 0.15)

    def test_pixels_changed(self):
        a = bytes([0]) * 4000
        self.assertFalse(tutor.pixels_changed(a, a))
        self.assertTrue(tutor.pixels_changed(a, bytes([200]) * 4000))
        self.assertTrue(tutor.pixels_changed(a, bytes(10)))


class Loop(unittest.TestCase):
    def test_multi_step_walkthrough_completes_by_screen_changes(self):
        w, host, brain, ev = make([
            {"step": step("Click File")},
            {"step_done": True, "step": step("Click Export")},
            {"step_done": True, "step": step("Choose GIF")},
            {"step_done": True, "done": True, "say": "All done: your GIF is exported."},
        ])
        w.start()
        shown(host, 1)
        host.screen_changes()   # the user clicked File
        shown(host, 2)
        host.screen_changes()
        shown(host, 3)
        host.screen_changes()
        ev.wait(lambda e: e[0] == "exit" and e[1].get("ok") and w.finished == "done")
        w._thread.join(2)
        self.assertEqual(host.shown, ["Click File", "Click Export", "Choose GIF"])
        self.assertEqual([s["caption"] for s in w.history], ["Click File", "Click Export", "Choose GIF"])
        self.assertIn("All done: your GIF is exported.", ev.says())
        self.assertTrue(brain.closed)
        self.assertFalse(w.active)
        self.assertEqual(host.agent_calls, [])  # never acted by itself
        self.assertGreaterEqual(host.settles, 3)  # verified after the screen settled each time

    def test_wrong_change_is_corrected_not_advanced(self):
        w, host, brain, ev = make([
            {"step": step("Click File")},
            {"step_done": False, "say": "That opened Edit instead.", "step": step("Click File, not Edit", x=50)},
            {"step_done": True, "done": True, "say": "done"},
        ])
        w.start()
        shown(host, 1)
        host.screen_changes()
        shown(host, 2)
        self.assertEqual(w.history, [])
        self.assertEqual(w.corrections, 1)
        self.assertIn("That opened Edit instead.", ev.says())
        host.screen_changes()
        ev.wait(lambda e: e[0] == "exit" and w.finished == "done")
        self.assertEqual(len(w.history), 1)

    def test_no_screen_change_means_no_advance(self):
        w, host, brain, ev = make([{"step": step("Click File")}])
        w.start()
        shown(host, 1)
        time.sleep(0.15)
        self.assertEqual(len(brain.asked), 1)  # still waiting for the user
        w.stop()
        w._thread.join(2)
        self.assertEqual(w.finished, "stopped")

    def test_next_back_repeat(self):
        w, host, brain, ev = make([
            {"step": step("Click File")},
            {"step": step("Click Export")},            # next: user says done, no screen change
            {"step": step("Click File again")},        # back
        ], can_see=False)
        w.start()
        shown(host, 1)
        w.send("repeat")
        shown(host, 2)
        self.assertEqual(host.shown[1], "Click File")
        self.assertEqual(len(brain.asked), 1)  # repeat costs no model call
        w.send("next")
        shown(host, 3)
        self.assertEqual(host.shown[2], "Click Export")
        self.assertIn("user_says_done", brain.asked[1])
        w.send("back")
        shown(host, 4)
        self.assertIn("user_went_back", brain.asked[2])
        self.assertIn('"previous_step": "Click File"', brain.asked[2])
        self.assertEqual(w.history, [])  # stepped back: the first step is the open one again
        self.assertEqual(w.current["caption"], "Click File again")
        w.stop()
        w._thread.join(2)

    def test_back_on_first_step_stays(self):
        w, host, brain, ev = make([{"step": step("Click File")}], can_see=False)
        w.start()
        shown(host, 1)
        w.send("back")
        shown(host, 2)
        self.assertIn("This is the first step.", ev.says())
        self.assertEqual(len(brain.asked), 1)
        w.stop()
        w._thread.join(2)

    def test_do_it_for_me_runs_the_agent_for_one_step(self):
        w, host, brain, ev = make([
            {"step": step("Click Export")},
            {"step_done": True, "step": step("Choose GIF")},
        ], can_see=False)
        w.start()
        shown(host, 1)
        w.send("do_it")
        shown(host, 2)
        self.assertEqual(len(host.agent_calls), 1)
        self.assertIn("Click Export", host.agent_calls[0])
        self.assertIn("export this as a GIF", host.agent_calls[0])
        self.assertEqual([s["caption"] for s in w.history], ["Click Export"])
        w.stop()
        w._thread.join(2)

    def test_risky_step_needs_a_second_do_it(self):
        w, host, brain, ev = make([
            {"step": step("Click Send (careful)")},
            {"step_done": True, "done": True, "say": "sent"},
        ], can_see=False)
        w.start()
        shown(host, 1)
        w.send("do_it")
        ev.wait(lambda e: e[0] == "say" and "again to let me do it" in str(e[1]))
        self.assertEqual(host.agent_calls, [])
        w.send("do_it")
        ev.wait(lambda e: e[0] == "exit" and w.finished == "done")
        self.assertEqual(len(host.agent_calls), 1)

    def test_stop_clears_and_ends(self):
        w, host, brain, ev = make([{"step": step("Click File")}], can_see=False)
        w.start()
        shown(host, 1)
        w.send("stop")
        w._thread.join(2)
        self.assertEqual(w.finished, "stopped")
        self.assertGreaterEqual(host.cleared, 1)
        self.assertTrue(ev.exits()[-1]["ok"])

    def test_model_failure_ends_with_an_error(self):
        w, host, brain, ev = make([RuntimeError("boom"), RuntimeError("boom")])
        w.start()
        w._thread.join(3)
        self.assertEqual(w.finished, "error")
        self.assertFalse(ev.exits()[-1]["ok"])
        self.assertIn("boom", ev.exits()[-1]["error"])

    def test_bad_coordinates_end_cleanly(self):
        w, host, brain, ev = make([{"step": {"caption": "Click it", "x": "left"}}])
        w.start()
        w._thread.join(3)
        self.assertEqual(w.finished, "error")

    def test_step_limit(self):
        replies = [{"step": step("s0")}] + [{"step_done": True, "step": step(f"s{i}")} for i in range(1, 6)]
        w, host, brain, ev = make(replies, max_steps=2)
        w.start()
        shown(host, 1)
        w.send("next")
        shown(host, 2)
        w.send("next")
        w._thread.join(3)
        self.assertEqual(w.finished, "limit")

    def test_idle_timeout(self):
        t = [0.0]
        def clock():
            t[0] += 100
            return t[0]
        w, host, brain, ev = make([{"step": step("Click File")}], idle_timeout=250, clock=clock)
        w.start()
        w._thread.join(3)
        self.assertEqual(w.finished, "idle")


class Routing(unittest.TestCase):
    def setUp(self):
        self.ev = Events()
        self.daemon = mock.Mock(tutor=None)

    def test_start_then_commands_then_other_requests(self):
        host = StubHost(StubBrain([{"step": step("Click File")}]), can_see=False)
        with mock.patch.object(tutor, "NimbusHost", return_value=host):
            self.assertTrue(tutor.route(self.daemon, {"text": "show me how to export this as a GIF"}, self.ev, object))
            wt = self.daemon.tutor
            shown(host, 1)
            self.assertFalse(tutor.route(self.daemon, {"text": "open spotify"}, self.ev, object))  # normal request passes
            self.assertTrue(tutor.route(self.daemon, {"text": "repeat"}, self.ev, object))
            shown(host, 2)
            self.assertTrue(tutor.route(self.daemon, {"text": "stop"}, self.ev, object))
            wt._thread.join(2)
            self.assertFalse(wt.active)
            self.assertFalse(tutor.route(self.daemon, {"text": "next"}, self.ev, object))  # nothing open any more

    def test_dry_run_and_macos(self):
        self.assertFalse(tutor.route(self.daemon, {"text": "show me how to x", "mode": "dry-run"}, self.ev, object))
        with mock.patch.object(tutor.sys, "platform", "darwin"):
            self.assertTrue(tutor.route(self.daemon, {"text": "show me how to export"}, self.ev, object))
        self.assertIn("Linux and Windows", str(self.ev.says()))
        self.assertIsNone(self.daemon.tutor)


class NimbusHostChange(unittest.TestCase):
    def test_changed_by_window_or_pixels(self):
        px = bytes(4000)
        self.assertFalse(tutor.NimbusHost.changed(("a", "t", px), ("a", "t", px)))
        self.assertTrue(tutor.NimbusHost.changed(("a", "t", px), ("b", "t", px)))
        self.assertTrue(tutor.NimbusHost.changed(("a", "t", px), ("a", "t2", px)))
        self.assertTrue(tutor.NimbusHost.changed(("a", "t", px), ("a", "t", bytes([255]) * 4000)))


class HostShow(unittest.TestCase):
    def test_show_flies_pointer_then_draws_ring_and_caption(self):
        class FakeTask:
            def __init__(self, *a): self.screen = mock.Mock(iw=1920, ih=1080)
            def point(self, a): return [a["x"] / 2, a["y"] / 2]
            def drawing(self, a): return {"id": a["shape"], "shape": a["shape"], "text": a.get("text", "")}
        ev = Events()
        daemon = mock.Mock(screen=mock.Mock(iw=1920, ih=1080))
        with mock.patch.object(tutor.time, "sleep"):
            h = tutor.NimbusHost(daemon, ev, FakeTask)
            h.show({"label": "Export", "caption": "Click Export", "x": 400, "y": 200, "r": 40}, "w1")
            h.clear()
        kinds = [e for e, _ in ev.log]
        self.assertEqual(kinds, ["step", "draw", "draw", "draw"])
        self.assertEqual(ev.log[0][1]["points"], [[200.0, 100.0]])
        self.assertEqual([d["shape"] for e, d in ev.log[1:3]], ["circle", "text"])
        self.assertEqual(ev.log[3][1], {"clear": True})


if __name__ == "__main__":
    unittest.main()
