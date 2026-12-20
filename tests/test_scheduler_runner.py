"""scheduler.runner against a fake daemon: queue, busy wait, countdown, hold, cancel, reporting."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import threading
import time
import unittest

from scheduler.model import Job, Kind, RunResult, Trigger
from scheduler.runner import Runner
from scheduler.safety import Safety


def job(text="pause the music", jid="j1", kind=Kind.TASK, confirmed=None, risk=None, needs=False):
    return Job(id=jid, name=text[:20], request=text, trigger=Trigger(at=1.0), tz="UTC", kind=kind,
               confirmed_at=confirmed, risk=risk or [], needs_confirm=needs)


class FakeDaemon:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or RunResult("ok", "done it")
        self.busy_for = 0
        self.cancelled = []
        self.gate = None  # Event: block run_job until set

    def busy(self):
        if self.busy_for > 0:
            self.busy_for -= 1
            return True
        return False

    def run_job(self, job, text, unattended=False, confirmed=False):
        self.calls.append({"id": job.id, "text": text, "unattended": unattended, "confirmed": confirmed})
        if self.gate:
            self.gate.wait(5)
        return self.result

    def cancel_job(self, jid):
        self.cancelled.append(jid)
        if self.gate:
            self.gate.set()


class Env:
    def __init__(self, presence="present", **kw):
        self.events, self.notes = [], []
        self.daemon = FakeDaemon()
        self.safety = Safety(idle_fn=lambda: {"present": 1, "idle": 150, "away": 900, "unknown": None}[self.p],
                             locked_fn=lambda: False)
        self.p = presence
        kw.setdefault("countdown_s", 0.3)
        kw.setdefault("busy_poll_s", 0.01)
        self.runner = Runner(self.daemon, None, self.events.append, self.safety,
                             notify=lambda t, b="": self.notes.append((t, b)), **kw)

    def run(self, j, reason="due", timeout=5):
        return self.runner.submit(j, reason, 1.0).result(timeout)

    def cards(self, type_):
        return [e for e in self.events if e.get("ev") == "card" and e.get("type") == type_]


class SafeJobs(unittest.TestCase):
    def test_runs_through_daemon_with_request_text(self):
        e = Env()
        r = e.run(job("pause the music and lock the screen"))
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(e.daemon.calls[0]["text"], "pause the music and lock the screen")
        self.assertFalse(e.daemon.calls[0]["unattended"])
        self.assertEqual(e.cards("job_countdown"), [])
        self.assertEqual(e.cards("job_result")[0]["text"], "done it")
        self.assertEqual(e.notes, [])  # present: no OS notification

    def test_away_runs_safe_job_unattended_and_notifies(self):
        e = Env("away")
        r = e.run(job())
        self.assertEqual(r.outcome, "ok")
        self.assertTrue(e.daemon.calls[0]["unattended"])
        self.assertEqual(len(e.notes), 1)

    def test_failed_result_reported_and_notified(self):
        e = Env()
        e.daemon.result = RunResult("failed", "no such window")
        r = e.run(job())
        self.assertEqual(r.outcome, "failed")
        self.assertFalse(e.cards("job_result")[0]["ok"])
        self.assertIn("Failed", e.notes[0][0])

    def test_daemon_exception_becomes_failed(self):
        e = Env()
        e.daemon.run_job = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        r = e.run(job())
        self.assertEqual(r.outcome, "failed")
        self.assertIn("boom", r.text)
        self.assertTrue(e.runner._thread.is_alive())  # the worker survives

    def test_duration_filled(self):
        e = Env()
        self.assertGreaterEqual(e.run(job()).duration_s, 0)


class Notify(unittest.TestCase):
    def test_reminder_rings_without_daemon_or_countdown(self):
        e = Env("away")
        r = e.run(job("call the dentist", kind=Kind.NOTIFY))
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(e.daemon.calls, [])
        ring = e.cards("ring")[0]
        self.assertEqual(ring["label"], "call the dentist")
        self.assertIn({"ev": "say", "data": "call the dentist"}, e.events)
        self.assertEqual(e.notes[0], ("Reminder", "call the dentist"))

    def test_reminder_with_risky_words_is_not_gated(self):
        e = Env()
        self.assertEqual(e.run(job("send the invoice", kind=Kind.NOTIFY)).outcome, "ok")


class Queue(unittest.TestCase):
    def test_burst_of_five_none_dropped_in_order(self):
        e = Env()
        futs = [e.runner.submit(job(f"task {i}", jid=f"j{i}"), "event", None) for i in range(5)]
        self.assertTrue(all(f.result(5).outcome == "ok" for f in futs))
        self.assertEqual([c["id"] for c in e.daemon.calls], [f"j{i}" for i in range(5)])

    def test_same_job_five_times(self):
        e = Env()
        futs = [e.runner.submit(job(), "event", float(i)) for i in range(5)]
        self.assertTrue(all(f.result(5).outcome == "ok" for f in futs))
        self.assertEqual(len(e.daemon.calls), 5)

    def test_waits_while_busy_then_runs(self):
        e = Env()
        e.daemon.busy_for = 5
        self.assertEqual(e.run(job()).outcome, "ok")

    def test_busy_timeout(self):
        e = Env(busy_max_s=0.1)
        e.daemon.busy_for = 10 ** 6
        r = e.run(job())
        self.assertEqual(r.outcome, "busy_timeout")
        self.assertEqual(e.daemon.calls, [])

    def test_cancel_queued_run(self):
        e = Env()
        e.daemon.gate = threading.Event()
        first = e.runner.submit(job("a", "a"), "due", None)
        time.sleep(0.1)
        second = e.runner.submit(job("b", "b"), "due", None)
        e.runner.cancel("b")
        self.assertEqual(second.result(2).outcome, "cancelled")
        e.daemon.gate.set()
        self.assertEqual(first.result(5).outcome, "ok")
        self.assertEqual([c["id"] for c in e.daemon.calls], ["a"])

    def test_cancel_running_stops_the_task(self):
        e = Env()
        e.daemon.gate = threading.Event()
        f = e.runner.submit(job("a", "a"), "due", None)
        time.sleep(0.15)
        e.runner.cancel("a")
        self.assertEqual(e.daemon.cancelled, ["a"])
        self.assertIn(f.result(5).outcome, ("ok", "cancelled"))  # resolves, never hangs


class RiskyGate(unittest.TestCase):
    def test_countdown_card_then_timeout_runs_when_present_and_confirmed(self):
        e = Env()
        r = e.run(job("shut down the computer", confirmed=100.0))
        self.assertEqual(r.outcome, "ok")
        cd = e.cards("job_countdown")[0]
        self.assertIn("power", cd["risk"])
        self.assertEqual(e.daemon.calls[0]["confirmed"], True)

    def test_timeout_holds_when_not_confirmed_at_creation(self):
        e = Env()
        r = e.run(job("send the invoice to John"))
        self.assertEqual(r.outcome, "held")
        self.assertEqual(e.daemon.calls, [])
        self.assertIn("never confirmed", r.held_reason)
        self.assertEqual(e.cards("job_held")[0]["id"], "j1")
        self.assertTrue(e.notes)

    def test_timeout_holds_when_user_went_idle(self):
        e = Env("idle")
        r = e.run(job("shut down", confirmed=100.0))
        self.assertEqual(r.outcome, "held")
        self.assertEqual(e.daemon.calls, [])

    def test_away_holds_immediately_even_if_confirmed(self):
        e = Env("away", countdown_s=30)
        t0 = time.time()
        r = e.run(job("shut down the computer", confirmed=100.0))
        self.assertEqual(r.outcome, "held")
        self.assertLess(time.time() - t0, 3)  # no 30 s wait for a user who is not there
        self.assertEqual(e.cards("job_countdown"), [])
        self.assertEqual(e.daemon.calls, [])
        self.assertIn("away", r.held_reason)
        self.assertTrue(e.notes)

    def test_unknown_presence_is_away_for_risky(self):
        e = Env("unknown")
        self.assertEqual(e.run(job("delete the temp files", confirmed=1.0)).outcome, "held")

    def test_unknown_presence_is_fine_for_safe(self):
        e = Env("unknown")
        self.assertEqual(e.run(job("pause the music")).outcome, "ok")

    def test_cancel_during_countdown(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("shut down", confirmed=1.0), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        self.assertTrue(e.runner.answer("j1", "cancel"))
        self.assertEqual(f.result(3).outcome, "cancelled")
        self.assertEqual(e.daemon.calls, [])

    def test_run_now_overrides_unconfirmed(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("send the invoice to John"), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        e.runner.answer("j1", "run_now")
        self.assertEqual(f.result(3).outcome, "ok")
        self.assertTrue(e.daemon.calls[0]["confirmed"])

    def test_skip_once(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("shut down", confirmed=1.0), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        e.runner.answer("j1", "skip_once")
        r = f.result(3)
        self.assertEqual(r.outcome, "cancelled")
        self.assertIn("skipped", r.text)

    def test_esc_cancels_every_countdown(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("shut down", confirmed=1.0), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        self.assertTrue(e.runner.cancel_countdowns())
        self.assertEqual(f.result(3).outcome, "cancelled")
        self.assertFalse(e.runner.cancel_countdowns())

    def test_runner_cancel_reaches_countdown(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("shut down", confirmed=1.0), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        e.runner.cancel("j1")
        self.assertEqual(f.result(3).outcome, "cancelled")

    def test_creation_risk_list_forces_gate_even_if_text_looks_safe(self):
        e = Env()
        r = e.run(job("run my cleanup", risk=["delete"], confirmed=None))
        self.assertEqual(r.outcome, "held")
        self.assertEqual(e.daemon.calls, [])

    def test_needs_confirm_flag_alone_gates(self):
        e = Env()
        self.assertEqual(e.run(job("do the thing", needs=True)).outcome, "held")

    def test_manual_run_by_present_user_skips_countdown(self):
        e = Env()
        r = e.run(job("send the invoice to John"), reason="manual")
        self.assertEqual(r.outcome, "ok")
        self.assertEqual(e.cards("job_countdown"), [])
        self.assertTrue(e.daemon.calls[0]["confirmed"])

    def test_manual_run_when_away_still_holds(self):
        e = Env("away")
        self.assertEqual(e.run(job("send the invoice"), reason="manual").outcome, "held")

    def test_held_result_from_daemon_is_reported(self):
        e = Env()
        e.daemon.result = RunResult("held", "", held_reason="delete 3 files")
        r = e.run(job("clean up"))
        self.assertEqual(r.outcome, "held")
        self.assertEqual(e.cards("job_held")[0]["reason"], "delete 3 files")

    def test_unattended_flag_passed_when_not_present(self):
        e = Env("idle")
        e.run(job("pause the music"))
        self.assertTrue(e.daemon.calls[0]["unattended"])


class Lifecycle(unittest.TestCase):
    def test_stop_cancels_countdown_and_refuses_new(self):
        e = Env(countdown_s=5)
        f = e.runner.submit(job("shut down", confirmed=1.0), "due", None)
        for _ in range(100):
            if e.runner.countdown_pending():
                break
            time.sleep(0.02)
        e.runner.stop()
        self.assertEqual(f.result(3).outcome, "cancelled")
        self.assertEqual(e.runner.submit(job(), "due", None).result(1).outcome, "cancelled")

    def test_missing_run_job_fails_loudly(self):
        e = Env()
        e.runner.daemon = object()
        self.assertEqual(e.run(job()).outcome, "failed")


class WithEngine(unittest.TestCase):
    """The real Engine + Runner + store, fake clock: a due job reaches the daemon and its result lands in history."""

    def test_due_job_runs_and_history_records_result(self):
        import os
        import tempfile
        try:
            import dateutil  # noqa: F401
        except ImportError:
            self.skipTest("python-dateutil not installed")
        from scheduler.engine import Engine
        from scheduler.store import JobStore
        from scheduler.testing import FakeClock
        clk = FakeClock()
        with tempfile.TemporaryDirectory() as d:
            store = JobStore(os.path.join(d, "jobs.json"), clock=clk.time)
            env = Env()
            eng = Engine(store, env.runner, env.events.append, clock=clk.time, mono=clk.monotonic, tz="UTC")
            j = job("pause the music", jid="eng1")
            j.trigger = Trigger(at=clk.time() + 60)
            j.next_run = j.trigger.at
            eng.add(j)
            clk.advance(61)
            eng.tick()
            for _ in range(100):
                got = store.get("eng1")
                if got and got.state.value == "done":
                    break
                time.sleep(0.02)
            got = store.get("eng1")
            self.assertEqual(got.state.value, "done")
            self.assertEqual(got.history[-1].result_text, "done it")
            self.assertEqual(env.daemon.calls[0]["text"], "pause the music")


if __name__ == "__main__":
    unittest.main()
