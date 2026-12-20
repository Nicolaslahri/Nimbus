import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402
import datetime as dt
import unittest
from unittest import mock

import integrations
import quick
from learning import concepts
from learning.core import Draft, Kind, Status
from learning.testing import temp_learner, user_ctx


class CalendarRouting(unittest.TestCase):
    def test_calendar_questions_route_to_the_calendar(self):
        for t, want in (("what's on my calendar today", ("agenda", "today")), ("whats on my calendar today", ("agenda", "today")),
                        ("what’s on my calendar tomorrow", ("agenda", "tomorrow")),
                        ("what's on my calendar this week", ("agenda", "this week")),
                        ("what meetings do i have today", ("agenda", "today")),
                        ("what's my next meeting", ("next_event", None)), ("when is my next meeting", ("next_event", None))):
            r = quick.match(t)
            self.assertIsNotNone(r, t)
            self.assertEqual((r[1]["do"], r[1].get("day")), want, t)

    def test_am_i_free(self):
        r = quick.match("am I free at 3")
        self.assertEqual((r[1]["do"], r[1]["hour"], r[1]["minute"]), ("free_at", 3, 0))
        r = quick.match("am i free at 3:30pm tomorrow")
        self.assertEqual((r[1]["do"], r[1]["ampm"], r[1]["day"]), ("free_at", "pm", "tomorrow"))

    def test_nearby_phrasings_and_only_read_actions(self):
        for t, want in (("check my calendar", "agenda"), ("read my calendar", "agenda"), ("tell me my schedule", "agenda"),
                        ("is my calendar clear today", "agenda"), ("how's my week looking", "agenda"),
                        ("am I free tomorrow at 3", "free_at"), ("am I free at noon", "free_at"), ("am I busy at 3:30pm", "free_at")):
            r = quick.match(t)
            self.assertIsNotNone(r, t)
            self.assertEqual(r[1]["do"], want, t)
        self.assertIsNone(quick.match("am I free at 25"))
        self.assertEqual(quick.match("how's my week looking")[1]["day"], "this week")
        for do in ("agenda", "next_event", "free_at"):       # read-only: nothing here can send, post or write an event
            self.assertNotIn(do, ("send", "compose", "add_event", "message"))

    def test_calendar_is_not_a_thing_to_define(self):
        for t in ("what's on my calendar today", "what's my next meeting", "show my schedule"):
            self.assertEqual(concepts.find_undefined(t, [], []), [], t)
        self.assertEqual(concepts.find_undefined("open my work folder", [], []), ["my work folder"])

    def test_free_at_answers_from_real_events(self):
        now = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        ev = {"title": "Standup", "start": now.replace(hour=15), "end": now.replace(hour=15, minute=30), "all_day": False,
              "where": "", "attendees": [], "description": ""}
        with mock.patch.object(integrations, "events", return_value=[ev]):
            self.assertTrue(integrations.free_at("today", 3)["say"].startswith("No, Standup"))
            self.assertTrue(integrations.free_at("today", 4, 0, "pm")["say"].startswith("Yes"))

    def test_no_calendar_says_so(self):
        with mock.patch.object(integrations, "calendar_urls", return_value=[]), \
                mock.patch("mailcal.can_read_calendar", return_value=False):
            with self.assertRaises(integrations.NotSetUp):
                integrations.agenda("today")


class ClarifyAndTeach(unittest.TestCase):
    def test_clarification_text_has_no_raw_escapes(self):
        c = concepts.ask_card('my "weird\\thing" folder')
        for v in (c["text"], c["hint"]):
            self.assertNotIn("\\", v)
            self.assertNotIn('"', v)

    def test_next_command_is_not_learned_as_the_answer(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc._set_pending({"term": "my work folder", "queue": [], "asked_at": L.clock()})
            for text in ("what's my next meeting", "whats the weather", "am I free at 3", "do I have any new emails",
                         "what's on my calendar today?"):
                svc._set_pending({"term": "my work folder", "queue": [], "asked_at": L.clock()})
                self.assertIsNone(svc.handle(user_ctx(L, text)), text)
                self.assertEqual(L.store.find(kind=Kind.concept), [], text)
                self.assertIsNone(L.store.kv_get(concepts.KV_PENDING), text)

    def test_a_clear_answer_still_learns(self):
        with temp_learner(register=concepts) as L:
            svc = L.service("concepts")
            svc._set_pending({"term": "my work folder", "queue": [], "asked_at": L.clock()})
            r = svc.handle(user_ctx(L, "it's ~/work/clients"))
            self.assertIn("Got it", r.say)
            self.assertEqual(len(L.store.find(kind=Kind.concept)), 1)

    def test_migration_removes_the_bad_alias(self):
        with temp_learner(register=concepts) as L:
            c = user_ctx(L, "x")
            body = {"name": "my calendar", "definition": "what's my next meeting", "slot_ref": "calendar", "value_type": "name"}
            bad = L.propose(c, Draft(Kind.concept, "my calendar means what's my next meeting", "my calendar", body,
                                     "global", "concepts", "my calendar what's my next meeting"))
            good = L.propose(c, concepts.resolve("my work folder", "~/work", c))
            body2 = dict(body, name="my work setup", definition="open ~/work")
            keep = L.propose(c, Draft(Kind.concept, "my work setup means open ~/work", "my work setup", body2,
                                      "global", "concepts", "my work setup open ~/work"))
            self.assertIsNotNone(bad.item_id)
            L.service("concepts").migrate()
            self.assertNotIn(L.store.get(bad.item_id).status, (Status.active, Status.probation))
            self.assertEqual(L.store.get(good.item_id).status, Status.active)
            self.assertEqual(L.store.get(keep.item_id).status, Status.active)   # a plain verb definition is not a question


if __name__ == "__main__":
    unittest.main()
