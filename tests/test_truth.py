"""Nimbus never claims a success that did not happen, and never says the same thing twice in one task.
Replays the 2026-12-20 events: 08:13 "where is freefall chart" (said "highlighted", drew nothing, said it again) and
07:23 "fill this form" (the model's own look said NOT DONE yet the exit was a tick). Fake brain, no desktop."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import truth  # noqa: E402
from test_feedback import Harness  # noqa: E402


class Script:
    """A brain that answers with the given replies, one per turn, and does no actions."""
    model = "claude-sonnet-5-5"

    def __init__(self, replies):
        self.replies, self.turns = list(replies), 0

    def ask(self, content, on_action=None):
        r = self.replies[min(self.turns, len(self.replies) - 1)]
        self.turns += 1
        for a in r.get("actions", []):
            if on_action:
                on_action(a)
        return {k: v for k, v in r.items() if k != "actions"}

    def close(self):
        pass


class Pure(unittest.TestCase):
    def test_not_done_reason(self):
        self.assertEqual(truth.not_done_reason("NOT DONE: drawing failed, nothing is marked on screen"),
                         "drawing failed, nothing is marked on screen")
        self.assertEqual(truth.not_done_reason("NOT DONE: form empty"), "form empty")
        self.assertEqual(truth.not_done_reason("sidebar with Freefall chat"), "")
        self.assertEqual(truth.not_done_reason("was NOT DONE before, now done and visible"), "")

    def test_repeat(self):
        a = "The Freefall chat is highlighted in the sidebar, under Pinned."
        self.assertTrue(truth.is_repeat("The Freefall chat is highlighted in the sidebar under pinned", [a]))
        self.assertFalse(truth.is_repeat("Opened Settings", [a]))

    def test_asks_user(self):
        self.assertTrue(truth.asks_user("Which Freefall chat do you mean?"))
        self.assertFalse(truth.asks_user("Done."))


class Replay(Harness):
    def test_0813_nothing_drawn_is_not_done_and_said_once(self):
        first = "The Freefall chat is highlighted in the sidebar, third from the top."
        brain = Script([
            {"needs_screen": True},  # the text route asks first, as at 08:13, then falls back to the screen
            {"see": "sidebar lists chats", "say": first, "done": False, "actions": [{"do": "wait", "seconds": 0}]},
            {"see": "NOT DONE: drawing failed, nothing is marked on screen",
             "say": "The Freefall chat is highlighted in the sidebar, third from the top.", "done": True}])
        self.run_task(brain, "Nimbus where is freefall chart", dry=False)
        says = [e["data"] for e in self.of("say")]
        self.assertEqual(len([s for s in says if "highlighted" in s and "did not work" not in s]), 1, says)
        self.assertFalse(any("highlighted" in s for s in says[1:]), says)
        ex = self.of("exit")[-1]["data"]
        self.assertEqual(ex["outcome"], "failed")
        self.assertIs(ex["verified"], False)
        self.assertFalse(ex["ok"])
        self.assertTrue(any("did not work" in s for s in says), says)

    def test_0723_form_empty_is_no_tick(self):
        brain = Script([{"see": "NOT DONE: form empty", "say": "I filled in the form.", "done": True}])
        self.run_task(brain, "fill this form", dry=False)
        says = [e["data"] for e in self.of("say")]
        self.assertFalse(any("filled in" in s for s in says), says)
        ex = self.of("exit")[-1]["data"]
        self.assertEqual(ex["outcome"], "failed")
        self.assertIs(ex["verified"], False)

    def test_asking_the_user_is_needs_you(self):
        brain = Script([{"see": "two Freefall chats", "say": "Which Freefall chat do you mean?", "done": True}])
        self.run_task(brain, "open the freefall chat", dry=False)
        ex = self.of("exit")[-1]["data"]
        self.assertEqual(ex["outcome"], "needs_you")
        self.assertIsNot(ex["verified"], True)
        self.assertFalse(ex["ok"])

    def test_honest_done_still_done(self):
        brain = Script([{"see": "the page is open", "say": "Opened it.", "done": True}])
        self.run_task(brain, "what time is it on the clock", dry=False)
        ex = self.of("exit")[-1]["data"]
        self.assertEqual(ex["outcome"], "done")

    def test_failed_step_then_empty_done_is_failed(self):
        h = truth.Honesty()
        h.turn("clicked", ["Click (1,2): FAILED no such button"])
        h.turn("looks fine", [])
        self.assertEqual(h.verdict("done", "Done.")[0], "failed")
        h.turn("ok", ["Click (3,4): ok"])
        self.assertEqual(h.verdict("done", "Done.")[0], "done")


if __name__ == "__main__":
    unittest.main()
