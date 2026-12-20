"""Old words must not come back over a new command (r31). Real shell/shell.qml (Linux) and windows/bar.qml (Windows), offscreen,
fed daemon lines in order with their run ids: the newest command owns the orb; a late say/card/exit of an older run goes to the
history only; nothing is replayed after a restart; a spent reply does not return. Run alone, never the whole suite:
QT_QPA_PLATFORM=offscreen PYTHONPATH=. python3 -m unittest tests.test_stale_text"""
import json, pathlib, sys, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests" / "morph"))
sys.path.insert(0, str(ROOT / "tests"))
try:
    import PySide6.QtQuick  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False
if HAVE:
    import shell_harness as H
    import win_bloom_harness as W


def line(ev, data=None, run=None):
    o = {"ev": ev, "data": data}
    if run is not None:
        o["run"] = run
        if isinstance(data, dict):
            o["data"] = {**data, "run": run}
    return "root.onClient(JSON.stringify(%s))" % json.dumps(o)


class Sources(unittest.TestCase):
    def test_both_hosts_use_the_run_gate_the_same_way(self):
        for f in ("shell/shell.qml", "windows/bar.qml"):
            src = (ROOT / f).read_text(encoding="utf-8")
            for needle in ('import "bloom/RunGate.js" as RunGate', "RunGate.command(root.runGate)", "RunGate.ack(", "RunGate.say(",
                           "RunGate.card(", "RunGate.exitIsCurrent(", "function clearOldAnswer()", "function daemonLost()", "id: trayFade"):
                self.assertIn(needle, src, f + ": " + needle)
            self.assertIn("root.sayText = \"\"; root.errorText = \"\"; foldTimer.restart()", src, f + ": a faded reply is spent")

    def test_the_daemon_stamps_a_task_thread_with_its_own_run(self):
        src = (ROOT / "nimbusd.py").read_text(encoding="utf-8")
        self.assertIn("FB.bind(", src)
        self.assertIn('emit("ack", {"run": run, "side": bool(busy)})', src)


class DaemonStamps(unittest.TestCase):
    """feedback.py: a task thread keeps its own run on everything it says, so the bar can tell a late line of an older run."""
    def test_a_bound_thread_keeps_its_run_after_a_newer_one_began(self):
        import threading
        sys.path.insert(0, str(ROOT))
        import feedback
        fb = feedback.Feedback(sink=None)
        out = {}
        a = fb.begin("AAAA")
        started, go = threading.Event(), threading.Event()

        def task_a():
            fb.bind(a)
            started.set(); go.wait(5)
            out["late"] = fb.stamp("say", "A's late reply")
            out["card"] = fb.stamp("card", {"type": "answer", "text": "x"})
            fb.unbind()
        t = threading.Thread(target=task_a); t.start(); started.wait(5)
        b = fb.begin("BBBB")                                    # the user said something new: B is live now
        out["other"] = fb.stamp("say", "said from the command loop")
        go.set(); t.join()
        self.assertEqual(out["late"]["run"], "AAAA", "the late say still says it is A's")
        self.assertEqual(out["card"]["data"]["run"], "AAAA")
        self.assertEqual(out["other"]["run"], b, "an unbound thread speaks for the live run, as before")
        self.assertEqual(fb.stamp("say", {"run": "QQQQ"})["data"]["run"], "QQQQ", "an explicit run still wins")
        fb.end(b)


class Spec:
    """The same story on both hosts: `feed(ev, data, run)` puts one daemon line in; the rest is read off the host."""

    def history(self):
        return json.loads(self.expr("JSON.stringify(root.bloomStageForTests().modesObj.history.map(h => h.text))"))

    def feed(self, ev, data=None, run=None):
        raise NotImplementedError

    # (a) a new heard replaces the old answer at once
    def check_new_heard_clears_the_old_answer(self):
        self.feed("ack", {}, "A")
        self.feed("say", "Here is the old answer.", "A")
        self.feed("card", {"type": "answer", "text": "old card"}, "A")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "Here is the old answer.")
        self.expr_exec("root.busy = true")                                  # the old run is still going when the user speaks
        self.feed("heard", {"addressed": True, "request": "play the first video", "text": "play the first video"})
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "", "the old reply is gone the moment the user speaks")
        self.assertIsNone(self.expr("root.card"), "so is the old card")
        self.assertNotIn(self.beat(), ("reply", "an-answer"))

    # (b) the older run's late words
    def check_a_late_say_of_an_older_run_never_takes_the_pill(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.settle()
        self.assertTrue(self.expr("root.busy"))
        self.feed("say", "A's late reply", "A")
        self.feed("card", {"type": "answer", "text": "A's late card"}, "A")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "", "the newest command owns the orb")
        self.assertIsNone(self.expr("root.card"))
        self.assertEqual(self.beat(), "thinking")
        self.assertIn("A's late reply", self.history(), "it is kept in the history")
        self.assertIn("A's late card", self.history())
        self.assertIsNone(self.expr("root.bloomStageForTests().modesObj.current"), "and it is not a toast either")
        self.feed("say", "B's own reply", "B")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "B")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "B's own reply")
        self.assertEqual(self.beat(), "reply")

    def check_an_older_exit_does_not_end_the_newest_run(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.feed("exit", {"ok": False, "outcome": "stopped"}, "A")          # A's second exit, late
        self.settle()
        self.assertTrue(self.expr("root.busy"), "B is still running")
        self.assertEqual(self.beat(), "thinking")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "B")
        self.settle()
        self.assertFalse(self.expr("root.busy"))

    def check_with_nothing_newer_running_the_late_say_shows_briefly(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "B")
        self.settle()
        self.feed("say", "A took a while.", "A")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "A took a while.", "nothing newer is running: it may show")
        self.assertLessEqual(self.expr("root.trayFadeMsForTests()"), 4000, "but only for a moment")

    # (c) bursts
    def check_nothing_is_replayed_after_a_restart(self):
        self.feed("ack", {}, "A")
        self.feed("say", "Before the restart.", "A")
        self.settle()
        self.expr_exec("root.daemonLost()")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "", "a restart wipes what the old daemon said")
        self.feed("say", "Replayed old reply", "")
        self.feed("card", {"type": "answer", "text": "replayed card"}, "")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "")
        self.assertIsNone(self.expr("root.card"))
        self.assertIn("Replayed old reply", self.history())
        self.feed("ready", {"models": []})
        self.feed("say", "Hello again.", "")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "Hello again.", "once the daemon says ready, lines are live")

    def check_the_same_reply_twice_is_one(self):
        self.feed("ack", {}, "A")
        self.feed("say", "Playing the first video.", "A")
        self.settle()
        self.expr_exec("root.trayShown = false")
        self.feed("say", "Playing the first video.", "A")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "Playing the first video.")
        self.assertFalse(self.expr("root.trayShown"), "the repeat did not raise the pill again")

    def check_the_same_words_for_two_commands_are_two_replies(self):
        self.expr_exec("root.send('what is done')")
        self.feed("ack", {}, "A")
        self.feed("say", "Done.", "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.settle()
        self.expr_exec("root.send('and now')")
        self.feed("ack", {}, "B")
        self.feed("say", "Done.", "B")
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "Done.", "the second command's answer is shown even when the words are the same")

    def check_a_burst_of_notices_is_not_a_queue_of_toasts(self):
        for i in range(7):
            self.feed("usage_alert", {"text": "Notice %d" % i})
        self.settle()
        self.assertLessEqual(self.expr("root.bloomStageForTests().modesObj.pending.length"), 2)
        self.assertEqual(self.expr("root.bloomStageForTests().modesObj.current.text"), "Notice 0")
        self.assertEqual(self.expr("root.bloomStageForTests().modesObj.history.length"), 7, "all of them are in the history")
        self.expr_exec("(function (m) { const old = Date.now() - 60000; m.pending = m.pending.map(n => Object.assign({}, n, { at: old })); m.advance() })(root.bloomStageForTests().modesObj)")
        self.assertIsNone(self.expr("root.bloomStageForTests().modesObj.current"), "a notice that waited too long is dropped, not shown late")

    def check_a_notice_of_an_older_run_while_a_newer_one_runs_is_history_only(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.feed("notice", {"kind": "extension", "text": "A's late notice"}, "A")
        self.feed("notice", {"kind": "extension", "text": "B's notice"}, "B")
        self.settle()
        self.assertEqual(self.expr("root.bloomStageForTests().modesObj.current.text"), "B's notice")
        self.assertIn("A's late notice", self.history())

    def check_a_spent_reply_does_not_come_back_when_a_card_ends(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "B")
        self.feed("say", "Sunny in Lisbon.", "A")                            # late, nothing newer running: brief (4 s)
        self.settle()
        self.assertEqual(self.expr("root.sayText"), "Sunny in Lisbon.")
        self.pump(4600)
        self.assertEqual(self.expr("root.sayText"), "", "the reply had its time and is spent")
        self.feed("card", {"type": "weather", "place": "Porto", "temp": 20, "cond": "Sunny", "high": 22, "low": 14})
        self.settle()
        self.assertEqual(self.beat(), "weather")
        self.expr_exec("root.card = null")
        self.settle()
        self.assertNotEqual(self.beat(), "reply", "the old reply is not under the card waiting to reappear")
        self.assertEqual(self.expr("root.sayText"), "")

    def check_the_last_request_words_are_not_the_next_listening(self):
        self.expr_exec("root.send('play the first video')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.settle()
        self.assertEqual(self.expr("root.partial"), "")
        self.expr_exec("root.followUp = true")
        self.settle()
        self.assertEqual(self.beat(), "listening")
        self.assertEqual(self.expr("root.bloomStageForTests().beat.text"), "Go ahead, I’m listening.")

    def check_an_older_runs_history_answer_does_not_open_the_history_page(self):
        self.expr_exec("root.send('first thing')")
        self.feed("ack", {}, "A")
        self.feed("exit", {"ok": True, "outcome": "done", "verified": True}, "A")
        self.expr_exec("root.send('second thing')")
        self.feed("ack", {}, "B")
        self.feed("history", {"items": [], "total": 0, "open": True}, "A")
        self.settle()
        self.assertFalse(self.opened_history())


@unittest.skipUnless(HAVE, "PySide6 not installed")
class LinuxShell(Spec, unittest.TestCase):
    def setUp(self):
        self.h = H.Harness()
        self.h.exec("root.loadingModel = false; root.lstate = 'listening'")
        self.h.pump(300)
        del H.WARNINGS[:]

    def tearDown(self):
        self.h.close()

    def feed(self, ev, data=None, run=None):
        self.h.exec(line(ev, data, run))

    def expr(self, e):
        return self.h.run(e)

    def expr_exec(self, e):
        self.h.exec(e)

    def pump(self, ms):
        self.h.pump(ms)

    def settle(self):
        for _ in range(20):
            self.h.exec("root.bloomStageForTests().step(1/30)"); self.h.pump(6)
        self.h.pump(300)

    def beat(self):
        return self.h.run("root.bloomStageForTests().beatId")

    def opened_history(self):
        return self.h.run("root.page === 7 && root.showSettings === true")

    def test_a_new_heard_replaces_the_old_answer_at_once(self): self.check_new_heard_clears_the_old_answer()
    def test_a_late_say_of_an_older_run_never_takes_the_pill(self): self.check_a_late_say_of_an_older_run_never_takes_the_pill()
    def test_an_older_exit_does_not_end_the_newest_run(self): self.check_an_older_exit_does_not_end_the_newest_run()
    def test_with_nothing_newer_running_the_late_say_shows_briefly(self): self.check_with_nothing_newer_running_the_late_say_shows_briefly()
    def test_nothing_is_replayed_after_a_restart(self): self.check_nothing_is_replayed_after_a_restart()
    def test_the_same_reply_twice_is_one(self): self.check_the_same_reply_twice_is_one()
    def test_the_same_words_for_two_commands_are_two_replies(self): self.check_the_same_words_for_two_commands_are_two_replies()
    def test_a_burst_of_notices_is_not_a_queue_of_toasts(self): self.check_a_burst_of_notices_is_not_a_queue_of_toasts()
    def test_a_notice_of_an_older_run_is_history_only(self): self.check_a_notice_of_an_older_run_while_a_newer_one_runs_is_history_only()
    def test_a_spent_reply_does_not_come_back_when_a_card_ends(self): self.check_a_spent_reply_does_not_come_back_when_a_card_ends()
    def test_the_last_request_words_are_not_the_next_listening(self): self.check_the_last_request_words_are_not_the_next_listening()
    def test_an_older_runs_history_does_not_open_the_page(self): self.check_an_older_runs_history_answer_does_not_open_the_history_page()


@unittest.skipUnless(HAVE, "PySide6 not installed")
class WindowsBar(Spec, W.Host):
    def feed(self, ev, data=None, run=None):
        self.bridge.feed(ev, data, run)
        W.spin(30)

    def expr(self, e):
        return self.js(e)[0]

    def expr_exec(self, e):
        self.js(e)

    def pump(self, ms):
        W.spin(ms)

    def settle(self):
        for _ in range(20):
            W.QMetaObject.invokeMethod(self.stage(), "step", W.Qt.DirectConnection, W.Q_ARG("QVariant", 1 / 30))
            W.spin(8)
        W.spin(300)

    def beat(self):
        return self.stage().property("beatId")

    def test_a_new_heard_replaces_the_old_answer_at_once(self): self.check_new_heard_clears_the_old_answer()
    def test_a_late_say_of_an_older_run_never_takes_the_pill(self): self.check_a_late_say_of_an_older_run_never_takes_the_pill()
    def test_an_older_exit_does_not_end_the_newest_run(self): self.check_an_older_exit_does_not_end_the_newest_run()
    def test_nothing_is_replayed_after_a_restart(self): self.check_nothing_is_replayed_after_a_restart()
    def test_a_burst_of_notices_is_not_a_queue_of_toasts(self): self.check_a_burst_of_notices_is_not_a_queue_of_toasts()
    def test_a_spent_reply_does_not_come_back_when_a_card_ends(self): self.check_a_spent_reply_does_not_come_back_when_a_card_ends()


if __name__ == "__main__":
    unittest.main()
