"""A misheard "start a timer for two minutes" must stay a timer, never a scheduler job (r29a, 2026-12-20)."""
import datetime
import unittest

import quick
from scheduler import create, parser

PHRASES = ["Start us timer for two minutes", "start uh timer for two minutes", "starter timer for two minutes",
           "put ah timer for 3 minutes", "set one timer for 5 minutes", "start the timer for two minutes",
           "start a timer for two minutes", "set a timer for 10 minutes", "set up a timer for 5 minutes",
           "put a timer on for 5 minutes", "start a timer in 2 minutes"]


class MisheardTimer(unittest.TestCase):
    def test_quick_rule_is_timer(self):
        for p in PHRASES:
            hit = quick.match(p)
            self.assertIsNotNone(hit, p)
            self.assertEqual(hit[1]["do"], "timer", p)
            self.assertTrue(hit[1]["secs"], p)

    def test_scheduler_parser_leaves_it_alone(self):
        now = datetime.datetime.now().timestamp()
        for p in PHRASES:
            res = parser.parse(p, now=now, tz=None)
            self.assertTrue(res is None or res.spec is None, p)

    def test_junk_request_is_not_a_command(self):
        self.assertFalse(create.looks_like_command("Start us", None, "Start us timer for two minutes"))

    def test_real_task_with_timer_still_schedules(self):
        res = parser.parse("start a timer for 5 minutes and open spotify", now=datetime.datetime.now().timestamp(), tz=None)
        self.assertIsNotNone(res.spec)
        self.assertEqual(res.spec.request, "open spotify")

    def test_junk_verb_not_kept_in_real_task(self):
        res = parser.parse("start us timer for two minutes and open spotify", now=datetime.datetime.now().timestamp(), tz=None)
        self.assertEqual(res.spec.request, "open spotify")

    def test_clock_time_timer_junk_is_not_a_job(self):
        self.assertIsNone(parser.parse("start the timer for 2:30", now=datetime.datetime.now().timestamp(), tz=None))


if __name__ == "__main__":
    unittest.main()


class TimerWithAName(unittest.TestCase):
    """Live 2026-12-21: 'Set a timer for 5 minute and call it pasta' became a scheduled job 'Claude pasta'."""

    def test_named_timers_are_timers(self):
        for t in ("set a timer for 5 minutes and call it pasta", "Set a timer for 5 minute and call it pasta",
                  "set a pasta timer for 5 minutes", "set a timer for 5 minutes called pasta"):
            label, a = quick.match(t)
            self.assertEqual((a["do"], a["secs"], a["label"]), ("timer", 300.0, "pasta"), t)


class CallItIsNotClaude(unittest.TestCase):
    def test_naming_keeps_call_it(self):
        import nimbusd
        self.assertEqual(nimbusd.fix_names("set a timer for 5 minutes and call it pasta"), "set a timer for 5 minutes and call it pasta")
        self.assertIn("Claude", nimbusd.fix_names("tell call it to open the repo"))
