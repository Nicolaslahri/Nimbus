"""Engine: due-time loop, next-fire maths, catch-up policy, job state machine, event fire.

Time rules: stored times are UTC epoch; recurrence is an RFC 5545 rule expanded in the job's local wall clock (dateutil),
with DST handled here (gap -> first valid minute after the gap, fall-back -> first occurrence). The loop sleeps in short
slices (<= max_tick_s) and compares wall time against the monotonic clock each tick: a drift above jump_s means a suspend,
an NTP step or a manual clock change, and everything is recomputed and caught up.

Everything testable is injectable: clock, mono, sleep. tick() never sleeps.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import model
from .model import Job, Kind, RunResult, State, Trigger, ValidationError
from .protocols import RunnerProtocol, UnavailableRunner
from .store import JobStore

log = logging.getLogger("nimbus.scheduler")

LATE_S = 60  # a run later than this is reported as "late"
MAX_SLOT_WALK = 10000


# ---- time maths (pure) -----------------------------------------------------------------------------------------
def system_tz_name() -> str:
    """Best-effort IANA name of the machine's zone: NIMBUS_TZ, TZ, /etc/localtime, /etc/timezone, tzlocal, else UTC."""
    for env in ("NIMBUS_TZ", "TZ"):
        v = os.environ.get(env, "").lstrip(":")
        if v:
            try:
                ZoneInfo(v)
                return v
            except (ZoneInfoNotFoundError, ValueError):
                pass
    try:
        real = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in real:
            return real.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    try:
        with open("/etc/timezone", "r", encoding="utf-8") as fh:
            v = fh.read().strip()
            if v:
                ZoneInfo(v)
                return v
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    try:  # Windows (and anything else): optional helper
        import tzlocal  # type: ignore
        return str(tzlocal.get_localzone_name())
    except Exception:
        return "UTC"


def get_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as e:
        if str(name).strip().upper() in ("UTC", "Z", "GMT", "ETC/UTC"):   # winfix-r5: no tzdata on a clean Windows install
            return timezone.utc  # type: ignore[return-value]
        raise ValidationError(f"unknown time zone {name!r}") from e


def local_to_epoch(naive: datetime, tz: ZoneInfo) -> float:
    """Wall-clock -> UTC epoch. Ambiguous (fall-back) -> first occurrence. Nonexistent (spring-forward) -> first valid
    minute after the gap."""
    dt = naive.replace(tzinfo=tz, fold=0)
    for _ in range(300):
        back = dt.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
        if back == dt.replace(tzinfo=None):
            return dt.timestamp()
        dt = (dt.replace(tzinfo=None) + timedelta(minutes=1)).replace(tzinfo=tz, fold=0)
    return dt.timestamp()


def epoch_to_local(ts: float, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(ts, tz).replace(tzinfo=None)


_STEP = {"MINUTELY": 60, "HOURLY": 3600, "DAILY": 86400}


def _build_rule(trig: Trigger, tz: ZoneInfo, local_after: datetime):
    from dateutil.rrule import rrulestr  # required dependency, imported lazily so model/store work without it
    body = (trig.rrule or "").strip()
    if body.upper().startswith("RRULE:"):
        body = body[6:]
    up = body.upper()
    if trig.count is not None and "COUNT=" not in up:
        body += f";COUNT={int(trig.count)}"
    if trig.until is not None and "UNTIL=" not in up:
        body += ";UNTIL=" + epoch_to_local(trig.until, tz).strftime("%Y%m%dT%H%M%S")
    dt0 = epoch_to_local(trig.dtstart if trig.dtstart is not None else local_to_epoch(local_after, tz), tz)
    # Re-anchor fine-grained rules near `after`, keeping the interval phase, so expansion stays O(1) for old jobs.
    f = re.search(r"FREQ=(MINUTELY|HOURLY|DAILY)", body.upper())
    if f and "COUNT=" not in body.upper() and local_after > dt0:
        iv = re.search(r"INTERVAL=(\d+)", body.upper())
        step = _STEP[f.group(1)] * (int(iv.group(1)) if iv else 1)
        k = int((local_after - dt0).total_seconds() // step) - 1
        if k > 0:
            dt0 = dt0 + timedelta(seconds=k * step)
    return rrulestr(body, dtstart=dt0)


def compute_next(trig: Trigger, tzname: str, after: float) -> Optional[float]:
    """First fire time strictly after `after` (UTC epoch), or None (event trigger, exhausted, or no future slot)."""
    if trig.at is not None:
        return trig.at if trig.at > after else None
    if trig.event is not None:
        return None
    if not trig.rrule:
        iv = trig.interval_s
        if not iv:
            return None
        if trig.dtstart is None:
            n, j = after + iv, 0
        else:
            j = 0 if after < trig.dtstart else int((after - trig.dtstart) // iv) + 1
            n = trig.dtstart + j * iv
        if trig.count is not None and j >= trig.count:
            return None
        if trig.until is not None and n > trig.until:
            return None
        return n
    tz = get_tz(tzname)
    cur = epoch_to_local(after, tz)
    try:
        rule = _build_rule(trig, tz, cur)
    except ValueError as e:
        raise ValidationError(f"bad repeat rule: {e}") from e
    for _ in range(2000):
        c = rule.after(cur, inc=False)
        if c is None:
            return None
        ep = local_to_epoch(c, tz)
        if ep > after:
            return ep
        cur = c  # a fall-back repeat of an hour already fired: skip it
    return None


# ---- engine ----------------------------------------------------------------------------------------------------
class Engine:
    def __init__(self, store: JobStore, runner: Optional[RunnerProtocol] = None,
                 emit: Optional[Callable[[dict], None]] = None,
                 clock: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic,
                 sleep: Optional[Callable[[float], Any]] = None, tz: Optional[str] = None,
                 max_tick_s: float = 30.0, jump_s: float = 5.0, stagger_s: float = 2.0) -> None:
        self.store = store
        self.runner: RunnerProtocol = runner or UnavailableRunner()
        self._emit_fn = emit or (lambda ev: None)
        self.clock, self.mono = clock, mono
        self.tz = tz or system_tz_name()
        self.max_tick_s, self.jump_s, self.stagger_s = max_tick_s, jump_s, stagger_s
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._sleep = sleep or self._default_sleep
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_wall: Optional[float] = None
        self._last_mono: Optional[float] = None
        self._first = True
        self._inflight: dict[str, int] = {}
        self._prev_state: dict[str, State] = {}
        self._event_last: dict[str, float] = {}
        self._hooks: dict[str, list[Callable]] = {"after_run": [], "missed": [], "changed": []}
        store.on_change(self._on_store_change)

    # ---- plumbing --------------------------------------------------------------------------------------------
    def _default_sleep(self, s: float) -> None:
        self._wake.wait(s)
        self._wake.clear()

    def nudge(self) -> None:
        """Wake the loop early (a job was added or changed)."""
        self._wake.set()

    def _on_store_change(self) -> None:
        self.nudge()
        for cb in list(self._hooks["changed"]):
            self._call(cb)

    def set_runner(self, runner: RunnerProtocol) -> None:
        self.runner = runner

    def add_hook(self, name: str, fn: Callable) -> None:
        """Hooks: after_run(job, result), missed(job, count), changed()."""
        self._hooks[name].append(fn)

    def _call(self, fn: Callable, *a: Any) -> None:
        try:
            fn(*a)
        except Exception:
            log.exception("scheduler hook failed")

    def _emit(self, kind: str, job: Optional[Job] = None, **extra: Any) -> None:
        ev: dict = {"ev": "job_event", "kind": kind}
        if job is not None:
            ev.update(id=job.id, name=job.name)
        ev.update(extra)
        self._call(self._emit_fn, ev)

    # ---- lifecycle -------------------------------------------------------------------------------------------
    def start(self, thread: bool = True) -> None:
        with self._lock:
            self._recover_interrupted()
            if self.store.recovered:
                self._emit("store_recovered", how=self.store.recovered)
                self.store.recovered = None
            self._first = True
            self._last_wall = self._last_mono = None
        if thread and not (self._thread and self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="nimbus-scheduler", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            self._sleep(self.next_wait())

    def next_wait(self) -> float:
        now = self.clock()
        best = None
        for j in self.store.all():
            t = j.next_run if j.state == State.ACTIVE else (j.pause_until if j.state == State.PAUSED else None)
            if t is not None and (best is None or t < best):
                best = t
        if best is None:
            return self.max_tick_s
        return max(0.05, min(best - now, self.max_tick_s))

    def next_due(self) -> Optional[float]:
        ts = [j.next_run for j in self.store.all([State.ACTIVE]) if j.next_run is not None]
        return min(ts) if ts else None

    def _recover_interrupted(self) -> None:
        """Jobs still RUNNING at start died with the previous process. Never re-run them blindly."""
        now = self.clock()
        for j in self.store.all([State.RUNNING]):
            def fix(x: Job) -> None:
                x.add_history("interrupted", "Nimbus restarted while this was running", ts=now)
                if x.trigger.event is not None or (x.trigger.recurring and x.next_run is not None):
                    x.state = State.ACTIVE
                else:
                    x.state, x.finished_at, x.next_run = State.FAILED, now, None
            self.store.mutate(j.id, fix)
            self._emit("interrupted", j)

    # ---- scheduling API --------------------------------------------------------------------------------------
    def _check_trigger(self, job: Job, now: float) -> Optional[float]:
        """Validate the trigger against the clock and return the first next_run."""
        trig = job.trigger
        trig.validate()
        get_tz(job.tz)
        if trig.at is not None:
            if trig.at < now - 60:
                raise ValidationError("that time has already passed")
            if trig.at > now + model.MAX_AHEAD_S:
                raise ValidationError("that is more than five years away")
            return trig.at
        if trig.event is not None:
            return None
        if trig.dtstart is None:
            trig.dtstart = now
        nxt = compute_next(trig, job.tz, now)
        if nxt is None:
            raise ValidationError("that schedule never fires")
        if nxt > now + model.MAX_AHEAD_S:
            raise ValidationError("that is more than five years away")
        if trig.rrule:
            if re.search(r"FREQ=SECONDLY", trig.rrule.upper()):
                raise ValidationError(f"repeats must be at least {model.MIN_INTERVAL_S} seconds apart")
            prev = nxt
            for _ in range(2):
                n2 = compute_next(trig, job.tz, prev)
                if n2 is None:
                    break
                if n2 - prev < model.MIN_INTERVAL_S:
                    raise ValidationError(f"repeats must be at least {model.MIN_INTERVAL_S} seconds apart")
                prev = n2
        return nxt

    def add(self, job: Job) -> Job:
        """Validate, compute the first run and persist. Raises ValidationError / store.LimitError."""
        with self._lock:
            now = self.clock()
            if not job.tz:
                job.tz = self.tz
            if not job.id:
                job.id = self.store.new_id()
            if not job.created_at:
                job.created_at = now
            job.next_run = self._check_trigger(job, now) if job.state == State.ACTIVE else job.next_run
            job.add_history("created", ts=now)
            saved = self.store.add(job)
            self._emit("added", saved, next_run=saved.next_run)
            return saved

    def compute_next(self, job: Job, after: float) -> Optional[float]:
        return compute_next(job.trigger, job.tz, after)

    def _need(self, job_id: str) -> Job:
        j = self.store.get(job_id)
        if j is None:
            raise KeyError(job_id)
        return j

    def reschedule(self, job_id: str, spec: Any) -> Job:
        """Move or edit. `spec` is a Trigger, or any object with .trigger and optional .tz/.grace_s/.name/.request
        (the parser's Spec). Revives done/missed/held/failed jobs; paused jobs stay paused."""
        with self._lock:
            old = self._need(job_id)
            if old.state == State.CANCELLED:
                raise ValidationError("that job was cancelled")
            trig = spec if isinstance(spec, Trigger) else spec.trigger
            probe = Job(id=old.id, name=old.name, request=old.request, trigger=trig,
                        tz=(getattr(spec, "tz", None) or old.tz), kind=old.kind, routine=old.routine)
            now = self.clock()
            nxt = self._check_trigger(probe, now)

            def apply(j: Job) -> None:
                j.trigger, j.tz = probe.trigger, probe.tz
                for attr in ("grace_s", "name", "request"):
                    v = getattr(spec, attr, None) if not isinstance(spec, Trigger) else None
                    if v:
                        if attr == "request" and v != j.request:
                            # a different thing to do: the old yes does not carry over to it
                            j.confirmed_at = None
                            try:
                                from .safety import classify
                                j.risk = sorted(classify(v).categories)
                            except Exception:  # noqa: BLE001
                                j.risk = []
                            j.needs_confirm = bool(j.risk)
                        setattr(j, attr, v)
                j.next_run = nxt
                j.finished_at = None
                j.retries = j.fail_streak = 0
                if j.state in (State.DONE, State.MISSED, State.HELD, State.FAILED):
                    j.state = State.ACTIVE
                j.add_history("rescheduled", ts=now)
            new = self.store.mutate(job_id, apply)
            self._emit("rescheduled", new, next_run=nxt)
            return new  # type: ignore[return-value]

    def pause(self, job_id: str, until: Optional[float] = None) -> Job:
        with self._lock:
            j = self._need(job_id)
            if j.state not in (State.ACTIVE, State.RUNNING, State.HELD):
                raise ValidationError(f"cannot pause a {j.state.value} job")
            self._prev_state.pop(job_id, None)

            def apply(x: Job) -> None:
                x.state, x.pause_until = State.PAUSED, until
                x.add_history("skipped", "paused" + (" until later" if until else ""), ts=self.clock())
            new = self.store.mutate(job_id, apply)
            self._emit("paused", new, until=until)
            return new  # type: ignore[return-value]

    def resume(self, job_id: str) -> Job:
        with self._lock:
            j = self._need(job_id)
            if j.state != State.PAUSED:
                raise ValidationError("that job is not paused")
            now = self.clock()

            def apply(x: Job) -> None:
                x.state, x.pause_until = State.ACTIVE, None
                if x.trigger.recurring:
                    x.next_run = compute_next(x.trigger, x.tz, now)
                x.add_history("edited", "resumed", ts=now)
            new = self.store.mutate(job_id, apply)
            self._emit("resumed", new, next_run=new.next_run if new else None)
            return new  # type: ignore[return-value]

    def cancel(self, job_id: str) -> Job:
        """Soft delete: state CANCELLED, kept 7 days, restore() undoes it."""
        with self._lock:
            self._need(job_id)
            now = self.clock()

            def apply(x: Job) -> None:
                x.state, x.next_run, x.finished_at = State.CANCELLED, None, now
                x.add_history("cancelled", ts=now)
            new = self.store.mutate(job_id, apply)
        self._call(self.runner.cancel, job_id)
        self._emit("cancelled", new)
        return new  # type: ignore[return-value]

    def restore(self, job_id: str) -> Job:
        with self._lock:
            j = self._need(job_id)
            if j.state in (State.ACTIVE, State.RUNNING, State.PAUSED):
                return j
            now = self.clock()
            nxt = self._check_trigger(j, now)

            def apply(x: Job) -> None:
                x.state, x.next_run, x.finished_at = State.ACTIVE, nxt, None
                x.retries = x.fail_streak = 0
                x.add_history("edited", "restored", ts=now)
            new = self.store.mutate(job_id, apply)
            self._emit("restored", new, next_run=nxt)
            return new  # type: ignore[return-value]

    def delete(self, job_id: str) -> bool:
        self._call(self.runner.cancel, job_id)
        return self.store.delete(job_id)

    def fire_now(self, job_id: str) -> Optional[Future]:
        """Run it now ("run it now" / the Run-now button). Recurring jobs keep their schedule."""
        with self._lock:
            j = self._need(job_id)
            if j.state == State.CANCELLED:
                raise ValidationError("that job was cancelled")
            now = self.clock()
            if j.trigger.at is not None:
                self.store.update(job_id, next_run=None)
            return self._dispatch(self._need(job_id), "manual", None, now)

    def recompute_all(self, from_now: bool = False) -> None:
        """Recompute next_run of recurring jobs (tz change, clock jump). Missed slots stay catchable unless from_now."""
        with self._lock:
            now = self.clock()
            for j in self.store.all([State.ACTIVE, State.HELD]):
                if not j.trigger.recurring:
                    continue
                after = now if (from_now or j.next_run is None) else min(j.next_run - 1, now)
                try:
                    nxt = compute_next(j.trigger, j.tz, after)
                except ValidationError:
                    continue
                if nxt != j.next_run:
                    self.store.update(j.id, next_run=nxt)

    def set_tz(self, tzname: str) -> None:
        """The machine changed zone: wall-clock rules move with it."""
        get_tz(tzname)
        self.tz = tzname
        self.recompute_all(from_now=True)

    # ---- events ----------------------------------------------------------------------------------------------
    def on_event(self, etype: str, **data: Any) -> int:
        """Fire event jobs matching this event. Returns how many jobs were submitted."""
        n = 0
        with self._lock:
            now = self.clock()
            for j in self.store.all([State.ACTIVE, State.RUNNING]):
                ev = j.trigger.event
                if not ev or ev.get("type") != etype:
                    continue
                if not all(str(v).lower() in str(data.get(k, "")).lower() for k, v in (ev.get("match") or {}).items()):
                    continue
                cool = float(ev.get("cooldown_s", 30))
                if now - self._event_last.get(j.id, -1e18) < cool:
                    continue
                self._event_last[j.id] = now
                if ev.get("once"):
                    self.store.update(j.id, next_run=None)
                if self._dispatch(self._need(j.id), "event", None, now, event_data=data) is not None:
                    n += 1
        return n

    # ---- the loop body ---------------------------------------------------------------------------------------
    def tick(self) -> None:
        with self._lock:
            now, m = self.clock(), self.mono()
            jump = False
            if self._last_wall is not None and self._last_mono is not None:
                drift = (now - self._last_wall) - (m - self._last_mono)
                if abs(drift) > self.jump_s:
                    jump = True
                    self._emit("clock_jump", drift_s=round(drift, 1))
            self._last_wall, self._last_mono = now, m
            catching = jump or self._first
            self._first = False
            if jump:
                self.recompute_all()
            self._unpause(now)
            due = [j for j in self.store.all([State.ACTIVE]) if j.next_run is not None and j.next_run <= now]
            due.sort(key=lambda j: j.next_run or 0)
            ran = 0
            for j in due:
                ran += self._handle_due(j, now, catching, ran)

    def _unpause(self, now: float) -> None:
        for j in self.store.all([State.PAUSED]):
            if j.pause_until is not None and j.pause_until <= now:
                try:
                    self.resume(j.id)
                except ValidationError:
                    pass

    def _handle_due(self, j: Job, now: float, catching: bool, ran_before: int) -> int:
        """Apply the missed-run policy to one due job. Returns 1 if it was (or will be) run."""
        slot = j.next_run or now
        collapsed, nxt_future = 0, None
        if j.trigger.recurring:
            last = slot
            for _ in range(MAX_SLOT_WALK):
                n = compute_next(j.trigger, j.tz, last)
                if n is None or n > now:
                    nxt_future = n
                    break
                last, collapsed = n, collapsed + 1
            else:
                nxt_future = compute_next(j.trigger, j.tz, now)
            slot = last
        late = now - slot
        if late <= j.effective_grace:
            if catching and ran_before > 0:  # stagger catch-up runs so they do not stampede the daemon
                self.store.update(j.id, next_run=now + self.stagger_s * ran_before)
                return 1
            reason = "late" if late > LATE_S else "due"
            if collapsed:
                self.store.mutate(j.id, lambda x: x.add_history("late", f"collapsed {collapsed} missed runs", ts=now))
            self._dispatch(self._need(j.id), reason, slot, now, lateness=late)
            return 1
        # too late: report, never run
        detail = f"missed by {int(late)}s" + (f", {collapsed + 1} runs" if collapsed else "")

        def miss(x: Job) -> None:
            x.add_history("missed", detail, ts=now)
            if x.trigger.recurring:
                x.next_run = nxt_future if nxt_future else compute_next(x.trigger, x.tz, now)
                if x.next_run is None:
                    x.state, x.finished_at = State.DONE, now
            else:
                x.state, x.next_run, x.finished_at = State.MISSED, None, now
        new = self.store.mutate(j.id, miss)
        self._emit("missed", new, count=collapsed + 1, late_s=late, recurring=j.trigger.recurring)
        for cb in list(self._hooks["missed"]):
            self._call(cb, new, collapsed + 1)
        return 0

    # ---- dispatch / finish -----------------------------------------------------------------------------------
    def _dispatch(self, job: Job, reason: str, occurrence: Optional[float], now: float,
                  event_data: Optional[dict] = None, lateness: float = 0.0) -> Optional[Future]:
        if job.os_wake and occurrence is not None and reason in ("due", "late"):
            if not self.store.claim(job.id, occurrence):
                fresh = self.store.get(job.id)  # another process ran this occurrence: just move on
                if fresh and fresh.next_run is not None and fresh.next_run <= now:
                    self.store.update(job.id, next_run=compute_next(fresh.trigger, fresh.tz, now))
                return None
        self._prev_state.setdefault(job.id, job.state if job.state in (State.ACTIVE, State.PAUSED) else State.ACTIVE)
        self._inflight[job.id] = self._inflight.get(job.id, 0) + 1

        def start(x: Job) -> None:
            x.state, x.last_run, x.run_count = State.RUNNING, now, x.run_count + 1
            if reason in ("due", "late") and x.trigger.recurring:
                x.next_run = compute_next(x.trigger, x.tz, max(now, occurrence or now))
            elif reason in ("due", "late"):
                x.next_run = None
            x.add_history("ran", reason + (f" (+{int(lateness)}s)" if lateness > LATE_S else ""), ts=now)
        job = self.store.mutate(job.id, start) or job
        self._emit("fired", job, reason=reason, occurrence=occurrence, event=event_data)
        try:
            fut = self.runner.submit(job, reason, occurrence)
        except Exception as e:  # runner must not raise, but a bug there must not wedge the job in RUNNING
            fut = Future()
            fut.set_result(RunResult("failed", f"runner error: {e}"))
        fut.add_done_callback(lambda f, jid=job.id, t0=now: self._finish(jid, t0, f))
        return fut

    def _finish(self, job_id: str, t0: float, fut: Future) -> None:
        try:
            res = fut.result()
            if not isinstance(res, RunResult):
                res = RunResult("failed", f"bad runner result: {res!r}")
        except BaseException as e:  # incl. CancelledError
            res = RunResult("cancelled" if fut.cancelled() else "failed", str(e) or type(e).__name__)
        with self._lock:
            now = self.clock()
            left = self._inflight.get(job_id, 1) - 1
            self._inflight[job_id] = max(left, 0)
            prev = self._prev_state.get(job_id, State.ACTIVE)
            if left <= 0:
                self._prev_state.pop(job_id, None)
                self._inflight.pop(job_id, None)
            hook_job: list = []

            def apply(x: Job) -> None:
                dur = res.duration_s or max(0.0, now - t0)
                oc = res.outcome
                x.fail_streak = 0 if oc == "ok" else x.fail_streak + (1 if oc == "failed" else 0)
                busy_retry = oc == "busy_timeout" and x.retries < 3
                x.retries = (x.retries + 1) if busy_retry else (0 if oc != "busy_timeout" else x.retries)
                if oc == "busy_timeout":
                    oc = "skipped" if busy_retry else "held"
                x.add_history({"ok": "ok", "failed": "failed", "held": "held", "cancelled": "skipped"}.get(oc, oc),
                              res.held_reason or ("" if oc == "ok" else res.text[:120]),
                              ts=now, duration_s=dur, result_text=res.text)
                if x.state != State.RUNNING or left > 0:
                    hook_job.append(x)
                    return  # cancelled / paused mid-run, or more runs of this job still in flight
                one_shot = x.trigger.event is None and x.next_run is None
                once_event = x.trigger.event is not None and x.trigger.event.get("once") and res.outcome == "ok"
                if busy_retry:
                    x.state = State.ACTIVE
                    x.next_run = now + 120 if x.next_run is None else min(x.next_run, now + 120)
                elif res.outcome == "busy_timeout" or res.outcome == "held":
                    x.state = State.HELD if one_shot else prev
                elif res.outcome == "ok":
                    x.state = State.DONE if (one_shot or once_event) else prev
                elif res.outcome == "cancelled":
                    x.state = State.CANCELLED if one_shot else prev
                else:  # failed
                    x.state = State.FAILED if one_shot else prev
                    if not one_shot and x.fail_streak >= model.FAIL_PAUSE_AFTER:
                        x.state = State.PAUSED
                if x.state in (State.DONE, State.CANCELLED, State.FAILED):
                    x.finished_at = now
                hook_job.append(x)
            job = self.store.mutate(job_id, apply)
            if job is None:
                return
            out = res.outcome
            if out == "busy_timeout":
                kind = "held" if job.retries >= 3 else "retry"
            else:
                kind = {"ok": "finished", "failed": "failed", "held": "held", "cancelled": "skipped"}.get(out, "failed")
            self._emit(kind, job, text=res.text[:400], held_reason=res.held_reason)
            if job.state == State.PAUSED and out == "failed" and job.fail_streak >= model.FAIL_PAUSE_AFTER:
                self._emit("paused_auto", job, reason=f"{job.fail_streak} failures in a row")
            for cb in list(self._hooks["after_run"]):
                self._call(cb, job, res)
            self.nudge()
