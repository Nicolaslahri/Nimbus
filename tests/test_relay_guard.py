"""r33: the chat relay only takes requests addressed to a chat, and never holds a run open."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.dirname(_os.path.abspath(__file__))) if _p not in _sys.path]  # noqa: E402,E702
import threading
import time
import unittest
from unittest import mock

import nimbusd
import relay_guard
import verify
from test_feedback import FakeBrain, Harness, fake_daemon

SEND = {"do": "type_in", "app": "claude", "text": "Turn on presence pause", "send": True}


class Guard(unittest.TestCase):
    def test_commands_for_nimbus_are_refused(self):
        for t in ("turn on presence pause", "pause when I leave", "turn on gestures", "enable posture coach", "start air draw",
                  "pause the music", "pause", "turn on the lights", "stop watching", "turn off presence pause",
                  "Turn on presence pause and confirm it is actually running, with a log line showing it"):
            with self.subTest(t=t):
                self.assertTrue(relay_guard.refuse(t, SEND))
                self.assertFalse(relay_guard.addressed_to_chat(t))

    def test_requests_addressed_to_a_chat_are_allowed(self):
        for t in ("ask claude to fix the build", "Ask Claude what a mutex is", "tell chatgpt to write a haiku", "tell it to continue",
                  "ask it to run the tests", "type hello in claude", "write hi in the claude chat", "send thanks to claude",
                  "in claude, summarise this page", "claude, what is the weather", "hey nimbus, message claude about the deploy",
                  "type that there", "put this into ChatGPT", "reply in the chat that I am on my way",
                  "go to the Freefall chat in claude and ask it to run the tests",
                  "hey claude fix the bug", "have claude review it", "Claude Code, run tests", "let claude know it passed",
                  "tell the agent to run tests", "use claude to refactor this", "continue in the chat"):
            with self.subTest(t=t):
                self.assertEqual(relay_guard.refuse(t, SEND), "")

    def test_only_chat_sends_are_judged(self):
        self.assertEqual(relay_guard.refuse("turn on presence pause", {"do": "type_in", "app": "kitty", "text": "ls"}), "")
        self.assertEqual(relay_guard.refuse("turn on presence pause", {"do": "click", "x": 1, "y": 2}), "")
        self.assertEqual(relay_guard.refuse("turn on presence pause", {"do": "type_in", "app": "claude", "text": "x", "send": False}), "")

    def test_chat_app_names(self):
        for a in ("claude", "Claude", "ChatGPT", "chat gpt", "gemini"):
            self.assertTrue(relay_guard.is_chat_app(a), a)
        for a in ("kitty", "discord", "firefox", ""):
            self.assertFalse(relay_guard.is_chat_app(a), a)

    def test_pause_limit_is_a_few_seconds(self):
        self.assertLessEqual(relay_guard.RELAY_PAUSE_LIMIT_S, 5.0)


class RelayRuns(Harness):
    """A whole run: the model plans a type_in to the Claude chat."""

    def make(self, text, *, brain=None):
        brain = brain or FakeBrain(actions=[SEND], say="Sent 'turn on presence pause' to the Claude chat that's already working on it.")
        nimbusd.FB.begin()
        t = nimbusd.Task(fake_daemon(brain), text, False)
        t.observer = mock.MagicMock()
        t.observer.window_geo.return_value = None
        t.observer.snap.return_value = {}
        self.acted = []
        t.act = lambda a, w: (self.acted.append(a), "typed and sent")[1]
        t.verified = lambda a, before, exp: None
        t.watch = None
        return t

    def go(self, t, timeout=8):
        th = threading.Thread(target=lambda: t.go("claude-sonnet-5-5"), daemon=True)
        t0 = time.time()
        th.start()
        th.join(timeout)
        self.assertFalse(th.is_alive(), "the run is still open")
        return time.time() - t0

    def exits(self):
        return self.of("exit")

    def patches(self):
        return (mock.patch.object(verify, "kind_of", lambda a: "exempt"), mock.patch.object(nimbusd, "FLY", 0.0))

    def test_a_command_is_not_relayed_and_the_run_exits_failed(self):
        t = self.make("turn on presence pause")
        with self.patches()[0], self.patches()[1]:
            self.go(t)
        self.assertEqual(self.acted, [], "the command was typed into the chat")
        ex = self.exits()
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]["data"]["outcome"], "failed")
        self.assertTrue(t.finished)

    def test_an_addressed_relay_sends_and_exits_done_at_once(self):
        t = self.make("ask claude to turn on presence pause", brain=FakeBrain(actions=[SEND], say="Sent to Claude."))
        with self.patches()[0], self.patches()[1]:
            self.go(t)
        self.assertEqual(len(self.acted), 1)
        ex = self.exits()
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0]["data"]["outcome"], "done")
        self.assertTrue(t.relay_sent)

    def test_a_pause_during_the_relay_never_holds_the_run(self):
        t = self.make("ask claude to turn on presence pause")
        once = []
        t.hold_if_paused = lambda: once or (once.append(1), t.gate.pause("You moved the mouse"))   # nudged on the way to the chat: nothing resumes it
        with self.patches()[0], self.patches()[1], mock.patch.object(relay_guard, "RELAY_PAUSE_LIMIT_S", 0.3):
            took = self.go(t)
        self.assertLess(took, 3.0)
        ex = self.exits()
        self.assertEqual(len(ex), 1)
        self.assertIn(ex[0]["data"]["outcome"], ("done", "failed"))
        self.assertEqual(self.acted, [], "nothing is typed while paused")

    def test_a_pause_after_the_send_ends_the_run_done(self):
        t = self.make("ask claude to turn on presence pause", brain=FakeBrain(actions=[SEND], say="Sent to Claude."))
        real = t.act

        def act(a, w):   # the mouse is moved while the message goes out
            r = real(a, w)
            t.gate.pause("You moved the mouse")
            return r
        t.act = act
        brain = t.d.take_brain("x")
        brain.repeat = False
        with self.patches()[0], self.patches()[1], mock.patch.object(relay_guard, "RELAY_PAUSE_LIMIT_S", 0.3):
            took = self.go(t)
        self.assertLess(took, 3.0)
        self.assertEqual([e["data"]["outcome"] for e in self.exits()], ["done"])


if __name__ == "__main__":
    unittest.main()
