"""nimbusd wiring for the scheduler: run_job, tagging/muting, held-for-confirm, schedule action, card buttons."""
import os as _os, sys as _sys; [_sys.path.insert(0, _p) for _p in (_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "windows"), _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "voice")) if _p not in _sys.path]  # noqa: E402  winfix-r4:overlay-tests script mode `python tests\x.py` needs the repo on sys.path
import io
import json
import sys
import threading
import time
import unittest
from unittest import mock

import nimbusd
from scheduler.model import Job, Trigger


def mkjob(text="pause the music", jid="d1"):
    return Job(id=jid, name="the music", request=text, trigger=Trigger(at=1.0), tz="UTC")


class Out:
    """Capture what the daemon prints to the bar."""

    def __enter__(self):
        self.buf = io.StringIO()
        self.p1 = mock.patch.object(nimbusd.sys, "stdout", self.buf)
        self.p2 = mock.patch.object(nimbusd, "log_line", lambda l: None)
        self.p1.start(); self.p2.start()
        return self

    def __exit__(self, *a):
        self.p1.stop(); self.p2.stop()

    @property
    def events(self):
        return [json.loads(l) for l in self.buf.getvalue().splitlines() if l.strip()]

    def of(self, ev):
        """What the bar got for `ev`; every line also carries run and seq (the feedback layer stamps them), dropped here."""
        return [{k: v for k, v in e["data"].items() if k not in ("run", "seq")} if isinstance(e["data"], dict) else e["data"]
                for e in self.events if e["ev"] == ev]


def daemon():
    d = nimbusd.Daemon.__new__(nimbusd.Daemon)
    d.task = None
    d.model = "test-model"
    d.history = []
    d._job_lock = threading.Lock()
    d.last_task_end = 0.0
    d.last_window = d.last_app = ""
    d.pending = None
    return d


def fake_go(script):
    """Replace Task.go with `script(task)`."""
    return mock.patch.object(nimbusd.Task, "go", lambda self, model: script(self))


class RunJob(unittest.TestCase):
    def setUp(self):
        self.hands = mock.patch.object(nimbusd, "Hands", mock.MagicMock())
        self.screen = mock.patch.object(nimbusd.Daemon, "screen", mock.MagicMock(), create=True)
        self.act = mock.patch.object(nimbusd.desktop, "active_window", return_value={})
        for p in (self.hands, self.screen, self.act):
            p.start(); self.addCleanup(p.stop)

    def test_ok_result_is_last_say_and_events_tagged(self):
        def go(t):
            nimbusd.emit("say", "Paused")
            nimbusd.emit("card", {"type": "info", "title": "x"})
            nimbusd.emit("exit", {"ok": True, "ms": 5})
            t.said = "Paused"
        with Out() as o, fake_go(go):
            r = daemon().run_job(mkjob(), "pause the music", unattended=False, confirmed=False)
        self.assertEqual((r.outcome, r.text), ("ok", "Paused"))
        card = o.of("card")[0]
        self.assertEqual((card["scheduled"], card["job"]), ("d1", "the music"))
        self.assertEqual([e["state"] for e in o.of("scheduled")], ["start", "end"])
        self.assertIn("Paused", o.of("say"))

    def test_marks_task_and_clears_context(self):
        seen = {}

        def go(t):
            seen.update(sched=t.scheduled, un=t.unattended, conf=t.job_confirmed, ask=t.ask_before == "more", ctx=nimbusd._JOB_CTX)
            nimbusd.emit("exit", {"ok": True})
        with Out(), fake_go(go):
            daemon().run_job(mkjob(), "x", unattended=True, confirmed=True)
        self.assertEqual((seen["sched"], seen["un"], seen["conf"], seen["ask"]), ("d1", True, True, True))
        self.assertIsNone(nimbusd._JOB_CTX)

    def test_unattended_mutes_speech_but_keeps_result(self):
        def go(t):
            nimbusd.emit("say", "Locked")
            nimbusd.emit("exit", {"ok": True})
        with Out() as o, fake_go(go):
            r = daemon().run_job(mkjob(), "lock", unattended=True)
        self.assertEqual(o.of("say"), [])
        self.assertEqual(r.text, "Locked")

    def test_failed_exit(self):
        def go(t):
            nimbusd.emit("exit", {"ok": False, "error": "no window"})
        with Out(), fake_go(go):
            r = daemon().run_job(mkjob(), "x")
        self.assertEqual((r.outcome, r.text), ("failed", "no window"))

    def test_exception_is_failed_and_context_cleared(self):
        def go(t):
            raise RuntimeError("kaput")
        with Out(), fake_go(go), mock.patch.object(nimbusd, "log_error"):
            r = daemon().run_job(mkjob(), "x")
        self.assertEqual(r.outcome, "failed")
        self.assertIn("kaput", r.text)
        self.assertIsNone(nimbusd._JOB_CTX)

    def test_busy_daemon_returns_busy_timeout(self):
        d = daemon()
        d.task = mock.Mock(stopped=False, _running=True)
        with Out():
            r = d.run_job(mkjob(), "x")
        self.assertEqual(r.outcome, "busy_timeout")
        self.assertTrue(d.busy())

    def test_cancelled_by_cancel_job(self):
        d = daemon()

        def go(t):
            d.cancel_job("d1")
            nimbusd.emit("exit", {"ok": False, "error": "cancelled"})
        with Out(), fake_go(go):
            r = d.run_job(mkjob(), "x")
        self.assertEqual(r.outcome, "cancelled")

    def test_history_gets_scheduled_marker(self):
        def go(t):
            t.said = "Paused"
            nimbusd.emit("exit", {"ok": True})
        d = daemon()
        with Out(), fake_go(go):
            d.run_job(mkjob(), "pause the music")
        self.assertTrue(d.history[-1]["request"].startswith("[scheduled job the music]"))
        self.assertFalse(d.busy())

    def test_scheduled_flag_set_only_during_run(self):
        from scheduler import safety
        seen = []

        def go(t):
            seen.append(safety.in_scheduled_run())
            nimbusd.emit("exit", {"ok": True})
        with Out(), fake_go(go):
            daemon().run_job(mkjob(), "x")
        self.assertEqual(seen, [True])
        self.assertFalse(safety.in_scheduled_run())

    def test_stored_request_is_not_an_answer_to_a_pending_question(self):
        d = daemon()
        d.pending = {"until": 9e12, "question": "which city?", "slot": "city", "then": {}, "hint": ""}
        t = mock.MagicMock(spec=nimbusd.Task)
        t.scheduled = "d1"
        t.d = d
        self.assertFalse(nimbusd.Task.answer_pending(t, 0.0))
        self.assertIsNotNone(d.pending)


class TaskSafety(unittest.TestCase):
    def mk(self, **kw):
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.scheduled, t.unattended, t.job_confirmed, t.dry, t.held = "j", False, False, False, None
        # what Task.__init__ gives the feedback layer (run controls, steps), for a Task built without it
        t.user_paused, t.pause_req, t.control, t.open_steps, t.steps, t.did = False, "", "running", {}, [], []
        t.cur_step, t.total, t.finished, t.last_confirm, t.phase = "", None, False, "", ("ask", "")
        t.target_shown, t.last_progress, t.model_name, t.t_start, t.run = False, 0.0, "", time.time(), ""
        t.gate = nimbusd.takeover.Gate(False, lambda *a, **k: None)  # the takeover gate (pause / step mode / the user's mouse)
        t.budget = nimbusd.verify.Budget(40, 3)
        t.observer = mock.MagicMock()
        t.lctx, t.recorded, t.rec_secret, t.probes = None, [], False, []
        t.__dict__.update(kw)
        return t

    def test_confirm_unattended_raises_held(self):
        t = self.mk(unattended=True)
        with self.assertRaises(nimbusd.HeldForConfirm) as c:
            t.confirm("Delete 3 files")
        self.assertEqual(c.exception.summary, "Delete 3 files")

    def test_gate_only_for_unconfirmed_scheduled(self):
        risky = {"do": "run", "cmd": "rm -rf ~/old"}
        self.assertTrue(self.mk().sched_gate(risky, ""))
        self.assertFalse(self.mk(job_confirmed=True).sched_gate(risky, ""))
        self.assertFalse(self.mk(scheduled=None).sched_gate(risky, ""))
        self.assertFalse(self.mk(dry=True).sched_gate(risky, ""))

    def test_gate_classifies_actions(self):
        t = self.mk()
        # deletes-only policy: an unconfirmed job is held only for a delete; sends and shutdowns hold only in "More"
        self.assertFalse(t.sched_gate({"do": "whatsapp", "to": "mom", "text": "hi"}, ""))
        self.assertFalse(t.sched_gate({"do": "quick", "args": {"do": "power", "action": "shutdown"}}, ""))
        self.assertTrue(t.sched_gate({"do": "click", "destructive": True}, "Delete"))
        self.assertTrue(t.sched_gate({"do": "run", "cmd": "rm -rf ~/Documents"}, ""))
        self.assertFalse(t.sched_gate({"do": "run", "cmd": "ls ~"}, ""))
        t = self.mk(ask_before="more")
        self.assertTrue(t.sched_gate({"do": "whatsapp", "to": "mom", "text": "hi"}, ""))
        self.assertTrue(t.sched_gate({"do": "quick", "args": {"do": "power", "action": "shutdown"}}, ""))
        self.assertFalse(t.sched_gate({"do": "media", "action": "pause"}, ""))
        self.assertFalse(t.sched_gate({"do": "quick", "args": {"do": "lock"}}, ""))
        self.assertFalse(t.sched_gate({"do": "spotify", "query": "lofi"}, ""))

    def test_run_actions_held_stops_task_and_records_held(self):
        t = self.mk(unattended=True, stopped=False, why="", n=0, ask_deletes=True)
        t.cv = threading.Condition()
        t.escs = []
        t.hands = mock.MagicMock()
        t.brain = None
        t.screen = mock.MagicMock()
        t.act = lambda a, w: t.confirm("Delete 3 files")
        t.label = lambda a: "Delete files"
        t.point = lambda a: None
        with Out():
            res = t.run_actions([{"do": "run", "cmd": "rm x"}, {"do": "run", "cmd": "later"}], [])
        self.assertEqual(t.held, "Delete 3 files")
        self.assertTrue(t.stopped)
        self.assertEqual(len(res), 1)
        self.assertIn("HELD", res[0])


class ScheduleAction(unittest.TestCase):
    def mk(self, scheduled=None):
        t = nimbusd.Task.__new__(nimbusd.Task)
        t.scheduled, t.said = scheduled, ""
        t.confirm = lambda s: True
        t.hands, t.d = mock.MagicMock(), mock.MagicMock()
        t.ask_deletes, t.dry, t.job_confirmed, t.unattended = False, False, True, False
        return t

    def test_delegates_to_scheduler_run_action_with_confirmer(self):
        from scheduler import safety
        seen = {}

        def run_action(a, emit):
            seen["confirm"] = safety.current_confirmer()
            seen["a"] = a
            return "Scheduled for 1 hour"
        t = self.mk()
        with mock.patch.object(nimbusd.scheduler, "run_action", run_action):
            r = t.act({"do": "schedule", "op": "add", "when": "in 1 hour", "request": "lock"}, [])
        self.assertEqual(r, "Scheduled for 1 hour")
        self.assertTrue(seen["confirm"]("ok?"))
        self.assertIsNone(safety.current_confirmer())
        self.assertEqual(t.said, "Scheduled for 1 hour")

    def test_not_installed_yet_says_so(self):
        t = self.mk()
        with Out() as o, mock.patch.object(nimbusd.scheduler, "run_action", side_effect=NotImplementedError):
            r = t.act({"do": "schedule", "op": "list"}, [])
        self.assertIn("not installed", r)
        self.assertTrue(o.of("say"))

    def test_scheduled_job_cannot_schedule(self):
        t = self.mk(scheduled="j1")
        with mock.patch.object(nimbusd.scheduler, "run_action") as ra:
            r = t.act({"do": "schedule", "op": "add", "when": "in 1 hour", "request": "x"}, [])
        ra.assert_not_called()
        self.assertIn("cannot schedule", r)

    def test_label(self):
        t = self.mk()
        self.assertEqual(t.label({"do": "schedule", "op": "cancel"}), "Cancel job")
        self.assertEqual(t.label({"do": "schedule"}), "Schedule")


class CardsAndEvents(unittest.TestCase):
    def test_card_buttons_reach_the_runner(self):
        d = daemon()
        runner = mock.Mock()
        runner.answer.return_value = True
        with mock.patch.object(d, "sched_runner", return_value=runner):
            self.assertTrue(d.sched_card("job_cancel", "j1"))
            runner.answer.assert_called_with("j1", "cancel")
            self.assertTrue(d.sched_card("job_run_now", "j1"))
            runner.answer.assert_called_with("j1", "run_now")
            self.assertTrue(d.sched_card("job_skip", "j1"))
            runner.answer.assert_called_with("j1", "skip_once")
            self.assertFalse(d.sched_card("copy", "x"))

    def test_run_now_on_held_job_fires_engine(self):
        d = daemon()
        runner = mock.Mock()
        runner.answer.return_value = False  # no countdown waiting: it is a held job
        with mock.patch.object(d, "sched_runner", return_value=runner), \
                mock.patch.object(nimbusd.scheduler.SCHED, "engine", mock.Mock()) as eng:
            self.assertTrue(d.sched_card("job_run_now", "j1"))
        eng.fire_now.assert_called_with("j1")

    def test_sched_emit_adapts_dicts(self):
        d = daemon()
        with Out() as o:
            d._sched_emit({"ev": "card", "type": "job_countdown", "id": "j1"})
            d._sched_emit({"ev": "say", "data": "hello"})
            d._sched_emit({"ev": "job_event", "kind": "fired", "id": "j1"})
        self.assertEqual(o.of("card"), [{"type": "job_countdown", "id": "j1"}])
        self.assertEqual(o.of("say"), ["hello"])
        self.assertEqual(o.of("job_event"), [{"kind": "fired", "id": "j1"}])

    def test_scheduler_events_not_tagged_during_a_job(self):
        d = daemon()
        nimbusd._JOB_CTX = {"id": "other", "name": "o", "says": [], "exit": None, "mute": True}
        try:
            with Out() as o:
                d._sched_emit({"ev": "card", "type": "job_held", "id": "j1"})
                d._sched_emit({"ev": "say", "data": "reminder!"})
        finally:
            nimbusd._JOB_CTX = None
        self.assertNotIn("scheduled", o.of("card")[0])
        self.assertEqual(o.of("say"), ["reminder!"])

    def test_esc_and_stop_word_cancel_countdown(self):
        d = daemon()
        runner = mock.Mock()
        runner.cancel_countdowns.return_value = True
        with mock.patch.object(d, "sched_runner", return_value=runner):
            self.assertTrue(d.sched_cancel_countdowns())
        with mock.patch.object(d, "sched_runner", return_value=None):
            self.assertFalse(d.sched_cancel_countdowns())

    def test_prompt_documents_schedule_action(self):
        self.assertIn('"do":"schedule"', nimbusd.SYSTEM)


if __name__ == "__main__":
    unittest.main()
