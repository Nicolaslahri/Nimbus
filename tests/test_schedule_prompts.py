import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import datetime as dt
import json
import os
import stat
import sys
import tempfile
import unittest

import quick
import schedule_prompts as sp
from tests.winpaths import assert_mode  # noqa: E402


def at(y, mo, d, h=0, mi=0) -> float:
    return dt.datetime(y, mo, d, h, mi).timestamp()


# 2026-12-21 is a Monday
MON = (2026, 12, 21)


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


class Harness:
    """A scheduler with a fake clock, a fake runner and synchronous execution."""

    def __init__(self, test, start=at(*MON, 8, 0), runner=None):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "state", "schedules.json")
        self.clock = Clock(start)
        self.events, self.notes, self.prompts = [], [], []
        self.runner = runner or self._ok
        self.s = self.make()

    def _ok(self, prompt, name):
        self.prompts.append(prompt)
        return {"ok": True, "text": f"done: {prompt}"}

    def make(self):
        return sp.Scheduler(self.path, runner=lambda p, n: self.runner(p, n), emit=lambda e, d: self.events.append((e, d)),
                            notify=lambda t, b="": self.notes.append((t, b)), clock=self.clock, submit=lambda f: f())

    def cards(self):
        return [d for e, d in self.events if e == "card"]


class Parsing(unittest.TestCase):
    def split(self, text):
        return sp.split_request(text)

    def test_weekday_morning(self):
        cron, human, prompt = self.split("every weekday at 9am check my inbox and summarise")
        self.assertEqual((cron, prompt), ("0 9 * * 1-5", "check my inbox and summarise"))
        self.assertEqual(human, "Weekdays at 9:00 AM")

    def test_friday_default_time_and_case_kept(self):
        cron, _, prompt = self.split("Every Friday tidy Downloads")
        self.assertEqual((cron, prompt), ("0 9 * * 5", "tidy Downloads"))

    def test_trailing_schedule(self):
        self.assertEqual(self.split("check my inbox every weekday at 9am")[::2], ("0 9 * * 1-5", "check my inbox"))
        self.assertEqual(self.split("tidy downloads on fridays")[::2], ("0 9 * * 5", "tidy downloads"))

    def test_lists_and_times(self):
        self.assertEqual(self.split("every monday and wednesday at 8 check calendar")[0], "0 8 * * 1,3")
        self.assertEqual(self.split("every day at 9am and 5pm check email")[0], "0 9,17 * * *")
        self.assertEqual(self.split("every day at 6:30 pm tidy")[0], "30 18 * * *")
        self.assertEqual(self.split("every sunday at midnight backup report")[0], "0 0 * * 0")
        self.assertEqual(self.split("every morning read me the news")[0], "0 9 * * *")
        self.assertEqual(self.split("daily at 21:15 check logs")[0], "15 21 * * *")

    def test_intervals(self):
        self.assertEqual(self.split("every 30 minutes check the build")[0], "*/30 * * * *")
        self.assertEqual(self.split("every hour summarise notifications")[0], "0 * * * *")
        self.assertEqual(self.split("every 2 hours check mail")[0], "0 */2 * * *")
        self.assertEqual(self.split("every half hour sync")[0], "*/30 * * * *")

    def test_monthly_and_weekly(self):
        self.assertEqual(self.split("on the 1st of every month at 10am pay summary")[0], "0 10 1 * *")
        self.assertEqual(self.split("every week summarise my week")[0], "0 9 * * 1")

    def test_too_frequent_or_odd_refused(self):
        with self.assertRaises(sp.ScheduleError):
            self.split("every 5 minutes check the build")
        with self.assertRaises(sp.ScheduleError):
            self.split("every 7 minutes check the build")
        with self.assertRaises(sp.ScheduleError):
            self.split("every day at 9:00 and 17:30 check mail")

    def test_not_a_schedule(self):
        for t in ("what time is it", "every time I say hi wave", "every weekday at 9am", "open spotify", "remind me in 5 minutes to stretch",
                  "play music on friday"):
            self.assertIsNone(self.split(t), t)

    def test_describe(self):
        self.assertEqual(sp.describe("*/20 * * * *"), "Every 20 minutes")
        self.assertEqual(sp.describe("0 */3 * * *"), "Every 3 hours")
        self.assertEqual(sp.describe("30 18 * * 0,6"), "Weekends at 6:30 PM")
        self.assertEqual(sp.describe("0 10 3 * *"), "Monthly on the 3rd at 10:00 AM")
        self.assertEqual(sp.describe("0 0 * * 1,3"), "Mondays and Wednesdays at 12:00 AM")

    def test_parse_schedule_phrase(self):
        self.assertEqual(sp.parse_schedule("every weekday at 9am")[0], "0 9 * * 1-5")
        with self.assertRaises(sp.ScheduleError):
            sp.parse_schedule("whenever")


class Cron(unittest.TestCase):
    def nxt(self, expr, *after):
        return sp.next_fire(expr, dt.datetime(*after))

    def test_weekdays_skip_weekend(self):
        # Friday 2026-12-25 10:00 -> Monday 28th 09:00
        self.assertEqual(self.nxt("0 9 * * 1-5", 2026, 12, 25, 10, 0), dt.datetime(2026, 12, 28, 9, 0))
        self.assertEqual(self.nxt("0 9 * * 1-5", 2026, 12, 21, 8, 59), dt.datetime(2026, 12, 21, 9, 0))
        self.assertEqual(self.nxt("0 9 * * 1-5", 2026, 12, 21, 9, 0), dt.datetime(2026, 12, 22, 9, 0))

    def test_step_and_lists(self):
        self.assertEqual(self.nxt("*/15 * * * *", 2026, 12, 21, 8, 1), dt.datetime(2026, 12, 21, 8, 15))
        self.assertEqual(self.nxt("0 9,17 * * *", 2026, 12, 21, 12, 0), dt.datetime(2026, 12, 21, 17, 0))
        self.assertEqual(self.nxt("0 */6 * * *", 2026, 12, 21, 7, 0), dt.datetime(2026, 12, 21, 12, 0))

    def test_month_end_and_year_roll(self):
        self.assertEqual(self.nxt("0 9 31 * *", 2026, 12, 31, 9, 0), dt.datetime(2027, 1, 31, 9, 0))
        self.assertEqual(self.nxt("0 9 31 * *", 2027, 1, 31, 9, 0), dt.datetime(2027, 3, 31, 9, 0))

    def test_sunday_zero_and_seven(self):
        self.assertEqual(self.nxt("0 9 * * 7", 2026, 12, 21, 0, 0), dt.datetime(2026, 12, 27, 9, 0))
        self.assertEqual(self.nxt("0 9 * * 0", 2026, 12, 21, 0, 0), dt.datetime(2026, 12, 27, 9, 0))

    def test_bad_cron(self):
        for bad in ("0 9 * *", "61 9 * * *", "0 25 * * *"):
            with self.assertRaises(sp.ScheduleError):
                sp.next_fire(bad, dt.datetime(2026, 1, 1))


class Firing(unittest.TestCase):
    def add(self, h, text="every weekday at 9am check my inbox and summarise"):
        cron, human, prompt = sp.split_request(text)
        return h.s.add(prompt, cron, human)

    def test_fires_at_the_time_and_not_before(self):
        h = Harness(self)  # Monday 08:00
        item = self.add(h)
        self.assertEqual(item["next_at"], at(*MON, 9, 0))
        h.clock.t = at(*MON, 8, 59)
        self.assertEqual(h.s.tick(), [])
        self.assertEqual(h.prompts, [])
        h.clock.t = at(*MON, 9, 0)
        self.assertEqual(h.s.tick(), [item["id"]])
        self.assertEqual(h.prompts, ["check my inbox and summarise"])
        self.assertEqual(h.s.tick(), [])  # not twice
        self.assertEqual(item["next_at"], at(2026, 12, 22, 9, 0))

    def test_result_card_and_notification(self):
        h = Harness(self)
        item = self.add(h)
        h.clock.t = at(*MON, 9, 0)
        h.s.tick()
        card = h.cards()[-1]
        self.assertEqual(card["type"], "answer")
        self.assertEqual(card["q"], item["name"])
        self.assertIn("done: check my inbox", card["text"])
        self.assertEqual(len(h.notes), 1)
        self.assertEqual(item["last"]["ok"], True)
        self.assertEqual(item["runs"], 1)

    def test_failed_run_shows_error_card_and_keeps_going(self):
        def boom(p, n):
            raise RuntimeError("model offline")
        h = Harness(self, runner=boom)
        item = self.add(h)
        h.clock.t = at(*MON, 9, 0)
        h.s.tick()
        card = h.cards()[-1]
        self.assertEqual(card["type"], "info")
        self.assertIn("did not finish", card["title"])
        self.assertIn("model offline", card["text"])
        self.assertFalse(item["last"]["ok"])
        self.assertFalse(item["running"])
        self.assertEqual(item["next_at"], at(2026, 12, 22, 9, 0))  # tomorrow still happens

    def test_runner_result_not_ok(self):
        h = Harness(self, runner=lambda p, n: {"ok": False, "text": "stopped by Esc"})
        self.add(h)
        h.clock.t = at(*MON, 9, 0)
        h.s.tick()
        self.assertIn("stopped by Esc", h.cards()[-1]["text"])

    def test_pause_resume(self):
        h = Harness(self)
        item = self.add(h)
        h.s.set_paused("inbox", True)
        h.clock.t = at(*MON, 9, 5)
        self.assertEqual(h.s.tick(), [])
        self.assertEqual(h.prompts, [])
        h.clock.t = at(2026, 12, 22, 8, 0)
        h.s.set_paused("inbox", False)  # nothing missed while paused runs on resume
        self.assertEqual(item["next_at"], at(2026, 12, 22, 9, 0))
        h.clock.t = at(2026, 12, 22, 9, 0)
        self.assertEqual(h.s.tick(), [item["id"]])

    def test_run_now_does_not_move_the_schedule(self):
        h = Harness(self)
        item = self.add(h)
        before = item["next_at"]
        h.s.run_now("inbox")
        self.assertEqual(len(h.prompts), 1)
        self.assertEqual(item["next_at"], before)
        self.assertEqual(h.cards()[-1]["type"], "answer")

    def test_run_now_while_running_refused(self):
        h = Harness(self)
        item = self.add(h)
        item["running"] = True
        with self.assertRaises(sp.ScheduleError):
            h.s.run_now("inbox")

    def test_survives_restart(self):
        h = Harness(self)
        self.add(h)
        h.s.set_paused("inbox", False)
        h2 = h.make()
        self.assertEqual(len(h2.items), 1)
        self.assertEqual(h2.items[0]["prompt"], "check my inbox and summarise")
        h.clock.t = at(*MON, 9, 0)
        h2.tick()
        self.assertEqual(h.prompts, ["check my inbox and summarise"])

    def test_missed_run_catches_up_once_when_recent(self):
        h = Harness(self)
        self.add(h)
        h.clock.t = at(*MON, 9, 30)  # Nimbus was down at 9:00 and starts at 9:30
        h2 = h.make()
        self.assertEqual(len(h2.tick()), 1)
        self.assertEqual(len(h2.tick()), 0)
        self.assertEqual(len(h.prompts), 1)

    def test_long_missed_run_is_skipped(self):
        h = Harness(self)
        self.add(h)
        h.clock.t = at(*MON, 15, 0)  # six hours late: not worth a surprise run now
        h2 = h.make()
        self.assertEqual(h2.tick(), [])
        self.assertEqual(h.prompts, [])
        self.assertEqual(h2.items[0]["next_at"], at(2026, 12, 22, 9, 0))

    def test_weekend_does_not_fire(self):
        h = Harness(self, start=at(2026, 12, 25, 10, 0))  # Friday after 9
        self.add(h)
        h.clock.t = at(2026, 12, 26, 9, 0)
        self.assertEqual(h.s.tick(), [])
        h.clock.t = at(2026, 12, 28, 9, 0)
        self.assertEqual(len(h.s.tick()), 1)

    def test_runs_wait_for_each_other_on_the_queue(self):
        # with the real queue two due schedules run one after the other, never together
        h = Harness(self)
        h.s._submit = h.s._enqueue
        self.add(h)
        self.add(h, "every weekday at 9am tidy downloads")
        h.clock.t = at(*MON, 9, 0)
        self.assertEqual(len(h.s.tick()), 2)
        self.assertEqual(len(h.s._queue), 2)
        while h.s._queue:
            h.s._queue.pop(0)()
        self.assertEqual(len(h.prompts), 2)

    def test_scheduled_prompt_cannot_schedule_another(self):
        h = Harness(self)
        with self.assertRaises(sp.ScheduleError):
            h.s.add("every day at 9am check mail", "0 9 * * *", "Every day at 9:00 AM")


class Store(unittest.TestCase):
    def test_file_is_private_and_atomic(self):
        h = Harness(self)
        Firing().add(h)
        self.assertTrue(os.path.exists(h.path))
        self.assertFalse(os.path.exists(h.path + ".tmp"))
        if not sys.platform.startswith("win"):
            assert_mode(self, h.path, 0o600)
        with open(h.path) as f:
            data = json.load(f)
        self.assertEqual(data[0]["cron"], "0 9 * * 1-5")
        self.assertNotIn("running", data[0])

    def test_corrupt_file_starts_empty(self):
        h = Harness(self)
        os.makedirs(os.path.dirname(h.path))
        with open(h.path, "w") as f:
            f.write("{not json")
        self.assertEqual(h.make().items, [])

    def test_limit(self):
        h = Harness(self)
        for i in range(sp.MAX_SCHEDULES):
            h.s.add(f"job {i}", "0 9 * * *", "Every day at 9:00 AM")
        with self.assertRaises(sp.ScheduleError):
            h.s.add("one too many", "0 9 * * *", "Every day at 9:00 AM")

    def test_find(self):
        h = Harness(self)
        a = Firing().add(h)
        b = Firing().add(h, "every friday tidy Downloads")
        self.assertIs(h.s.find("downloads"), b)
        self.assertIs(h.s.find("1"), a)
        self.assertIs(h.s.find("number 2"), b)
        for bad in ("nothing like it", "3", ""):
            with self.assertRaises(sp.ScheduleError):
                h.s.find(bad)


class Voice(unittest.TestCase):
    """The spoken commands, through quick.match / quick.run, with the module-level scheduler pointed at a fake one."""

    def setUp(self):
        self.h = Harness(self)
        self.old = sp._SCHED
        sp._SCHED = self.h.s
        self.addCleanup(lambda: setattr(sp, "_SCHED", self.old))
        self.cards = []
        self.said = []

    def say(self, text):
        m = quick.match(text)
        self.assertIsNotNone(m, text)
        r = quick.run(m[1], lambda ev, d: (self.cards if ev == "card" else self.said).append(d))
        return r

    def test_create_by_voice(self):
        r = self.say("Nimbus, every weekday at 9am check my inbox and summarise")
        self.assertIn("weekdays at 9:00 am", r.lower())
        self.assertEqual(len(self.h.s.items), 1)
        self.assertEqual(self.h.s.items[0]["cron"], "0 9 * * 1-5")
        self.assertEqual(self.cards[-1]["title"], "Weekdays at 9:00 AM")

    def test_full_voice_loop_fires_and_card_appears(self):
        self.say("every friday tidy Downloads")
        item = self.h.s.items[0]
        self.h.clock.t = item["next_at"]
        self.h.s.tick()
        self.assertEqual(self.h.prompts, ["tidy Downloads"])
        self.assertEqual(self.h.cards()[-1]["type"], "answer")

    def test_list_pause_resume_run_last(self):
        self.say("every weekday at 9am check my inbox and summarise")
        self.say("list my schedules")
        self.assertIn("check my inbox", self.cards[-1]["text"].lower())
        self.assertIn("tomorrow" if False else "today", self.cards[-1]["text"])
        self.say("pause schedule inbox")
        self.assertTrue(self.h.s.items[0]["paused"])
        self.say("list my schedules")
        self.assertIn("paused", self.cards[-1]["text"])
        self.say("resume schedule inbox")
        self.assertFalse(self.h.s.items[0]["paused"])
        self.say("run the inbox schedule now")
        self.assertEqual(len(self.h.prompts), 1)
        self.say("what did schedule inbox say")
        self.assertIn("done: check my inbox", self.cards[-1]["text"])
        self.say("pause all schedules")
        self.assertTrue(self.h.s.items[0]["paused"])

    def test_delete_needs_confirmation(self):
        self.say("every friday tidy Downloads")
        self.say("delete schedule downloads")
        self.assertEqual(len(self.h.s.items), 1)  # only asked
        self.assertIn("confirm", self.cards[-1]["text"].lower())
        self.say("confirm delete")
        self.assertEqual(self.h.s.items, [])

    def test_delete_confirm_by_repeating_and_it_expires(self):
        self.say("every friday tidy Downloads")
        self.say("delete schedule downloads")
        self.h.clock.t += sp.CONFIRM_S + 5
        with self.assertRaises(sp.ScheduleError):
            self.say("confirm delete")
        self.say("delete schedule downloads")  # asks again
        self.assertEqual(len(self.h.s.items), 1)
        self.say("delete schedule downloads")  # repeated within the minute
        self.assertEqual(self.h.s.items, [])

    def test_errors_are_sayable(self):
        with self.assertRaises(ValueError) as cm:
            self.say("pause schedule inbox")
        self.assertIn("no scheduled prompts", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.say("every 5 minutes check the build")
        self.assertIn("too often", str(cm.exception))

    def test_other_commands_untouched(self):
        for t in ("what time is it", "remind me in 5 minutes to stretch", "cancel the timer", "show my timers"):
            m = quick.match(t)
            self.assertNotEqual((m or ("", {}))[1].get("do"), "schedule", t)


class Guard(unittest.TestCase):
    def test_headless_note_forbids_sending_and_deleting(self):
        n = sp.HEADLESS_NOTE.lower()
        for w in ("send", "post", "buy", "delete"):
            self.assertIn(w, n)

    def test_daemon_runs_scheduled_prompts_with_the_guard_on(self):
        import ast
        with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "nimbusd.py"), encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src)
        fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "run_scheduled")
        calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, "id", "") == "Task"]
        self.assertEqual(len(calls), 1)
        a = calls[0].args  # Task(self, text, dry, ask_deletes)
        self.assertEqual(a[2].value, False)
        self.assertEqual(a[3].value, True)  # ask_deletes on: the action guard is not bypassed


if __name__ == "__main__":
    unittest.main()
