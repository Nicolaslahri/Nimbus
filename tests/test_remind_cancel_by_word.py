"""'cancel the water reminder' must find a reminder made by 'remind me in 10 minutes to drink water' (reminder store),
as well as scheduler jobs; ambiguous matches ask which one."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import quick  # noqa: E402
import reminders as R  # noqa: E402
from scheduler import commands as C  # noqa: E402
from scheduler.model import Kind  # noqa: E402
from tests.test_scheduler_commands import Base, Out  # noqa: E402

NOW = dt.datetime(2026, 12, 21, 1, 13)


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.rem = R.Reminders(os.path.join(self.tmp, "r.json"))
        self.rem.clock = lambda: NOW.timestamp()

    def test_find_by_word_and_time(self):
        w = self.rem.add(R.parse("remind me in 10 minutes to drink water", NOW))
        self.rem.add(R.parse("remind me in 3 hours to call mum", NOW))
        self.assertEqual([r["id"] for r in self.rem.find("water")], [w["id"]])
        self.assertEqual([r["id"] for r in self.rem.find("the 1:23 reminder")], [w["id"]])
        self.assertEqual([r["id"] for r in self.rem.find("1:23 am")], [w["id"]])
        self.assertEqual(self.rem.find("1:24"), [])
        self.assertEqual(self.rem.find("tea"), [])

    def test_parse_command_forms(self):
        for t in ("cancel the water reminder", "delete my water reminder", "remove the water reminder"):
            self.assertEqual(R.parse_command(t, NOW), {"do": "rem_cancel", "which": "water", "all": False}, t)
        self.assertEqual(R.parse_command("cancel reminder about water", NOW)["which"], "water")
        self.assertEqual(R.parse_command("cancel the 1:23 reminder", NOW)["which"], "1:23")
        self.assertTrue(R.parse_command("cancel all reminders", NOW)["all"])
        self.assertIsNone(R.parse_command("cancel the timer", NOW))


class WithScheduler(Base):
    def setUp(self):
        super().setUp()
        self.tmp2 = tempfile.mkdtemp()
        self.rems = R.Reminders(os.path.join(self.tmp2, "r.json"))
        self.rems.clock = lambda: NOW.timestamp()
        p = mock.patch.object(quick, "REMINDERS", self.rems)
        p.start()
        self.addCleanup(p.stop)

    def test_cancel_by_word(self):
        self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW))
        self.rems.add(R.parse("remind me in 3 hours to call mum", NOW))
        for phrase in ("cancel the water reminder", "delete my water reminder", "cancel reminder about water",
                       "cancel the 1:23 reminder"):
            for r in self.rems.items:
                r["status"] = "active"
            out = self.say(phrase)
            self.assertIn("Drink water", out, phrase)
            self.assertIn("Cancel", out)
            self.assertEqual([r["text"] for r in self.rems.active()], ["Call mum"], phrase)

    def test_nothing_found(self):
        out = self.say("cancel the water reminder")
        self.assertNotEqual(out, "No jobs match.")
        self.assertIn("water", out)

    def test_ambiguous_asks_then_cancels_chosen(self):
        self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW))
        self.rems.add(R.parse("remind me in 30 minutes to water the plants", NOW))
        out = self.say("cancel the water reminder")
        self.assertIn("Which one", out)
        self.assertEqual(len(self.rems.active()), 2)
        a = C.match("2")
        self.assertIsNotNone(a)
        o = Out()
        C.run_action(a, o)
        self.assertEqual([r["text"] for r in self.rems.active()], ["Drink water"])
        self.assertIn("plants", o.last)

    def test_reminder_and_job_both_match(self):
        self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW))
        job = self.add("Water the garden", at=self.NOW + 3600, kind=Kind.NOTIFY)
        out = self.say("cancel the water reminder")
        self.assertIn("Which one", out)
        o = Out()
        C.run_action(C.match("all"), o)
        self.assertEqual(self.rems.active(), [])
        self.assertEqual(self.eng.store.get(job.id).state.value, "cancelled")

    def test_nearby_phrasings(self):
        for phrase in ("cancel reminders about water", "cancel all water reminders", "delete the reminder about drinking water",
                       "cancel the first reminder", "cancel reminder 1", "cancel the reminder for water", "cancel water reminder"):
            for r in self.rems.items:
                r["status"] = "active"
            self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW)) if not self.rems.items else None
            if len(self.rems.items) < 2:
                self.rems.add(R.parse("remind me in 3 hours to call mum", NOW))
            out = self.say(phrase)
            self.assertIn("Drink water", out, phrase)
            self.assertEqual([r["text"] for r in self.rems.active()], ["Call mum"], phrase)

    def test_second_and_bare_reminder(self):
        self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW))
        self.rems.add(R.parse("remind me in 3 hours to call mum", NOW))
        out = self.say("cancel the 2nd reminder")
        self.assertIn("Call mum", out)
        self.assertEqual([r["text"] for r in self.rems.active()], ["Drink water"])
        self.rems.add(R.parse("remind me in 3 hours to call mum", NOW))
        self.assertIn("Which one", self.say("cancel that reminder"))
        self.assertEqual(len(self.rems.active()), 2)

    def test_all_matching_cancelled_together(self):
        self.rems.add(R.parse("remind me in 10 minutes to drink water", NOW))
        self.rems.add(R.parse("remind me in 30 minutes to water the plants", NOW))
        self.rems.add(R.parse("remind me in 3 hours to call mum", NOW))
        out = self.say("cancel all water reminders")
        self.assertIn("Cancelled 2", out)
        self.assertEqual([r["text"] for r in self.rems.active()], ["Call mum"])

    def test_job_only_unchanged(self):
        job = self.add("Water the garden", at=self.NOW + 3600)
        out = self.say("cancel the garden job")
        self.assertIn("Cancelled", out)
        self.assertEqual(self.eng.store.get(job.id).state.value, "cancelled")


if __name__ == "__main__":
    unittest.main()
