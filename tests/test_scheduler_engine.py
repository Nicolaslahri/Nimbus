"""scheduler.engine with a fake clock: next-fire maths, DST, catch-up, jump detection, state machine, events."""
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    import dateutil  # noqa: F401
    HAVE_DU = True
except ImportError:
    HAVE_DU = False

from scheduler import model  # noqa: E402
from scheduler.model import Job, Kind, RunResult, State, Trigger, ValidationError  # noqa: E402
from scheduler.store import JobStore, LimitError  # noqa: E402
from scheduler.testing import FakeClock, FakeRunner  # noqa: E402

if HAVE_DU:
    from scheduler.engine import Engine, compute_next, local_to_epoch  # noqa: E402


def ts(y, mo, d, h=0, mi=0, tz="UTC"):
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(tz)).timestamp()


def loc(t, tz):
    return datetime.fromtimestamp(t, ZoneInfo(tz)).strftime("%Y-%m-%d %H:%M")


@unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
class ComputeNextTests(unittest.TestCase):
    def test_at(self):
        t = Trigger(at=100.0)
        self.assertEqual(compute_next(t, "UTC", 50), 100.0)
        self.assertIsNone(compute_next(t, "UTC", 100))

    def test_event_never(self):
        self.assertIsNone(compute_next(Trigger(event={"type": "x"}), "UTC", 0))

    def test_interval_anchored(self):
        t = Trigger(interval_s=600, dtstart=1000.0)
        self.assertEqual(compute_next(t, "UTC", 500), 1000.0)
        self.assertEqual(compute_next(t, "UTC", 1000), 1600.0)
        self.assertEqual(compute_next(t, "UTC", 1599), 1600.0)
        self.assertEqual(compute_next(t, "UTC", 99_999), 100_000.0)

    def test_interval_count_until(self):
        t = Trigger(interval_s=100, dtstart=1000.0, count=3)  # 1000 1100 1200
        self.assertEqual(compute_next(t, "UTC", 1100), 1200.0)
        self.assertIsNone(compute_next(t, "UTC", 1200))
        u = Trigger(interval_s=100, dtstart=1000.0, until=1150.0)
        self.assertEqual(compute_next(u, "UTC", 1000), 1100.0)
        self.assertIsNone(compute_next(u, "UTC", 1100))

    def test_daily_utc(self):
        d0 = ts(2026, 6, 1, 9)
        t = Trigger(rrule="FREQ=DAILY", dtstart=d0)
        self.assertEqual(loc(compute_next(t, "UTC", ts(2026, 6, 1, 9)), "UTC"), "2026-06-02 09:00")
        self.assertEqual(loc(compute_next(t, "UTC", ts(2026, 6, 1, 8)), "UTC"), "2026-06-01 09:00")

    def test_weekdays_skip_weekend(self):
        t = Trigger(rrule="FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", dtstart=ts(2026, 6, 1, 9))  # Mon
        fri = ts(2026, 6, 5, 9)
        self.assertEqual(loc(compute_next(t, "UTC", fri), "UTC"), "2026-06-08 09:00")  # Monday

    def test_timezone_wall_clock(self):
        tz = "Asia/Kolkata"
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 6, 1, 9, tz=tz))
        n = compute_next(t, tz, ts(2026, 6, 1, 10, tz=tz))
        self.assertEqual(loc(n, tz), "2026-06-02 09:00")
        self.assertEqual(loc(n, "UTC"), "2026-06-02 03:30")

    def test_count_and_until_for_rrule(self):
        d0 = ts(2026, 6, 1, 9)
        t = Trigger(rrule="FREQ=DAILY", dtstart=d0, count=2)
        n1 = compute_next(t, "UTC", d0)
        self.assertEqual(loc(n1, "UTC"), "2026-06-02 09:00")
        self.assertIsNone(compute_next(t, "UTC", n1))
        u = Trigger(rrule="FREQ=DAILY", dtstart=d0, until=ts(2026, 6, 3, 9))
        self.assertEqual(loc(compute_next(u, "UTC", ts(2026, 6, 2, 9)), "UTC"), "2026-06-03 09:00")
        self.assertIsNone(compute_next(u, "UTC", ts(2026, 6, 3, 9)))

    def test_month_end_skips_short_months(self):
        t = Trigger(rrule="FREQ=MONTHLY;BYMONTHDAY=31", dtstart=ts(2026, 1, 31, 9))
        self.assertEqual(loc(compute_next(t, "UTC", ts(2026, 1, 31, 9)), "UTC"), "2026-03-31 09:00")

    def test_leap_day(self):
        t = Trigger(rrule="FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29", dtstart=ts(2024, 2, 29, 9))
        self.assertEqual(loc(compute_next(t, "UTC", ts(2024, 2, 29, 9)), "UTC"), "2028-02-29 09:00")

    def test_midnight_rollover(self):
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 6, 1, 0, 0))
        self.assertEqual(loc(compute_next(t, "UTC", ts(2026, 6, 1, 23, 59)), "UTC"), "2026-06-02 00:00")

    def test_reanchor_matches_naive_expansion(self):
        d0 = ts(2025, 1, 1, 0, 3)
        t = Trigger(rrule="FREQ=MINUTELY;INTERVAL=7", dtstart=d0)
        after = ts(2026, 6, 1, 12, 0)
        n = compute_next(t, "UTC", after)
        self.assertGreater(n, after)
        self.assertEqual((n - d0) % (7 * 60), 0)
        self.assertLessEqual(n - after, 7 * 60)
        self.assertEqual(compute_next(t, "UTC", n - 1), n)

    def test_bad_rrule(self):
        with self.assertRaises(ValidationError):
            compute_next(Trigger(rrule="FREQ=NOPE", dtstart=1.0), "UTC", 0)

    def test_bad_tz(self):
        with self.assertRaises(ValidationError):
            compute_next(Trigger(rrule="FREQ=DAILY", dtstart=1.0), "Mars/Base", 0)


@unittest.skipUnless(HAVE_DU, "python-dateutil not installed")
class DstTests(unittest.TestCase):
    def test_london_spring_gap_shifts_to_first_valid_minute(self):
        tz = "Europe/London"  # 2026-03-29: 01:00 -> 02:00, so 01:30 does not exist
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 3, 27, 1, 30, tz))
        n = compute_next(t, tz, ts(2026, 3, 28, 1, 30, tz))
        self.assertEqual(loc(n, tz), "2026-03-29 02:00")
        self.assertEqual(loc(n, "UTC"), "2026-03-29 01:00")
        n2 = compute_next(t, tz, n)
        self.assertEqual(loc(n2, tz), "2026-03-30 01:30")  # back to normal the next day

    def test_new_york_spring_gap(self):
        tz = "America/New_York"  # 2026-03-08: 02:00 -> 03:00
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 3, 6, 2, 30, tz))
        n = compute_next(t, tz, ts(2026, 3, 7, 2, 30, tz))
        self.assertEqual(loc(n, tz), "2026-03-08 03:00")

    def test_local_to_epoch_gap_and_fold(self):
        tz = ZoneInfo("Europe/London")
        gap = local_to_epoch(datetime(2026, 3, 29, 1, 15), tz)
        self.assertEqual(loc(gap, "Europe/London"), "2026-03-29 02:00")
        fold = local_to_epoch(datetime(2026, 10, 25, 1, 30), tz)  # ambiguous: first occurrence = BST
        self.assertEqual(loc(fold, "UTC"), "2026-10-25 00:30")

    def test_london_fall_back_fires_once(self):
        tz = "Europe/London"  # 2026-10-25: 02:00 BST -> 01:00 GMT, 01:30 happens twice
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 10, 23, 1, 30, tz))
        n = compute_next(t, tz, ts(2026, 10, 24, 1, 30, tz))
        self.assertEqual(loc(n, "UTC"), "2026-10-25 00:30")  # first occurrence
        n2 = compute_next(t, tz, n)
        self.assertEqual(loc(n2, tz), "2026-10-26 01:30")  # the repeated 01:30 GMT is skipped

    def test_fall_back_from_inside_second_pass(self):
        tz = "Europe/London"
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 10, 23, 1, 30, tz))
        second = datetime(2026, 10, 25, 1, 10, tzinfo=ZoneInfo(tz), fold=1).timestamp()  # 01:10 GMT, after first 01:30 BST
        self.assertEqual(loc(compute_next(t, tz, second), tz), "2026-10-26 01:30")

    def test_hourly_across_fall_back_never_goes_backwards(self):
        tz = "Europe/London"
        t = Trigger(rrule="FREQ=HOURLY", dtstart=ts(2026, 10, 25, 0, 0, tz))
        cur, seen = ts(2026, 10, 24, 23, 0, tz), []
        for _ in range(8):
            cur = compute_next(t, tz, cur)
            seen.append(cur)
        self.assertEqual(seen, sorted(set(seen)))

    def test_daily_noon_across_dst_keeps_wall_clock(self):
        tz = "America/New_York"
        t = Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 3, 7, 12, 0, tz))
        n = compute_next(t, tz, ts(2026, 3, 7, 12, 0, tz))
        self.assertEqual(loc(n, tz), "2026-03-08 12:00")
        self.assertEqual(loc(n, "UTC"), "2026-03-08 16:00")


class EngCase(unittest.TestCase):
    def setUp(self):
        if not HAVE_DU:
            self.skipTest("python-dateutil not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = FakeClock(ts(2026, 6, 1, 8, 0))
        self.store = JobStore(os.path.join(self.tmp.name, "jobs.json"), clock=self.clock.time)
        self.runner = FakeRunner()
        self.events = []
        self.eng = Engine(self.store, self.runner, self.events.append, clock=self.clock.time, mono=self.clock.monotonic,
                          tz="UTC", stagger_s=2.0)
        self.eng.start(thread=False)
        self.eng.tick()  # consume the startup catch-up tick

    def tearDown(self):
        self.eng.stop()
        self.tmp.cleanup()

    def kinds(self):
        return [e["kind"] for e in self.events]

    def job(self, trigger, **kw):
        return self.eng.add(Job(id=kw.pop("id", ""), name=kw.pop("name", "j"), request=kw.pop("request", "pause the music"),
                                trigger=trigger, tz=kw.pop("tz", "UTC"), **kw))

    def in_(self, s, **kw):
        return self.job(Trigger(at=self.clock.time() + s), **kw)

    def go(self, s):
        self.clock.advance(s)
        self.eng.tick()


class AddTests(EngCase):
    def test_one_shot_next_run(self):
        j = self.in_(3600)
        self.assertEqual(j.next_run, self.clock.time() + 3600)
        self.assertEqual(len(j.id), 6)
        self.assertEqual(j.history[0].outcome, "created")
        self.assertIn("added", self.kinds())

    def test_past_rejected_but_few_seconds_ok(self):
        with self.assertRaises(ValidationError):
            self.in_(-3600)
        self.in_(-30)

    def test_too_far_rejected(self):
        with self.assertRaises(ValidationError):
            self.in_(6 * 365 * 86400)

    def test_min_interval_rrule(self):
        with self.assertRaises(ValidationError):
            self.job(Trigger(rrule="FREQ=SECONDLY"))
        with self.assertRaises(ValidationError):
            self.job(Trigger(interval_s=10))

    def test_every_five_minutes_allowed(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.assertEqual(j.next_run, self.clock.time() + 300)

    def test_exhausted_schedule_rejected(self):
        with self.assertRaises(ValidationError):
            self.job(Trigger(rrule="FREQ=DAILY", dtstart=self.clock.time() - 86400 * 3, until=self.clock.time() - 86400))

    def test_event_job_has_no_next_run(self):
        j = self.job(Trigger(event={"type": "job_finished"}))
        self.assertIsNone(j.next_run)

    def test_bad_tz(self):
        with self.assertRaises(ValidationError):
            self.in_(60, tz="Nope/Zone")

    def test_limit(self):
        old = model.MAX_ACTIVE
        model.MAX_ACTIVE = 2
        try:
            self.in_(60)
            self.in_(60)
            with self.assertRaises(LimitError):
                self.in_(60)
        finally:
            model.MAX_ACTIVE = old

    def test_default_dtstart_filled(self):
        j = self.job(Trigger(rrule="FREQ=DAILY"))
        self.assertEqual(j.trigger.dtstart, self.clock.time())


class FireTests(EngCase):
    def test_one_shot_fires_once_and_is_done(self):
        j = self.in_(3600)
        self.go(3599)
        self.assertEqual(self.runner.calls, [])
        self.go(2)
        self.assertEqual([c[:2] for c in self.runner.calls], [(j.id, "due")])
        got = self.store.get(j.id)
        self.assertEqual((got.state, got.run_count, got.next_run), (State.DONE, 1, None))
        self.assertEqual(got.history[-1].outcome, "ok")
        self.assertIsNotNone(got.finished_at)
        self.go(7200)
        self.assertEqual(len(self.runner.calls), 1)

    def test_recurring_advances_before_run_no_double_fire(self):
        self.runner.manual = True
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        first = j.next_run
        self.go(301)
        mid = self.store.get(j.id)
        self.assertEqual(mid.state, State.RUNNING)
        self.assertEqual(mid.next_run, first + 300)  # advanced while the run is still going
        self.go(1)
        self.assertEqual(len(self.runner.calls), 1)  # RUNNING jobs are not re-dispatched
        self.runner.resolve()
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)
        self.assertEqual(self.runner.calls[0][2], first)

    def test_recurring_keeps_going(self):
        self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        for _ in range(4):
            self.go(300)
        self.assertEqual(len(self.runner.calls), 4)

    def test_exhausted_recurring_becomes_done(self):
        # dtstart is the first occurrence and counts toward `count`
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5", count=2, dtstart=self.clock.time() + 300))
        self.go(300)
        self.go(300)
        self.assertEqual(self.store.get(j.id).state, State.DONE)
        self.go(900)
        self.assertEqual(len(self.runner.calls), 2)

    def test_job_snapshot_passed_to_runner_is_running(self):
        self.in_(10)
        self.go(11)
        self.assertEqual(self.runner.jobs[0].state, State.RUNNING)

    def test_runner_exception_is_failure_not_wedge(self):
        def boom(job, reason):
            raise RuntimeError("x")
        self.runner.submit = boom
        j = self.in_(10)
        self.go(11)
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.FAILED)
        self.assertIn("runner error", got.history[-1].result_text)

    def test_unavailable_runner_fails_loudly(self):
        from scheduler.protocols import UnavailableRunner
        self.eng.set_runner(UnavailableRunner())
        j = self.in_(10)
        self.go(11)
        self.assertEqual(self.store.get(j.id).state, State.FAILED)


class OutcomeTests(EngCase):
    def test_held_one_shot(self):
        self.runner.default = RunResult("held", "needs confirm", held_reason="send")
        j = self.in_(10)
        self.go(11)
        self.assertEqual(self.store.get(j.id).state, State.HELD)
        self.assertIn("held", self.kinds())

    def test_held_recurring_stays_active(self):
        self.runner.default = RunResult("held", "", held_reason="away")
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.go(301)
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.ACTIVE)
        self.assertEqual(got.history[-1].outcome, "held")
        self.assertIsNotNone(got.next_run)

    def test_held_job_can_be_run_now(self):
        self.runner.default = RunResult("held")
        j = self.in_(10)
        self.go(11)
        self.runner.default = RunResult("ok", "done")
        self.eng.fire_now(j.id)
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_cancelled_by_user_countdown_one_shot(self):
        self.runner.default = RunResult("cancelled")
        j = self.in_(10)
        self.go(11)
        self.assertEqual(self.store.get(j.id).state, State.CANCELLED)

    def test_cancelled_run_of_recurring_is_just_skipped(self):
        self.runner.default = RunResult("cancelled")
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.go(301)
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)

    def test_failed_one_shot(self):
        self.runner.default = RunResult("failed", "boom")
        j = self.in_(10)
        self.go(11)
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.FAILED)
        self.assertEqual(got.history[-1].outcome, "failed")

    def test_three_failures_pause_recurring(self):
        self.runner.default = RunResult("failed", "boom")
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        for _ in range(2):
            self.go(300)
            self.assertEqual(self.store.get(j.id).state, State.ACTIVE)
        self.go(300)
        self.assertEqual(self.store.get(j.id).state, State.PAUSED)
        self.assertIn("paused_auto", self.kinds())
        self.go(3000)
        self.assertEqual(len(self.runner.calls), 3)

    def test_success_resets_failure_streak(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.runner.default = RunResult("failed")
        self.go(300)
        self.go(300)
        self.runner.default = RunResult("ok")
        self.go(300)
        self.assertEqual(self.store.get(j.id).fail_streak, 0)

    def test_busy_timeout_retries_then_holds(self):
        self.runner.default = RunResult("busy_timeout")
        j = self.in_(10)
        self.go(11)
        got = self.store.get(j.id)
        self.assertEqual((got.state, got.retries), (State.ACTIVE, 1))
        self.assertEqual(got.next_run, self.clock.time() + 120)
        for _ in range(2):
            self.go(121)
        got = self.store.get(j.id)
        self.assertEqual(got.retries, 3)
        self.go(121)
        self.assertEqual(self.store.get(j.id).state, State.HELD)
        self.assertEqual(len(self.runner.calls), 4)

    def test_after_run_hook(self):
        seen = []
        self.eng.add_hook("after_run", lambda job, res: seen.append((job.id, res.outcome)))
        j = self.in_(10)
        self.go(11)
        self.assertEqual(seen, [(j.id, "ok")])


class CatchUpTests(EngCase):
    def test_suspend_within_grace_runs_once_late(self):
        j = self.in_(600)
        self.clock.suspend(600 + 1200)  # lid closed across the due time, woke 20 min late
        self.eng.tick()
        self.assertEqual([c[1] for c in self.runner.calls], ["late"])
        self.assertIn("clock_jump", self.kinds())
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_suspend_past_grace_is_missed_not_run(self):
        j = self.in_(600)
        self.clock.suspend(600 + 4 * 3600)
        self.eng.tick()
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.MISSED)
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(got.history[-1].outcome, "missed")
        self.assertIn("missed", self.kinds())

    def test_reminder_grace_is_a_day(self):
        j = self.in_(600, kind=Kind.NOTIFY)
        self.clock.suspend(600 + 4 * 3600)
        self.eng.tick()
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_custom_grace(self):
        self.in_(600, grace_s=60)
        self.clock.suspend(600 + 120)
        self.eng.tick()
        self.assertEqual(self.runner.calls, [])

    def test_recurring_collapses_missed_slots_into_one_run(self):
        j = self.job(Trigger(rrule="FREQ=HOURLY", dtstart=self.clock.time()))
        self.clock.suspend(5 * 3600 + 600)  # 5 slots passed; latest was 10 min ago
        self.eng.tick()
        self.assertEqual(len(self.runner.calls), 1)
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.ACTIVE)
        self.assertGreater(got.next_run, self.clock.time())
        self.assertTrue(any("collapsed" in h.detail for h in got.history))

    def test_recurring_past_grace_skips_to_next_future_slot(self):
        j = self.job(Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 6, 1, 9)))
        self.clock.suspend(3 * 86400 + 4 * 3600)  # 12:00 on the 4th; latest slot (09:00) is 3 h old; grace 1 h
        self.eng.tick()
        self.assertEqual(self.runner.calls, [])
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.ACTIVE)
        self.assertEqual(loc(got.next_run, "UTC"), "2026-06-05 09:00")
        self.assertEqual(got.history[-1].outcome, "missed")

    def test_startup_catch_up_after_restart(self):
        j = self.in_(600)
        self.eng.stop()
        self.clock.advance(1000)  # nimbus was closed and reopened 7 minutes after the due time
        eng2 = Engine(self.store, self.runner, self.events.append, clock=self.clock.time, mono=self.clock.monotonic, tz="UTC")
        eng2.start(thread=False)
        eng2.tick()
        self.assertEqual([c[1] for c in self.runner.calls], ["late"])
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_catch_up_runs_are_staggered(self):
        ids = [self.in_(100 + i).id for i in range(3)]
        self.clock.suspend(400)
        self.eng.tick()
        self.assertEqual(len(self.runner.calls), 1)
        self.clock.advance(2.5)
        self.eng.tick()
        self.assertEqual(len(self.runner.calls), 2)
        self.clock.advance(2.0)
        self.eng.tick()
        self.assertEqual(sorted(c[0] for c in self.runner.calls), sorted(ids))

    def test_missed_does_not_consume_a_stagger_slot(self):
        self.in_(100, grace_s=10)  # will be missed
        keep = self.in_(110)
        self.clock.suspend(400)
        self.eng.tick()
        self.assertEqual([c[0] for c in self.runner.calls], [keep.id])

    def test_missed_hook(self):
        seen = []
        self.eng.add_hook("missed", lambda job, n: seen.append((job.id, n)))
        j = self.in_(100, grace_s=10)
        self.clock.suspend(400)
        self.eng.tick()
        self.assertEqual(seen, [(j.id, 1)])


class JumpDetectionTests(EngCase):
    def test_normal_time_passing_is_not_a_jump(self):
        for _ in range(5):
            self.go(25)
        self.assertNotIn("clock_jump", self.kinds())

    def test_ntp_step_forward_detected(self):
        self.clock.set_wall(self.clock.time() + 3600)
        self.eng.tick()
        self.assertIn("clock_jump", self.kinds())

    def test_clock_set_back_detected_and_nothing_fires(self):
        j = self.in_(600)
        self.clock.set_wall(self.clock.time() - 7200)
        self.eng.tick()
        self.assertIn("clock_jump", self.kinds())
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)

    def test_small_drift_tolerated(self):
        self.clock.wall += 3
        self.eng.tick()
        self.assertNotIn("clock_jump", self.kinds())

    def test_recompute_all_keeps_correct_schedule(self):
        j = self.job(Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 6, 1, 9)))
        before = self.store.get(j.id).next_run
        self.eng.recompute_all()
        self.assertEqual(self.store.get(j.id).next_run, before)

    def test_set_tz_moves_wall_clock_rules(self):
        j = self.job(Trigger(rrule="FREQ=DAILY", dtstart=ts(2026, 6, 1, 9)))
        self.eng.set_tz("UTC")
        self.assertEqual(self.store.get(j.id).next_run, ts(2026, 6, 1, 9))


class ManageTests(EngCase):
    def test_pause_skips_and_resume_recomputes_without_catch_up(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.eng.pause(j.id)
        self.go(1800)
        self.assertEqual(self.runner.calls, [])
        self.eng.resume(j.id)
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.ACTIVE)
        self.assertGreater(got.next_run, self.clock.time())
        self.go(1)
        self.assertEqual(self.runner.calls, [])

    def test_pause_until_auto_resumes(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.eng.pause(j.id, until=self.clock.time() + 900)
        self.go(600)
        self.assertEqual(self.store.get(j.id).state, State.PAUSED)
        self.go(400)
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)
        self.go(300)
        self.assertEqual(len(self.runner.calls), 1)

    def test_cancel_then_restore(self):
        j = self.in_(600)
        self.eng.cancel(j.id)
        self.assertEqual(self.store.get(j.id).state, State.CANCELLED)
        self.assertIn(j.id, self.runner.cancelled)
        self.go(700)
        self.assertEqual(self.runner.calls, [])
        with self.assertRaises(ValidationError):
            self.eng.restore(j.id)  # time passed: cannot restore a past one-shot
        k = self.in_(600)
        self.eng.cancel(k.id)
        self.eng.restore(k.id)
        self.assertEqual(self.store.get(k.id).state, State.ACTIVE)

    def test_cancel_mid_run_sticks(self):
        self.runner.manual = True
        j = self.in_(10)
        self.go(11)
        self.eng.cancel(j.id)
        self.runner.resolve(RunResult("ok"))
        self.assertEqual(self.store.get(j.id).state, State.CANCELLED)

    def test_reschedule_moves_next_run(self):
        j = self.in_(600)
        self.eng.reschedule(j.id, Trigger(at=self.clock.time() + 7200))
        self.assertEqual(self.store.get(j.id).next_run, self.clock.time() + 7200)
        self.go(900)
        self.assertEqual(self.runner.calls, [])

    def test_reschedule_accepts_spec_like_object(self):
        class Spec:
            trigger = Trigger(at=self.clock.time() + 100)
            tz = "Asia/Kolkata"
            name = "renamed"
            grace_s = 5
        j = self.in_(600)
        new = self.eng.reschedule(j.id, Spec())
        self.assertEqual((new.name, new.tz, new.grace_s), ("renamed", "Asia/Kolkata", 5))

    def test_reschedule_revives_missed_and_validates(self):
        j = self.in_(100)
        self.clock.suspend(100 + 5 * 3600)
        self.eng.tick()
        self.assertEqual(self.store.get(j.id).state, State.MISSED)
        self.eng.reschedule(j.id, Trigger(at=self.clock.time() + 60))
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)
        with self.assertRaises(ValidationError):
            self.eng.reschedule(j.id, Trigger(at=self.clock.time() - 9999))
        self.assertEqual(self.store.get(j.id).next_run, self.clock.time() + 60)  # failed edit changes nothing

    def test_fire_now_one_shot_ends_it(self):
        j = self.in_(3600)
        self.eng.fire_now(j.id)
        self.assertEqual(self.runner.calls[0][1], "manual")
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_fire_now_recurring_keeps_schedule(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        nxt = j.next_run
        self.eng.fire_now(j.id)
        got = self.store.get(j.id)
        self.assertEqual((got.state, got.next_run), (State.ACTIVE, nxt))

    def test_fire_now_paused_stays_paused(self):
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.eng.pause(j.id)
        self.eng.fire_now(j.id)
        self.assertEqual(self.store.get(j.id).state, State.PAUSED)

    def test_pause_rejects_finished(self):
        j = self.in_(10)
        self.go(11)
        with self.assertRaises(ValidationError):
            self.eng.pause(j.id)

    def test_delete(self):
        j = self.in_(600)
        self.assertTrue(self.eng.delete(j.id))
        self.assertIsNone(self.store.get(j.id))

    def test_unknown_id(self):
        with self.assertRaises(KeyError):
            self.eng.cancel("nope00")


class EventTests(EngCase):
    def ev(self, **kw):
        return self.job(Trigger(event={"type": "job_finished", "match": kw.get("match", {}), "cooldown_s": kw.get("cd", 30)}))

    def test_match_and_fire(self):
        j = self.ev(match={"name": "render"})
        self.assertEqual(self.eng.on_event("job_finished", name="My Render 01"), 1)
        self.assertEqual(self.runner.calls[0][:2], (j.id, "event"))
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)

    def test_no_match(self):
        self.ev(match={"name": "render"})
        self.assertEqual(self.eng.on_event("job_finished", name="export"), 0)
        self.assertEqual(self.eng.on_event("other", name="render"), 0)

    def test_cooldown_then_again(self):
        self.ev(cd=30)
        self.assertEqual(self.eng.on_event("job_finished"), 1)
        self.assertEqual(self.eng.on_event("job_finished"), 0)
        self.clock.advance(31)
        self.assertEqual(self.eng.on_event("job_finished"), 1)

    def test_burst_across_jobs_none_dropped(self):
        for _ in range(5):
            self.ev()
        self.assertEqual(self.eng.on_event("job_finished"), 5)
        self.assertEqual(len(self.runner.calls), 5)

    def test_once_event_job_done_after_first(self):
        j = self.job(Trigger(event={"type": "job_finished", "once": True}))
        self.eng.on_event("job_finished")
        self.assertEqual(self.store.get(j.id).state, State.DONE)

    def test_paused_event_job_ignored(self):
        j = self.ev()
        self.eng.pause(j.id)
        self.assertEqual(self.eng.on_event("job_finished"), 0)

    def test_overlapping_event_runs_restore_state_once(self):
        self.runner.manual = True
        j = self.ev(cd=0)
        self.eng.on_event("job_finished")
        self.eng.on_event("job_finished")
        self.runner.resolve()
        self.assertEqual(self.store.get(j.id).state, State.RUNNING)
        self.runner.resolve()
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)


class RecoveryTests(EngCase):
    def test_running_one_shot_at_startup_is_failed_not_rerun(self):
        self.runner.manual = True
        j = self.in_(10)
        self.go(11)
        self.eng.stop()
        runner2 = FakeRunner()
        eng2 = Engine(self.store, runner2, self.events.append, clock=self.clock.time, mono=self.clock.monotonic, tz="UTC")
        eng2.start(thread=False)
        eng2.tick()
        got = self.store.get(j.id)
        self.assertEqual(got.state, State.FAILED)
        self.assertEqual(got.history[-1].outcome, "interrupted")
        self.assertEqual(runner2.calls, [])

    def test_running_recurring_at_startup_back_to_active(self):
        self.runner.manual = True
        j = self.job(Trigger(rrule="FREQ=MINUTELY;INTERVAL=5"))
        self.go(301)
        eng2 = Engine(self.store, FakeRunner(), self.events.append, clock=self.clock.time, mono=self.clock.monotonic, tz="UTC")
        eng2.start(thread=False)
        self.assertEqual(self.store.get(j.id).state, State.ACTIVE)

    def test_store_recovered_event(self):
        self.store.recovered = "backup"
        self.eng.start(thread=False)
        self.assertIn("store_recovered", self.kinds())


class OsWakeClaimTests(EngCase):
    def test_other_process_already_claimed_occurrence(self):
        j = self.in_(600, os_wake=True)
        self.store.claim(j.id, j.next_run)  # the --run-job process got there first
        self.go(601)
        self.assertEqual(self.runner.calls, [])

    def test_claim_taken_when_os_wake(self):
        j = self.in_(600, os_wake=True)
        self.go(601)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.store.get(j.id).last_claim, j.next_run)


class ThreadTests(unittest.TestCase):
    def test_real_loop_fires_and_stops(self):
        if not HAVE_DU:
            self.skipTest("python-dateutil not installed")
        with tempfile.TemporaryDirectory() as d:
            store = JobStore(os.path.join(d, "jobs.json"))
            runner = FakeRunner()
            eng = Engine(store, runner, tz="UTC", max_tick_s=0.2)
            eng.start()
            try:
                j = eng.add(Job(id="", name="n", request="r", trigger=Trigger(at=time.time() + 0.4), tz="UTC"))
                deadline = time.time() + 5
                while not runner.calls and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual([c[0] for c in runner.calls], [j.id])
            finally:
                eng.stop()
            self.assertFalse(eng._thread.is_alive())

    def test_nudge_picks_up_new_job_quickly(self):
        if not HAVE_DU:
            self.skipTest("python-dateutil not installed")
        with tempfile.TemporaryDirectory() as d:
            store = JobStore(os.path.join(d, "jobs.json"))
            runner = FakeRunner()
            eng = Engine(store, runner, tz="UTC", max_tick_s=30)
            eng.start()
            try:
                time.sleep(0.2)  # loop is now asleep for up to 30 s
                eng.add(Job(id="", name="n", request="r", trigger=Trigger(at=time.time() + 0.3), tz="UTC"))
                deadline = time.time() + 5
                while not runner.calls and time.time() < deadline:
                    time.sleep(0.05)
                self.assertEqual(len(runner.calls), 1)
            finally:
                eng.stop()


if __name__ == "__main__":
    unittest.main()
