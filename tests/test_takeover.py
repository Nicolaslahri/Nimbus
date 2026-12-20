import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import verify
import time
import unittest
from unittest import mock

import takeover
from takeover import Gate, MouseWatch


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def later(fn, delay=0.05):
    th = threading.Timer(delay, fn)
    th.start()
    return th


class GateStates(unittest.TestCase):
    def test_states(self):
        g = Gate()
        self.assertEqual(g.state, "running")
        g.step_mode(True)
        self.assertEqual(g.state, "stepping")
        g.pause("x")
        self.assertEqual(g.state, "paused")
        g.resume()
        self.assertEqual(g.state, "stepping")

    def test_pause_blocks_until_resume(self):
        g = Gate()
        g.pause("r")
        th = later(g.resume)
        t0 = time.time()
        self.assertTrue(g.wait_turn(2))
        self.assertGreaterEqual(time.time() - t0, 0.04)
        th.join()

    def test_timeout_while_paused(self):
        g = Gate()
        g.pause()
        self.assertFalse(g.wait_turn(0.05))
        self.assertEqual(g.before_action("s1", "l", timeout=0.05), "timeout")

    def test_stop_wins_over_resume(self):
        g = Gate()
        g.pause()
        later(g.stop, 0.03)
        self.assertFalse(g.wait_turn(2))
        g.resume()
        self.assertFalse(g.wait_turn(0.01))
        self.assertEqual(g.before_action("s1", "l"), "stop")

    def test_pause_emits_once(self):
        ev = []
        g = Gate(emit=lambda e, d: ev.append((e, d)))
        self.assertTrue(g.pause("You moved the mouse"))
        self.assertFalse(g.pause("again"))
        g.resume()
        self.assertEqual(ev, [("paused", {"reason": "You moved the mouse"}), ("resumed", {})])
        self.assertEqual(g.pauses, 1)

    def test_not_running_without_pause(self):
        self.assertEqual(Gate().before_action("s1", "l"), "go")


class MouseWatchTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.pos = Clock(), [(500, 500)]
        self.gate = Gate()
        self.w = MouseWatch(self.gate, lambda: self.pos[0], self.clock)

    def test_first_sample_only_anchors(self):
        self.w.poll()
        self.assertFalse(self.gate.paused)

    def test_agent_move_ignored_inside_grace(self):
        self.w.poll()
        self.w.note_agent_move(900, 300)
        self.pos[0] = (900, 300)
        self.clock.t += 0.05
        self.w.poll()
        self.assertFalse(self.gate.paused)

    def test_agent_move_then_still_at_target(self):
        self.w.poll()
        self.w.note_agent_move(900, 300)
        self.pos[0] = (901, 299)
        self.clock.t += 0.5
        self.w.poll()
        self.assertFalse(self.gate.paused)

    def test_user_move_pauses(self):
        self.w.poll()
        self.w.note_agent_move(900, 300)
        self.pos[0] = (900, 300)
        self.clock.t += 0.5
        self.w.poll()
        self.pos[0] = (700, 300)
        self.clock.t += 0.03
        self.w.poll()
        self.assertTrue(self.gate.paused)
        self.assertEqual(self.gate.reason, "You moved the mouse")

    def test_tolerance(self):
        self.w.poll()
        self.pos[0] = (506, 494)    # exactly 6 px: still ours
        self.clock.t += 1
        self.w.poll()
        self.assertFalse(self.gate.paused)
        self.pos[0] = (507, 500)    # 7 px: somebody moved it
        self.w.poll()
        self.assertTrue(self.gate.paused)

    def test_resume_starts_clean(self):
        self.w.poll()
        self.pos[0] = (100, 100)
        self.clock.t += 1
        self.w.poll()
        self.assertTrue(self.gate.paused)
        self.pos[0] = (120, 140)    # still steering while paused
        self.w.poll()
        self.gate.resume()
        self.clock.t += 1
        self.w.poll()
        self.assertFalse(self.gate.paused)

    def test_unreadable_pointer(self):
        self.w.read_pos = lambda: None
        self.w.poll()
        self.assertFalse(self.gate.paused)


class StepMode(unittest.TestCase):
    def run_steps(self, g, labels, answers):
        """Run stub actions through the gate the way Task.run_actions does; answers feed the 'bar'."""
        events, ran = [], []
        g._emit = lambda ev, d: (events.append((ev, d["label"] if ev == "step_wait" else None)), self.answer(g, answers))
        for i, label in enumerate(labels):
            v = g.before_action(f"s{i}", label)
            if v == "stop":
                break
            if v == "go":
                events.append(("run", label))
                ran.append(label)
        return events, ran

    def answer(self, g, answers):
        if answers:
            choice = answers.pop(0)
            later(lambda: g.answer_step(choice), 0.02)

    def test_label_shown_before_each_action_runs(self):
        events, ran = self.run_steps(Gate(True), ["Click A", "Type B"], ["next", "next"])
        self.assertEqual(events, [("step_wait", "Click A"), ("run", "Click A"),
                                  ("step_wait", "Type B"), ("run", "Type B")])
        self.assertEqual(ran, ["Click A", "Type B"])

    def test_skip_and_stop(self):
        events, ran = self.run_steps(Gate(True), ["a", "b", "c"], ["skip", "next", "stop"])
        self.assertEqual(ran, ["b"])
        self.assertEqual([e for e in events if e[0] == "step_wait"], [("step_wait", "a"), ("step_wait", "b"), ("step_wait", "c")])

    def test_no_wait_when_step_mode_off(self):
        events, ran = self.run_steps(Gate(False), ["a", "b"], [])
        self.assertEqual(ran, ["a", "b"])
        self.assertFalse([e for e in events if e[0] == "step_wait"])

    def test_stop_unblocks_waiting_step(self):
        g = Gate(True)
        later(g.stop, 0.03)
        self.assertEqual(g.before_action("s1", "x"), "stop")

    def test_turning_step_mode_off_releases_waiting_step(self):
        g = Gate(True)
        later(lambda: g.step_mode(False), 0.03)
        self.assertEqual(g.before_action("s1", "x"), "go")

    def test_pause_while_step_waits_then_next(self):
        g = Gate(True)

        def go():
            g.pause("p")
            g.answer_step("next")
            later(g.resume, 0.03)
        later(go, 0.03)
        self.assertEqual(g.before_action("s1", "x"), "go")

    def test_wrong_id_ignored(self):
        g = Gate(True)
        later(lambda: (g.answer_step("next", "other"), g.answer_step("skip", "s1")), 0.03)
        self.assertEqual(g.before_action("s1", "x"), "skip")


class Commands(unittest.TestCase):
    def test_parse_voice(self):
        for w, want in (("pause", "pause"), ("Wait.", "pause"), ("hold on", "pause"), ("continue", "resume"),
                        ("go on", "resume"), ("next", "next"), ("skip it", "skip"), ("open spotify", None)):
            self.assertEqual(takeover.parse_voice(w), want, w)

    def test_step_phrases(self):
        self.assertTrue(takeover.wants_step_mode("do it step by step"))
        self.assertTrue(takeover.wants_step_mode("One step at a time please"))
        self.assertFalse(takeover.wants_step_mode("open spotify"))

    def test_handle_cmd(self):
        g = Gate()
        self.assertTrue(takeover.handle_cmd(g, {"cmd": "pause"}))
        self.assertTrue(g.paused)
        self.assertTrue(takeover.handle_cmd(g, {"cmd": "resume"}))
        self.assertFalse(g.paused)
        takeover.handle_cmd(g, {"cmd": "step_mode", "on": True})
        self.assertTrue(g.step)
        self.assertFalse(takeover.handle_cmd(g, {"cmd": "run"}))

    def test_voice_pause_and_resume(self):
        g = Gate()
        self.assertTrue(takeover.handle_voice(g, "pause"))
        self.assertTrue(g.paused)
        self.assertTrue(takeover.handle_voice(g, "resume"))
        self.assertFalse(g.paused)
        self.assertFalse(takeover.handle_voice(g, "next"))   # nothing waiting


class TaskIntegration(unittest.TestCase):
    """run_actions with a real Task shell and stub actions."""

    def make(self, step=False):
        import nimbusd
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.stopped, t.why, t.n = False, "", 0
        t.cv = threading.Condition()
        t.gate = Gate(step)
        t.dry = False
        t.recorded, t.rec_secret = [], False
        t.budget = verify.Budget(40, 3)   # Task.__init__ makes these; the shell skips it
        t.point = lambda a: None
        t.label = lambda a: a["do"]
        t.ran = []
        t.act = lambda a, w: t.ran.append(a["do"]) or "ok"
        t.brain = None
        return nimbusd, t

    def test_paused_task_runs_nothing_until_resume(self):
        nimbusd, t = self.make()
        t.gate.pause("You moved the mouse")
        out = []
        with mock.patch.object(nimbusd, "emit"):
            th = threading.Thread(target=lambda: out.extend(t.run_actions([{"do": "a"}, {"do": "b"}], [])))
            th.start()
            time.sleep(0.1)
            self.assertEqual(t.ran, [])
            t.gate.resume()
            th.join(2)
        self.assertEqual(t.ran, ["a", "b"])

    def test_stop_while_paused(self):
        nimbusd, t = self.make()
        t.gate.pause()
        with mock.patch.object(nimbusd, "emit"):
            th = threading.Thread(target=lambda: t.run_actions([{"do": "a"}], []))
            th.start()
            time.sleep(0.05)
            t.stop("stopped")
            th.join(2)
        self.assertFalse(th.is_alive())
        self.assertEqual(t.ran, [])

    def test_step_mode_order(self):
        nimbusd, t = self.make(step=True)
        log = []

        def fake_emit(ev, d):
            log.append(ev)
            if ev == "step_wait":
                later(lambda: t.gate.answer_step("skip" if d["label"] == "b" else "next"), 0.02)
        t.gate._emit = fake_emit
        with mock.patch.object(nimbusd, "emit", side_effect=fake_emit):
            res = t.run_actions([{"do": "a"}, {"do": "b"}, {"do": "c"}], [])
        self.assertEqual(t.ran, ["a", "c"])
        self.assertEqual(log[0], "step_wait")
        self.assertIn("skipped by the user", res[1])
        self.assertLess(log.index("step_wait"), log.index("step"))


if __name__ == "__main__":
    unittest.main()
