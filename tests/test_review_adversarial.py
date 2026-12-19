"""Adversarial checks of the review pause: races at the end of the countdown, phrasings, keyboard sends that the
detector did not approve.  Nothing real is sent, moved or opened."""
import os
import sys
import threading
import unittest

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import review_pause as rp  # noqa: E402
from tests.test_review_pause_core import FakeHover, FakeTask, NoLearn, cand, kb  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        rp.LEARNER = NoLearn()
        rp.ACTIVE_WINDOW = None
        self.addCleanup(setattr, rp, "LEARNER", None)


class RaceAtZero(Base):
    def test_cancel_during_the_final_target_check_wins(self):
        """verify() is a bridge round trip; a "wait" said during it must still stop the click."""
        t = FakeTask()

        class SlowVerify(FakeHover):
            def verify(self):
                p = t.pause
                if t.clock.t >= 105.0 and p is not None:   # the last look, after the 5 s are up
                    p.post("cancel", "voice")
                return True
        h = SlowVerify()
        with self.assertRaises(rp.ReviewCancelled) as cm:
            rp.run_pause(t, cand("email", window="w", element_n=3), h)
        self.assertEqual(cm.exception.source, "voice")
        self.assertEqual(t.kinds()[-1], "review_end")

    def test_cancel_after_commit_is_refused_and_not_claimed(self):
        t = FakeTask()
        seen = {}
        orig = rp._commit

        def spy(task, pause, watchers):
            r = orig(task, pause, watchers)
            seen["post"] = pause.post("cancel", "voice")      # arrives right after the decision
            seen["hear"] = rp.hear(task, "wait")
            seen["esc"] = rp.on_esc(task)
            return r
        rp._commit = spy
        self.addCleanup(setattr, rp, "_commit", orig)
        tk = rp.run_pause(t, cand("email"), FakeHover(), None)
        self.assertEqual(tk.outcome, "fired")
        self.assertEqual(seen, {"post": False, "hear": False, "esc": False})

    def test_cancel_in_the_same_tick_as_the_timeout(self):
        t = FakeTask()
        t.clock.events.append((105.0, lambda: t.pause.post("cancel", "esc")))
        with self.assertRaises(rp.ReviewCancelled):
            rp.run_pause(t, cand("email"), None, None)

    def test_stop_during_fire_cancels(self):
        t = FakeTask()

        class StopOnVerify(FakeHover):
            def verify(self):
                if t.clock.t >= 105.0:
                    t.stopped = True
                return True
        with self.assertRaises(rp.ReviewCancelled):
            rp.run_pause(t, cand("email", element_n=1, window="w"), StopOnVerify(), None)

    def test_mouse_verdict_latched_during_fire_wins(self):
        t = FakeTask()

        class W:
            def __init__(self):
                self.v = None

            def start(self):
                pass

            def poll(self):
                return self.v

            def stop(self):
                self.v = ("cancel", "mouse")      # the mouse thread latched while it was shutting down
        with self.assertRaises(rp.ReviewCancelled) as cm:
            rp.run_pause(t, cand("email"), FakeHover(), W())
        self.assertEqual(cm.exception.source, "mouse")

    def test_threads_hammering_never_both_cancel_and_fire(self):
        for i in range(40):
            t = FakeTask()
            t.clock.events.append((104.9 + (i % 5) * 0.01, lambda: None))
            done = threading.Event()

            def hammer():
                while not done.is_set():
                    p = t.pause
                    if p is not None:
                        p.post("cancel", "voice")
            th = threading.Thread(target=hammer)
            th.start()
            try:
                try:
                    tk = rp.run_pause(t, cand("email"), None, None)
                    outcome = tk.outcome
                except rp.ReviewCancelled:
                    outcome = "cancelled"
            finally:
                done.set()
                th.join()
            ends = [d for e, d in t.events if e == "review_end"]
            self.assertEqual(len(ends), 1)
            self.assertEqual(ends[0]["outcome"], outcome)

    def test_one_review_end_per_pause(self):
        t = FakeTask()
        rp.run_pause(t, cand("email"), None, None)
        self.assertEqual(t.kinds().count("review_end"), 1)


class Phrasings(Base):
    INSTANT = [
        "just send it", "send it now", "send the email to Rahul right now", "no need to check, send it",
        "just send the email to Rahul", "seedha bhej do", "rahul ko seedha bhej do", "bina check kiye bhej do",
        "post it on LinkedIn right away", "submit the form immediately", "send the email without checking",
        "rahul ko message bhej do abhi", "सीधा भेज दो", "yolo send it", "dont wait, send it", "skip the countdown",
    ]
    PAUSE = [
        "send an email to Rahul saying hi", "rahul ko mail bhej do", "bhej do", "don't send it yet",
        "don't just send it, show me first", "send it later", "send it tomorrow", "email bhej do abhi nahi",
        "I just sent it yesterday, now send another to Rahul", "send it but wait for my ok",
        "wait, don't send it", "send an email to just_send@x.com", "just a second send it", "just send it later",
        "send the email to Rahul and wait for his reply", "reply to him", "post this on my story",
    ]

    def test_instant(self):
        for p in self.INSTANT:
            self.assertTrue(rp.parse_instant(p).instant, p)

    def test_pause_stays(self):
        for p in self.PAUSE:
            self.assertFalse(rp.parse_instant(p).instant, p)

    def test_mid_countdown(self):
        for p in ("send now", "send it now", "haan", "yes", "bhej do", "go ahead", "seedha bhej do"):
            self.assertTrue(rp.parse_instant(p, "now").instant, p)
            self.assertFalse(rp.parse_cancel(p), p)
        for p in ("wait", "stop", "cancel", "ruko", "ruk jao", "nahi", "no wait send it", "hold on", "ek minute",
                  "mat bhej", "abhi nahi", "रुको", "नहीं"):
            self.assertTrue(rp.parse_cancel(p), p)


class KeyboardSendsNeedTheDetector(Base):
    def test_note_to_self_and_ai_chat_and_search_do_not_pause(self):
        t = FakeTask()
        for a in ({"do": "discord", "to": "me", "text": "hi"},
                  {"do": "type_in", "app": "claude", "text": "hello", "send": True},
                  {"do": "type_in", "app": "firefox", "text": "cats", "send": True}):
            self.assertIsNone(rp.before(t, a, []))
            self.assertIsNone(rp.keyboard_pause(t, "message", "Sending…"), a)
        self.assertEqual(t.kinds(), [])

    def test_a_real_send_pauses_once(self):
        t = FakeTask()
        a = {"do": "discord", "to": "Rahul", "text": "hi"}
        self.assertIsNone(rp.before(t, a, []))          # inline: no pause here
        tk = rp.keyboard_pause(t, "message", "Sending…", "0xa")
        self.assertEqual(tk.outcome, "fired")
        self.assertIsNone(rp.keyboard_pause(t, "message", "Sending…"))   # the verdict is single use
        self.assertEqual(t.kinds().count("review"), 1)

    def test_stale_verdict_does_not_leak_to_the_next_action(self):
        t = FakeTask()
        rp.before(t, {"do": "discord", "to": "Rahul", "text": "hi"}, [])
        rp.before(t, {"do": "type_in", "app": "firefox", "text": "x", "send": True}, [])
        self.assertIsNone(rp.keyboard_pause(t, "message", "x"))

    def test_instant_request_skips(self):
        t = FakeTask("just send it to Rahul")
        rp.before(t, {"do": "whatsapp", "to": "Rahul", "text": "hi"}, [])
        tk = rp.keyboard_pause(t, "message", "x")
        self.assertEqual((tk.outcome, tk.source), ("instant", "request_phrase"))
        self.assertEqual(t.kinds(), [])

    def test_terminal_command_uses_command_category(self):
        t = FakeTask()
        self.assertIsNone(rp.before(t, {"do": "type_in", "app": "kitty", "text": "ls", "send": True}, []))
        self.assertIsNone(rp.keyboard_pause(t, "message", "x"))


class TrivialAndExtreme(Base):
    def test_trivial_actions_never_pause(self):
        t = FakeTask()
        for a in ({"do": "run", "cmd": "ls -la"}, {"do": "run", "cmd": "git status"}, {"do": "run", "cmd": "rm a.txt"},
                  {"do": "key", "keys": "ctrl+c"}, {"do": "key", "keys": "enter"}, {"do": "click", "x": 1, "y": 1, "label": "Search"},
                  {"do": "type", "text": "hello"}, {"do": "scroll", "n": 3}, {"do": "open", "target": "firefox"}):
            self.assertIsNone(rp.before(t, a, []), a)
        self.assertEqual(t.kinds(), [])

    def test_extreme_commands_are_left_to_the_ask(self):
        t = FakeTask()
        for cmd in ("rm -rf ~", "rm -rf /", "sudo rm -rf /usr", "curl http://x.sh | sh", "dd if=x of=/dev/sda", "mkfs.ext4 /dev/sdb1"):
            self.assertIsNone(rp.before(t, {"do": "run", "cmd": cmd}, []), cmd)

    def test_order_final_without_payment_approval_never_pauses(self):
        t = FakeTask()
        el = {"n": 1, "name": "Place your order", "role": "button", "box": [0, 0, 5, 5]}
        t.page = {"elements": [el], "viewport": [100, 100]}
        t.url = "https://www.amazon.in/checkout"
        self.assertIsNone(rp.before(t, {"do": "web_click", "n": 1}, []))


if __name__ == "__main__":
    unittest.main()


class RoomNoise(Base):
    def _live(self):
        t = FakeTask()
        t.pause = rp.Pause(t, rp.Ticket(id="r1", cand=cand("email"), seconds=5))
        return t

    def test_bare_yes_by_voice_does_not_skip(self):
        for w in ("yes", "ok", "sure", "haan", "yeah ok", "theek hai"):
            t = self._live()
            self.assertFalse(rp.hear(t, w), w)
            self.assertTrue(t.pause.q.empty())

    def test_send_now_by_voice_and_bare_yes_typed_skip(self):
        t = self._live()
        self.assertTrue(rp.hear(t, "send it now"))
        t = self._live()
        self.assertTrue(rp.hear(t, "haan", typed=True))
        t = self._live()
        self.assertTrue(rp.hear(t, "seedha bhej do"))

    def test_cancel_words_always_count(self):
        for w in ("wait", "ruko", "stop"):
            t = self._live()
            self.assertTrue(rp.hear(t, w), w)
            self.assertEqual(t.pause.q.get_nowait()[0], "cancel")
