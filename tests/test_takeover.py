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
    """A moved mouse is only noted; it never pauses the Gate. Only yield_to_user (real input) waits."""

    def setUp(self):
        self.clock, self.pos = Clock(), [(500, 500)]
        self.gate = Gate()
        self.said = []
        self.w = MouseWatch(self.gate, lambda: self.pos[0], self.clock, say=self.said.append, sleep=self.tick)

    def tick(self, dt):
        self.clock.t += dt

    def test_first_sample_only_anchors(self):
        self.w.poll()
        self.assertFalse(self.w.user_busy())

    def test_agent_move_ignored_inside_grace(self):
        self.w.poll()
        self.w.note_agent_move(900, 300)
        self.pos[0] = (900, 300)
        self.clock.t += 0.05
        self.w.poll()
        self.assertFalse(self.w.user_busy())

    def test_tolerance(self):
        self.w.poll()
        self.pos[0] = (506, 494)    # exactly 6 px: still ours
        self.clock.t += 1
        self.w.poll()
        self.assertFalse(self.w.user_busy())
        self.pos[0] = (507, 500)    # 7 px: somebody moved it
        self.w.poll()
        self.assertTrue(self.w.user_busy())

    def test_user_move_never_pauses_the_gate(self):
        events = []
        self.gate._emit = lambda ev, d: events.append(ev)
        self.w.poll()
        self.pos[0] = (100, 100)
        self.clock.t += 1
        self.w.poll()
        self.assertTrue(self.w.user_busy())
        self.assertFalse(self.gate.paused)
        self.assertEqual(self.gate.before_action("s1", "think", timeout=0.1), "go")   # thinking / shell / API steps carry on
        self.assertEqual(events, [])

    def test_real_input_with_a_still_mouse_goes_straight_through(self):
        self.w.poll()
        t0 = self.clock.t
        self.w.yield_to_user()
        self.assertEqual(self.clock.t, t0)
        self.assertEqual(self.said, [])

    def test_real_input_waits_for_the_user_to_stop_then_carries_on(self):
        self.w.poll()
        self.pos[0] = (100, 100)
        self.clock.t += 0.5
        t0 = self.clock.t
        self.w.yield_to_user()                 # returns by itself: nobody clicks "Carry on"
        self.assertGreaterEqual(self.clock.t - t0, 1.0)
        self.assertLess(self.clock.t - t0, 2.0)
        self.assertEqual(self.said, [takeover.WAIT_LINE])
        self.assertFalse(self.gate.paused)

    def test_keeps_waiting_while_the_mouse_keeps_moving(self):
        self.w.poll()
        n = [0]

        def sleep(dt):
            self.clock.t += dt
            n[0] += 1
            if n[0] < 100:                      # still moving for ~3 s
                self.pos[0] = (self.pos[0][0] + 20, 500)
        self.w.sleep = sleep
        self.pos[0] = (100, 500)
        self.w.yield_to_user()
        self.assertGreaterEqual(n[0], 100)
        self.assertEqual(len(self.said), 1, "one short line, not one per poll")

    def test_stop_ends_the_wait(self):
        self.w.poll()
        self.pos[0] = (100, 100)
        self.clock.t += 0.1
        self.w.sleep = lambda dt: (self.tick(dt), self.gate.stop())
        with self.assertRaises(RuntimeError):
            self.w.yield_to_user()

    def test_explicit_stop_before_input(self):
        self.gate.stop()
        with self.assertRaises(RuntimeError):
            self.w.yield_to_user()

    def test_a_mouse_that_never_rests_gives_up(self):
        self.w.limit = 5
        self.w.poll()

        def sleep(dt):
            self.clock.t += dt
            self.pos[0] = (self.pos[0][0] + 20, 500)
        self.w.sleep = sleep
        self.pos[0] = (100, 500)
        with self.assertRaises(RuntimeError):
            self.w.yield_to_user()

    def test_unreadable_pointer(self):
        self.w.read_pos = lambda: None
        self.w.poll()
        self.w.yield_to_user()
        self.assertFalse(self.gate.paused)

    def test_explicit_pause_still_pauses(self):
        self.assertTrue(self.gate.pause("Paused"))
        self.assertEqual(self.gate.before_action("s1", "x", timeout=0.05), "timeout")


class HandsYield(unittest.TestCase):
    """Only Hands methods that send real pointer/key input call the hook; dry runs never do."""

    def test_real_input_calls_hook_dry_does_not(self):
        import desktop
        calls = []
        h = desktop.Hands(True)
        h.before_input = lambda: calls.append(1)
        h.move(1, 2); h.click(); h.keys("a"); h.type("x"); h.scroll(1)
        self.assertEqual(calls, [])
        h.dry = False
        with mock.patch.object(desktop, "run"), mock.patch.object(desktop, "dispatch"), mock.patch.object(desktop.time, "sleep"):
            for fn in (lambda: h.move(1, 2), h.click, lambda: h.keys("a"), lambda: h.type("x"), lambda: h.scroll(1), lambda: h.button(True)):
                fn()
        self.assertEqual(len(calls), 6)

    def test_hook_raising_blocks_the_input(self):
        import desktop
        h = desktop.Hands(False)
        h.before_input = mock.Mock(side_effect=RuntimeError("stopped"))
        with mock.patch.object(desktop, "run") as run, mock.patch.object(desktop, "dispatch") as disp:
            with self.assertRaises(RuntimeError):
                h.click()
        run.assert_not_called()
        disp.assert_not_called()

    def test_windows_hands_is_wrapped_too(self):
        import desktop
        calls = []
        h = desktop._WinHands(False)
        h.before_input = lambda: calls.append(1)
        with mock.patch.object(desktop, "_win_send_mouse"), mock.patch.object(h, "_btn"), mock.patch.object(desktop.time, "sleep"):
            h.move(1, 2)
            h.click()
        self.assertEqual(len(calls), 2)

    def test_task_wires_the_watch_to_the_hands(self):
        import nimbusd
        with open(nimbusd.__file__, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("self.hands.before_input = self.watch.yield_to_user", src)


class BreakIt(unittest.TestCase):
    """Review round: a click never lands on the user's pointer, Stop races, held buttons, Windows drag."""

    def setUp(self):
        self.clock, self.pos = Clock(), [(500, 500)]
        self.gate = Gate()
        self.w = MouseWatch(self.gate, lambda: self.pos[0], self.clock, sleep=self.tick)

    def tick(self, dt):
        self.clock.t += dt

    def moved_by_user(self, to):
        self.pos[0] = to
        self.clock.t += 0.3
        self.w.poll()

    def test_stop_during_last_wait_blocks_input(self):
        self.w.poll(); self.moved_by_user((900, 900))
        calls = []

        def sleep(dt):
            self.clock.t += dt
            if self.clock.t - self.w.user_at > 1.4:
                self.gate.stop()
        self.w.sleep = sleep
        with self.assertRaises(RuntimeError):
            self.w.yield_to_user()

    def test_pause_during_wait_holds_input_until_resume(self):
        self.w.poll(); self.moved_by_user((900, 900))
        self.gate.pause("user")
        later(self.gate.resume, 0.05)
        self.w.sleep = lambda dt: setattr(self.clock, "t", self.clock.t + dt)
        t0 = time.time()
        self.w.yield_to_user()
        self.assertGreaterEqual(time.time() - t0, 0.04)

    def test_displaced_flag_cleared_by_agent_move(self):
        self.w.poll(); self.moved_by_user((900, 900))
        self.assertTrue(self.w.displaced)
        self.w.note_agent_move(10, 10)
        self.assertFalse(self.w.displaced)

    def _hands(self, cls_name):
        import desktop
        h = getattr(desktop, cls_name)(False)
        h.before_input = self.w.yield_to_user
        h.on_move = self.w.note_agent_move
        return desktop, h

    def test_click_after_user_grabbed_mouse_goes_back_to_target(self):
        import desktop
        for name in ("Hands", "_WinHands"):
            self.setUp()
            desk, h = self._hands(name)
            moves = []
            with mock.patch.object(desk, "run"), mock.patch.object(desk, "dispatch", side_effect=lambda c: moves.append(c)), \
                    mock.patch.object(desk, "_win_send_mouse", side_effect=lambda x, y: moves.append((x, y))), \
                    mock.patch.object(h, "_btn", create=True), mock.patch.object(desk.time, "sleep"):
                self.w.poll()
                h.move(200, 300)
                self.clock.t += 0.5
                self.pos[0] = (800, 800)      # the user grabs the mouse after we aimed
                self.clock.t += 0.3
                self.w.poll()
                moves.clear()
                h.click()
            self.assertTrue(moves, name)      # re-aimed at (200, 300) before the click
            self.assertIn("x=200,y=300" if name == "Hands" else (200, 300),
                          [m if name != "Hands" else m[m.index("x="):m.index("}")] for m in moves], name)
            self.assertFalse(self.w.displaced)

    def test_release_never_waits_and_nothing_waits_while_button_held(self):
        desk, h = self._hands("_WinHands")
        calls = []
        h.before_input = lambda: calls.append(1)
        with mock.patch.object(desk, "_win_send_mouse"), mock.patch.object(desk, "_win_input"), \
                mock.patch.object(desk, "_win_mouse_item"), mock.patch.object(h, "_btn"), mock.patch.object(desk.time, "sleep"):
            h.button(True)
            self.assertEqual(len(calls), 1)
            h.move(5, 5); h.scroll(1)
            h.button(False)
            self.assertEqual(len(calls), 1)    # held: no waiting, so the user cannot drag with our button
            h.button(True)
            self.assertEqual(len(calls), 2)

    def test_release_resets_held_flag(self):
        desk, h = self._hands("Hands")
        calls = []
        h.before_input = lambda: calls.append(1)
        with mock.patch.object(desk, "run"):
            h.button(True)
            h.release()
            h.keys("a")
        self.assertEqual(len(calls), 2)

    def test_windows_stroke_tells_the_watcher(self):
        desk, h = self._hands("_WinHands")
        self.w.poll()
        with mock.patch.object(desk, "_win_send_mouse"), mock.patch.object(h, "_btn"), mock.patch.object(desk.time, "sleep"):
            h.stroke([(100, 100), (600, 100)])
        self.assertEqual(self.w.anchor, (600, 100))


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
