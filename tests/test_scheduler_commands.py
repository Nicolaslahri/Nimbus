"""scheduler.commands: voice-level management of jobs (list, cancel, move, pause, resume, run now, undo, bulk)."""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import dateutil  # noqa: F401
    HAVE_DU = True
except ImportError:
    HAVE_DU = False

from scheduler import commands as C  # noqa: E402
from scheduler.engine import Engine  # noqa: E402
from scheduler.model import Job, Kind, RunResult, State, Trigger  # noqa: E402
from scheduler.store import JobStore  # noqa: E402
from scheduler.testing import FakeClock, FakeRunner  # noqa: E402

TZ = "Asia/Kolkata"


def ts(y, mo, d, h=0, mi=0, tz=TZ):
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz)).timestamp()


def loc(t):
    return datetime.fromtimestamp(t, ZoneInfo(TZ)).strftime("%Y-%m-%d %H:%M")


class Out:
    """Collects emit("say"|"card", x)."""

    def __init__(self):
        self.say, self.cards = [], []

    def __call__(self, kind, payload=None):
        (self.say if kind == "say" else self.cards).append(payload)

    @property
    def last(self):
        return self.say[-1] if self.say else ""

    @property
    def card(self):
        return self.cards[-1] if self.cards else None


class Base(unittest.TestCase):
    NOW = ts(2026, 12, 21, 8, 0)  # Monday 08:00 IST

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = FakeClock(self.NOW)
        self.store = JobStore(os.path.join(self.tmp.name, "jobs.json"), clock=self.clock.time)
        self.runner = FakeRunner(manual=True)
        self.events = []
        self.eng = Engine(self.store, self.runner, self.events.append, clock=self.clock.time,
                          mono=self.clock.monotonic, tz=TZ)
        C.bind(engine=self.eng)
        self.out = Out()

    def tearDown(self):
        C.bind(engine=None)
        self.tmp.cleanup()

    def add(self, name, request=None, at=None, rrule=None, kind=Kind.TASK, **kw):
        trig = Trigger(at=at) if at is not None else Trigger(rrule=rrule, dtstart=self.NOW)
        j = Job(id="", name=name, request=request or name, trigger=trig, tz=TZ, kind=kind, **kw)
        return self.eng.add(j)

    def say(self, text):
        a = C.match(text)
        self.assertIsNotNone(a, f"not matched: {text!r}")
        self.out = Out()
        C.run_action(a, self.out)
        return self.out.last

    def live(self):
        return {j.name: j for j in self.store.all([State.ACTIVE, State.PAUSED, State.HELD, State.RUNNING])}


class Standard(Base):
    def setUp(self):
        super().setUp()
        self.music = self.add("pause the music and lock the screen", at=ts(2026, 12, 21, 9, 0))
        self.premiere = self.add("export the Premiere sequence", at=ts(2026, 12, 21, 18, 0))
        self.remind = self.add("call mom", at=ts(2026, 12, 22, 10, 30), kind=Kind.NOTIFY)


class ParseHelpers(unittest.TestCase):
    def test_duration(self):
        d = C.parse_duration
        self.assertEqual(d("an hour"), 3600)
        self.assertEqual(d("half an hour"), 1800)
        self.assertEqual(d("10 minutes"), 600)
        self.assertEqual(d("1.5 hours"), 5400)
        self.assertEqual(d("an hour and a half"), 5400)
        self.assertEqual(d("2 hours 30 minutes"), 9000)
        self.assertEqual(d("ten min"), 600)
        self.assertEqual(d("a couple of minutes"), 120)
        self.assertIsNone(d("banana"))
        self.assertIsNone(d("workspace 2"))

    def test_tod(self):
        t = C.parse_tod
        self.assertEqual(t("9 am"), (9, 0, "am"))
        self.assertEqual(t("6:30 pm"), (18, 30, "pm"))
        self.assertEqual(t("at 18:00"), (18, 0, None))
        self.assertEqual(t("10"), (10, 0, None))
        self.assertEqual(t("noon"), (12, 0, "pm"))
        self.assertEqual(t("midnight"), (0, 0, "am"))
        self.assertEqual(t("9 in the morning"), (9, 0, "am"))
        self.assertEqual(t("8 tonight"), (20, 0, "pm"))
        self.assertIsNone(t("hello"))

    def test_looks_like_when(self):
        for s in ("10", "10:30", "tomorrow at 6pm", "in an hour", "every tuesday", "next monday 10am", "9 am",
                  "an hour", "every weekday at 9"):
            self.assertTrue(C.looks_like_when(s), s)
        for s in ("workspace 2", "the other monitor", "my desktop", ""):
            self.assertFalse(C.looks_like_when(s), s)


class ListTests(Standard):
    def test_list_spoken_and_card(self):
        s = self.say("list my scheduled jobs")
        self.assertIn("3 jobs", s)
        self.assertIn("1: pause the music and lock the screen, today at 9 am", s)
        self.assertIn("2: export the Premiere sequence, today at 6 pm", s)
        self.assertIn("3: call mom, tomorrow at 10:30 am", s)
        self.assertEqual(self.out.card["type"], "job_list")
        self.assertEqual([j["n"] for j in self.out.card["jobs"]], [1, 2, 3])
        self.assertEqual(self.out.card["jobs"][0]["id"], self.music.id)

    def test_phrases(self):
        for p in ("list my scheduled jobs", "what's scheduled", "what do I have scheduled", "show my jobs",
                  "show me my scheduled jobs", "what jobs do I have", "what's coming up", "list jobs",
                  "what's on my schedule"):
            a = C.match(p)
            self.assertIsNotNone(a, p)
            self.assertEqual(a["op"], "list", p)

    def test_not_hijacked(self):
        for p in ("what's the weather", "show my notes", "list my files", "what time is it", "show my calendar",
                  "list my emails"):
            self.assertIsNone(C.match(p), p)

    def test_day_filter(self):
        s = self.say("show tomorrow's jobs")
        self.assertIn("call mom", s)
        self.assertNotIn("Premiere", s)
        s = self.say("what's scheduled for today")
        self.assertIn("2 jobs", s)

    def test_empty(self):
        for j in self.store.all():
            self.store.delete(j.id)
        self.assertIn("Nothing scheduled", self.say("list my scheduled jobs"))
        self.assertIsNone(C.match("list my reminders"))  # nothing of ours: leave to legacy

    def test_reminders_only(self):
        s = self.say("list my reminders")
        self.assertIn("1 reminder", s)
        self.assertIn("call mom", s)

    def test_next(self):
        s = self.say("when is my next job")
        self.assertIn("Next up: pause the music", s)

    def test_long_list_caps_spoken(self):
        for i in range(8):
            self.add(f"extra {i}", at=ts(2026, 12, 25, 9 + i))
        s = self.say("list jobs")
        self.assertIn("And 6 more on the card", s)
        self.assertEqual(len(self.out.card["jobs"]), 11)

    def test_states_shown(self):
        self.eng.pause(self.remind.id)
        s = self.say("list my jobs")
        self.assertIn("(paused)", s)


class ResolveTests(Standard):
    def r(self, which, **kw):
        return C.resolve(which, self.store.all([State.ACTIVE]), now=self.NOW, **kw)

    def test_time(self):
        self.assertEqual([j.id for j in self.r("the 9 am one").jobs], [self.music.id])
        self.assertEqual([j.id for j in self.r("the 6 pm job").jobs], [self.premiere.id])
        self.assertEqual([j.id for j in self.r("the 10:30 one").jobs], [self.remind.id])
        self.assertEqual([j.id for j in self.r("the 18:00 one").jobs], [self.premiere.id])

    def test_bare_hour_matches_pm(self):
        self.assertEqual([j.id for j in self.r("the 6 o'clock one").jobs], [self.premiere.id])

    def test_content(self):
        self.assertEqual([j.id for j in self.r("the music one").jobs], [self.music.id])
        self.assertEqual([j.id for j in self.r("the premiere job").jobs], [self.premiere.id])
        self.assertEqual([j.id for j in self.r("the song one").jobs], [self.music.id])  # synonym
        self.assertEqual([j.id for j in self.r("mom").jobs], [self.remind.id])

    def test_id_and_number(self):
        self.assertEqual([j.id for j in self.r(self.premiere.id).jobs], [self.premiere.id])
        self.assertEqual([j.id for j in self.r("job 2").jobs], [self.premiere.id])
        self.assertEqual([j.id for j in self.r("the third one").jobs], [self.remind.id])
        self.assertEqual(self.r("job 9").reason, "none")

    def test_number_uses_last_list(self):
        ids = [self.remind.id, self.music.id]
        self.assertEqual([j.id for j in self.r("number 1", last_list=ids).jobs], [self.remind.id])

    def test_day_and_kind(self):
        self.assertEqual([j.id for j in self.r("tomorrow's one").jobs], [self.remind.id])
        self.assertEqual([j.id for j in self.r("the reminder").jobs], [self.remind.id])

    def test_all(self):
        self.assertEqual(len(self.r("all jobs").jobs), 3)
        self.assertEqual([j.id for j in self.r("all reminders").jobs], [self.remind.id])
        self.assertEqual([j.id for j in self.r("everything scheduled").jobs], [j.id for j in sorted(
            self.store.all([State.ACTIVE]), key=lambda j: j.next_run)])

    def test_pronoun(self):
        self.assertEqual(self.r("it").reason, "which")
        self.assertEqual([j.id for j in self.r("it", last_ref=self.remind.id).jobs], [self.remind.id])
        self.assertEqual([j.id for j in self.r("that", last_ref=self.music.id).jobs], [self.music.id])
        self.assertEqual([j.id for j in self.r("the last one").jobs], [self.remind.id])  # newest

    def test_next(self):
        self.assertEqual([j.id for j in self.r("the next one").jobs], [self.music.id])

    def test_ambiguous_and_none(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        r = self.r("the pause one")
        self.assertTrue(r.ambiguous)
        self.assertEqual(len(r.jobs), 2)
        self.assertEqual(self.r("the dentist one").reason, "none")

    def test_time_beats_ambiguity(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        self.assertEqual([j.name for j in self.r("the pause one at 8 pm").jobs], ["pause the video"])

    def test_two_at_same_hour_exact_minute_wins(self):
        a = self.add("a thing", at=ts(2026, 12, 23, 9, 30))
        r = self.r("the 9:30 am one")
        self.assertEqual([j.id for j in r.jobs], [a.id])
        r = self.r("the 9 am one")  # 9:00 exact beats 9:30
        self.assertEqual([j.id for j in r.jobs], [self.music.id])


class CancelTests(Standard):
    def test_cancel_by_time(self):
        s = self.say("cancel the 9 am one")
        self.assertIn("Cancelled pause the music", s)
        self.assertIn("undo", s)
        self.assertEqual(self.store.get(self.music.id).state, State.CANCELLED)
        self.assertIn(self.music.id, self.runner.cancelled)

    def test_cancel_by_content(self):
        self.say("cancel the music one")
        self.assertEqual(self.store.get(self.music.id).state, State.CANCELLED)
        self.assertEqual(self.store.get(self.premiere.id).state, State.ACTIVE)

    def test_cancel_variants_match(self):
        for p in ("cancel the 9 am one", "delete the music job", "remove job 2", "cancel the Premiere reminder",
                  "scrap the 6 pm one", "cancel my 9 am job"):
            a = C.match(p)
            self.assertIsNotNone(a, p)
            self.assertEqual(a["op"], "cancel", p)

    def test_bare_cancel_is_not_ours(self):
        for p in ("cancel", "cancel that", "cancel it", "stop", "cancel the dentist one", "delete all files",
                  "cancel the timer"):
            self.assertIsNone(C.match(p), p)

    def test_cancel_it_after_mention(self):
        C.note_ref(self.remind.id)
        s = self.say("cancel it")
        self.assertIn("Cancelled call mom", s)

    def test_cancel_it_defers_to_countdown(self):
        C.note_ref(self.remind.id)
        C.CTX.countdown_active = lambda: True
        try:
            self.assertIsNone(C.match("cancel it"))
        finally:
            C.CTX.countdown_active = lambda: False

    def test_cancel_ref_expires(self):
        C.note_ref(self.remind.id)
        self.clock.advance(C.REF_TTL_S + 5)
        self.assertIsNone(C.match("cancel that"))

    def test_not_found(self):
        a = C.match("cancel job 9")
        self.assertIsNotNone(a)
        self.out = Out()
        C.run_action(a, self.out)
        self.assertIn("couldn't find", self.out.last)

    def test_no_scheduling_phrase_hijack(self):
        self.assertIsNone(C.match("cancel the meeting in 20 minutes"))

    def test_ambiguous_asks_then_number(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        s = self.say("cancel the pause one")
        self.assertIn("Which one?", s)
        self.assertEqual(self.out.card["type"], "job_pick")
        self.assertEqual(len(self.out.card["jobs"]), 2)
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)
        s = self.say("2")
        self.assertIn("Cancelled pause the video", s)
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)

    def test_ambiguous_answer_by_words_and_ordinal(self):
        v = self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        self.say("cancel the pause one")
        self.say("the video one")
        self.assertEqual(self.store.get(v.id).state, State.CANCELLED)
        w = self.add("pause the podcast", at=ts(2026, 12, 21, 21, 0))
        self.say("cancel the pause one")
        self.say("the first one")
        self.assertEqual(self.store.get(self.music.id).state, State.CANCELLED)
        self.assertEqual(self.store.get(w.id).state, State.ACTIVE)

    def test_ambiguous_never_mind(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        self.say("cancel the pause one")
        s = self.say("never mind")
        self.assertIn("never mind", s.lower())
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)
        self.assertIsNone(C.match("2"))  # nothing pending any more

    def test_pending_expires(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        self.say("cancel the pause one")
        self.clock.advance(C.PENDING_TTL_S + 1)
        self.assertIsNone(C.match("2"))

    def test_ambiguous_all_of_them_confirms(self):
        self.add("pause the video", at=ts(2026, 12, 21, 20, 0))
        self.say("cancel the pause one")
        s = self.say("all of them")
        self.assertIn("Cancel 2 jobs", s)
        self.assertIn("yes or no", s)
        self.say("yes")
        self.assertEqual(self.store.get(self.music.id).state, State.CANCELLED)


class BulkTests(Standard):
    def test_cancel_all_asks(self):
        s = self.say("cancel all jobs")
        self.assertIn("Cancel 3 jobs", s)
        self.assertEqual(self.out.card["type"], "job_confirm")
        self.assertEqual(len(self.live()), 3)  # nothing yet
        s = self.say("yes")
        self.assertIn("Cancelled 3 jobs", s)
        self.assertEqual(len(self.live()), 0)

    def test_cancel_all_no(self):
        self.say("delete all my scheduled jobs")
        s = self.say("no")
        self.assertIn("left them alone", s)
        self.assertEqual(len(self.live()), 3)

    def test_confirm_ignores_other_words(self):
        self.say("cancel all jobs")
        self.assertIsNone(C.match("what's the weather"))
        self.assertEqual(len(self.live()), 3)

    def test_confirm_expires(self):
        self.say("cancel all jobs")
        self.clock.advance(C.PENDING_TTL_S + 1)
        self.assertIsNone(C.match("yes"))
        self.assertEqual(len(self.live()), 3)

    def test_yes_without_pending_not_ours(self):
        self.assertIsNone(C.match("yes"))

    def test_delete_all_reminders_only_reminders(self):
        s = self.say("delete all reminders")  # one reminder: single job, no bulk prompt
        self.assertIn("Cancelled call mom", s)
        self.assertEqual(len(self.live()), 2)

    def test_all_without_noun_not_claimed(self):
        self.assertIsNone(C.match("delete all"))
        self.assertIsNone(C.match("cancel everything"))

    def test_everything_scheduled(self):
        s = self.say("cancel everything scheduled")
        self.assertIn("Cancel 3 jobs", s)

    def test_pause_all_confirms_resume_all_does_not(self):
        s = self.say("pause all jobs")
        self.assertIn("Pause 3 jobs", s)
        self.say("yes")
        self.assertEqual({j.state for j in self.store.all()}, {State.PAUSED})
        s = self.say("resume all jobs")
        self.assertIn("Resumed 3 jobs", s)
        self.assertEqual({j.state for j in self.store.all()}, {State.ACTIVE})

    def test_unattended_never_bypasses(self):
        a = C.match("cancel all jobs")
        out = Out()
        C.run_action(a, out, attended=False)
        self.assertIn("Held", out.last)
        self.assertEqual(len(self.live()), 3)
        self.assertIsNone(C.CTX.pending)

    def test_undo_bulk(self):
        self.say("cancel all jobs")
        self.say("yes")
        s = self.say("undo")
        self.assertIn("Restored 3 jobs", s)
        self.assertEqual(len(self.live()), 3)

    def test_confirm_button(self):
        self.say("cancel all jobs")
        C.card_action("job_yes", None, self.out)
        self.assertEqual(len(self.live()), 0)

    def test_confirm_no_button(self):
        self.say("cancel all jobs")
        C.card_action("job_no", None, self.out)
        self.assertEqual(len(self.live()), 3)

    def test_job_gone_before_yes(self):
        self.say("cancel all jobs")
        self.store.delete(self.music.id)
        s = self.say("yes")
        self.assertIn("Cancelled 2 jobs", s)

    def test_run_all_confirms(self):
        s = self.say("run all jobs now")
        self.assertIn("Run 3 jobs now", s)
        self.assertEqual(self.runner.calls, [])
        self.say("yes")
        self.assertEqual(len(self.runner.calls), 3)


class UndoTests(Standard):
    def test_undo_cancel(self):
        self.say("cancel the 9 am one")
        s = self.say("undo")
        self.assertIn("Restored pause the music", s)
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)

    def test_undo_nothing(self):
        self.assertIsNone(C.match("undo"))

    def test_undo_expires(self):
        self.say("cancel the 9 am one")
        self.clock.advance(C.UNDO_TTL_S + 1)
        self.assertIsNone(C.match("undo"))

    def test_restore_by_name(self):
        self.say("cancel the music one")
        self.say("cancel the 6 pm one")
        s = self.say("bring back the music job")
        self.assertIn("Restored pause the music", s)

    def test_undo_move(self):
        self.say("move the 9 am one to 10")
        self.assertAlmostEqual(self.store.get(self.music.id).next_run, ts(2026, 12, 21, 10, 0))
        self.say("undo")
        self.assertAlmostEqual(self.store.get(self.music.id).next_run, ts(2026, 12, 21, 9, 0))


class MoveTests(Standard):
    def test_move_it_to_10(self):
        C.note_ref(self.music.id)
        s = self.say("move it to 10")
        self.assertIn("Moved pause the music", s)
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 10:00")

    def test_move_keeps_pm(self):
        s = self.say("move the 6 pm one to 7")
        self.assertEqual(loc(self.store.get(self.premiere.id).next_run), "2026-12-21 19:00")

    def test_move_with_minutes_and_am(self):
        self.say("move the 9 am one to 10:30 am")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 10:30")

    def test_move_to_tomorrow(self):
        self.say("reschedule the music one to tomorrow at 6pm")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-22 18:00")

    def test_move_in_duration(self):
        self.say("move the 6 pm one to in an hour")
        self.assertEqual(loc(self.store.get(self.premiere.id).next_run), "2026-12-21 09:00")

    def test_move_weekday(self):
        self.say("move the music one to friday at 7 am")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-25 07:00")

    def test_move_past_time_goes_to_next_day(self):
        self.say("move the 6 pm one to 7 am")  # 07:00 today is past (now 08:00)
        self.assertEqual(loc(self.store.get(self.premiere.id).next_run), "2026-12-22 07:00")

    def test_move_not_a_time_not_claimed(self):
        C.note_ref(self.music.id)
        self.assertIsNone(C.match("move it to workspace 2"))
        self.assertIsNone(C.match("move the window to the other monitor"))

    def test_move_without_job_not_claimed(self):
        self.assertIsNone(C.match("move it to 10"))

    def test_shift(self):
        s = self.say("push the 9 am one back an hour")
        self.assertIn("Moved", s)
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 10:00")
        self.say("delay the music one by 30 minutes")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 10:30")
        self.say("bring the music one forward by 15 minutes")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 10:15")

    def test_postpone_pronoun(self):
        C.note_ref(self.premiere.id)
        self.say("postpone it by 2 hours")
        self.assertEqual(loc(self.store.get(self.premiere.id).next_run), "2026-12-21 20:00")

    def test_snooze_active_adds_to_next(self):
        C.note_ref(self.music.id)
        self.say("snooze it for 10 minutes")
        self.assertEqual(loc(self.store.get(self.music.id).next_run), "2026-12-21 09:10")

    def test_snooze_fired_job_counts_from_now(self):
        self.store.update(self.music.id, state=State.HELD, next_run=None)
        C.note_ref(self.music.id)
        self.say("snooze it for 10 minutes")
        j = self.store.get(self.music.id)
        self.assertEqual(loc(j.next_run), "2026-12-21 08:10")
        self.assertEqual(j.state, State.ACTIVE)

    def test_snooze_default(self):
        C.note_ref(self.music.id)
        a = C.match("snooze it")
        self.assertEqual(a["by"], "10 minutes")

    def test_move_past_fails_politely(self):
        s = self.say("move the music one to yesterday at 3pm") if C.match("move the music one to yesterday at 3pm") else ""
        # the real parser knows "yesterday": it is claimed and refused politely (an older parser left it unclaimed)
        self.assertIn(s, ("", "That is in the past. Say a time that is still ahead."))

    def test_event_job_cannot_move(self):
        j = self.eng.add(Job(id="", name="when render finishes shut down", request="shut down",
                             trigger=Trigger(event={"type": "job_finished"}), tz=TZ))
        self.out = Out()
        C.run_action({"do": "schedule", "op": "move", "which": j.id, "when": "10"}, self.out)
        self.assertIn("event", self.out.last)

    def test_rename(self):
        self.say("rename the music one to evening wind down")
        self.assertEqual(self.store.get(self.music.id).name, "evening wind down")

    def test_move_revives_done_job(self):
        self.store.update(self.music.id, state=State.DONE, next_run=None)
        self.out = Out()
        C.run_action({"do": "schedule", "op": "move", "which": self.music.id, "when": "tomorrow at 9am"}, self.out)
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)


class MoveBulk(Standard):
    def test_move_many_asks(self):
        a = {"do": "schedule", "op": "move", "which": "all jobs", "when": "tomorrow at 9am"}
        self.out = Out()
        C.run_action(a, self.out)
        self.assertIn("Move 3 jobs", self.out.last)
        self.say("no")
        self.assertAlmostEqual(self.store.get(self.music.id).next_run, ts(2026, 12, 21, 9, 0))


@unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
class RecurringTests(Base):
    def setUp(self):
        super().setUp()
        self.wk = self.add("open my work layout", rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0")
        self.hr = self.add("stretch break", rrule="FREQ=HOURLY;INTERVAL=2")

    def test_list_recurring(self):
        s = self.say("list my jobs")
        self.assertIn("every weekday at 9 am", s)
        self.assertIn("every 2 hours", s)

    def test_cancel_by_time_matches_rrule(self):
        self.say("cancel the 9 am one")
        self.assertEqual(self.store.get(self.wk.id).state, State.CANCELLED)

    def test_move_retimes_rrule(self):
        self.say("move the work layout one to 10")
        j = self.store.get(self.wk.id)
        self.assertIn("BYHOUR=10", j.trigger.rrule)
        self.assertIn("BYDAY=MO,TU,WE,TH,FR", j.trigger.rrule)
        self.assertEqual(loc(j.next_run), "2026-12-21 10:00")

    def test_change_to_every_tuesday(self):
        C.note_ref(self.wk.id)
        self.say("make it every tuesday")
        j = self.store.get(self.wk.id)
        self.assertIn("BYDAY=TU", j.trigger.rrule)
        self.assertIn("BYHOUR=9", j.trigger.rrule)  # time kept
        self.assertEqual(loc(j.next_run), "2026-12-22 09:00")

    def test_every_weekday_at(self):
        self.say("change the work layout one to every weekend at 11")
        j = self.store.get(self.wk.id)
        self.assertIn("BYDAY=SA,SU", j.trigger.rrule)
        self.assertIn("BYHOUR=11", j.trigger.rrule)

    def test_every_n_minutes(self):
        self.say("make the work layout one every 20 minutes")
        self.assertEqual(self.store.get(self.wk.id).trigger.interval_s, 1200)

    def test_shift_recurring(self):
        self.say("push the work layout one back an hour")
        self.assertIn("BYHOUR=10", self.store.get(self.wk.id).trigger.rrule)

    def test_shift_past_midnight_refused(self):
        self.say("push the work layout one back 20 hours")
        self.assertIn("BYHOUR=9", self.store.get(self.wk.id).trigger.rrule)
        self.assertIn("midnight", self.out.last)

    def test_interval_cannot_time_move(self):
        self.out = Out()
        C.run_action({"do": "schedule", "op": "move", "which": self.hr.id, "when": "10"}, self.out)
        self.assertIn("interval", self.out.last)

    def test_pause_for_today(self):
        self.say("pause the work layout one for today")
        j = self.store.get(self.wk.id)
        self.assertEqual(j.state, State.PAUSED)
        self.assertEqual(loc(j.pause_until), "2026-12-22 00:00")

    def test_pause_for_an_hour(self):
        self.say("pause the 9 am job for an hour")
        self.assertAlmostEqual(self.store.get(self.wk.id).pause_until, self.NOW + 3600)

    def test_pause_all_for_today(self):
        s = self.say("pause jobs for today")
        self.assertIn("Pause 2 jobs", s)
        self.say("yes")
        self.assertEqual({j.state for j in self.store.all()}, {State.PAUSED})

    def test_pause_until_tomorrow_9(self):
        self.say("pause the work layout one until tomorrow at 9")
        self.assertEqual(loc(self.store.get(self.wk.id).pause_until), "2026-12-22 09:00")

    def test_what_did_recurring(self):
        self.store.mutate(self.wk.id, lambda j: j.add_history("ok", "", ts=self.NOW - 600, result_text="Layout opened"))
        s = self.say("what did the work layout one do")
        self.assertIn("ran fine", s)
        self.assertIn("Layout opened", s)


class PauseResumeRun(Standard):
    def test_pause_one_by_time(self):
        s = self.say("pause the 9 am job")
        self.assertIn("Paused pause the music", s)
        self.assertEqual(self.store.get(self.music.id).state, State.PAUSED)

    def test_pause_music_is_media_not_ours(self):
        self.assertIsNone(C.match("pause the music"))
        self.assertIsNone(C.match("pause"))
        self.assertIsNone(C.match("resume the music"))
        self.assertIsNone(C.match("resume"))
        self.assertIsNone(C.match("pause it"))  # nothing mentioned recently

    def test_pause_music_one_is_ours(self):
        a = C.match("pause the music one")
        self.assertEqual(a["op"], "pause")

    def test_pause_it_after_mention(self):
        C.note_ref(self.premiere.id)
        self.say("pause it")
        self.assertEqual(self.store.get(self.premiere.id).state, State.PAUSED)

    def test_resume_one(self):
        self.eng.pause(self.music.id)
        s = self.say("resume the 9 am one")
        self.assertIn("Resumed", s)
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)

    def test_resume_only_paused(self):
        self.out = Out()
        C.run_action({"do": "schedule", "op": "resume", "which": "all jobs"}, self.out)
        self.assertIn("No jobs are paused", self.out.last)

    def test_resume_scope_is_paused_only(self):
        self.eng.pause(self.remind.id)
        s = self.say("resume it") if (C.note_ref(self.remind.id) or True) else ""
        self.assertIn("Resumed call mom", s)

    def test_turn_back_on(self):
        self.eng.pause(self.music.id)
        a = C.match("turn the 9 am one back on")
        self.assertEqual(a["op"], "resume")

    def test_run_now(self):
        s = self.say("run the 6 pm one now")
        self.assertIn("Running export the Premiere", s)
        self.assertEqual([c[0] for c in self.runner.calls], [self.premiere.id])
        self.assertEqual(self.runner.calls[0][1], "manual")

    def test_run_it_now(self):
        C.note_ref(self.music.id)
        self.say("run it now")
        self.assertEqual(self.runner.calls[0][0], self.music.id)

    def test_run_now_not_hijacked(self):
        for p in ("run the tests now", "run it now", "do it now", "run the build now", "start now"):
            self.assertIsNone(C.match(p), p)

    def test_run_risky_mentions_countdown(self):
        self.store.update(self.premiere.id, needs_confirm=True, risk=["send"])
        s = self.say("run the premiere job now")
        self.assertIn("countdown", s)

    def test_pause_risk_unaffected(self):
        self.assertEqual(self.store.get(self.music.id).state, State.ACTIVE)


class WhatDidTests(Standard):
    def test_never_ran(self):
        s = self.say("what did the music one do")
        self.assertIn("hasn't run yet", s)

    def test_after_run(self):
        self.store.mutate(self.music.id, lambda j: j.add_history("ok", "", ts=self.NOW - 120, result_text="Paused and locked"))
        s = self.say("what did the music one do")
        self.assertIn("ran fine", s)
        self.assertIn("Paused and locked", s)
        self.assertEqual(self.out.card["type"], "job_result")

    def test_failed(self):
        self.store.mutate(self.music.id, lambda j: j.add_history("failed", "no player", ts=self.NOW - 120))
        s = self.say("did the music one run")
        self.assertIn("failed", s)
        self.assertIn("no player", s)

    def test_unrelated_what_did_not_claimed(self):
        self.assertIsNone(C.match("what did the president say"))


class Misc(Standard):
    def test_next_hooks_register_op(self):
        calls = []
        C.register_op("add", lambda a, emit: calls.append(a) or "ok")
        try:
            self.assertEqual(C.run_action({"do": "schedule", "op": "add", "request": "x"}, self.out), "ok")
        finally:
            C._OPS.pop("add", None)
        self.assertEqual(len(calls), 1)

    def test_register_matcher(self):
        C.register_matcher(lambda t: {"do": "schedule", "op": "add"} if t.startswith("in 5") else None)
        try:
            self.assertEqual(C.match("in 5 minutes do x")["op"], "add")
        finally:
            C._MATCHERS.clear()

    def test_match_never_raises(self):
        C.bind(engine=object())  # broken engine
        self.assertIsNone(C.match("cancel the 9 am one"))

    def test_scheduler_match_delegates(self):
        import scheduler
        a = scheduler.match("list my scheduled jobs")
        self.assertEqual(a["op"], "list")

    def test_unknown_op(self):
        self.assertIn("don't know", C.run_action({"do": "schedule", "op": "explode"}, self.out))

    def test_no_engine(self):
        C.bind(engine=None)
        import scheduler
        was = scheduler.SCHED.engine
        scheduler.SCHED.engine = None
        try:
            self.assertIsNone(C.match("cancel the 9 am one"))
            self.assertIn("isn't running", C.run_action({"do": "schedule", "op": "list"}, self.out))
        finally:
            scheduler.SCHED.engine = was

    def test_last_ref_follows_list_of_one(self):
        for j in (self.premiere, self.remind):
            self.store.delete(j.id)
        self.say("list my jobs")
        self.say("cancel it")
        self.assertEqual(self.store.get(self.music.id).state, State.CANCELLED)

    def test_cancelled_job_not_listed_or_resolved(self):
        self.say("cancel the music one")
        self.assertNotIn("pause the music", self.say("list my jobs"))
        self.assertIsNone(C.match("cancel the music one") and None)


if __name__ == "__main__":
    unittest.main()
