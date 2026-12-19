"""Scheduler runner: executes a due job as a real Nimbus task through the daemon.

One FIFO queue, one worker thread, so a burst of event-triggered jobs is never dropped. For every job the worker:
  1. NOTIFY kind: rings the reminder (card + say + OS notification) and finishes.
  2. waits until the daemon is idle (up to busy_max_s, then outcome busy_timeout: the engine retries later),
  3. re-checks safety at RUN time (always, even when confirmed at creation): risky text gets a countdown card
     (Cancel / Run now / Skip once); nobody present => HELD, never run,
  4. calls daemon.run_job(job, text, unattended, confirmed), which runs the request exactly like a spoken one
     (instant command when fast_path matches, else the model) and returns a RunResult,
  5. reports: a result card, an OS notification when the user is away, and the RunResult goes back to the engine, which
     stores it in the job's history.

The daemon contract (nimbusd.Daemon implements it):
    run_job(job, text, unattended: bool, confirmed: bool) -> RunResult      # synchronous; busy => busy_timeout
    busy() -> bool                                                         # a user task is running
    cancel_job(job_id) -> None                                             # stop the job's running task (optional)
Cards and events are dicts sent to `emit`; the daemon adapts them to its own emit(ev, data).
"""
from __future__ import annotations

import queue
import threading
import time
from concurrent.futures import Future
from typing import Any, Callable, Optional

from .model import Job, Kind, RunResult
from .safety import COUNTDOWN_S, SAFETY, Countdown, HeldForConfirm, decide_on_timeout, describe_risk

BUSY_POLL_S = 0.5
BUSY_MAX_S = 15 * 60
RESULT_CAP = 400


def _default_notify(title: str, body: str = "") -> None:
    try:
        import quick  # type: ignore
        quick.notify(title, body)
    except Exception:  # noqa: BLE001
        pass


class _Item:
    __slots__ = ("job", "reason", "occurrence", "future", "cancel", "countdown", "stage")

    def __init__(self, job: Job, reason: str, occurrence: Optional[float]) -> None:
        self.job, self.reason, self.occurrence = job, reason, occurrence
        self.future: "Future[RunResult]" = Future()
        self.cancel = threading.Event()
        self.countdown: Optional[Countdown] = None
        self.stage = "queued"  # queued | waiting | gate | running | done


class Runner:
    def __init__(self, daemon: Any, store: Any, emit: Callable[[dict], Any], safety: Any = None, *,
                 countdown_s: float = COUNTDOWN_S, busy_poll_s: float = BUSY_POLL_S, busy_max_s: float = BUSY_MAX_S,
                 notify: Optional[Callable[[str, str], Any]] = None, clock: Callable[[], float] = time.time) -> None:
        self.daemon, self.store, self.emit = daemon, store, emit
        self.safety = safety or SAFETY
        self.countdown_s, self.busy_poll_s, self.busy_max_s = countdown_s, busy_poll_s, busy_max_s
        self.notify = notify or _default_notify
        self.clock = clock
        self._q: "queue.Queue[Optional[_Item]]" = queue.Queue()
        self._items: list[_Item] = []
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stopping = False

    # ---- RunnerProtocol ---------------------------------------------------------------------------------------
    def submit(self, job: Job, reason: str, occurrence: Optional[float]) -> "Future[RunResult]":
        it = _Item(job, reason, occurrence)
        if self._stopping:
            it.future.set_result(RunResult("cancelled", "Nimbus is shutting down"))
            return it.future
        with self._lock:
            self._items.append(it)
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._work, name="scheduler-runner", daemon=True)
                self._thread.start()
        self._q.put(it)
        return it.future

    def cancel(self, job_id: str) -> None:
        """Cancel the queued, waiting, countdown or running stage of every run of this job."""
        with self._lock:
            items = [i for i in self._items if i.job.id == job_id]
        for it in items:
            it.cancel.set()
            cd = it.countdown
            if cd:
                cd.answer("cancel")
            if it.stage == "queued" and not it.future.done():
                self._finish(it, RunResult("cancelled", "cancelled before it started"))
            elif it.stage == "running":
                fn = getattr(self.daemon, "cancel_job", None)
                if callable(fn):
                    try:
                        fn(job_id)
                    except Exception:  # noqa: BLE001
                        pass

    # ---- extra control (card buttons, Esc, stop word) ---------------------------------------------------------
    def answer(self, job_id: str, choice: str) -> bool:
        """A countdown card button: cancel | run_now | skip_once. True when a countdown for this job was waiting."""
        with self._lock:
            cds = [i.countdown for i in self._items if i.job.id == job_id and i.countdown]
        return any([cd.answer(choice) for cd in cds])

    def countdown_pending(self) -> bool:
        with self._lock:
            return any(i.countdown and i.stage == "gate" for i in self._items)

    def cancel_countdowns(self) -> bool:
        """Esc / 'stop' / 'cancel' while a countdown card is up: cancel them all. True if any was showing."""
        with self._lock:
            cds = [i.countdown for i in self._items if i.countdown and i.stage == "gate"]
        for cd in cds:
            cd.answer("cancel")
        return bool(cds)

    def queued(self) -> int:
        with self._lock:
            return sum(1 for i in self._items if i.stage != "done")

    def stop(self) -> None:
        self._stopping = True
        with self._lock:
            items = list(self._items)
        for it in items:
            it.cancel.set()
            if it.countdown:
                it.countdown.answer("cancel")
        self._q.put(None)

    # ---- worker ------------------------------------------------------------------------------------------------
    def _finish(self, it: _Item, res: RunResult) -> None:
        it.stage = "done"
        with self._lock:
            if it in self._items:
                self._items.remove(it)
        if not it.future.done():
            it.future.set_result(res)

    def _work(self) -> None:
        while True:
            it = self._q.get()
            if it is None:
                return
            if it.future.done():  # cancelled while queued
                continue
            t0 = self.clock()
            try:
                res = self._process(it)
            except HeldForConfirm as e:
                res = RunResult("held", "", held_reason=e.summary or "needs confirmation")
            except Exception as e:  # noqa: BLE001  never let one job kill the worker
                res = RunResult("failed", f"runner error: {e}")
            if not res.duration_s:
                res.duration_s = max(0.0, self.clock() - t0)
            try:
                self._report(it.job, res)
            except Exception:  # noqa: BLE001
                pass
            self._finish(it, res)

    def _risk(self, job: Job) -> set:
        cats = set(job.risk or [])
        try:
            cats |= set(self.safety.classify(job.request).categories)
        except Exception:  # noqa: BLE001
            pass
        return cats

    def _wait_idle(self, it: _Item) -> Optional[RunResult]:
        it.stage = "waiting"
        busy = getattr(self.daemon, "busy", None)
        if not callable(busy):
            return None
        deadline = self.clock() + self.busy_max_s
        while busy():
            if it.cancel.is_set():
                return RunResult("cancelled", "cancelled while waiting for Nimbus to be free")
            if self.clock() >= deadline:
                return RunResult("busy_timeout", "Nimbus stayed busy, will try again shortly")
            time.sleep(self.busy_poll_s)
        return None

    def _process(self, it: _Item) -> RunResult:
        job = it.job
        if it.cancel.is_set():
            return RunResult("cancelled", "cancelled")
        if job.kind == Kind.NOTIFY:
            return self._ring(job)
        res = self._wait_idle(it)
        if res:
            return res
        presence = self.safety.presence()
        risk = self._risk(job)
        confirmed = bool(job.confirmed_at)
        if risk or job.needs_confirm:
            gate = self._gate(it, presence, risk or set(job.risk or ["sensitive"]))
            if isinstance(gate, RunResult):
                return gate
            confirmed = confirmed or gate == "run_now"
            presence = self.safety.presence()
            res = self._wait_idle(it)  # a user task may have started during the countdown
            if res:
                return res
        if it.cancel.is_set():
            return RunResult("cancelled", "cancelled")
        runner = getattr(self.daemon, "run_job", None)
        if not callable(runner):
            return RunResult("failed", "the daemon cannot run jobs")
        it.stage = "running"
        out = runner(job, job.request, unattended=(presence != "present"), confirmed=confirmed)
        if it.cancel.is_set() and out.outcome != "ok":
            return RunResult("cancelled", out.text or "cancelled", duration_s=out.duration_s)
        return out

    def _gate(self, it: _Item, presence: str, risk: set) -> "str | RunResult":
        """The run-time confirmation. Returns 'run' | 'run_now' to proceed, or a final RunResult (held / cancelled)."""
        job = it.job
        summary = f"{job.name}: {job.request}"[:200]
        if it.reason == "manual" and presence in ("present", "idle"):
            return "run_now"  # the user asked for it right now, at the machine
        if presence in ("away", "unknown"):
            return self._hold(job, risk, f"you were away ({presence}) and this would {describe_risk(risk)}")
        it.stage = "gate"
        cd = it.countdown = Countdown(job, summary, list(risk), self.countdown_s, self.emit, self.clock)
        if it.cancel.is_set():
            cd.answer("cancel")
        choice = cd.wait()
        it.countdown = None
        if it.cancel.is_set() or choice in ("cancel", "stopped"):
            return RunResult("cancelled", "you cancelled it")
        if choice == "skip":
            return RunResult("cancelled", "skipped this time")
        if choice == "run_now":
            return "run_now"
        if decide_on_timeout(self.safety.presence(), job.confirmed_at) == "run":
            return "run"
        why = ("nobody answered" if job.confirmed_at else "it was never confirmed and nobody answered")
        return self._hold(job, risk, f"{why}; it would {describe_risk(risk)}")

    def _hold(self, job: Job, risk: set, why: str) -> RunResult:
        return RunResult("held", f"Held: {job.name}. {why}.", held_reason=why)

    def _ring(self, job: Job) -> RunResult:
        text = (job.request or job.name).strip()
        self.emit({"ev": "card", "type": "ring", "kind": "reminder", "label": text, "id": job.id,
                   "scheduled": job.id, "job": job.name})
        self.emit({"ev": "say", "data": text})
        self.notify("Reminder", text)
        return RunResult("ok", text[:RESULT_CAP])

    # ---- reporting ---------------------------------------------------------------------------------------------
    def _report(self, job: Job, res: RunResult) -> None:
        if job.kind == Kind.NOTIFY:
            return  # the ring card is the report
        text = (res.text or "")[:RESULT_CAP]
        away = self.safety.presence() != "present"
        if res.outcome == "held":
            self.emit({"ev": "card", "type": "job_held", "id": job.id, "name": job.name,
                       "request": job.request, "reason": res.held_reason or "needs confirmation",
                       "actions": ["run_now", "dismiss"]})
            self.notify(f"Held: {job.name}", res.held_reason or "needs your OK before it runs")
        elif res.outcome in ("ok", "failed"):
            ok = res.outcome == "ok"
            self.emit({"ev": "card", "type": "job_result", "id": job.id, "name": job.name, "ok": ok, "text": text})
            if away or not ok:
                self.notify(job.name if ok else f"Failed: {job.name}", text or ("done" if ok else "it did not work"))
        elif res.outcome == "cancelled":
            self.emit({"ev": "card", "type": "cancelled", "id": job.id})
