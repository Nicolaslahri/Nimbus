"""protocol: everything Nimbus says to / hears from the shell, on stdin/stdout.

Byte-compatible with the old listen.py (shell.qml onVoice, windows/bar.py):
one JSON object per line, ``json.dumps(obj, ensure_ascii=False)`` with default
separators. New keys are additive only.

Three parts
-----------
``StdinReader`` (daemon thread)
    Reads command lines and dispatches them. Legacy: ``start``, ``stop``,
    ``cancel``, ``auto on``, ``auto off``, ``quit`` (EOF means quit) go to
    handlers registered with ``on(name, fn)`` (names: start stop cancel
    auto_on auto_off quit). New optional lines, plain or JSON
    (``{"cmd": "mute", "secs": 5}``), become bus topics:

    =====================  =============  ===========================================
    line                   topic          payload
    =====================  =============  ===========================================
    ``tts_start <text>``   tts.start      {text}
    ``tts_end``            tts.end        {}
    ``task running|idle``  task.state     {running: bool, state: str}
    ``mute <secs>``        mute           {secs: float}  (bare ``mute`` = secs 0 =
                                          until unmute)
    ``unmute``             mute           {secs: 0.0, unmute: True}
    ``why [n]``            why            {n: int}  (n-th most recent ignored)
    ``feedback <kind>``    feedback       {kind: "ignored" | "wrong"}
    ``reply <text>``       reply          {text}  (a reply shown, not spoken: opens the follow-up window)
    ``listen_only on|off`` listen.only    {on: bool}  ("listen to me only"; enrolls the voice the first time)
    ``enroll [cancel]``    enroll         {action: "start" | "cancel"}
    =====================  =============  ===========================================

    Unknown lines are counted and ignored, never fatal. Handlers run on a
    worker thread so a slow ``start`` can never stop us reading ``quit``; a
    handler stuck past its budget is abandoned and replaced by a new worker.

``Emitter``
    ``say(obj)`` never blocks: it appends to a bounded queue drained by ONE
    writer thread (``sys.stdout.write`` + flush). If the shell stops reading,
    only the writer blocks. ``level`` is coalesced (latest per 50 ms),
    ``partial`` keeps the latest, droppable kinds (level, partial, status,
    ignored) are dropped oldest first above 512 queued items.
    ``final``/``heard``/``ready``/``error`` are never dropped (the queue grows
    to 2048, then the oldest droppable is evicted; if none is left it keeps
    growing rather than lose a critical line).

``Dispatcher``
    The old nimbusd handoff. ``submit(decision)`` turns verdicts into lines:
    ACT / ASK / WAKE_ONLY / INTERRUPT -> ``heard`` (ASK carries ``maybe``);
    IGNORE -> nothing (``ignored`` only when ``cfg.log.emit_ignored``).
    A decision older than 6 s at emit time is dropped as ``stale``. While a
    task runs, an ACT with p < 0.85 and no wake text is downgraded to ASK so
    a TV cannot replace the running task. ``heard``/dropped lines are also
    appended to the legacy ``nimbus-voice.log`` (2 MB cap, one rotation).

Assumptions: ``Decision.t`` is the utterance end time on ``ctx.clock`` (a
value <= 0 means unknown and is never considered stale). No threads or I/O
happen at import.
"""
from __future__ import annotations

import collections
import dataclasses
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .core import (Clock, Ctx, Decision, Health, Reason, RealClock, StageBase, Verdict,
                   register)

__all__ = ["StdinReader", "Emitter", "Dispatcher", "VoiceLog", "Protocol", "parse_line",
           "classify", "STALE_TTL_S", "TASK_GUARD_P", "LEVEL_INTERVAL_S"]

STALE_TTL_S = 6.0
TASK_GUARD_P = 0.85
LEVEL_INTERVAL_S = 0.05
SOFT_CAP = 512
HARD_CAP = 2048
VOICE_LOG_MAX = 2_000_000
HANDLER_BUDGET_S = 2.0
TASK_STATE_TTL_S = 900.0        # a task 'running' report older than this is stale
MAX_LINE = 1 << 16

LEGACY_CMDS = ("start", "stop", "cancel", "auto_on", "auto_off", "quit")


# ---------------------------------------------------------------------------
# Emitter
# ---------------------------------------------------------------------------
CRITICAL = ("heard", "final", "ready", "error")
STATE = ("speaking", "listening", "auto")
DROPPABLE = frozenset({"level", "partial", "status", "ignored"})


def classify(obj: dict) -> str:
    """Queue class of an outgoing object: critical, state, level, partial,
    status, ignored, or other (treated as state)."""
    for k in CRITICAL:
        if k in obj:
            return "critical"
    for k in STATE:
        if k in obj:
            return "state"
    for k in ("level", "partial", "ignored", "status"):
        if k in obj:
            return k
    return "other"


class _Item:
    __slots__ = ("obj", "kind", "tries")

    def __init__(self, obj: dict, kind: str):
        self.obj, self.kind, self.tries = obj, kind, 0


def _dump(obj: dict, ascii_only: bool = False) -> str:
    return json.dumps(obj, ensure_ascii=ascii_only, default=str) + "\n"


class Emitter:
    """Non-blocking JSON-lines writer. See module docstring."""

    def __init__(self, ctx: Optional[Ctx] = None, out: Any = None, *,
                 clock: Optional[Clock] = None, soft_cap: int = SOFT_CAP,
                 hard_cap: int = HARD_CAP, level_interval_s: float = LEVEL_INTERVAL_S):
        self.ctx = ctx
        self._out = out
        self.clock: Clock = clock or (ctx.clock if ctx else RealClock())
        self.soft_cap, self.hard_cap = soft_cap, max(hard_cap, soft_cap)
        self.level_interval_s = level_interval_s
        self._cv = threading.Condition(threading.Lock())
        self._q: collections.deque = collections.deque()
        self._pend: dict[str, Optional[_Item]] = {"level": None, "partial": None}
        self._last_level_t = -1e9
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._writing = False
        self._write_t0: Optional[float] = None       # real monotonic, while inside write
        self._sync = bool(ctx and ctx.cfg.test.sync)
        self.stats_ = collections.Counter({k: 0 for k in (
            "said", "written", "coalesced", "dropped", "evicted", "write_errors", "retried",
            "lost", "max_depth")})

    # -- producers (never block) -------------------------------------
    def say(self, obj: Optional[dict] = None, **kw) -> bool:
        """Queue one object. Returns False if it was coalesced away or dropped."""
        o = dict(obj) if obj else {}
        o.update(kw)
        if not o:
            return False
        kind = classify(o)
        with self._cv:
            self.stats_["said"] += 1
            if kind in ("level", "partial"):
                pend = self._pend[kind]
                if pend is not None:                     # keep only the latest
                    pend.obj = o
                    self.stats_["coalesced"] += 1
                    return True
                if kind == "level":
                    now = self.clock.now()
                    if (o["level"] != 0 and now - self._last_level_t < self.level_interval_s):
                        self.stats_["coalesced"] += 1
                        return False
                    self._last_level_t = now
            item = _Item(o, kind)
            ok = self._enqueue_locked(item)
            if ok and kind in self._pend:
                self._pend[kind] = item
            self._cv.notify()
        if not self._sync and ok:
            self._ensure_thread()
        return ok

    def _enqueue_locked(self, item: _Item, front: bool = False) -> bool:
        n = len(self._q)
        if item.kind in DROPPABLE:
            if n >= self.soft_cap and not self._evict_locked(DROPPABLE):
                self.stats_["dropped"] += 1
                return False
        elif n >= self.hard_cap:
            if not self._evict_locked(DROPPABLE):
                self._evict_locked(("state", "other"))
        (self._q.appendleft if front else self._q.append)(item)
        if len(self._q) > self.stats_["max_depth"]:
            self.stats_["max_depth"] = len(self._q)
        return True

    def _evict_locked(self, kinds) -> bool:
        for it in self._q:
            k = "critical" if it.kind == "critical" else it.kind
            if k in kinds:
                self._q.remove(it)
                for pk, pv in self._pend.items():
                    if pv is it:
                        self._pend[pk] = None
                self.stats_["evicted"] += 1
                return True
        return False

    # -- writer ---------------------------------------------------------
    def _ensure_thread(self) -> None:
        if self._stop.is_set():
            return
        t = self._thread
        if t is not None and t.is_alive():
            return
        with self._cv:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="nimbus-protocol-writer",
                                                daemon=True)
                self._thread.start()

    def start(self) -> None:
        self._stop.clear()
        if not self._sync:
            self._ensure_thread()

    def stop(self, timeout: float = 1.0) -> None:
        """Ask the writer to finish. Does not wait on a blocked pipe past timeout."""
        self.flush(min(timeout, 0.5))
        self._stop.set()
        with self._cv:
            self._cv.notify_all()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)

    def _take(self, wait: bool) -> Optional[_Item]:
        with self._cv:
            while not self._q:
                if not wait or self._stop.is_set():
                    return None
                self._cv.wait(0.25)
            it = self._q.popleft()
            for pk, pv in self._pend.items():
                if pv is it:
                    self._pend[pk] = None
            self._writing = True
            return it

    def _run(self) -> None:
        while True:
            it = self._take(True)
            if it is None:
                if self._stop.is_set():
                    return
                continue
            self._write_item(it)

    def pump(self, max_items: int = 100000) -> int:
        """Write queued items inline (sync/test mode). Returns how many."""
        n = 0
        while n < max_items:
            it = self._take(False)
            if it is None:
                break
            self._write_item(it)
            n += 1
        return n

    def _write_item(self, it: _Item) -> None:
        ok = False
        try:
            if self.ctx is not None:
                self.ctx.fault.hit("protocol.write")
            out = self._out if self._out is not None else sys.stdout
            self._write_t0 = time.monotonic()
            try:
                try:
                    out.write(_dump(it.obj))
                except UnicodeEncodeError:
                    out.write(_dump(it.obj, True))
                out.flush()
            finally:
                self._write_t0 = None
            ok = True
            self.stats_["written"] += 1
        except BaseException as e:                      # BrokenPipe, closed file, injected fault
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
            self.stats_["write_errors"] += 1
        finally:
            with self._cv:
                if not ok and it.kind == "critical" and it.tries < 3:
                    it.tries += 1
                    self.stats_["retried"] += 1
                    self._enqueue_locked(it, front=True)
                elif not ok:
                    self.stats_["lost"] += 1
                self._writing = False
                self._cv.notify_all()
        if not ok and not self._sync:
            self._stop.wait(0.05)                        # do not spin on a dead pipe

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait (real time) until everything queued was written. Test/shutdown helper."""
        if self._sync:
            self.pump()
            return True
        end = time.monotonic() + timeout
        with self._cv:
            while self._q or self._writing:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(min(left, 0.05))
        return True

    # -- introspection ----------------------------------------------------
    def depth(self) -> int:
        return len(self._q)

    def stuck_s(self) -> float:
        """How long the writer has been inside one write call (blocked pipe)."""
        t0 = self._write_t0
        return 0.0 if t0 is None else time.monotonic() - t0

    def stats(self) -> dict[str, int]:
        d = dict(self.stats_)
        d["depth"] = len(self._q)
        return d


# ---------------------------------------------------------------------------
# Legacy voice log
# ---------------------------------------------------------------------------
class VoiceLog:
    """Append-only ``nimbus-voice.log`` for heard/dropped lines. 2 MB cap, one
    rotated generation. Never raises."""

    def __init__(self, path: Optional[os.PathLike] = None, max_bytes: int = VOICE_LOG_MAX):
        self.path = Path(path) if path else None
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self.errors = 0

    def write(self, msg: str) -> None:
        if self.path is None:
            return
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                    os.replace(self.path, str(self.path) + ".1")
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
        except (OSError, ValueError):
            self.errors += 1


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------
class Dispatcher:
    """Decision -> shell line. Thread safe."""

    def __init__(self, ctx: Ctx, emitter: Emitter, *, voice_log: Optional[VoiceLog] = None,
                 stale_ttl_s: float = STALE_TTL_S, guard_p: float = TASK_GUARD_P):
        self.ctx, self.emitter = ctx, emitter
        if voice_log is None:
            try:
                voice_log = VoiceLog(ctx.dirs.cache / "nimbus-voice.log")
            except Exception:
                voice_log = VoiceLog(None)
        self.voice_log = voice_log
        self.stale_ttl_s, self.guard_p = stale_ttl_s, guard_p
        self.task_running = False
        self._task_t: Optional[float] = None   # ctx.clock time of the last "running" report
        self.counts: collections.Counter = collections.Counter()
        self._lock = threading.Lock()
        self._unsubs = [ctx.bus.subscribe("task.state", self._on_task),
                        ctx.bus.subscribe("why", self._on_why)]

    def close(self) -> None:
        for u in self._unsubs:
            u()
        self._unsubs = []

    # -- bus ----------------------------------------------------------------
    def _on_task(self, p: dict) -> None:
        r = p.get("running")
        if not isinstance(r, bool):
            r = str(p.get("state", "")).lower() == "running"
        with self._lock:
            self.task_running = r
            self._task_t = self.ctx.clock.now()

    def _on_why(self, p: dict) -> None:
        try:
            n = max(1, int(p.get("n", 1)))
        except (TypeError, ValueError):
            n = 1
        ig = [d for d in self._recent(500) if d.verdict is Verdict.IGNORE]
        if len(ig) < n:
            self.emitter.say(status="Nothing ignored recently")
            return
        d = ig[-n]
        why = ", ".join(d.codes()) or "no reason recorded"
        self.emitter.say(status=f'Ignored "{d.text}" ({why}; p={d.p:.2f})')

    def _recent(self, n: int) -> list[Decision]:
        try:
            return list(self.ctx.log.recent(n))
        except Exception:
            return []

    # -- main entry --------------------------------------------------------------
    def submit(self, d: Decision) -> str:
        """Returns what happened: emitted, ask, downgraded, stale, ignored."""
        now = self.ctx.clock.now()
        late = False
        if d.t > 0 and now - d.t > self.stale_ttl_s and d.verdict is not Verdict.IGNORE:
            if (d.verdict is Verdict.ACT and self._has_wake_text(d)
                    and now - d.t <= 3 * self.stale_ttl_s):
                # said TO Nimbus by name but decoded late (busy GPU): silently dropping it is the
                # worst outcome, running it blind 10 s later is the second worst: ask instead
                d = self._amend(d, Verdict.ASK, Reason("stale", "protocol", 0.5,
                                                       f"late age={now - d.t:.1f}s"))
                self._log_decision(d)
                late = True
        if not late and d.t > 0 and now - d.t > self.stale_ttl_s and d.verdict is not Verdict.IGNORE:
            d2 = self._amend(d, Verdict.IGNORE, Reason("stale", "protocol", 1.0,
                                                       f"age={now - d.t:.1f}s"))
            self._log_decision(d2)
            self._dropped(d2, "stale")
            self.counts["stale"] += 1
            return "stale"
        if d.verdict is Verdict.IGNORE:
            self._dropped(d, ",".join(d.codes()) or "ignored")
            self.counts["ignored"] += 1
            return "ignored"
        outcome = "downgraded" if late else "emitted"
        if late:
            self.counts["late"] += 1
        v = d.verdict
        with self._lock:
            running = self.task_running
            if running and self._task_t is not None and now - self._task_t > TASK_STATE_TTL_S:
                # a lost "task idle" line must not downgrade every command forever
                running = self.task_running = False
                self.counts["task_state_expired"] += 1
        if (running and v is Verdict.ACT and d.p < self.guard_p
                and not self._has_wake_text(d)):
            d = self._amend(d, Verdict.ASK, Reason("low_conf", "protocol", d.p, "task_guard"))
            self._log_decision(d)
            v = Verdict.ASK
            outcome = "downgraded"
            self.counts["downgraded"] += 1
        self._emit_heard(d, v)
        self.counts["heard"] += 1
        return outcome

    # -- helpers ------------------------------------------------------------
    @staticmethod
    def _has_wake_text(d: Decision) -> bool:
        return d.feats.get("wake.text", 0.0) >= 0.5 or "wake_text" in d.codes()

    @staticmethod
    def _amend(d: Decision, verdict: Verdict, reason: Reason) -> Decision:
        return dataclasses.replace(d, verdict=verdict, reasons=tuple(d.reasons) + (reason,))

    def _log_decision(self, d: Decision) -> None:
        try:
            self.ctx.log.emit(d)
        except Exception:
            self.counts["log_errors"] += 1

    def _secs(self, d: Decision) -> float:
        try:
            return round(float(d.feats.get("asr.dur", 0.0)), 1)
        except (TypeError, ValueError):
            return 0.0

    def _emit_heard(self, d: Decision, v: Verdict) -> None:
        secs = self._secs(d)
        obj: dict = {"heard": d.text, "secs": secs, "p": round(float(d.p), 3),
                     "verdict": v.value, "why": list(d.codes()),
                     "pre": bool(v is Verdict.ACT and d.p >= self.ctx.cfg.addressee.act),
                     "route": d.route,
                     "barge": bool(v is Verdict.INTERRUPT or d.route == "barge")}
        if v is Verdict.ASK:
            obj["maybe"] = True
        self.emitter.say(obj)
        self.voice_log.write(f"heard {secs:.1f} s: {d.text!r}")

    def _dropped(self, d: Decision, why: str) -> None:
        self.voice_log.write(f"dropped: {d.text!r} ({self._secs(d):.1f} s) {why}")
        if getattr(self.ctx.cfg.log, "emit_ignored", False):
            self.emitter.say({"ignored": d.text, "why": list(d.codes())})


# ---------------------------------------------------------------------------
# Stdin reader
# ---------------------------------------------------------------------------
_PLAIN = {"start": "start", "stop": "stop", "cancel": "cancel", "quit": "quit",
          "tts_end": "tts_end", "unmute": "unmute", "mute": "mute", "why": "why"}


def parse_line(line: str) -> Optional[tuple[str, dict]]:
    """Parse one stdin line into (command, args), or None if unknown/empty.

    Commands: start stop cancel auto_on auto_off quit tts_start tts_end task
    mute unmute why feedback.
    """
    s = line.strip()
    if not s:
        return None
    if s.startswith("{"):
        try:
            j = json.loads(s)
        except ValueError:
            return None
        if not isinstance(j, dict):
            return None
        return _from_json(j)
    s = " ".join(s.split())
    low = s.lower()
    if low in ("auto on", "auto off"):
        return ("auto_on" if low.endswith("on") else "auto_off"), {}
    head, _, rest = s.partition(" ")
    head, rest = head.lower(), rest.strip()
    if head == "tts_start":
        return "tts_start", {"text": rest}
    if head == "task":
        return _task(rest.lower())
    if head == "mute":
        if not rest:
            return "mute", {"secs": 0.0}
        try:
            return _mute(float(rest))
        except ValueError:
            return None
    if head == "why":
        if not rest:
            return "why", {"n": 1}
        return ("why", {"n": min(int(rest), 500)}) if (rest.isascii() and rest.isdigit()
                                                       and len(rest) <= 6) else None
    if head == "reply":
        return "reply", {"text": rest}
    if head == "listen_only":
        return "listen_only", {"on": rest.lower() not in ("off", "0", "false", "no")}
    if head == "enroll":
        return "enroll", {"action": "cancel" if rest.lower() == "cancel" else "start"}
    if head == "feedback":
        return ("feedback", {"kind": rest.lower()}) if rest.lower() in ("ignored", "wrong") else None
    if head in _PLAIN and not rest and head in ("start", "stop", "cancel", "quit", "tts_end",
                                                 "unmute"):
        return head, {}
    return None


def _task(state: str) -> Optional[tuple[str, dict]]:
    if state in ("running", "idle"):
        return "task", {"running": state == "running", "state": state}
    return None


def _mute(secs: float) -> Optional[tuple[str, dict]]:
    if secs != secs or secs < 0 or secs == float("inf"):
        return None
    return "mute", {"secs": secs}


def _from_json(j: dict) -> Optional[tuple[str, dict]]:
    cmd = str(j.get("cmd", "")).lower()
    if cmd == "auto":
        on = j.get("on")
        return ("auto_on" if on else "auto_off", {}) if isinstance(on, bool) else None
    if cmd in ("start", "stop", "cancel", "quit", "auto_on", "auto_off", "tts_end", "unmute"):
        return cmd, {}
    if cmd == "tts_start":
        return "tts_start", {"text": str(j.get("text", ""))}
    if cmd == "task":
        return _task(str(j.get("state", "")).lower())
    if cmd == "mute":
        try:
            return _mute(float(j.get("secs", 0.0)))
        except (TypeError, ValueError, OverflowError):
            return None
    if cmd == "why":
        try:
            return "why", {"n": min(500, max(1, int(j.get("n", 1))))}
        except (TypeError, ValueError, OverflowError):
            return None
    if cmd == "reply":
        return "reply", {"text": str(j.get("text", ""))}
    if cmd == "listen_only":
        return "listen_only", {"on": bool(j.get("on", True))}
    if cmd == "enroll":
        return "enroll", {"action": "cancel" if str(j.get("action", "")).lower() == "cancel" else "start"}
    if cmd == "feedback":
        k = str(j.get("kind", "")).lower()
        return ("feedback", {"kind": k}) if k in ("ignored", "wrong") else None
    return None


_TOPIC = {"tts_start": "tts.start", "tts_end": "tts.end", "task": "task.state",
          "mute": "mute", "unmute": "mute", "why": "why", "feedback": "feedback",
          "listen_only": "listen.only", "enroll": "enroll", "reply": "reply"}


class StdinReader(threading.Thread):
    """Reads command lines and dispatches them. See module docstring."""

    def __init__(self, ctx: Ctx, stream: Any = None, *,
                 handler_budget_s: float = HANDLER_BUDGET_S):
        super().__init__(name="nimbus-protocol-stdin", daemon=True)
        self.ctx = ctx
        self.stream = stream
        self.budget_s = handler_budget_s
        self._handlers: dict[str, list[Callable[[], None]]] = collections.defaultdict(list)
        self.quit_event = threading.Event()
        self.unknown = 0
        self.unknown_samples: collections.deque = collections.deque(maxlen=5)
        self.counts: collections.Counter = collections.Counter()
        self._sync = bool(ctx.cfg.test.sync)
        self._q: queue.SimpleQueue = queue.SimpleQueue()
        self._gen = 0
        self._cur: Optional[tuple[str, float]] = None     # (cmd, real start) while a handler runs
        self._wlock = threading.Lock()
        self._worker: Optional[threading.Thread] = None
        self._quit_done = False
        self._pending = 0                     # queued-but-unfinished jobs (closes the get()->_cur gap)

    def on(self, name: str, fn: Callable[[], None]) -> None:
        if name not in LEGACY_CMDS:
            raise ValueError(f"unknown handler name {name!r}; use one of {LEGACY_CMDS}")
        self._handlers[name].append(fn)

    # -- line handling ---------------------------------------------------
    def handle_line(self, line: str) -> Optional[str]:
        """Process one line. Returns the command name, or None if ignored."""
        parsed = parse_line(line)
        if parsed is None:
            if line.strip():
                self.unknown += 1
                self.unknown_samples.append(line.strip()[:80])
            return None
        cmd, args = parsed
        self.counts[cmd] += 1
        if cmd == "quit":
            self._quit()
        elif cmd in LEGACY_CMDS:
            self._run_handlers(cmd)
        else:
            try:
                payload = dict(args)
                if cmd == "unmute":
                    payload.update(secs=0.0, unmute=True)
                self.ctx.bus.publish(_TOPIC[cmd], payload)
            except Exception:
                self.counts["publish_errors"] += 1
        return cmd

    def _quit(self) -> None:
        if self._quit_done:
            return
        self._quit_done = True
        if not self._sync:                    # let already-queued stop/cancel run first (<= 0.5 s)
            end = time.monotonic() + 0.5
            while (self._pending > 0 or not self._q.empty() or self._cur is not None) and time.monotonic() < end:
                time.sleep(0.01)
        self.quit_event.set()
        for fn in list(self._handlers.get("quit", ())):
            self._call(fn, "quit")

    def _call(self, fn: Callable[[], None], cmd: str) -> None:
        try:
            fn()
        except Exception:
            self.counts["handler_errors"] += 1

    def _run_handlers(self, cmd: str) -> None:
        fns = list(self._handlers.get(cmd, ()))
        if not fns:
            return
        if self._sync:
            for fn in fns:
                self._call(fn, cmd)
            return
        self._ensure_worker()
        self._pending += 1
        self._q.put((cmd, fns))

    # -- handler worker (never blocks the reader) ----------------------------
    def _ensure_worker(self) -> None:
        with self._wlock:
            cur = self._cur
            stuck = cur is not None and time.monotonic() - cur[1] > self.budget_s
            alive = self._worker is not None and self._worker.is_alive()
            if alive and not stuck:
                return
            if stuck:
                self.counts["abandoned"] += 1
            self._gen += 1
            self._cur = None
            self._worker = threading.Thread(target=self._work, args=(self._gen,),
                                            name=f"nimbus-protocol-cmd-{self._gen}", daemon=True)
            self._worker.start()

    def _work(self, gen: int) -> None:
        while gen == self._gen:
            try:
                cmd, fns = self._q.get(timeout=0.25)
            except queue.Empty:
                continue
            if gen != self._gen:                  # abandoned while waiting: hand the job back
                self._q.put((cmd, fns))
                return
            for fn in fns:
                if gen != self._gen:              # abandoned: the new worker owns _cur now
                    break
                self._cur = (cmd, time.monotonic())
                self._call(fn, cmd)
                if gen == self._gen:
                    self._cur = None
            self._pending = max(0, self._pending - 1)

    # -- thread body ---------------------------------------------------------------
    def run(self) -> None:
        stream = self.stream if self.stream is not None else sys.stdin
        try:                                       # undecodable bytes become U+FFFD, never a spin
            stream.reconfigure(errors="replace")
        except Exception:
            pass
        while not self.quit_event.is_set():
            try:
                try:
                    line = stream.readline(MAX_LINE)
                except TypeError:                  # a stream whose readline takes no size
                    line = stream.readline()
            except UnicodeDecodeError:
                self.counts["bad_bytes"] += 1
                continue
            except (OSError, ValueError):          # closed stdin
                line = ""
            if not line:                           # EOF == quit
                self.counts["eof"] += 1
                self._quit()
                return
            try:
                self.handle_line(line)
            except Exception:                      # nothing a line says may kill the reader
                self.counts["errors"] += 1


# ---------------------------------------------------------------------------
# Stage wrapper
# ---------------------------------------------------------------------------
@register("protocol")
class Protocol(StageBase):
    """Bundle for the pipeline: ``.emitter``, ``.dispatcher``, ``.reader``."""

    name = "protocol"

    def __init__(self, ctx: Optional[Ctx] = None, *, out: Any = None, stream: Any = None,
                 start_reader: bool = False):
        super().__init__(ctx)
        self._out, self._stream, self._start_reader = out, stream, start_reader
        self.emitter: Optional[Emitter] = None
        self.dispatcher: Optional[Dispatcher] = None
        self.reader: Optional[StdinReader] = None
        if ctx is not None:
            self._build(ctx)

    def _build(self, ctx: Ctx) -> None:
        self.emitter = Emitter(ctx, self._out)
        self.dispatcher = Dispatcher(ctx, self.emitter)
        self.reader = StdinReader(ctx, self._stream)

    def start(self, ctx: Ctx) -> None:
        super().start(ctx)
        if self.emitter is None:
            self._build(ctx)
        self.emitter.start()
        if self._start_reader and not self.reader.is_alive():
            self.reader.start()

    def stop(self) -> None:
        super().stop()
        if self.dispatcher:
            self.dispatcher.close()
        if self.emitter:
            self.emitter.stop()

    def health(self) -> Health:
        h = super().health()
        if self.emitter is not None:
            h.counters.update(self.emitter.stats())
            if self.emitter.stuck_s() > 5.0:
                h.ok, h.state = False, "pipe_blocked"
        if self.reader is not None:
            h.counters["unknown_lines"] = self.reader.unknown
        return h
