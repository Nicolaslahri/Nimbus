"""Filler noise ("Huh", "Mmm", "Alright", "okay") must not become a command or cancel a running task."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import filler  # noqa: E402
from converse import Converse  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class IsFiller(unittest.TestCase):
    def test_fillers(self):
        for t in ("Huh", "Mmm.", "Alright", "okay", "Uh, okay", "mm-hmm", "Thank you", "all right", "Hmm, alright?"):
            self.assertTrue(filler.is_filler(t), t)

    def test_real_requests_and_meaningful_words_are_not(self):
        for t in ("okay open youtube", "yes", "no", "stop", "wait", "please", "nimbus", "hey nimbus okay",
                  "what time is it", "go", "okay okay okay okay okay", ""):
            self.assertFalse(filler.is_filler(t), t)


class InTheFollowUpWindow(unittest.TestCase):
    def daemon(self, running=False):
        import nimbusd
        clock = Clock()
        conv = Converse(None, lambda e, d: None, clock)
        task = SimpleNamespace(_running=True, hear=lambda t: False, takeover_voice=lambda t: False,
                               stop=mock.Mock()) if running else None
        d = SimpleNamespace(task=task, jobs=SimpleNamespace(waiting=lambda: False), converse=conv, armed_until=0.0,
                            pending=None, last_task_end=clock.t - 3, bridge=mock.Mock(up=False), dict=None, goals=None,
                            tutor=None, loop_control=lambda t: False, quiz=None,
                            intent=mock.Mock(check=mock.Mock(return_value=(True, "x", "follow-up"))))
        return nimbusd, d, conv

    def hear(self, nimbusd, d, text, **extra):
        sent = []
        with mock.patch.object(nimbusd, "emit", lambda ev, data: sent.append((ev, data))), \
                mock.patch.object(nimbusd, "PRESENCE", SimpleNamespace(start=lambda s: None, windows=[], playing=False, headset=False)):
            nimbusd.Daemon.heard(d, {"text": text, **extra})
        return sent

    def test_filler_after_an_answer_is_ignored(self):
        nimbusd, d, conv = self.daemon()
        conv.on_say("Done")   # opens the follow-up window
        sent = self.hear(nimbusd, d, "Huh")
        heard = [data for ev, data in sent if ev == "heard"]
        self.assertEqual(len(heard), 1)
        self.assertFalse(heard[0]["addressed"])
        self.assertEqual(heard[0]["reason"], "filler")
        d.intent.check.assert_not_called()

    def test_filler_the_listener_was_sure_about_is_still_ignored(self):
        nimbusd, d, conv = self.daemon()
        conv.on_say("Done")
        sent = self.hear(nimbusd, d, "Alright", pre=True)
        self.assertFalse([data for ev, data in sent if ev == "heard"][0]["addressed"])

    def test_filler_does_not_stop_a_running_task(self):
        nimbusd, d, conv = self.daemon(running=True)
        sent = self.hear(nimbusd, d, "Mmm")
        d.task.stop.assert_not_called()
        self.assertFalse([data for ev, data in sent if ev == "heard"][0]["addressed"])

    def test_an_open_yes_no_question_still_takes_okay(self):
        nimbusd, d, conv = self.daemon()
        got = []
        conv.on_say("Delete it?")
        conv.expect("yes_no", on_answer=lambda a: got.append(a.value) or True)
        self.hear(nimbusd, d, "okay")
        self.assertEqual(got, [True])

    def test_the_intent_check_drops_filler_too(self):
        import nimbusd
        it = nimbusd.Intent({})
        ok, _t, how = it.check("Huh", [], 3.0)   # 3 s after a task: used to count as a follow-up
        self.assertFalse(ok)
        self.assertEqual(it.reason, "filler")
        self.assertTrue(it.check("turn it up", [], 3.0)[0])


if __name__ == "__main__":
    unittest.main()
