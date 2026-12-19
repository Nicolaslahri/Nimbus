"""Supervisor: the thing that guarantees the listener returns to idle.

Implements core.SupervisorLike. A daemon thread calls tick() once a second
(the thread body catches everything, including BaseException, so it can never
die; a dead thread is revived by ensure_thread()). tick() is pure with respect
to ctx.clock, so tests drive it with a FakeClock.

What one tick does, in order (each section isolated, so one broken component
cannot stop the rest):

 a. phase deadlines -> defined action per phase (flush, followup_close, ptt
    stop, escalate, "asr: degraded" and proceed)
 b. expired jobs -> restart the right component and emit a Decision so no
    utterance ever vanishes silently
 c. stale heartbeats -> escalation ladder (capture > 1 s, frame pipeline and
    decision thread > 2 s, ASR worker via ping)
 d. escalation ladder: level 0 reset, 1 restart, 2 restart capture + ASR,
    3 ask the shell to relaunch us (exit 75). Backoff between attempts,
    failures older than 60 s are forgotten ("healthy reset")
 e. invariant: a phase that should be impossible to sit in is forced to IDLE
 f. systemd notify (READY/WATCHDOG/trigger) or the Windows heartbeat file
 g. idle canary: a synthetic wake + command clip pushed through the real
    pipeline in dry-run mode every 10 quiet minutes

Components are duck-typed, looked up by key in the `components` dict:
  capture, asr_pool (restart, optional ping), endpoint (flush, reset),
  aec / selfvoice / vad (reset), decision (restart), ptt (stop), followup
  (followup_close or close), pipeline (run_canary(pcm, dry_run=True)).
Anything missing is skipped. Every call into a component has a timeout.
"""
from __future__ import annotations

import array
import json
import math
import os
import socket
import sys
import threading
import wave
from typing import Any, Callable, Mapping, Optional

from .core import (BACKOFF_S, EXIT_RESTART, SR, Action, Clock, Decision, Event,
                   JobState, Phase, Reason, Verdict, make_decision)

__all__ = ["Supervisor", "canary_pcm", "read_heartbeat_file", "FRAME_STAGES"]

FRAME_STAGES = ("aec", "selfvoice", "vad", "endpoint")      # reset in this order
# Spec thresholds (seconds). Applied on top of whatever each component
# registered with Heartbeats; the stricter one wins.
STALE_LIMITS = {"capture": 1.0, "vad": 2.0, "endpoint": 2.0, "decision": 2.0}
FAILURE_WINDOW_S = 60.0
EXIT_AFTER_FAILURES = 5


# --------------------------------------------------------------------------
# canary clip: tiny formant synth, no dependencies
# --------------------------------------------------------------------------
def _synth_canary(secs: float = 2.4) -> bytes:
    """Voiced, syllable-shaped buzz with moving formants: enough to trip the
    VAD and give the ASR something to chew on. Not intelligible speech; the
    real wake+command clip comes from the corpus module when it exists."""
    n = int(SR * secs)
    out = array.array("h")
    f0 = 118.0
    formants = ((700, 1220), (300, 2300), (500, 1500), (800, 1100))   # a / i / e / a-ish
    phase = 0.0
    syl = 0.18                                                       # syllable period
    for i in range(n):
        t = i / SR
        # amplitude envelope: syllables with 25 % gaps, 60 ms fade in/out overall
        sp = (t % syl) / syl
        env = math.sin(math.pi * min(1.0, sp / 0.75)) if sp < 0.75 else 0.0
        env *= min(1.0, t / 0.06, (secs - t) / 0.06)
        f1, f2 = formants[int(t / syl) % len(formants)]
        f = f0 * (1.0 + 0.04 * math.sin(2 * math.pi * 3.1 * t))
        phase += 2 * math.pi * f / SR
        s = 0.0
        for h in range(1, 24):
            fh = h * f
            if fh > 3800:
                break
            g = (math.exp(-((fh - f1) / 180.0) ** 2) + 0.6 * math.exp(-((fh - f2) / 260.0) ** 2)
                 + 0.15 / h)
            s += g * math.sin(h * phase)
        out.append(int(max(-1.0, min(1.0, 0.18 * env * s)) * 32767))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def canary_pcm(path: Any = None, secs: float = 2.4) -> bytes:
    """The canary clip: read from `path` (wav, 16 kHz mono s16) if it exists,
    else synthesize and try to cache it there. Never raises."""
    try:
        if path is not None and os.path.exists(path):
            with wave.open(str(path), "rb") as w:
                if w.getframerate() == SR and w.getnchannels() == 1 and w.getsampwidth() == 2:
                    data = w.readframes(w.getnframes())
                    if data:
                        return data
    except Exception:
        pass
    pcm = _synth_canary(secs)
    if path is not None:
        try:
            os.makedirs(os.path.dirname(str(path)) or ".", exist_ok=True)
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes(pcm)
        except Exception:
            pass
    return pcm


def read_heartbeat_file(path: Any) -> Optional[dict]:
    """For bar.py: {'ts': wall seconds, 'phase': str, 'pid': int} or None."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.loads(f.read())
    except Exception:
        return None


# --------------------------------------------------------------------------
class Supervisor:
    name = "supervisor"

    def __init__(self, ctx, phase, jobs, heartbeats=None, components: Optional[Mapping[str, Any]] = None, *,
                 env: Optional[Mapping[str, str]] = None,
                 exit_fn: Optional[Callable[[int], None]] = None,
                 status_fn: Optional[Callable[[str, bool], None]] = None,
                 submit_fn: Optional[Callable[[Any], None]] = None,
                 mode_fn: Optional[Callable[[], str]] = None,
                 canary_fn: Optional[Callable[[bytes], Any]] = None,
                 canary_clip: Optional[bytes] = None,
                 canary_every_s: float = 600.0, canary_quiet_s: float = 30.0,
                 canary_timeout_s: float = 10.0,
                 interval_s: float = 1.0, call_timeout_s: float = 1.5,
                 ping_every_s: float = 5.0, hb_file: Any = None,
                 wall: Optional[Callable[[], float]] = None,
                 platform: Optional[str] = None):
        self.ctx = ctx
        self.phase = phase
        self.jobs = jobs
        self.beats = heartbeats if heartbeats is not None else ctx.beats
        self.components: dict[str, Any] = dict(components or {})
        self.clock: Clock = ctx.clock
        self.env = os.environ if env is None else env
        self.exit_fn = exit_fn or self._default_exit
        self.status_fn = status_fn
        self.submit_fn = submit_fn
        self.mode_fn = mode_fn
        self.canary_fn = canary_fn
        self._canary_clip = canary_clip
        self.canary_every_s = canary_every_s
        self.canary_quiet_s = canary_quiet_s
        self.canary_timeout_s = canary_timeout_s
        self.interval_s = interval_s
        self.call_timeout_s = call_timeout_s
        self.ping_every_s = ping_every_s
        self.platform = platform or getattr(ctx, "platform", "linux")
        self.wall = wall or __import__("time").time
        self.hb_file = hb_file if hb_file is not None else self._default_hb_file()

        now = self.clock.now()
        self._tick_lock = threading.Lock()
        self._fails: dict[str, list[float]] = {}
        self._all_fails: list[float] = []
        self._last_action: dict[str, float] = {}
        self._degraded: dict[str, float] = {}
        self._last_ping = now
        self._last_active = now
        self._last_canary = now
        self._canary: Optional[dict] = None
        self.canary_runs = 0
        self.canary_failures = 0
        self.exit_requested: Optional[int] = None
        self._exit_t = 0.0
        self._exit_retries = 0
        self._exit_failed = False
        self.ticks = 0
        self.errors: dict[str, int] = {}
        self.call_timeouts = 0
        self.actions_total = 0
        self.sd_errors = 0
        self.sd_sent: list[str] = []
        self._last_wd = now - 1e9
        self._wd_s = self._watchdog_interval()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ---------------------------------------------------------------- setup
    def _default_hb_file(self):
        if self.platform != "win":
            return None
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "nimbus", "listening.hb")

    def _watchdog_interval(self) -> Optional[float]:
        try:
            usec = float(self.env.get("WATCHDOG_USEC", "") or 0)
        except (TypeError, ValueError):
            usec = 0.0
        return max(0.25, usec / 1e6 / 2.0) if usec > 0 else None

    @staticmethod
    def _default_exit(code: int) -> None:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(code)

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self._sd("READY=1")
        self._sd("STATUS=listening")
        self.ensure_thread()

    def ensure_thread(self) -> bool:
        """Start (or revive) the tick thread. True if a new thread was started."""
        t = self._thread
        if t is not None and t.is_alive():
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="nimbus-supervisor", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._sd("STOPPING=1")

    def _run(self) -> None:
        # Nothing escapes this loop: the supervisor is what saves everyone else.
        while not self._stop.wait(self.interval_s):
            try:
                self.tick()
            except BaseException:
                self.errors["thread"] = self.errors.get("thread", 0) + 1

    def alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # --------------------------------------------------------- safe helpers
    def _call(self, fn: Callable, *args, timeout: Optional[float] = None, **kw):
        """Run fn in a helper thread with a deadline. -> (ok, value). A hung
        component is abandoned (daemon thread), never waited on forever."""
        box: dict = {}

        def run():
            try:
                box["v"] = fn(*args, **kw)
            except BaseException as e:                      # noqa: BLE001
                box["e"] = e
        t = threading.Thread(target=run, name="nimbus-sup-call", daemon=True)
        t.start()
        t.join(self.call_timeout_s if timeout is None else timeout)
        if t.is_alive():
            self.call_timeouts += 1
            return False, None
        if "e" in box:
            self.errors["call"] = self.errors.get("call", 0) + 1
            return False, None
        return True, box.get("v")

    def _comp(self, key: str, attr: str):
        c = self.components.get(key)
        return getattr(c, attr, None) if c is not None else None

    def _section(self, name: str, fn: Callable, acts: list) -> None:
        try:
            r = fn()
            if r:
                acts.extend(r)
        except BaseException:                               # noqa: BLE001
            self.errors[name] = self.errors.get(name, 0) + 1

    def _publish(self, topic: str, payload: dict) -> None:
        try:
            self.ctx.bus.publish(topic, payload)
        except Exception:
            pass

    def _status(self, text: str, ok: bool = False) -> None:
        self._publish("status", {"component": self.name, "text": text, "ok": ok})
        if self.status_fn is not None:
            try:
                self.status_fn(text, ok)
            except Exception:
                pass
        self._sd(f"STATUS={text}")

    def _emit(self, utt_id: int, verdict: Verdict, codes, *, text: str = "",
              route: str = "none", t_submit: Optional[float] = None, detail: str = "") -> Decision:
        now = self.clock.now()
        reasons = [Reason(c, "supervisor", 0.0, detail) for c in codes]
        d = make_decision(utt_id, verdict, p=0.0, text=text, route=route, reasons=reasons,
                          phase=self.phase.phase.value,
                          mode=(self._safe_mode()), t=now,
                          latency_ms=int(max(0.0, now - t_submit) * 1000) if t_submit is not None else 0)
        try:
            self.ctx.log.emit(d)
        except Exception:
            self.errors["log"] = self.errors.get("log", 0) + 1
        return d

    def _safe_mode(self) -> str:
        try:
            return str(self.mode_fn()) if self.mode_fn else ""
        except Exception:
            return ""

    def _submit(self, utts) -> None:
        for u in utts or ():
            try:
                (self.submit_fn or self.jobs.submit)(u)
            except Exception:
                self.errors["submit"] = self.errors.get("submit", 0) + 1

    def _flush_endpoint(self, why: str) -> None:
        fl = self._comp("endpoint", "flush")
        if fl is None:
            return
        ok, out = self._call(fl, why)
        if ok and out:
            self._submit(out)

    # -------------------------------------------------------- escalation
    def _note_failure(self, name: str, why: str) -> Optional[int]:
        """Record one failure for `name`. Returns the ladder level to apply,
        or None while still inside the backoff window of the last action."""
        now = self.clock.now()
        fl = [t for t in self._fails.get(name, ()) if now - t <= FAILURE_WINDOW_S]
        self._all_fails = [t for t in self._all_fails if now - t <= FAILURE_WINDOW_S]
        last = self._last_action.get(name)
        n = len(fl)
        if n and last is not None and now - last < BACKOFF_S[min(n - 1, len(BACKOFF_S) - 1)]:
            self._fails[name] = fl
            return None
        fl.append(now)
        self._fails[name] = fl
        self._all_fails.append(now)
        self._last_action[name] = now
        self._degraded.setdefault(name, now)
        if len(self._all_fails) >= EXIT_AFTER_FAILURES or len(fl) >= EXIT_AFTER_FAILURES:
            return 3
        return 0 if len(fl) == 1 else 1 if len(fl) == 2 else 2

    def level_for(self, name: str) -> int:
        """Ladder position `name` would get on its next failure (for tests/diagnostics)."""
        now = self.clock.now()
        n = len([t for t in self._fails.get(name, ()) if now - t <= FAILURE_WINDOW_S])
        return 3 if n + 1 >= EXIT_AFTER_FAILURES else min(2, n)

    def _restart(self, name: str, level: int) -> bool:
        fn = self._comp(name, "restart") or self.beats.restart_fn(name)
        if fn is None:
            return False
        ok, _ = self._call(fn, level)
        return ok

    def _recover_frames(self, why: str) -> None:
        for key in FRAME_STAGES:
            r = self._comp(key, "reset")
            if r is not None:
                self._call(r)
        self._flush_endpoint("forced_idle")
        self.phase.force_idle("forced_idle")
        self._emit(0, Verdict.IGNORE, ("forced_idle",), detail=why)

    def _apply(self, name: str, level: int, why: str, *, min_level: int = 0) -> Action:
        level = max(level, min_level) if level < 3 else 3
        self.actions_total += 1
        act = Action(name, level, why)
        self._publish("fault", {"component": name, "kind": "recover", "level": level, "why": why})
        if level >= 3:
            self._request_exit(why)
            return act
        if name in FRAME_STAGES and level == 0:
            self._recover_frames(why)
        elif level >= 2:
            self._restart("capture", 2)
            self._restart("asr_pool", 2)
            if name not in ("capture", "asr_pool"):
                self._restart(name, 2)
            if name in FRAME_STAGES or name == "decision":
                self._recover_frames(why)
        else:
            self._restart(name, level)
            if name in FRAME_STAGES:
                self._recover_frames(why)
        if name in self.beats.names():
            self.beats.resume(name)                  # measure staleness from now on
        self._status(f"{name}: recovering", False)
        return act

    def _request_exit(self, why: str) -> None:
        if self.exit_requested is not None:
            return
        self.exit_requested = EXIT_RESTART
        self._exit_t = self.clock.now()
        self._sd("WATCHDOG=trigger")
        self._status("listening: restarting", False)
        self._publish("fault", {"component": "supervisor", "kind": "exit", "code": EXIT_RESTART, "why": why})
        self._call_exit()

    def _call_exit(self) -> None:
        self._exit_failed = False
        try:
            self.exit_fn(EXIT_RESTART)
        except SystemExit:
            raise
        except Exception:
            self._exit_failed = True
            self.errors["exit"] = self.errors.get("exit", 0) + 1

    def _fail_and_act(self, name: str, why: str, *, min_level: int = 0) -> Optional[Action]:
        lvl = self._note_failure(name, why)
        if lvl is None:
            return None
        return self._apply(name, lvl, why, min_level=min_level)

    # ------------------------------------------------------------------ tick
    def tick(self) -> list[Action]:
        if not self._tick_lock.acquire(blocking=False):
            return []
        acts: list[Action] = []
        try:
            self.ticks += 1
            now = self.clock.now()
            if self.phase.phase not in (Phase.IDLE, Phase.SUSPENDED) or self.jobs.active():
                self._last_active = now
            self._section("phase", self._check_phase, acts)
            self._section("jobs", self._check_jobs, acts)
            self._section("beats", self._check_beats, acts)
            self._section("ping", self._check_ping, acts)
            self._section("invariant", self._check_invariant, acts)
            self._section("canary", self._check_canary, acts)
            self._section("recovered", self._check_recovered, acts)
            self._section("bus", self._check_bus, acts)
            self._section("notify", self._notify, acts)
        finally:
            self._tick_lock.release()
        return acts

    # (a) ------------------------------------------------------------------
    def _check_phase(self) -> list[Action]:
        acts: list[Action] = []
        for ph, _ev in self.phase.check_deadlines():
            if ph is Phase.SPEECH:
                self._flush_endpoint("cap")
                acts.append(Action("endpoint", 0, "speech_cap"))
            elif ph is Phase.FOLLOWUP:
                for attr in ("followup_close", "close"):
                    fn = self._comp("followup", attr)
                    if fn is not None:
                        self._call(fn)
                        break
                acts.append(Action("followup", 0, "followup_timeout"))
            elif ph is Phase.PTT:
                self._stop_ptt()
                self._flush_endpoint("cap")
                acts.append(Action("ptt", 0, "ptt_timeout"))
            elif ph is Phase.RECOVER:
                a = self._fail_and_act("pipeline", "recover_timeout", min_level=2)
                if a:
                    acts.append(a)
            elif ph is Phase.BOOT:
                # phase table sent BOOT -> RECOVER; boot is overdue: carry on degraded
                self._status("asr: degraded", False)
                self._publish("fault", {"component": "asr_pool", "kind": "boot_overdue"})
                self.phase.fire(Event.recovered, "boot_degraded")
                acts.append(Action("asr_pool", 0, "boot_overdue"))
            elif ph is Phase.SUSPENDED:
                for n in self.beats.names():
                    self.beats.resume(n)
                self._status("listening: resumed", True)
                acts.append(Action("phase", 0, "suspend_expired"))
        return acts

    def _stop_ptt(self) -> None:
        fn = self._comp("ptt", "stop")
        if fn is None:
            return
        for kw, args in (({"forced": True}, ()), ({}, ("forced",)), ({}, ())):
            ok, _ = self._call(fn, *args, **kw)
            if ok:
                return
            # a TypeError is swallowed by _call as a failure; try the next shape

    # (b) ------------------------------------------------------------------
    def _check_jobs(self) -> list[Action]:
        acts: list[Action] = []
        prev = {j.id: j.state for j in self.jobs.active()}
        for job in self.jobs.expired():
            st = prev.get(job.id, JobState.QUEUED)
            route = (job.utt.source if job.utt is not None and job.utt.source in
                     ("barge", "ptt", "wake") else "none")
            route = {"wake": "wake", "ptt": "ptt", "barge": "barge"}.get(route, "none")
            if st is JobState.QUEUED:
                codes, why = ("stale",), "job_stale"
            elif st is JobState.DECODING:
                codes, why = ("decode_timeout",), "decode_timeout"
            elif st is JobState.DECIDING:
                codes, why = ("low_conf",), "decide_timeout"
            else:
                codes, why = ("stale",), "dispatch_timeout"
            self._emit(job.id, Verdict.IGNORE, codes, route=route, t_submit=job.t_submit,
                       detail=f"expired in {st.value}")
            if st is JobState.DECODING:
                a = self._fail_and_act("asr_pool", why, min_level=1)
                if a:
                    acts.append(a)
            elif st is JobState.DECIDING:
                a = self._fail_and_act("decision", why)
                if a:
                    acts.append(a)
            else:
                acts.append(Action("jobs", 0, why))
        return acts

    # (c) ------------------------------------------------------------------
    def _entry(self, name: str) -> Optional[dict]:
        return getattr(self.beats, "_d", {}).get(name)

    def _stale_names(self) -> list[str]:
        out = list(self.beats.stale())
        for name, lim in STALE_LIMITS.items():
            e = self._entry(name)
            if e is None or e.get("paused") or name in out:
                continue
            if self.beats.age(name) > lim:
                out.append(name)
        return out

    def _check_beats(self) -> list[Action]:
        ph = self.phase.phase
        if ph in (Phase.BOOT, Phase.SUSPENDED):
            return []
        stale = self._stale_names()
        if not stale:
            return []
        acts: list[Action] = []
        if "capture" in stale:
            # downstream stages starve when capture is dead; fix the cause only
            stale = ["capture"]
        else:
            frames = [n for n in stale if n in FRAME_STAGES]
            if frames:
                stale = [n for n in stale if n not in FRAME_STAGES] + frames[:1]
        for name in stale:
            a = self._fail_and_act(name, "heartbeat_stale")
            if a:
                acts.append(a)
        return acts

    def _check_ping(self) -> list[Action]:
        ping = self._comp("asr_pool", "ping")
        now = self.clock.now()
        if ping is None or self.phase.phase is Phase.BOOT or now - self._last_ping < self.ping_every_s:
            return []
        if any(j.state is JobState.DECODING for j in self.jobs.active()):
            return []                                  # a busy worker answers late; jobs cover it
        self._last_ping = now
        ok, res = self._call(ping, timeout=min(self.call_timeout_s, 1.5))
        if ok and res is not False:
            return []
        a = self._fail_and_act("asr_pool", "ping_failed", min_level=1)
        return [a] if a else []

    # (e) ------------------------------------------------------------------
    def _check_invariant(self) -> list[Action]:
        snap = self.phase.snapshot()
        ph = snap["phase"]
        t = self.ctx.cfg.timeouts
        limits = {"speech": t.speech_s, "boot": t.boot_s, "ptt": t.ptt_s,
                  "followup": max(t.followup_s, 12.0)}
        if ph not in limits:
            return []
        if self.clock.now() - snap["since"] <= limits[ph] + 2.0:
            return []
        self.phase.force_idle("forced_idle")
        self._emit(0, Verdict.IGNORE, ("forced_idle",), detail=f"invariant: stuck in {ph}")
        self._publish("fault", {"component": "phase", "kind": "invariant", "phase": ph})
        self._status("listening: reset", False)
        return [Action("phase", 0, f"invariant_{ph}")]

    # (g) ------------------------------------------------------------------
    def canary_clip(self) -> bytes:
        if self._canary_clip is None:
            try:
                path = self.ctx.dirs.data / "canary.wav"
            except Exception:
                path = None
            self._canary_clip = canary_pcm(path)
        return self._canary_clip

    def _canary_target(self) -> Optional[Callable]:
        return self.canary_fn or self._comp("pipeline", "run_canary")

    def _check_canary(self) -> list[Action]:
        now = self.clock.now()
        c = self._canary
        if c is not None:
            if "result" in c:
                self._canary = None
                return self._canary_done(c["result"], c.get("err"))
            if now - c["t0"] > self.canary_timeout_s:
                self._canary = None
                return self._canary_done(None, "timeout")
            return []
        fn = self._canary_target()
        if (fn is None or self.phase.phase is not Phase.IDLE or self.jobs.active()
                or self.exit_requested is not None
                or now - self._last_canary < self.canary_every_s
                or now - self._last_active < self.canary_quiet_s):
            return []
        self._last_canary = now
        self.canary_runs += 1
        box = {"t0": now}
        self._canary = box
        clip = self.canary_clip()

        def run():
            try:
                box["result"] = fn(clip) if fn is self.canary_fn else fn(clip, dry_run=True)
            except BaseException as e:                        # noqa: BLE001
                box["err"] = repr(e)[:120]
                box["result"] = None
        threading.Thread(target=run, name="nimbus-canary", daemon=True).start()
        return []

    @staticmethod
    def _canary_ok(res: Any) -> bool:
        if isinstance(res, Decision):
            return res.verdict in (Verdict.ACT, Verdict.WAKE_ONLY, Verdict.ASK)
        if isinstance(res, dict):
            return bool(res.get("ok"))
        return bool(res)

    def _canary_done(self, res: Any, err: Optional[str]) -> list[Action]:
        if err is None and self._canary_ok(res):
            self._degraded.pop("canary", None)
            return []
        self.canary_failures += 1
        self._publish("fault", {"component": "canary", "kind": "canary", "why": err or "no_result"})
        a = self._fail_and_act("asr_pool", "canary", min_level=1)
        return [a] if a else [Action("asr_pool", 1, "canary")]

    # status recovery ------------------------------------------------------
    def _check_recovered(self) -> list[Action]:
        if not self._degraded:
            return []
        now = self.clock.now()
        stale = set(self._stale_names()) if self.phase.phase not in (Phase.BOOT, Phase.SUSPENDED) else set()
        for name in list(self._degraded):
            if name in stale or now - self._last_action.get(name, 0.0) < 3.0:
                continue
            del self._degraded[name]
            self._status(f"{name}: ok", True)
        return []

    def _check_bus(self) -> list[Action]:
        chk = getattr(self.ctx.bus, "check", None)
        if chk is not None:
            chk()
        return []

    # (f) ------------------------------------------------------------------
    def _notify(self) -> list[Action]:
        now = self.clock.now()
        # exit_fn raised, so we are still alive: retry (never wedge
        # in a half-dead "exit requested" state; systemd also kills us once
        # WATCHDOG pings stop)
        if (self.exit_requested is not None and self._exit_failed and self._exit_retries < 3
                and now - self._exit_t >= 5.0 * (self._exit_retries + 1)):
            self._exit_retries += 1
            self._call_exit()
        if self._wd_s is not None and self.exit_requested is None and now - self._last_wd >= self._wd_s:
            self._last_wd = now
            self._sd("WATCHDOG=1")
        if self.hb_file:
            self._write_hb()
        return []

    def _sd(self, msg: str) -> None:
        addr = self.env.get("NOTIFY_SOCKET") if self.env is not None else None
        if not addr:
            return
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            try:
                s.settimeout(0.2)
                s.sendto(msg.encode("utf-8"), addr)
            finally:
                s.close()
            self.sd_sent.append(msg)
            del self.sd_sent[:-50]
        except (OSError, AttributeError):
            self.sd_errors += 1

    def _write_hb(self) -> None:
        path = str(self.hb_file)
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps({"ts": self.wall(), "phase": self.phase.phase.value,
                                    "pid": os.getpid()}))
            os.replace(tmp, path)
        except OSError:
            self.errors["hb_file"] = self.errors.get("hb_file", 0) + 1

    # ------------------------------------------------------------ diagnostics
    def snapshot(self) -> dict:
        now = self.clock.now()
        return {"ticks": self.ticks, "errors": dict(self.errors), "actions": self.actions_total,
                "call_timeouts": self.call_timeouts, "exit_requested": self.exit_requested,
                "degraded": sorted(self._degraded),
                "failures_60s": len([t for t in self._all_fails if now - t <= FAILURE_WINDOW_S]),
                "canary": {"runs": self.canary_runs, "failures": self.canary_failures},
                "alive": self.alive()}

