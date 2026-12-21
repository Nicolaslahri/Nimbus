"""Pipeline: wires every listening stage together, owns the threads, and is the
entry point voice/listen.py calls (``main()``).

Threads (all daemons, all with a top-level catch: a thread never dies silently)
  capture reader   inside ``capture`` (not ours)
  FrameThread      capture.frames() -> aec -> selfvoice -> vad -> wake/barge taps -> endpoint
                   Every stage call is wrapped: an exception is counted, logged with a
                   traceback, the frame passes on, and a stage that throws 5x in 10 s gets
                   ``stage.reset()``.
  DecisionThread   transcripts from the ASR callback queue -> providers (50 ms budget each,
                   run on throw-away helper threads so a hung provider cannot hang us) ->
                   addressee -> eventlog + protocol + followup
  protocol writer  bounded queue, level frames coalesced, never blocks a producer
  watchdog         deadlines, job expiry, stale heartbeats (escalation ladder 0..3), forced
                   idle, faulthandler re-arm
  bus dispatcher   inside ``Bus``

Guarantees
  * Every Utterance gets exactly one Decision (ACT/ASK/IGNORE/INTERRUPT/WAKE_ONLY), including
    queue drops, decode timeouts, ASR failures and shutdown. Duplicates are discarded.
  * ``{"status":"loading"}`` until capture runs AND the ASR is warm, then ``{"ready":true}``.
    A degraded ASR (or mic that never opens within the boot deadline) still ends in
    ``ready`` plus a status text, never a silent wait.
  * auto off = push-to-talk only: capture keeps running (pre-roll for PTT), the endpoint is
    held in reset.
  * ``stop(budget_s=3)`` stops everything in reverse start order, each call bounded, then
    ``main()`` ends with ``os._exit``.

Synchronous test mode (``cfg.test.sync``): no threads at all. ``pump(n)`` pulls n frames from
the source, advances the (Fake)Clock by one frame each, steps the frame chain, drains the bus
and runs the decision work inline. Fully deterministic.

Stage contracts (all duck typed; every missing or broken stage degrades, see
``Pipeline.notes``)
  asr_pool   ``AsrPool.submit(utt, deadline_s=, cb=)`` (cb gets a Transcript, ok=False with
             an err code on failure), ``wait_ready``, ``status()``, ``restart(level)``,
             ``tick()`` (sync mode). An object with only ``transcribe(utt)`` (testing.FakeAsr)
             is run on a worker thread of ours.
  protocol   the ``Protocol`` stage: ``emitter.say``, ``dispatcher.submit(decision)``, ``reader``
             (stdin). Without it a built-in JSON-lines writer and ``handle_command`` are used.
  ptt        ``PttController`` (attach/start/stop/cancel/feed/tick) owns push-to-talk and its
             exactly-one ``final``; without it a built-in PTT is used.
  supervisor ``Supervisor(ctx, phase, jobs, beats, components, ...)`` is created in start();
             while it runs it owns job expiry and the escalation ladder, ours stands down.
  eventlog   a Sink; fanned out with the in-memory ring. Decisions are de-duplicated by
             utterance id in front of every sink, whoever emits them (supervisor included).
"""
from __future__ import annotations

import re

import collections
import faulthandler
import importlib
import inspect
import json
import os
import queue
import signal
import sys
import threading
import time
import traceback
from typing import Any, Callable, Iterator, Optional

from .core import (BYTES_PER_SECOND, EXIT_RESTART, F_GAP, FRAME_MS, REGISTRY, Bus, Clock,
                   Config, ConvState, Ctx, Decision, Event, Evidence, FakeClock, FeatureSet,
                   Frame, Health, JobState, JobTracker, Mode, MultiSink, Phase, PhaseMachine,
                   Reason, RealClock, RingSink, TickThread, Transcript, Utterance, Verdict,
                   make_decision)

__all__ = ["Pipeline", "build", "main", "pipeline", "PROVIDER_ORDER", "STAGE_NAMES", "IdGen",
           "BARE_WAKE_ID_BASE", "SHUTDOWN_BUDGET_S"]

SHUTDOWN_BUDGET_S = 3.0
MIC_WAIT_S = 20.0   # after the speech model is warm, how long boot waits for the first microphone frame
PROVIDER_BUDGET_S = 0.12        # a provider that times out costs evidence (tts echo, wake text): be generous
WARMUP_BUDGET_S = 0.6           # first call of a provider: lazy imports / model loads
MAX_MUTE_S = 4 * 3600.0         # "mute until unmute" still ends if the unmute line is ever lost
WD_CALL_BUDGET_S = 0.5
PROVIDER_BUDGETS = {"speaker": 0.25, "lexical": 0.4}     # it embeds audio on its own 150 ms-bounded worker
INTENT_BUDGET_S = 0.6
BARE_WAKE_ID_BASE = 2_000_000_000
STAGE_ERR_LIMIT = 5
STAGE_ERR_WINDOW_S = 10.0
LADDER_FORGET_S = 30.0

# Dependency-aware provider order. The spec lists selfvoice, hallucination, lexical, followup,
# context, speaker, wakeword, intentgate, but context needs wake.text (call-mode hard rule),
# hallucination needs wake.text (a wake word overrides a hallucination) and lexical reads
# the conversation state followup refreshes; so wakeword goes second and lexical after followup.
PROVIDER_ORDER = ("selfvoice", "wakeword", "hallucination", "followup", "context",
                  "speaker", "lexical", "intentgate")
STAGE_NAMES = ("capture", "aec", "selfvoice", "vad", "endpoint", "wakeword", "speaker",
               "asr_pool", "hallucination", "lexical", "followup", "context", "intentgate",
               "addressee", "protocol", "eventlog", "supervisor", "ptt", "barge", "adapt")

_FALLBACK_CLASSES = {"speaker": ("speaker", "SpeakerStage"), "wakeword": ("wakeword", "WakeWord")}
_FRAME_S = FRAME_MS / 1000.0


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
class IdGen:
    """Thread-safe utterance id source shared by the endpoint and PTT."""

    def __init__(self, start: int = 0):
        self._n = start
        self._lk = threading.Lock()

    def next(self) -> int:
        with self._lk:
            self._n += 1
            return self._n


def _call_factory(factory: Callable, ctx: Ctx, kw: dict):
    """Call a registry factory / class with ctx plus whichever of kw it accepts."""
    try:
        params = inspect.signature(factory).parameters
    except (TypeError, ValueError):
        params = {}
    var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    args = {k: v for k, v in kw.items() if v is not None and (k in params or var_kw)}
    if "ctx" in params:
        return factory(ctx=ctx, **args)
    return factory(ctx, **args)


def _factory_for(name: str) -> Optional[Callable]:
    f = REGISTRY.get(name)
    if f is not None:
        return f
    fb = _FALLBACK_CLASSES.get(name)
    if fb is not None:
        try:
            mod = importlib.import_module("." + fb[0], __package__)
            return getattr(mod, fb[1], None)
        except Exception:
            return None
    return None


_DUCK_FILE = os.path.expanduser("~/.cache/nimbus-duck.json")   # what the ducking turned down, until it is put back


def _sibling(name: str):
    """Late-bound import of a sibling module (the wiring module is the only one allowed to
    know them; done dynamically so a broken sibling only disables its own feature)."""
    return importlib.import_module(f"{__package__}.{name}")


def _safe(fn: Callable, *a, default=None, **kw):
    try:
        return fn(*a, **kw)
    except Exception:
        return default


def _bounded(fn: Callable, timeout: float, name: str = "bounded") -> bool:
    """Run fn on a helper thread; True if it finished within timeout."""
    done = threading.Event()

    def run():
        try:
            fn()
        except Exception:
            pass
        finally:
            done.set()
    threading.Thread(target=run, name=f"nimbus-{name}", daemon=True).start()
    return done.wait(max(0.0, timeout))


def _failed_transcript(utt: Utterance, err: str) -> Transcript:
    return Transcript("", "", 0.0, (), 0, utt.audio_s, False, False, err)


class _Notes:
    def __init__(self):
        self.missing: list[str] = []
        self.errors: dict[str, str] = {}

    def as_dict(self) -> dict:
        return {"missing": list(self.missing), "errors": dict(self.errors)}


class _OnceSink:
    """Front of the decision sinks: the first Decision for an utterance id wins, later ones
    (a supervisor expiry racing a late transcript, a double timeout) are dropped and
    counted. Id 0 is for pipeline-level events (forced idle) and is never de-duplicated."""

    def __init__(self, inner: Any, ring: Optional[RingSink] = None, keep: int = 4096):
        self.inner, self.ring = inner, ring
        self.seen: collections.OrderedDict = collections.OrderedDict()
        self._lk = threading.Lock()
        self.keep = keep
        self.dups = 0
        self.on_first: Optional[Callable[[int], None]] = None

    def claim(self, uid: int) -> bool:
        if uid <= 0:
            return True
        with self._lk:
            if uid in self.seen:
                self.dups += 1
                return False
            self.seen[uid] = True
            while len(self.seen) > self.keep:
                self.seen.popitem(last=False)
        return True

    def decided(self, uid: int) -> bool:
        return uid in self.seen

    def emit(self, d: Decision, *a, **k) -> None:
        if not self.claim(d.utt_id):
            return
        self.write(d)
        cb = self.on_first
        if cb is not None and d.utt_id > 0:
            _safe(cb, d.utt_id)

    def write(self, d: Decision) -> None:
        """Emit a Decision whose id the caller already claimed."""
        self.inner.emit(d)

    def recent(self, n: int = 10):
        src = self.ring or self.inner
        return src.recent(n) if hasattr(src, "recent") else []

    def find(self, uid: int):
        src = self.ring or self.inner
        return src.find(uid) if hasattr(src, "find") else []

    def last_ignored(self):
        src = self.ring or self.inner
        return src.last_ignored() if hasattr(src, "last_ignored") else None


class _Shim:
    """Tiny component object for the supervisor (restart/stop/reset by callable)."""

    def __init__(self, name: str, **fns: Callable):
        self.name = name
        for k, v in fns.items():
            setattr(self, k, v)


# --------------------------------------------------------------------------
# Budgeted calls: a hung provider can never hang the decision thread
# --------------------------------------------------------------------------
class _Budget:
    """Runs fn(arg) with a hard timeout on a dedicated helper thread (inline in sync mode).
    A timed-out helper is abandoned (it is a daemon) and replaced on the next call. Three
    consecutive overruns open a breaker for ``cool_s`` so a wedged provider costs nothing."""

    def __init__(self, name: str, clock: Clock, sync: bool, cool_s: float = 10.0):
        self.name, self.clock, self.sync, self.cool_s = name, clock, sync, cool_s
        self._q: Optional[queue.Queue] = None
        self._t: Optional[threading.Thread] = None
        self._lk = threading.Lock()
        self.timeouts = 0
        self.errors = 0
        self.calls = 0
        self._streak = 0
        self._open_until = -1.0
        self._ok = 0

    def open(self) -> bool:
        return self.clock.now() < self._open_until

    def call(self, fn: Callable, arg, budget_s: float):
        """Returns fn(arg). Raises TimeoutError (budget/breaker) or whatever fn raised."""
        self.calls += 1
        if self.sync:
            return fn(arg)
        if self.open():
            raise TimeoutError(f"{self.name}: breaker open")
        with self._lk:
            if self._t is None or not self._t.is_alive() or self._q is None:
                self._q = queue.Queue()
                self._t = threading.Thread(target=self._run, args=(self._q,),
                                           name=f"nimbus-prov-{self.name}", daemon=True)
                self._t.start()
            q = self._q
        job = {"fn": fn, "arg": arg, "ev": threading.Event(), "res": None, "err": None}
        if self._ok == 0 and self.timeouts == 0:
            budget_s = max(budget_s, WARMUP_BUDGET_S)
        q.put(job)
        if not job["ev"].wait(max(0.001, budget_s)):
            self.timeouts += 1
            self._streak += 1
            with self._lk:
                self._q = None             # abandon the (possibly hung) helper
            if self._streak >= 3:
                self._open_until = self.clock.now() + self.cool_s
                self._streak = 0
            raise TimeoutError(f"{self.name}: over {budget_s * 1000:.0f} ms")
        self._streak = 0
        self._ok += 1
        if job["err"] is not None:
            self.errors += 1
            raise job["err"]
        return job["res"]

    @staticmethod
    def _run(q: queue.Queue) -> None:
        while True:
            try:
                job = q.get(timeout=30.0)
            except queue.Empty:
                return
            try:
                job["res"] = job["fn"](job["arg"])
            except BaseException as e:    # noqa: BLE001 - delivered to the caller
                job["err"] = e
            finally:
                job["ev"].set()


# --------------------------------------------------------------------------
# Per-stage guard (FrameThread)
# --------------------------------------------------------------------------
class _Guard:
    def __init__(self, pl: "Pipeline", name: str, stage: Any):
        self.pl, self.name, self.stage = pl, name, stage
        self.errs: collections.deque = collections.deque()
        self.resets = 0

    def run(self, fn: Callable, arg, default):
        try:
            r = fn(arg)
            return default if r is None else r
        except Exception:
            self.pl._count(f"stage_error.{self.name}")
            self.pl._log_exc(f"stage.{self.name}")
            now = self.pl.clock.now()
            self.errs.append(now)
            while self.errs and now - self.errs[0] > STAGE_ERR_WINDOW_S:
                self.errs.popleft()
            if len(self.errs) >= STAGE_ERR_LIMIT:
                self.errs.clear()
                self.resets += 1
                self.pl._count(f"stage_reset.{self.name}")
                _safe(self.stage.reset)
            return default


# --------------------------------------------------------------------------
# ASR adapter
# --------------------------------------------------------------------------
class _AsrAdapter:
    """Uniform submit/warm over an asr_pool-like object or a bare ``transcribe``."""

    def __init__(self, obj: Any, clock: Clock, sync: bool, on_result: Callable[[int, Transcript], None],
                 hang_s: float = 10.0):
        self.obj, self.clock, self.sync, self.on_result = obj, clock, sync, on_result
        self.mode = ("none" if obj is None else "pool" if hasattr(obj, "submit")
                     else "worker" if hasattr(obj, "transcribe") else "none")
        self.hang_s = hang_s
        self._q: queue.Queue = queue.Queue()
        self._gen = 0
        self._busy_since: Optional[float] = None
        self._stop = threading.Event()
        self._lk = threading.Lock()
        self._threads: list[threading.Thread] = []
        self.abandoned = 0
        self.warm_error = ""

    @property
    def available(self) -> bool:
        return self.mode != "none"

    # -- submit ----------------------------------------------------------
    def submit(self, utt: Utterance, deadline_s: float,
               on_result: Optional[Callable[[int, Transcript], None]] = None) -> None:
        sink = on_result or self.on_result
        if self.mode == "pool":
            def cb(*a):
                tr = next((x for x in reversed(a) if isinstance(x, Transcript)), None)
                sink(utt.id, tr if tr is not None else _failed_transcript(utt, "bad result"))
            try:
                try:
                    self.obj.submit(utt, deadline_s=deadline_s, cb=cb)
                except TypeError:
                    self.obj.submit(utt, cb)
            except Exception as e:
                sink(utt.id, _failed_transcript(utt, f"submit: {type(e).__name__}: {e}"))
        elif self.mode == "worker":
            if self.sync:
                self._run_one(utt, None, sink)
            else:
                self._ensure_worker()
                self._q.put((utt, sink))
        else:
            sink(utt.id, _failed_transcript(utt, "no asr available"))

    def decode_barge(self, pcm: bytes, timeout_s: float = 1.0) -> Optional[Transcript]:
        """Keyword decode for the barge-in fast path (its own slot in the pool, never queued
        behind a long main decode). Bounded by timeout_s."""
        o = self.obj
        if o is None:
            return None
        fn = getattr(o, "decode_barge", None)
        if callable(fn):
            return fn(pcm, timeout_s=timeout_s)
        utt = Utterance(-1, 0.0, len(pcm) / BYTES_PER_SECOND, pcm, 0, "barge", {}, {})
        if self.mode == "pool":
            try:
                tk = o.submit(utt, "keyword", deadline_s=timeout_s)
                return tk.result(timeout_s + 0.2)
            except Exception:
                return None
        if self.mode == "worker":
            try:
                tr = o.transcribe(utt)
                return tr if isinstance(tr, Transcript) else None
            except Exception:
                return None
        return None

    def cancel(self, utt_id: int) -> None:
        c = getattr(self.obj, "cancel", None)
        if callable(c):
            _safe(c, utt_id)

    # -- worker form -----------------------------------------------------
    def _ensure_worker(self) -> None:
        with self._lk:
            self._threads = [t for t in self._threads if t.is_alive()]
            if not self._threads and not self._stop.is_set():
                self._gen += 1
                t = threading.Thread(target=self._loop, args=(self._gen,),
                                     name="nimbus-asr-worker", daemon=True)
                self._threads.append(t)
                t.start()

    def _loop(self, gen: int) -> None:
        while not self._stop.is_set() and gen == self._gen:
            try:
                utt, sink = self._q.get(timeout=0.2)
            except queue.Empty:
                continue
            self._run_one(utt, gen, sink)

    def _run_one(self, utt: Utterance, gen: Optional[int] = None,
                 sink: Optional[Callable] = None) -> None:
        self._busy_since = time.monotonic()
        try:
            tr = self.obj.transcribe(utt)
            if not isinstance(tr, Transcript):
                tr = Transcript(str(tr or ""), "", 0.0, (), 0, utt.audio_s)
        except Exception as e:
            tr = _failed_transcript(utt, f"{type(e).__name__}: {e}")
        finally:
            self._busy_since = None
        if gen is not None and gen != self._gen:
            return                               # abandoned: someone else owns the result
        (sink or self.on_result)(utt.id, tr)

    def tick(self) -> None:
        """Abandon a worker stuck inside transcribe(); a replacement takes over. In sync
        mode also drives a pool that has no ticker thread."""
        if self.sync and self.mode == "pool" and callable(getattr(self.obj, "tick", None)):
            _safe(self.obj.tick)
        b = self._busy_since
        if self.mode == "worker" and not self.sync and b is not None \
                and time.monotonic() - b > self.hang_s:
            self.abandoned += 1
            self._busy_since = None
            with self._lk:
                self._gen += 1
                self._threads = []
            self._ensure_worker()

    # -- lifecycle -------------------------------------------------------
    def warm(self, timeout: float) -> bool:
        """True when ready. False = degraded (still usable or not, the caller says so)."""
        if self.mode == "none":
            self.warm_error = "no asr available"
            return False
        o = self.obj
        try:
            wr, w = getattr(o, "wait_ready", None), getattr(o, "warm", None)
            if callable(wr):
                ok = bool(wr(timeout))
            elif callable(w):
                try:
                    r = w(timeout)
                except TypeError:
                    r = w()
                ok = r is not False
            else:
                rd = getattr(o, "ready", True)
                ok = bool(rd.is_set() if hasattr(rd, "is_set") else rd() if callable(rd) else rd)
            st = o.status() if callable(getattr(o, "status", None)) else ""
        except Exception as e:
            self.warm_error = f"{type(e).__name__}: {e}"
            return False
        if "degraded" in str(st) or getattr(o, "degraded", False) is True:
            self.warm_error = str(st) or "asr degraded"
            return False
        if not ok:
            self.warm_error = str(st) or "not ready in time"
        return ok

    def restart(self, level: int) -> None:
        r = getattr(self.obj, "restart", None)
        if callable(r):
            _safe(r, level)
        elif self.mode == "worker" and level >= 1:
            with self._lk:
                self._gen += 1
                self._threads = []

    def stop(self) -> None:
        self._stop.set()
        s = getattr(self.obj, "stop", None)
        if callable(s):
            _safe(s)


# --------------------------------------------------------------------------
# Built-in protocol (JSON lines on stdout, commands on stdin)
# --------------------------------------------------------------------------
class _LineProtocol:
    """Bounded writer thread. Producers never block: the queue drops the oldest item when full
    and ``level`` frames are coalesced to the latest value."""

    def __init__(self, out=None, sync: bool = False, depth: int = 512):
        self.out = out
        self.sync = sync
        self.history: collections.deque = collections.deque(maxlen=500)
        self.sent: list[dict] = []          # sync mode: everything, in order
        self._q: collections.deque = collections.deque(maxlen=depth)
        self._level: Optional[dict] = None
        self._cv = threading.Condition()
        self._stop = False
        self._t: Optional[threading.Thread] = None
        self.dropped = 0
        self.errors = 0
        self.broken = False
        self.on_broken: Optional[Callable[[], None]] = None

    def start(self) -> None:
        if self.sync or self._t is not None:
            return
        self._t = threading.Thread(target=self._run, name="nimbus-proto-writer", daemon=True)
        self._t.start()

    def send(self, obj: dict) -> None:
        self.history.append(obj)
        if self.sync:
            self.sent.append(obj)
            return
        with self._cv:
            if "level" in obj and len(obj) == 1:
                self._level = obj
            else:
                if len(self._q) == self._q.maxlen:
                    self.dropped += 1
                self._q.append(obj)
            self._cv.notify()

    def _write(self, obj: dict) -> None:
        if self.out is None or self.broken:
            return
        try:
            self.out.write(json.dumps(obj, ensure_ascii=False) + "\n")
            self.out.flush()
        except (BrokenPipeError, ValueError, OSError):
            self.broken = True
            cb = self.on_broken
            if cb is not None:
                _safe(cb)
        except Exception:
            self.errors += 1

    def _run(self) -> None:
        while True:
            try:
                with self._cv:
                    while not self._q and self._level is None and not self._stop:
                        self._cv.wait(0.5)
                    if self._stop and not self._q:
                        return
                    items = list(self._q)
                    self._q.clear()
                    lvl, self._level = self._level, None
                for it in items:
                    self._write(it)
                if lvl is not None:
                    self._write(lvl)
            except Exception:
                self.errors += 1
                time.sleep(0.05)

    def stop(self, timeout: float = 0.5) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        t = self._t
        if t is not None:
            t.join(timeout)


class _SyncCapture:
    """Capture stand-in for sync mode (frames come from an injected Source)."""

    name = "capture"

    def __init__(self, source: Any = None):
        self.source = source
        self._it: Optional[Iterator[Frame]] = None
        self.running = False
        self.exhausted = False

    def start(self, ctx: Ctx) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False
        if self.source is not None:
            _safe(self.source.close)

    def reset(self) -> None:
        pass

    def restart(self, level: int = 1) -> None:
        pass

    def health(self) -> Health:
        return Health(self.running, "running" if self.running else "stopped", 0.0, {})

    def frames(self, from_seq: Optional[int] = None) -> Iterator[Frame]:
        if self.source is None:
            return iter(())
        if self._it is None:
            self._it = iter(self.source.frames())
        return self._it


class _Precomputed:
    """The one provider the addressee sees: the merged result the pipeline computed itself."""

    name = "pipeline"

    def __init__(self):
        self.fs = FeatureSet({})
        self._lk = threading.Lock()

    def compute(self, ev: Evidence) -> FeatureSet:
        return self.fs


class _FallbackAddressee:
    """Used only when no addressee stage is registered."""

    name = "addressee"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.pre: Optional[_Precomputed] = None

    def start(self, ctx): pass
    def stop(self): pass
    def reset(self): pass
    def health(self): return Health(True, "fallback", 0.0, {})

    def decide(self, ev: Evidence) -> Decision:
        text = ev.tr.text.strip() if ev.tr is not None else ""
        f = dict(ev.feats)
        fs = self.pre.fs if self.pre is not None else FeatureSet({})
        f.update(fs.values)
        if ev.utt.source == "ptt" and text:
            return make_decision(ev.utt.id, Verdict.ACT, p=1.0, text=text, route="ptt",
                                 reasons=[Reason("ptt", "fallback")], feats=f, t=ev.utt.t1)
        if not text:
            return make_decision(ev.utt.id, Verdict.IGNORE, text=text,
                                 reasons=[Reason("empty", "fallback")], feats=f, t=ev.utt.t1)
        if fs.hard is not None:
            return make_decision(ev.utt.id, fs.hard[0], p=0.0, text=text,
                                 reasons=list(fs.reasons), feats=f, t=ev.utt.t1)
        if f.get("wake.text", 0.0) >= 0.5 or f.get("wake.hit", 0.0) >= 0.5:
            return make_decision(ev.utt.id, Verdict.ACT, p=0.9, text=text, route="wake",
                                 reasons=[Reason("wake_text", "fallback")], feats=f, t=ev.utt.t1)
        return make_decision(ev.utt.id, Verdict.IGNORE, p=0.1, text=text,
                             reasons=[Reason("low_conf", "fallback")], feats=f, t=ev.utt.t1)

    def explain(self, d: Decision) -> str:
        return f"{d.verdict.value}: {', '.join(d.codes()) or 'no signal'}"


# --------------------------------------------------------------------------
# The pipeline
# --------------------------------------------------------------------------
class Pipeline:
    def __init__(self, ctx: Ctx, stages: dict, *, source: Any = None, asr: Any = None,
                 ids: Optional[IdGen] = None, auto: bool = True, out=None,
                 notes: Optional[_Notes] = None, ring: Optional[RingSink] = None,
                 start_order: Optional[list] = None):
        self.ctx, self.cfg, self.clock, self.bus = ctx, ctx.cfg, ctx.clock, ctx.bus
        self.sync = bool(ctx.cfg.test.sync)
        self.stages = {k: v for k, v in stages.items() if v is not None}
        self.notes = notes or _Notes()
        self.ids = ids or IdGen()
        self.ring = ring
        s = self.stages
        self.aec, self.selfvoice, self.vad = s.get("aec"), s.get("selfvoice"), s.get("vad")
        self.endpoint, self.wake, self.barge = s.get("endpoint"), s.get("wakeword"), s.get("barge")
        self.followup, self.context = s.get("followup"), s.get("context")
        self.intentgate, self.speaker = s.get("intentgate"), s.get("speaker")
        self.supervisor, self.adapt = s.get("supervisor"), s.get("adapt")
        self.capture = s.get("capture") or _SyncCapture(source)
        self.addressee = s.get("addressee") or _FallbackAddressee(self.cfg)
        self.counters: collections.Counter = collections.Counter()
        self.last_errors: dict[str, str] = {}
        self.history: collections.deque = collections.deque(maxlen=2000)
        self.auto = bool(auto)
        self.exit_code: Optional[int] = None
        self._exit_evt = threading.Event()
        self._stop = threading.Event()
        self._started = False
        self._stopped = False
        self._lk = threading.RLock()
        self._started_order: list[tuple[str, Any]] = []

        # core state machines
        self.pm = PhaseMachine(self.clock, self.cfg, self.bus)
        self.jobs = JobTracker(self.clock, self.cfg, self.bus)
        if self.endpoint is not None and hasattr(self.endpoint, "attach_phase"):
            _safe(self.endpoint.attach_phase, self.pm)
        if self.followup is not None and hasattr(self.followup, "set_phase_machine"):
            _safe(self.followup.set_phase_machine, self.pm)
        if hasattr(self.addressee, "_phase_fn"):
            self.addressee._phase_fn = lambda: self.pm.phase.value

        # one-decision-per-utterance arbiter in front of every sink
        if isinstance(ctx.log, _OnceSink):
            self.once = ctx.log
        else:
            self.once = _OnceSink(ctx.log, ring)
            ctx.log = self.once
        self.once.on_first = self._external_decided

        # protocol: the real stage when present, else the built-in writer
        self.protocol = s.get("protocol")
        self.emitter = getattr(self.protocol, "emitter", None)
        self.dispatcher = getattr(self.protocol, "dispatcher", None)
        self.proto = _LineProtocol(out if out is not None else sys.__stdout__, sync=self.sync)
        self.proto.on_broken = lambda: self.request_exit(0, "stdout closed")
        self.ptt_mod = s.get("ptt")

        # providers
        self._pre = _Precomputed()
        if isinstance(self.addressee, _FallbackAddressee):
            self.addressee.pre = self._pre
        elif hasattr(self.addressee, "set_providers"):
            _safe(self.addressee.set_providers, [self._pre])
        self.providers: list[tuple[str, Any]] = [(n, s[n]) for n in PROVIDER_ORDER
                                                 if n in s and n != "intentgate"
                                                 and callable(getattr(s[n], "compute", None))]
        self._budgets: dict[str, _Budget] = {n: _Budget(n, self.clock, self.sync)
                                              for n, _ in self.providers}
        self._budgets["intentgate"] = _Budget("intentgate", self.clock, self.sync)
        self._budgets["asr_submit"] = _Budget("asr_submit", self.clock, self.sync)
        for n in ("wd_wake", "wd_followup", "wd_endpoint", "wd_asr"):
            self._budgets[n] = _Budget(n, self.clock, self.sync)

        # ASR
        self.asr = _AsrAdapter(asr, self.clock, self.sync, self._on_asr_result,
                               hang_s=max(2 * self.cfg.timeouts.decode_min_s, 8.0))

        # per-utterance bookkeeping
        self._pending: dict[int, Utterance] = {}
        self._jstate: dict[int, JobState] = {}
        self._dq: queue.Queue = queue.Queue()
        self._bare_n = 0
        self._submitted: list[int] = []
        self._ptt_refused = False
        self._ptt_cut = False
        self._dup_ids: set = set()

        # frame chain
        self._guards = {n: _Guard(self, n, s[n]) for n in ("aec", "selfvoice", "vad", "wakeword",
                                                          "barge", "endpoint") if n in s}
        self._frame_gen = 0
        self._dec_gen = 0
        self._threads: dict[str, threading.Thread] = {}
        self._watchdog: Optional[TickThread] = None
        self._want_supervisor = False
        self.frames_seen = 0
        self._speaking = False
        self._vad_state = None

        # PTT / mute
        self._ptt_on = False
        self._ptt_buf = bytearray()
        self._ptt_t0 = 0.0
        self._ptt_t1 = 0.0
        self._ptt_pre: collections.deque = collections.deque(maxlen=15)
        self._ptt_pre_ms = 0
        self._mute_until: Optional[float] = None
        self._suspended_by_us = False

        # listening state shown on the bar, "listen to me only", voice enrollment
        self._lstate_last: Optional[tuple] = None
        self._lstate_t = 0.0
        self._tts_on = False
        self._task_on = False
        self._enroll: Optional[dict] = None
        self._mute_wall: Optional[float] = None
        self._state_loaded = False

        # boot / ladder
        self.ready = False
        self.degraded: list[str] = []
        self._ladder: dict[str, list] = {}
        self._boot_thread: Optional[threading.Thread] = None
        self._unsubs: list[Callable[[], None]] = []
        self._hang_file = None
        self._level_t = 0.0

        for u in self._wire_bus():
            self._unsubs.append(u)
        if self.wake is not None and hasattr(self.wake, "on_bare"):
            _safe(self.wake.on_bare, lambda a: self._dq.put(("bare", a)))
        if self.barge is not None and hasattr(self.barge, "on_decision"):
            self.barge.on_decision.append(lambda d: self._dq.put(("barge", d)))

    # ------------------------------------------------------------------
    # logging / counting
    # ------------------------------------------------------------------
    @property
    def phase(self) -> Phase:
        """Current front-end phase (the PhaseMachine itself is ``pm``)."""
        return self.pm.phase

    def _count(self, key: str, n: int = 1) -> None:
        self.counters[key] += n

    def _log_exc(self, where: str) -> None:
        tb = traceback.format_exc()
        self.last_errors[where] = tb.strip().splitlines()[-1][:200]
        n = self.counters[f"exc.{where}"] = self.counters[f"exc.{where}"] + 1
        if n <= 3 or n % 100 == 0:
            try:
                sys.stderr.write(f"[nimbus-listening] {where} (#{n})\n{tb}\n")
                sys.stderr.flush()
            except Exception:
                pass

    def say(self, obj: Optional[dict] = None, **kw) -> None:
        """Send one JSON line to the shell. Never blocks."""
        o = dict(obj) if obj else {}
        o.update(kw)
        self.history.append(o)
        if self.emitter is not None:
            try:
                self.emitter.say(o)
                return
            except Exception:
                self._count("emitter_error")
        self.proto.send(o)

    @property
    def sent(self) -> list:
        return list(self.history)

    def _flush_out(self) -> None:
        """Sync mode: write what the real emitter queued."""
        if self.sync and self.emitter is not None and hasattr(self.emitter, "pump"):
            _safe(self.emitter.pump)

    # ------------------------------------------------------------------
    # bus wiring
    # ------------------------------------------------------------------
    def _wire_bus(self) -> list:
        b = self.bus
        subs = [
            b.subscribe("level", self._on_level),
            b.subscribe("status", self._on_status),
            b.subscribe("phase.changed", self._on_phase),
            b.subscribe("mode.changed", self._on_mode),
            b.subscribe("fault", self._on_fault),
            b.subscribe("mute", self._on_mute),
            b.subscribe("tts.start", self._on_tts_start),
            b.subscribe("tts.end", self._on_tts_end),
            b.subscribe("task.state", self._on_task_state),
            b.subscribe("listen.only", self._on_listen_only),
            b.subscribe("enroll", self._on_enroll),
            b.subscribe("why", self._on_why),
        ]
        return subs

    def _engaged(self) -> bool:
        """Session mode: the orb reacts to speech only inside a session or once "Nimbus" is heard in the live words
        (a video or a room talking must not make it pulse, 2026-12-21). Without session mode: always."""
        if not getattr(self.cfg.addressee, "session", False) or self._ptt_on:
            return True
        if getattr(self, "_wake_live", False):
            return True
        try:   # a video on speakers: no follow-up window, so the orb does not react to the video's speech
            tr = getattr(self.stages.get("context"), "tracker", None)
            if tr is not None and _sibling("core").Mode.MEDIA == tr.mode and not _sibling("context").mic_is_headset():
                return False
        except Exception:  # noqa: BLE001
            pass
        return self.clock.now() < getattr(self.addressee, "_session_until", 0.0)

    def _on_level(self, p: dict) -> None:
        if (self._speaking and self._engaged()) or self._ptt_on:
            self.say(level=round(float(p.get("level", 0.0)), 3))

    def _on_status(self, p: dict) -> None:
        txt = p.get("text")
        if txt:
            self.say(status=txt, component=p.get("component", ""), ok=bool(p.get("ok", True)))

    def _on_phase(self, p: dict) -> None:
        new, old = p.get("new"), p.get("old")
        sp = new == Phase.SPEECH.value
        if sp != self._speaking:
            self._speaking = sp
            if sp:
                if self._engaged():
                    self.say(speaking=True)
                # (no ducking on any speech in a session: the video's own speech pumped the volume, live 2026-12-21;
                # only "Sonic" in the live words turns the sound down)
            else:
                self._wake_live = False
                self.say(speaking=False, level=0)
                if getattr(self, "_ducked", None):
                    self._duck(False)               # the sentence ended: the sound comes back as Nimbus starts on it
        self._update_lstate()

    def _on_mode(self, p: dict) -> None:
        m = p.get("mode")
        if self.vad is not None and m is not None and hasattr(self.vad, "set_mode"):
            _safe(self.vad.set_mode, m)
        self._update_lstate()

    def _on_mute(self, p: dict) -> None:
        """mute{secs}: secs>0 suspends for that long, secs==0 until unmute; {unmute:true}
        resumes. (privacy is context's business.)"""
        if p.get("unmute") or p.get("off"):
            self._unmute()
            self._save_state()
            self._update_lstate()
            return
        if "secs" not in p:
            return
        try:
            secs = float(p["secs"])
        except (TypeError, ValueError):
            return
        span = min(secs, MAX_MUTE_S) if secs > 0 else MAX_MUTE_S
        self._mute_until = self.clock.now() + span
        self._mute_wall = self.clock.wall() + span
        self._save_state()
        if self.pm.phase is not Phase.SUSPENDED:
            if self._ptt_active():
                self.ptt_stop(False, "mute")
            if self.endpoint is not None:
                _safe(self.endpoint.reset)
            self.pm.fire(Event.suspend, "mute")
            self._suspended_by_us = self.pm.phase is Phase.SUSPENDED
        self._update_lstate()

    def _on_fault(self, p: dict) -> None:
        if p.get("source") == "pipeline":
            return
        comp = str(p.get("stage") or p.get("component") or "unknown")
        self._count(f"fault.{comp}")

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def start(self) -> "Pipeline":
        if self._started:
            return self
        self._started = True
        if not self.sync:
            _safe(Pipeline.undo_leftover_duck)
        self._start_stage("protocol", self.protocol)
        self.say(status="loading")
        if not self.sync:
            self.bus.start()
            self.proto.start()
        # stages start in pipeline order; each start is isolated
        for name in STAGE_NAMES:
            st = self.capture if name == "capture" else self.stages.get(name)
            if st is None or name in ("protocol", "ptt"):   # ptt.start()/stop() mean "start/stop recording"
                continue
            self._start_stage(name, st)
        self._attach_ptt()
        self._attach_misc()
        self._make_supervisor()
        self.ctx.beats.register("frames", 5.0, restart=lambda lvl: self._restart_frames(lvl))
        self.ctx.beats.register("decision", 5.0, restart=lambda lvl: self._restart_decision(lvl))
        if not self.sync:
            self._spawn_frame_thread()
            self._spawn_decision_thread()
            self._watchdog = TickThread(self._watchdog_tick, 0.25, "nimbus-watchdog")
            self._watchdog.start()
            if getattr(self.cfg.addressee, "session", False):   # live words on the orb while the owner talks to Nimbus
                self._lp = {"busy": False, "last": ""}
                self._live_partials = TickThread(self._live_partial_tick, 0.3, "nimbus-live-partial")
                self._live_partials.start()
            if self.supervisor is not None:
                _safe(self.supervisor.start)
            self._boot_thread = threading.Thread(target=self._boot, name="nimbus-boot", daemon=True)
            self._boot_thread.start()
        else:
            self._boot()
        return self

    @staticmethod
    def undo_leftover_duck() -> None:
        """A listener stopped while the other sound was turned down (live 2026-12-21: Chrome stuck at 10%, "my speakers
        stopped working"): put those streams back at start."""
        import subprocess  # noqa: PLC0415
        try:
            with open(_DUCK_FILE, encoding="utf-8") as fh:
                saved = json.load(fh)
            os.remove(_DUCK_FILE)
        except (OSError, ValueError):
            return
        for sid, v in (saved or {}).items():
            if str(sid).isdigit():
                subprocess.run(["pactl", "set-sink-input-volume", str(sid), f"{int(v)}%"], timeout=1, capture_output=True)

    def _duck(self, on: bool) -> None:
        """Off the audio/decision threads: pactl calls must never hold up listening."""
        if on:
            self._ducked = getattr(self, "_ducked", None) or {"pending": 0}     # marks it at once (no double duck)
            self._duck_until = self.clock.now() + 8.0
        threading.Thread(target=self._duck_now, args=(on,), name="nimbus-duck", daemon=True).start()

    def _duck_now(self, on: bool) -> None:
        """Other apps' sound to 10% while the owner talks to Nimbus (after "Sonic", or speaking in a session), only when
        the sound comes out of speakers; it comes back as soon as the sentence ends (owner 2026-12-21), 8 s at most."""
        import subprocess  # noqa: PLC0415
        try:
            if on and (not self._on_speakers() or _sibling("context").mic_is_headset()):
                return                              # headphones or a headset mic: it does not hear the video, nothing to turn down
            if on:
                out = subprocess.run(["pactl", "list", "sink-inputs"], capture_output=True, text=True, timeout=1).stdout
                saved = {}
                for block in out.split("Sink Input #")[1:]:
                    sid = block.split("\n", 1)[0].strip()
                    name = (re.search(r'application\.name = "([^"]*)"', block) or [None, ""])[1].lower()
                    vol = re.search(r"Volume: [^\n]*?(\d+)%", block)
                    if not sid.isdigit() or not vol or any(k in name for k in ("nimbus", "python", "speech", "parec", "pw-")):
                        continue
                    saved[sid] = int(vol.group(1))
                    subprocess.run(["pactl", "set-sink-input-volume", sid, f"{max(3, saved[sid] // 10)}%"], timeout=1)   # 10%
                if self._ducked is None:            # the sentence already ended while we were turning it down
                    for sid, v in saved.items():
                        subprocess.run(["pactl", "set-sink-input-volume", sid, f"{v}%"], timeout=1)
                    return
                self._ducked = saved or {"none": 0}
                if saved:                           # written down: a listener stopped mid-duck restores it at start
                    try:
                        with open(_DUCK_FILE, "w", encoding="utf-8") as fh:
                            json.dump(saved, fh)
                    except OSError:
                        pass
                    self._legacy_log(f"ducked {len(saved)} stream(s) while he speaks")
            else:
                saved, self._ducked = getattr(self, "_ducked", None) or {}, None
                for sid, v in saved.items():
                    if sid.isdigit():
                        subprocess.run(["pactl", "set-sink-input-volume", sid, f"{v}%"], timeout=1)
                try:
                    os.remove(_DUCK_FILE)
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 - ducking is a nicety
            self._count("duck_error")

    def _on_speakers(self) -> bool:
        """Is the sound going to speakers (not a headset)? Cached for 5 s."""
        import subprocess  # noqa: PLC0415
        now = self.clock.now()
        c = getattr(self, "_spk_cache", None)
        if c and now - c[0] < 5.0:
            return c[1]
        try:
            sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=1).stdout.strip()
            info = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=1).stdout
            block = next((b for b in info.split("Sink #") if f"Name: {sink}\n" in b), "")
            ff = (re.search(r'device\.form_factor = "([^"]*)"', block) or [None, ""])[1].lower()
            icon = (re.search(r'device\.icon_name = "([^"]*)"', block) or [None, ""])[1].lower()
            if ff in ("speaker", "tv", "computer", "hifi", "car") or "speaker" in icon:
                hs = False                  # the device says it is a speaker (a Bluetooth soundbar, HDMI TV)
            elif ff in ("headset", "headphone", "hands-free", "handset", "earbud") or any(k in icon for k in ("headset", "headphone")):
                hs = True
            else:
                hs = _sibling("context").HEADSET_RE.search(sink) is not None
        except Exception:  # noqa: BLE001
            hs = False
        self._spk_cache = (now, not hs)
        return not hs

    def _live_partial_tick(self) -> None:
        """While speech is going on, show what has been heard so far (the owner: "instant feedback in text what its
        hearing"). Only inside a session, or once the wake word is heard: a room or a video never shows up."""
        ep, asr = self.stages.get("endpoint"), self.stages.get("asr_pool")
        lp = getattr(self, "_lp", None)
        if getattr(self, "_ducked", None) and self.clock.now() > getattr(self, "_duck_until", 0.0):
            self._duck(False)                       # never left turned down (it comes back when the sentence ends)
        if ep is None or asr is None or lp is None or lp["busy"]:
            return
        if getattr(ep, "_state", 0) != 2:          # not inside speech
            lp["last"] = ""
            return
        pcm = b"".join(f.pcm for f in list(getattr(ep, "_act", []) or []))
        if len(pcm) < int(BYTES_PER_SECOND * 0.3):   # 0.3 s of speech: "Sonic" is in it, so the orb wakes early
            return
        lp["busy"] = True
        try:
            from .core import Utterance as _Utt   # noqa: PLC0415
            # only the last few seconds: decoding 12 s every 0.3 s over a talking video swamped the decoder and short
            # commands ("more") were lost behind it (live 2026-12-21: queue_drop)
            until0 = getattr(self.addressee, "_session_until", 0.0)
            win = 6 if self.clock.now() < until0 else 3
            t = asr.submit(_Utt(-1, 0.0, 0.0, pcm[-win * BYTES_PER_SECOND:], 0, "auto", {"live_partial": True}, {}),
                           mode="partial", deadline_s=0.4)
            text = str(getattr(t.result(timeout=0.45), "text", "") or "").strip()
            until = getattr(self.addressee, "_session_until", 0.0)
            in_session = self.clock.now() < until
            if text and text != lp["last"] and (in_session or re.search(r"\bsonic\b", text, re.I)):
                lp["last"] = text
                if not in_session and not getattr(self, "_wake_live", False):
                    self._wake_live = True          # "Nimbus" heard mid-sentence: the orb wakes up now
                    self.say(speaking=True)
                    self._update_lstate()
                if re.search(r"\bsonic\b", text, re.I) and not getattr(self, "_ducked", None):
                    # the wake word over a talking video: turn the other sound down, and drop what came before it
                    self._duck(True)
                    try:
                        ep.trim_to_recent(1.6)
                    except Exception:  # noqa: BLE001
                        self._count("wake_trim_error")
                self.say(partial=text)
        except Exception:  # noqa: BLE001 - live words are a nicety; the final transcript is what counts
            self._count("live_partial_error")
        finally:
            lp["busy"] = False

    def _start_stage(self, name: str, st: Any) -> None:
        if st is None:
            return
        fn = getattr(st, "start", None)
        try:
            if callable(fn):
                try:
                    fn(self.ctx)
                except TypeError:
                    fn()
            self._started_order.append((name, st))
        except Exception as e:
            self.notes.errors[name] = f"start: {type(e).__name__}: {e}"
            self._log_exc(f"start.{name}")

    def _attach_ptt(self) -> None:
        p = self.ptt_mod
        if p is None or not hasattr(p, "attach"):
            self.ptt_mod = None
            return
        try:
            if self.sync and hasattr(p, "autothread"):
                p.autothread = False
            p.attach(capture=self.capture, asr_pool=self.asr.obj,
                     emitter=lambda d: self.say(d), phase=self.pm,
                     eventlog=self.stages.get("eventlog"))
        except Exception:
            self._log_exc("attach_ptt")
            self.ptt_mod = None

    def _attach_misc(self) -> None:
        if self.adapt is not None and hasattr(self.adapt, "phase_fn"):
            self.adapt.phase_fn = lambda: self.pm.phase.value
        if self.barge is not None and self.asr.available:
            self.barge.asr = self.asr          # exposes decode_barge(pcm, timeout_s)
        if self.barge is not None and self.speaker is not None and getattr(self.barge, "spk_fn", None) is None \
                and hasattr(self.speaker, "similarity"):
            self.barge.spk_fn = self.speaker.similarity   # an enrolled owner may cut Nimbus off with any barge word

    def _make_supervisor(self) -> None:
        if self.supervisor is None and not self._want_supervisor:
            return
        try:
            if self.supervisor is None:
                Supervisor = _sibling("supervisor").Supervisor
                comps = {"capture": self.capture, "aec": self.aec, "selfvoice": self.selfvoice,
                         "vad": self.vad, "endpoint": self.endpoint, "followup": self.followup,
                         "asr_pool": self.asr.obj if self.asr.mode == "pool" else None,
                         "decision": _Shim("decision", restart=self._restart_decision),
                         "frames": _Shim("frames", restart=self._restart_frames),
                         "ptt": _Shim("ptt", stop=lambda *a, **k: self.ptt_stop(True, "supervisor")),
                         "pipeline": self}
                self.supervisor = Supervisor(
                    self.ctx, self.pm, self.jobs, self.ctx.beats,
                    {k: v for k, v in comps.items() if v is not None},
                    exit_fn=lambda code: self.request_exit(code, "supervisor"),
                    status_fn=lambda text, ok: self.say(status=text, ok=bool(ok)),
                    submit_fn=self.submit_utterance, mode_fn=lambda: self._mode().value)
            elif hasattr(self.supervisor, "attach"):
                self.supervisor.attach(self)
            self._started_order.append(("supervisor", self.supervisor))
        except Exception as e:
            self.notes.errors["supervisor"] = f"{type(e).__name__}: {e}"
            self._log_exc("supervisor")
            self.supervisor = None

    # -- boot ------------------------------------------------------------
    def _capture_running(self) -> bool:
        try:
            h = self.capture.health()
            return h.state == "running" or (h.ok and h.state not in ("starting", "stopped"))
        except Exception:
            return False

    def _boot(self) -> None:
        """loading -> (ASR warm, capture running) -> ready. The model load is the long pole,
        so it starts first; the mic is then awaited for whatever is left of the boot
        budget. Either one failing to come up yields ready WITH a status, never silence."""
        try:
            limit = max(1.0, self.cfg.timeouts.boot_s - 5.0)
            t0 = self.clock.now()
            asr_ok = self.asr.warm(0.0 if self.sync else limit)
            asr_done_at = self.clock.now() - t0
            last_status = -1e9
            while not self._stop.is_set():
                if self._capture_running() or self.sync:
                    break
                elapsed = self.clock.now() - t0
                if elapsed >= limit:
                    break
                # The speech model is warm now: a microphone that has not produced a frame MIC_WAIT_S after the start is a
                # problem to report ("ready" with a status, retried in the background), not a reason to leave the setup
                # screen on "Loading the speech model" for the rest of the 2 minute boot budget.
                if asr_ok is True and elapsed >= max(MIC_WAIT_S, asr_done_at + 3.0):  # the mic has been opening since the start
                    break
                if elapsed - last_status >= 5.0:
                    last_status = elapsed
                    self.say(status="loading: waiting for the microphone")
                self._stop.wait(0.1)
            notes = []
            if not self._capture_running():
                self.degraded.append("capture")
                notes.append("mic unavailable, retrying")
            if asr_ok is not True:
                self.degraded.append("asr")
                notes.append("speech model degraded" +
                             (f" ({self.asr.warm_error})" if self.asr.warm_error else ""))
            if notes:
                self.say(status="; ".join(notes))
            self.say(ready=True)
            self.ready = True
            self.pm.fire(Event.boot_ok, "ready")
            self._load_state()
            self._update_lstate(force=True)
            if self.pm.phase is Phase.RECOVER:
                self.pm.fire(Event.recovered, "boot")
        except Exception:
            self._log_exc("boot")
            if not self.ready:
                self.say(ready=True)
                self.ready = True
                self.pm.force_idle("boot_error")

    # -- stop ------------------------------------------------------------
    def stop(self, budget_s: float = SHUTDOWN_BUDGET_S) -> float:
        """Stop everything in reverse start order inside budget_s. Returns elapsed seconds.
        Pending utterances get an IGNORE decision first (exactly one each)."""
        t0 = time.monotonic()
        deadline = t0 + max(0.2, budget_s)
        if self._stopped:
            return 0.0
        self._stopped = True
        self._stop.set()
        if self._watchdog is not None:
            self._watchdog.stop()
        if self.ptt_mod is not None and self.pm.phase is Phase.PTT:
            _safe(self.ptt_mod.cancel)
        self._flush_pending("shutdown")

        def left() -> float:
            return max(0.0, deadline - time.monotonic())

        steps: list[tuple[str, Callable]] = []
        for name, st in reversed(self._started_order):
            fn = getattr(st, "stop", None)
            if callable(fn):
                steps.append((name, fn))
        if all(n != "asr_pool" for n, _ in self._started_order):
            steps.append(("asr", self.asr.stop))
        steps.append(("bus", self.bus.stop))
        steps.append(("proto", lambda: self.proto.stop(0.3)))
        for u in self._unsubs:
            _safe(u)
        n = len(steps)
        for i, (name, fn) in enumerate(steps):
            share = left() / max(1, n - i)
            if share <= 0.0:
                self._count(f"stop_skipped.{name}")
                continue
            if not _bounded(fn, min(share * 1.5, left()), f"stop-{name}"):
                self._count(f"stop_timeout.{name}")
        for t in list(self._threads.values()):
            if t is not threading.current_thread():
                t.join(min(0.1, left()))
        return time.monotonic() - t0

    def request_exit(self, code: int = 0, why: str = "") -> None:
        if self.exit_code is None:
            self.exit_code = int(code)
        self.say(status=f"exiting: {why}" if why else "exiting")
        self._exit_evt.set()

    def wait_exit(self, timeout: Optional[float] = None) -> bool:
        return self._exit_evt.wait(timeout)

    # ------------------------------------------------------------------
    # threads
    # ------------------------------------------------------------------
    def _spawn_frame_thread(self) -> None:
        self._frame_gen += 1
        t = threading.Thread(target=self._frame_loop, args=(self._frame_gen,),
                             name="nimbus-frames", daemon=True)
        self._threads["frames"] = t
        t.start()

    def _spawn_decision_thread(self) -> None:
        self._dec_gen += 1
        t = threading.Thread(target=self._decision_loop, args=(self._dec_gen,),
                             name="nimbus-decision", daemon=True)
        self._threads["decision"] = t
        t.start()

    def _frame_loop(self, gen: int) -> None:
        while not self._stop.is_set() and gen == self._frame_gen:
            try:
                for f in self.capture.frames():
                    if self._stop.is_set() or gen != self._frame_gen:
                        return
                    self.step(f)
                self._stop.wait(0.05)
            except Exception:
                self._count("frame_thread_error")
                self._log_exc("frame_thread")
                self._stop.wait(0.05)
            except BaseException:               # never die silently, even on odd interrupts
                self._log_exc("frame_thread.fatal")
                self._stop.wait(0.05)

    def _decision_loop(self, gen: int) -> None:
        while not self._stop.is_set() and gen == self._dec_gen:
            try:
                try:
                    item = self._dq.get(timeout=0.05)
                except queue.Empty:
                    item = None
                if gen != self._dec_gen:
                    if item is not None:
                        self._dq.put(item)
                    return
                if item is not None:
                    self._handle_item(item)
                self._sweep()
                self.ctx.beats.beat("decision")
            except Exception:
                self._count("decision_thread_error")
                self._log_exc("decision_thread")
                self._stop.wait(0.02)
            except BaseException:
                self._log_exc("decision_thread.fatal")
                self._stop.wait(0.02)

    def _restart_frames(self, level: int) -> None:
        if level <= 0:
            for st in (self.aec, self.selfvoice, self.vad, self.endpoint, self.wake, self.barge):
                if st is not None:
                    _safe(st.reset)
            self.ctx.beats.beat("frames")
            return
        if level == 1 and not self.sync:
            self._spawn_frame_thread()
            self.ctx.beats.beat("frames")
        elif level >= 2:
            _safe(self.capture.restart, level)
            if not self.sync:
                self._spawn_frame_thread()
            self.ctx.beats.beat("frames")

    def _restart_decision(self, level: int) -> None:
        if not self.sync:
            self._spawn_decision_thread()
        self.ctx.beats.beat("decision")

    # ------------------------------------------------------------------
    # frame chain
    # ------------------------------------------------------------------
    _CHAIN = ("aec", "selfvoice", "vad", "endpoint", "wakeword", "barge")

    def _beat_chain(self) -> None:
        """Stages we deliberately do not feed (suspended, auto off, PTT) must not look dead."""
        b = self.ctx.beats
        for n in self._CHAIN:
            if n in self.stages:
                b.beat(n)

    def _ptt_active(self) -> bool:
        p = self.ptt_mod
        if p is not None:
            return bool(_safe(lambda: p.recording, default=False))
        return self._ptt_on

    def step(self, f: Frame) -> list[Utterance]:
        """One frame through aec -> selfvoice -> vad -> taps -> endpoint. Never raises."""
        out: list[Utterance] = []
        try:
            self.frames_seen += 1
            self.ctx.beats.beat("frames")
            if self.pm.phase is Phase.SUSPENDED:
                self._beat_chain()
                return out
            g = self._guards
            if "aec" in g:
                f = g["aec"].run(self.aec.process, f, f)
            if "selfvoice" in g:
                f = g["selfvoice"].run(self.selfvoice.process, f, f)
            ptt = self._ptt_active()
            if self.ptt_mod is not None:
                if ptt and self.sync:
                    _safe(self.ptt_mod.feed, f)
            elif self._ptt_on:
                self._ptt_buf.extend(f.pcm)
                self._ptt_t1 = f.t + _FRAME_S
                if len(self._ptt_buf) > int(self.cfg.timeouts.ptt_s * BYTES_PER_SECOND):
                    self.ptt_stop(True, "cap")
            else:
                self._ptt_pre.append(f.pcm)
            vs = None
            if "vad" in g:
                g["vad"].run(self.vad.process, f, f)
                vs = _safe(self.vad.state_for, f.seq) if hasattr(self.vad, "state_for") else None
            if "wakeword" in g:
                g["wakeword"].run(self.wake.process, f, f)
                if vs is not None and getattr(vs, "is_speech", False) and hasattr(self.wake, "note_speech"):
                    _safe(self.wake.note_speech, f.t)
            if "barge" in g:
                g["barge"].run(self.barge.process, f, f)
            if "endpoint" in g and self.auto and not ptt:
                res = g["endpoint"].run(lambda fr: self.endpoint.feed(fr, vs), f, [])
                out = list(res)
            else:
                self.ctx.beats.beat("endpoint")
        except Exception:
            self._count("step_error")
            self._log_exc("step")
        for u in out:
            self.submit_utterance(u)
        return out

    # ------------------------------------------------------------------
    # utterance flow
    # ------------------------------------------------------------------
    def submit_utterance(self, utt: Utterance) -> None:
        """Queue an utterance for decoding. Exactly one Decision will follow."""
        try:
            if self.selfvoice is not None and hasattr(self.selfvoice, "annotate"):
                _safe(self.selfvoice.annotate, utt)
            with self._lk:
                self._pending[utt.id] = utt
                self._submitted.append(utt.id)
                del self._submitted[:-5000]
            job = self.jobs.submit(utt)
            for did in job.dropped_ids:
                self._drop(did, "queue_drop", "queue full")
            if self.once.decided(job.id) or job.state is not JobState.QUEUED:
                return
            self._promote()
            dl = max(self.cfg.timeouts.decode_min_s, self.cfg.timeouts.decode_mult * utt.audio_s)
            if self.sync:
                self.asr.submit(utt, dl)
            else:
                try:
                    self._budgets["asr_submit"].call(lambda u: self.asr.submit(u, dl), utt, 0.5)
                except TimeoutError:
                    self._count("asr_submit_slow")      # the job expires into a decode_timeout
        except Exception:
            self._log_exc("submit_utterance")
            self._drop(utt.id, "decode_timeout", "submit failed")

    def _promote(self) -> None:
        """Mark the oldest QUEUED jobs DECODING while a decode slot is free, so only a job
        that is really being decoded gets the long decode deadline and the rest stay
        droppable (oldest first) with the short queue deadline."""
        slots = max(1, int(self.cfg.asr.workers))
        with self._lk:
            states = dict(self._jstate)
            order = list(self._pending)
        running = sum(1 for u in order if states.get(u) is JobState.DECODING)
        for uid in order:
            if running >= slots:
                break
            if states.get(uid, JobState.QUEUED) is JobState.QUEUED and uid in self._pending:
                self._adv(uid, JobState.DECODING)
                running += 1

    def _adv(self, uid: int, state: JobState) -> None:
        self._jstate[uid] = state
        _safe(self.jobs.advance, uid, state)

    def _drop(self, uid: int, code: str, detail: str) -> None:
        with self._lk:
            utt = self._pending.get(uid)
        if utt is None:
            return
        self.asr.cancel(uid)
        self._finalize(uid, self._fail_decision(utt, code, detail))

    def _on_asr_result(self, uid: int, tr: Transcript) -> None:
        """ASR callback (any thread): hand over to the decision side."""
        self._dq.put(("tr", uid, tr))

    def _handle_item(self, item: tuple) -> None:
        kind = item[0]
        if kind == "tr":
            self._handle_transcript(item[1], item[2])
        elif kind == "bare":
            self._handle_bare(item[1])
        elif kind == "barge":
            self._handle_barge(item[1])

    def _handle_transcript(self, uid: int, tr: Transcript) -> None:
        with self._lk:
            utt = self._pending.get(uid)
        if utt is None:
            self._count("late_result")
            return
        self._adv(uid, JobState.DECIDING)
        try:
            if self._enroll is not None and self._enroll_take(utt, tr):
                d = self._enrolling_decision(utt, tr)
            elif not tr.ok:
                code = (tr.err or "").split(":")[0]
                code = code if code in ("queue_drop", "stale", "decode_timeout") else "decode_timeout"
                d = self._fail_decision(utt, code, tr.err or "decode failed")
            else:
                d = self._decide(utt, tr)
        except Exception:
            self._log_exc("decide")
            d = self._fail_decision(utt, "low_conf", "decider error", tr)
            if utt.source == "ptt" and tr.text.strip():
                d = make_decision(uid, Verdict.ACT, p=1.0, text=tr.text.strip(), lang=tr.lang,
                                  route="ptt", reasons=[Reason("ptt", "pipeline")],
                                  t=self.clock.now())
        self._finalize(uid, d)

    def _fail_decision(self, utt: Utterance, code: str, detail: str = "",
                       tr: Optional[Transcript] = None) -> Decision:
        return make_decision(utt.id, Verdict.IGNORE, p=0.0, text=(tr.text if tr else ""),
                             lang=(tr.lang if tr else ""),
                             route="ptt" if utt.source == "ptt" else "none",
                             reasons=[Reason(code, "pipeline", 0.0, detail[:120])],
                             feats=dict(utt.feats), phase=self.pm.phase.value,
                             mode=self._mode().value,
                             latency_ms=int(max(0.0, self.clock.now() - utt.t1) * 1000),
                             t=self.clock.now())

    # -- the decision ------------------------------------------------------
    def _mode(self) -> Mode:
        c = self.context
        if c is not None and hasattr(c, "get_mode"):
            m = _safe(c.get_mode, default=Mode.ACTIVE)
            return m if isinstance(m, Mode) else Mode.ACTIVE
        return Mode.ACTIVE

    def _conv(self) -> ConvState:
        f = self.followup
        if f is not None and hasattr(f, "conv_state"):
            c = _safe(f.conv_state)
            if isinstance(c, ConvState):
                return c
        return ConvState()

    @staticmethod
    def _asr_feats(utt: Utterance, tr: Transcript) -> dict:
        f: dict[str, float] = {"asr.dur": float(tr.audio_s or utt.audio_s),
                               "asr.nwords": float(len(tr.text.split())),
                               "asr.lang_p": float(tr.lang_p)}
        segs = tr.segments
        if segs:
            f["asr.avg_logprob"] = sum(s.avg_logprob for s in segs) / len(segs)
            f["asr.no_speech"] = max(s.no_speech_prob for s in segs)
            f["asr.compress"] = max(s.compression_ratio for s in segs)
        dur = max(0.3, f["asr.dur"])
        f["asr.cps"] = len(tr.text.replace(" ", "")) / dur
        return f

    def _merge(self, ev: Evidence, fs: FeatureSet, acc_vals: dict, acc_reasons: list,
               hard: list) -> None:
        if not isinstance(fs, FeatureSet):
            return
        for k, v in (fs.values or {}).items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv == fv:
                acc_vals[k] = fv
                ev.feats[k] = fv                 # later providers see earlier results
        acc_reasons.extend(fs.reasons or ())
        if fs.hard is not None:
            hard[:] = [fs.hard]

    def _run_providers(self, ev: Evidence) -> FeatureSet:
        vals: dict[str, float] = {}
        reasons: list[Reason] = []
        hard: list = []
        for name, prov in self.providers:
            b = self._budgets[name]
            try:
                fs = b.call(prov.compute, ev, PROVIDER_BUDGETS.get(name, PROVIDER_BUDGET_S))
            except TimeoutError as e:
                self._count(f"provider_slow.{name}")
                if self.counters[f"provider_slow.{name}"] == 1:      # never lose evidence silently
                    try:
                        sys.stderr.write(f"[nimbus-listening] WARNING provider {name} skipped: {e}\n")
                        sys.stderr.flush()
                    except Exception:
                        pass
                continue
            except Exception:
                self._count(f"provider_error.{name}")
                self._log_exc(f"provider.{name}")
                continue
            self._merge(ev, fs, vals, reasons, hard)
        if self.intentgate is not None:
            try:                                  # cached answer only; also starts the prefetch
                fs = self._budgets["intentgate"].call(self.intentgate.compute, ev, PROVIDER_BUDGET_S)
                self._merge(ev, fs, vals, reasons, hard)
            except Exception:
                self._count("provider_slow.intentgate")
        return FeatureSet(vals, tuple(reasons), hard[0] if hard else None)

    def _decide(self, utt: Utterance, tr: Transcript) -> Decision:
        text = tr.text.strip()
        ev = Evidence(utt, tr, self._conv(), self._mode(), dict(utt.feats))
        for k, v in self._asr_feats(utt, tr).items():
            ev.feats.setdefault(k, v)
        if not text and utt.source != "ptt":
            return make_decision(utt.id, Verdict.IGNORE, text="", lang=tr.lang, route="none",
                                 reasons=[Reason("empty", "pipeline")], feats=ev.feats,
                                 phase=self.pm.phase.value, mode=ev.mode.value,
                                 latency_ms=int(max(0.0, self.clock.now() - utt.t1) * 1000),
                                 t=self.clock.now())
        fs = self._run_providers(ev)
        self.ctx.beats.beat("decision")
        self._pre.fs = fs
        # text path of barge-in: a stop word while TTS or a task runs beats everything
        if utt.source != "ptt":
            d = self._barge_text(ev)
            if d is not None:
                return d
        d = self.addressee.decide(ev)
        if d.verdict is Verdict.ASK and self.intentgate is not None and hasattr(self.intentgate, "resolve"):
            try:
                fs2 = self._budgets["intentgate"].call(
                    lambda e: self.intentgate.resolve(e, INTENT_BUDGET_S), ev, INTENT_BUDGET_S + 0.2)
                merged = FeatureSet(dict(fs.values), tuple(fs.reasons), fs.hard)
                v2: dict = {}
                r2: list = []
                h2: list = [fs.hard] if fs.hard else []
                self._merge(ev, fs2, v2, r2, h2)
                if v2 or r2:
                    merged.values.update(v2)
                    merged = FeatureSet(merged.values, tuple(merged.reasons) + tuple(r2),
                                        h2[0] if h2 else None)
                    self._pre.fs = merged
                    d = self.addressee.decide(ev)
            except Exception:
                self._count("intentgate_resolve_failed")
        return d

    def _barge_text(self, ev: Evidence) -> Optional[Decision]:
        try:
            _b = _sibling("barge")
        except Exception:
            return None
        try:
            d = _b.barge_check(ev, soft_thr=self.cfg.speaker.soft_thr, now=self.clock.now(),
                               phase=self.pm.phase.value)
        except Exception:
            return None
        if d is not None and self.barge is not None and hasattr(self.barge, "recently_fired") \
                and (_safe(self.barge.recently_fired, 2.0, default=False)
                     or (hasattr(self.barge, "fired_since")
                         and _safe(self.barge.fired_since, ev.utt.t0, default=False))):
            self._count("barge_dedup")
            self._dup_ids.add(ev.utt.id)      # logged as INTERRUPT, not re-sent to the shell
        return d

    # -- finalize ----------------------------------------------------------
    def _external_decided(self, uid: int) -> None:
        """Someone else (the supervisor) already wrote this utterance's Decision."""
        with self._lk:
            utt = self._pending.pop(uid, None)
            self._jstate.pop(uid, None)
        self.asr.cancel(uid)
        self._count("external_decision")
        if utt is not None and utt.source == "ptt":
            self.say(error="could not transcribe: timed out")
            self.say(final="")                 # exactly one final per PTT stop, always
        self._promote()

    def _finalize(self, uid: int, d: Decision) -> bool:
        """The one place a Decision is committed: claim the id, log, feed the conversation
        state, tell the shell. Returns False if the utterance was already decided."""
        if not self.once.claim(uid):
            self._count("dup_decision")
            return False
        with self._lk:
            utt = self._pending.pop(uid, None)
            self._jstate.pop(uid, None)
        dup = uid in self._dup_ids
        self._dup_ids.discard(uid)
        if utt is not None:
            _safe(self.jobs.advance, uid, JobState.DISPATCH)
        self._promote()
        try:
            self.once.write(d)
        except Exception:
            self._count("log_error")
        if self.followup is not None and hasattr(self.followup, "note_decision"):
            _safe(self.followup.note_decision, d)
        self._count(f"verdict.{d.verdict.value}")
        try:
            self._emit_protocol(utt, d, dup)
        except Exception:
            self._log_exc("emit_protocol")
        if utt is not None:
            _safe(self.jobs.advance, uid, JobState.DONE)
        try:
            self.bus.publish("decision", d.to_json())
        except Exception:
            pass
        self._flush_out()
        return True

    def _explain(self, d: Decision) -> str:
        ex = getattr(self.addressee, "explain", None)
        if callable(ex):
            r = _safe(ex, d)
            if isinstance(r, str):
                return r
        return f"{d.verdict.value}: {', '.join(d.codes()) or 'no signal'}"

    def _emit_protocol(self, utt: Optional[Utterance], d: Decision, dup: bool) -> None:
        src = utt.source if utt is not None else ("barge" if d.verdict is Verdict.INTERRUPT else "wake")
        if src == "ptt":
            codes = d.codes()
            if any(c in codes for c in ("decode_timeout", "stale", "queue_drop", "forced_idle")):
                self.say(error="could not transcribe: " + (d.reasons[0].detail or d.reasons[0].code))
            self.say(final=d.text if d.verdict is Verdict.ACT else "")
            return
        if dup:
            return
        if d.verdict is Verdict.IGNORE:
            self._emit_ignored(d)
        if self.dispatcher is not None:
            try:
                self.dispatcher.submit(d)
                return
            except Exception:                  # a broken dispatcher must not swallow a command
                self._count("dispatcher_error")
                self._log_exc("dispatcher")
        secs = round(utt.audio_s, 1) if utt is not None else 0.0
        if d.verdict in (Verdict.ACT, Verdict.INTERRUPT):
            self.say(heard=d.text, secs=secs, p=round(d.p, 3), verdict=d.verdict.value,
                     why=self._explain(d), pre=d.verdict is Verdict.ACT)
            self._legacy_log(f"heard {secs:.1f} s: {d.text!r}")
        elif d.verdict is Verdict.WAKE_ONLY:
            self.say(wake=True, text=d.text)
        elif d.verdict is Verdict.ASK:
            self.say(ask=True, text=d.text, p=round(d.p, 3))
            self._emit_ignored(d)             # ASK band: the bar shows "not sure that was for me"
        else:
            self._legacy_log(f"dropped: {d.text!r} ({','.join(d.codes())})")

    def _emit_ignored(self, d: Decision) -> None:
        """The bar's quiet "ignored: TV audio" peek. Droppable (the emitter sheds it first)."""
        if getattr(self.cfg.addressee, "session", False):   # session mode: what is not for Nimbus is not shown at all
            return
        try:
            pk = _sibling("peek").peek_payload(d, self._explain(d))
            if pk is not None:
                self.say(pk)
        except Exception:
            self._log_exc("peek")

    def _legacy_log(self, msg: str) -> None:
        if self.sync:
            return
        try:
            path = self.ctx.dirs.cache / "nimbus-voice.log"
            if path.exists() and path.stat().st_size > 2_000_000:
                os.replace(path, str(path) + ".1")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:
            pass

    def _handle_bare(self, armed: Any) -> None:
        self._bare_n += 1
        uid = BARE_WAKE_ID_BASE + self._bare_n
        d = make_decision(uid, Verdict.WAKE_ONLY, p=1.0, text="", route="wake",
                          reasons=[Reason("wake_hit", "wake", 1.0, "bare wake")],
                          phase=self.pm.phase.value, mode=self._mode().value,
                          t=self.clock.now())
        self._finalize(uid, d)

    def _handle_barge(self, d: Decision) -> None:
        self._finalize(d.utt_id, d)

    # -- sweeping: deadlines can never be missed ---------------------------
    def _sweep(self) -> None:
        # with a supervisor running it owns job expiry (it emits the Decision; _OnceSink
        # tells us); without one we do it here
        for job in ([] if self.supervisor is not None else _safe(self.jobs.expired, default=[])):
            prior = self._jstate.get(job.id, JobState.QUEUED)
            code = ("stale" if prior is JobState.QUEUED else
                    "decode_timeout" if prior is JobState.DECODING else "forced_idle")
            self._count(f"job_expired.{code}")
            self._drop(job.id, code, f"deadline in {prior.value}")
        # a pending utterance the tracker no longer knows (e.g. dropped by us) must not leak
        if len(self._pending) > 64:
            for uid in list(self._pending)[:-32]:
                self._drop(uid, "stale", "pending overflow")

    def _flush_pending(self, why: str) -> None:
        if self.endpoint is not None:
            for u in _safe(self.endpoint.flush, "shutdown", default=[]) or []:
                with self._lk:
                    self._pending[u.id] = u
        for uid in list(self._pending):
            self._drop(uid, "forced_idle", why)

    def run_canary(self, pcm: bytes, dry_run: bool = True, timeout_s: float = 8.0) -> dict:
        """Supervisor idle canary: push a synthetic clip through the real ASR and report
        whether it answered. Dry run: nothing is logged, nothing reaches the shell."""
        utt = Utterance(self.ids.next(), 0.0, len(pcm) / BYTES_PER_SECOND, pcm, 0, "wake",
                        {"canary": True}, {})
        box: dict = {}
        ev = threading.Event()

        def done(uid: int, tr: Transcript) -> None:
            box["tr"] = tr
            ev.set()
        self.asr.submit(utt, timeout_s, on_result=done)
        if self.sync:
            self.asr.tick()
        if not ev.wait(0 if self.sync else timeout_s):
            return {"ok": False, "err": "timeout"}
        tr = box["tr"]
        return {"ok": bool(tr.ok), "text": tr.text, "err": tr.err}

    def drain(self, max_rounds: int = 50) -> int:
        """Run queued decision work inline (sync mode and tests)."""
        n = 0
        for _ in range(max_rounds):
            try:
                item = self._dq.get_nowait()
            except queue.Empty:
                break
            n += 1
            try:
                self._handle_item(item)
            except Exception:
                self._log_exc("drain")
        self._sweep()
        self.ctx.beats.beat("decision")
        self._flush_out()
        return n

    # ------------------------------------------------------------------
    # watchdog
    # ------------------------------------------------------------------
    def _watchdog_tick(self) -> None:
        self.ctx.beats.beat("watchdog")
        if self._hang_file is not None:
            try:                      # only fires if THIS thread stops running for 60 s
                faulthandler.cancel_dump_traceback_later()
                faulthandler.dump_traceback_later(60, repeat=True, file=self._hang_file)
            except Exception:
                pass
        now = self.clock.now()
        sup = self.supervisor
        if self._mute_until is not None and now >= self._mute_until:
            self._unmute()
            self._save_state()
            self.say(status="mute ended")
        self._enroll_tick()
        self._update_lstate(force=True)
        if sup is None:
            for (ph, ev) in _safe(self.pm.check_deadlines, default=[]):
                self._count(f"deadline.{ph.value}")
                if ph is Phase.SPEECH and self.endpoint is not None:
                    for u in _safe(self.endpoint.flush, "cap", default=[]) or []:
                        self.submit_utterance(u)
                elif ph is Phase.PTT:
                    self.ptt_stop(True, "timeout")
                elif ph is Phase.RECOVER:
                    self._escalate("recover", "recover timeout")
                elif ph is Phase.BOOT:
                    self.pm.fire(Event.recovered, "boot_degraded")
        elif self.sync:
            _safe(sup.tick)
        if self.ptt_mod is None and self._ptt_on and self.pm.phase is not Phase.PTT:
            self.ptt_stop(True, "phase")
        if self.ptt_mod is not None and self.sync:
            _safe(self.ptt_mod.tick)
        # a component that hangs inside its tick must not freeze the watchdog (mute expiry,
        # deadlines, forced idle): each call runs on a helper with a hard budget
        if self.endpoint is not None and hasattr(self.endpoint, "tick"):
            for u in self._wd_call("wd_endpoint", self.endpoint.tick, []) or []:
                self.submit_utterance(u)
        if self.wake is not None and hasattr(self.wake, "poll"):
            self._wd_call("wd_wake", self.wake.poll, None)
        if self.followup is not None and hasattr(self.followup, "tick"):
            self._wd_call("wd_followup", self.followup.tick, None)
        self._wd_call("wd_asr", self.asr.tick, None)
        self._sweep()
        if sup is None:
            snap = self.pm.snapshot()
            lim = {"speech": self.cfg.timeouts.speech_s, "ptt": self.cfg.timeouts.ptt_s,
                   "followup": self.cfg.timeouts.followup_s * 2 + 4.0}.get(snap["phase"])
            if lim is not None and now - snap["since"] > lim + 3.0:
                self._count("forced_idle")
                if self.endpoint is not None and snap["phase"] == "speech":
                    for u in _safe(self.endpoint.flush, "watchdog", default=[]) or []:
                        self.submit_utterance(u)
                if self._ptt_on:
                    self.ptt_stop(True, "watchdog")
                self.pm.force_idle("forced_idle")
            stale = _safe(self.ctx.beats.stale, default=[])
            if stale:
                for name in stale:
                    self._escalate(name, "heartbeat stale")
            elif self.pm.phase is Phase.RECOVER:
                self.pm.fire(Event.recovered, "healthy")
        if not self.sync and hasattr(self.bus, "check"):
            _safe(self.bus.check)
        self._flush_out()

    def _wd_call(self, name: str, fn: Callable, default):
        try:
            return self._budgets[name].call(lambda _a: fn(), None, WD_CALL_BUDGET_S)
        except TimeoutError:
            self._count(f"wd_slow.{name}")
        except Exception:
            self._count(f"wd_error.{name}")
        return default

    def tick(self) -> None:
        """Run one watchdog pass (sync mode / tests / harness)."""
        self._watchdog_tick()
        if self.sync:
            self.drain()

    def _escalate(self, comp: str, why: str) -> None:
        st = self._ladder.setdefault(comp, [0, -1e9])
        now = self.clock.now()
        if now - st[1] > LADDER_FORGET_S:
            st[0] = 0
        level = st[0]
        st[0], st[1] = min(3, level + 1), now
        self.apply_action(comp, level, why)

    def apply_action(self, comp: str, level: int, why: str = "") -> None:
        """Escalation ladder: 0 reset the stage, 1 restart it, 2 restart capture + ASR,
        3 exit(75) so the shell relaunches us with back-off."""
        self._count(f"action.{level}")
        try:
            self.bus.publish("fault", {"component": comp, "level": level, "why": why,
                                       "source": "pipeline"})
        except Exception:
            pass
        if level >= 3:
            self.request_exit(EXIT_RESTART, f"{comp}: {why}")
            return
        if self.pm.phase is not Phase.RECOVER:
            self.pm.fire(Event.fault, why or comp)
        st = self.stages.get(comp) or (self.capture if comp == "capture" else None)
        fn = _safe(self.ctx.beats.restart_fn, comp)
        if level == 0:
            if st is not None:
                _safe(st.reset)
            if comp == "frames":
                self._restart_frames(0)
            if fn is not None and st is None:
                _safe(fn, 0)
        elif level == 1:
            if fn is not None:
                _safe(fn, 1)
            elif st is not None and hasattr(st, "restart"):
                _safe(st.restart, 1)
            elif st is not None:
                _safe(st.reset)
        else:
            _safe(self.capture.restart, 2)
            self.asr.restart(2)
            if fn is not None:
                _safe(fn, 2)
            if self.endpoint is not None:
                _safe(self.endpoint.reset)
        self.ctx.beats.resume(comp) if comp in self.ctx.beats.names() else None
        if self.ptt_mod is None and self._ptt_on and self.pm.phase is not Phase.PTT:
            self.ptt_stop(False, "recover")
        self.pm.fire(Event.recovered, f"{comp}:{level}")

    # ------------------------------------------------------------------
    # push to talk
    # ------------------------------------------------------------------
    def ptt_start(self) -> None:
        self._ptt_refused = self._ptt_cut = False
        if self._ptt_active():
            return
        if self.pm.phase in (Phase.BOOT, Phase.RECOVER, Phase.SUSPENDED):
            self.say(error="not ready for push-to-talk yet")
            self._ptt_refused = True
            return
        if self.endpoint is not None:
            _safe(self.endpoint.reset)
        if self.ptt_mod is not None:
            _safe(self.ptt_mod.start)
            return
        self.pm.fire(Event.ptt_start, "ptt")
        if self.pm.phase is not Phase.PTT:
            self.say(error="push-to-talk refused (busy)")
            self._ptt_refused = True
            return
        self._ptt_on = True
        self._ptt_buf = bytearray(b"".join(self._ptt_pre))
        self._ptt_pre_ms = len(self._ptt_pre) * FRAME_MS
        self._ptt_t0 = self.clock.now() - len(self._ptt_buf) / BYTES_PER_SECOND
        self._ptt_t1 = self.clock.now()
        self.say(listening=True)

    def ptt_stop(self, final: bool = True, why: str = "stop") -> None:
        owed = self._ptt_refused or (self._ptt_cut and not self._ptt_on and why == "stop")
        if owed and not self._ptt_on:
            # the start was refused, or recovery/mute cut the recording short: the shell still
            # waits for its one final per stop
            self._ptt_refused = self._ptt_cut = False
            if final:
                now = self.clock.now()
                utt = Utterance(self.ids.next(), now, now, b"", 0, "ptt", {}, {})
                with self._lk:
                    self._pending[utt.id] = utt
                    self._submitted.append(utt.id)
                self._finalize(utt.id, self._fail_decision(utt, "forced_idle", "push-to-talk was interrupted"))
            return
        if self.ptt_mod is not None:
            _safe(self.ptt_mod.stop if final else self.ptt_mod.cancel)
            return
        if not self._ptt_on:
            return
        self._ptt_on = False
        self._ptt_cut = not final and why in ("recover", "mute")
        buf, self._ptt_buf = bytes(self._ptt_buf), bytearray()
        if self.pm.phase is Phase.PTT:
            self.pm.fire(Event.ptt_stop if final else Event.ptt_cancel, why)
        self.say(listening=False)
        if not final:
            return
        utt = Utterance(self.ids.next(), self._ptt_t0, self._ptt_t0 + len(buf) / BYTES_PER_SECOND,
                        buf, self._ptt_pre_ms, "ptt", {}, {})
        if len(buf) < 0.3 * BYTES_PER_SECOND:
            # nothing worth decoding (mic stalled, tap too short): still one decision + one final
            with self._lk:
                self._pending[utt.id] = utt
                self._submitted.append(utt.id)
            self._finalize(utt.id, self._fail_decision(utt, "too_short", f"{len(buf)} bytes"))
            return
        self.submit_utterance(utt)

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------
    def set_auto(self, on: bool) -> None:
        if on == self.auto:
            return
        self.auto = on
        if self.endpoint is not None:
            _safe(self.endpoint.reset)
        self.say(auto=on)

    def _unmute(self) -> None:
        self._mute_until = None
        self._mute_wall = None
        if self._suspended_by_us:
            self._suspended_by_us = False
            self.pm.fire(Event.resume, "unmute")

    def mute(self, secs: float) -> None:
        """Same as the protocol's ``mute <secs>`` line (0 = until unmute)."""
        self.bus.publish("mute", {"secs": float(secs)})

    def why(self) -> None:
        d = self.once.last_ignored()
        if d is None:
            self.say(why="nothing ignored recently")
        else:
            self.say(why=self._explain(d), utt_id=d.utt_id, text=d.text, codes=list(d.codes()))

    # ------------------------------------------------------------------
    # listening state for the bar, "stop listening for N minutes", "why did you ignore
    # that", "listen to me only" (voice enrollment)
    # ------------------------------------------------------------------
    ENROLL_NEED = 3
    # one sentence to read per clip (the pill shows it: "Read this aloud: ..."); the first is the one in the design
    ENROLL_SENTENCES = ("The harbour lights came on at dusk.", "A quiet river wound between the green hills.",
                        "She carried the lantern across the old stone bridge.")
    ENROLL_MIN_S = 1.5
    ENROLL_TIMEOUT_S = 90.0

    def _state_path(self):
        try:
            return self.ctx.dirs.data / "listen_state.json"
        except Exception:
            return None

    def _load_state(self) -> None:
        """Mute and "listen to me only" survive a restart of the listener (a crash must not
        silently un-mute you, and must not drop the speaker lock either)."""
        if self._state_loaded or self.sync:
            return
        self._state_loaded = True
        p = self._state_path()
        if p is None:
            return
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(st, dict):
            return
        if st.get("speaker_required") is True:
            self.cfg.speaker.required = True
        try:
            until = float(st.get("mute_until_wall") or 0.0)
        except (TypeError, ValueError):
            until = 0.0
        left = until - self.clock.wall()
        if 1.0 < left <= MAX_MUTE_S:
            self.bus.publish("mute", {"secs": left})

    def _save_state(self) -> None:
        p = self._state_path()
        if p is None or self.sync:
            return
        st = {"speaker_required": bool(getattr(self.cfg.speaker, "required", False)),
              "mute_until_wall": self._mute_wall or 0.0}
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(st), encoding="utf-8")
            os.replace(tmp, p)
        except Exception:
            self._count("state_save_error")

    def _spk_enrolled(self) -> bool:
        return bool(self.speaker is not None and _safe(lambda: self.speaker.enrolled, default=False))

    def lstate(self) -> dict:
        """What the bar shows. state is one of: loading ptt muted privacy call paused recovering
        enrolling speaking working hearing thinking followup listening."""
        now = self.clock.now()
        conv = self._conv()
        mode = self._mode()
        ph = self.pm.phase
        if not self.ready:
            state = "loading"
        elif self._enroll is not None:
            state = "enrolling"
        elif ph is Phase.SUSPENDED or self._mute_until is not None:
            state = "muted"
        elif mode is Mode.PRIVACY:
            state = "privacy"
        elif mode is Mode.CALL:
            state = "call"
        elif mode is Mode.PAUSED:
            state = "paused"
        elif ph in (Phase.RECOVER, Phase.BOOT) or "capture" in self.degraded:
            state = "recovering"
        elif not self.auto:
            state = "ptt"
        elif self._tts_on or conv.tts_active:
            state = "speaking"
        elif ph is Phase.SPEECH and self._engaged():
            state = "hearing"
        elif self._pending and self._engaged():
            state = "thinking"
        elif self._task_on or conv.task_running:
            state = "working"
        elif ph is Phase.FOLLOWUP or conv.followup_open:
            state = "followup"
        else:
            state = "listening"
        out: dict = {"state": state}
        if mode in (Mode.MEDIA, Mode.GAME):
            out["strict"] = mode.value               # TV / game: the bar can say "strict"
        if getattr(self.cfg.speaker, "required", False) and self._spk_enrolled():
            out["only_me"] = True
        if self._mute_wall is not None and state == "muted":
            out["until"] = round(self._mute_wall, 1)
        if self._enroll is not None:
            out["have"], out["need"] = len(self._enroll["clips"]), self.ENROLL_NEED
        return out

    def _update_lstate(self, force: bool = False) -> None:
        try:
            st = self.lstate()
        except Exception:
            self._log_exc("lstate")
            return
        key = (st.get("state"), st.get("strict"), st.get("only_me"), st.get("until"),
               st.get("have"))
        now = self.clock.now()
        with self._lk:
            if key == self._lstate_last and not (force and now - self._lstate_t > 5.0):
                return
            self._lstate_last, self._lstate_t = key, now
        self.say(lstate=st)

    def _on_tts_start(self, p: dict) -> None:
        self._tts_on = True
        self._update_lstate()

    def _on_tts_end(self, p: dict) -> None:
        self._tts_on = False
        self._update_lstate()

    def _on_task_state(self, p: dict) -> None:
        r = p.get("running")
        if not isinstance(r, bool):
            r = str(p.get("state", "")).lower() == "running"
        self._task_on = r
        self._update_lstate()

    def _on_why(self, p: dict) -> None:
        """Structured answer for the bar (the protocol stage also sends a plain status line)."""
        try:
            n = max(1, int(p.get("n", 1)))
        except (TypeError, ValueError):
            n = 1
        ig = [d for d in _safe(self.once.recent, 500, default=[]) or [] if d.verdict is Verdict.IGNORE
              and d.text.strip()]
        if len(ig) < n:
            self.say(why="nothing ignored recently", kind="none")
            return
        d = ig[-n]
        kind, label = _sibling("peek").classify(d)
        self.say(why=self._explain(d), text=d.text, kind=kind, label=label,
                 codes=list(d.codes()), utt_id=d.utt_id)

    def _on_listen_only(self, p: dict) -> None:
        on = bool(p.get("on", True))
        if not on:
            self.cfg.speaker.required = False
            self._enroll = None
            self._save_state()
            self.say(status="listening to everyone again", only_me=False)
            self._update_lstate()
            return
        if self.speaker is None:
            self.say(status="voice matching is not available on this install", only_me=False)
            return
        if self._spk_enrolled() and not p.get("reenroll"):
            self.cfg.speaker.required = True
            self._save_state()
            self.say(status="listening to your voice only", only_me=True)
            self._update_lstate()
            return
        self._enroll_start()

    def _on_enroll(self, p: dict) -> None:
        act = str(p.get("action", "start"))
        if act == "cancel":
            self._enroll_end("cancelled")
        else:
            self._enroll_start()

    def _enroll_start(self) -> None:
        if self.speaker is None or not hasattr(self.speaker, "enroll"):
            self.say(enroll={"state": "failed", "why": "voice matching is not available"})
            return
        self._enroll = {"clips": [], "t0": self.clock.now()}
        self.say(enroll={"state": "start", "have": 0, "need": self.ENROLL_NEED,
                         "prompt": f"Say {self.ENROLL_NEED} sentences, a few seconds each. "
                                   "Keep the TV and other voices quiet.",
                         "sentence": self.ENROLL_SENTENCES[0]})
        self._update_lstate()

    def _enroll_end(self, why: str) -> None:
        if self._enroll is None:
            return
        self._enroll = None
        self.say(enroll={"state": why})
        self._update_lstate()

    def _enroll_take(self, utt: Utterance, tr: Transcript) -> bool:
        """True if this utterance was consumed as an enrollment clip (no command runs)."""
        e = self._enroll
        if e is None:
            return False
        if utt.source != "auto" or not tr.ok or utt.audio_s < self.ENROLL_MIN_S \
                or len(tr.text.split()) < 3 or self._tts_on:
            return False
        e["clips"].append(bytes(utt.pcm))
        have = len(e["clips"])
        if have < self.ENROLL_NEED:
            self.say(enroll={"state": "clip", "have": have, "need": self.ENROLL_NEED,
                             "sentence": self.ENROLL_SENTENCES[have % len(self.ENROLL_SENTENCES)]})
            self._update_lstate()
            return True
        clips = e["clips"]
        self._enroll = None

        def finish() -> None:
            try:
                self.speaker.enroll(clips)
                self.cfg.speaker.required = True
                self._save_state()
                self.say(enroll={"state": "done"}, only_me=True,
                         status="listening to your voice only")
            except Exception as ex:
                self._log_exc("enroll")
                self.say(enroll={"state": "failed", "why": str(ex)[:120]})
            self._update_lstate()
        if self.sync:
            finish()
        else:
            threading.Thread(target=finish, name="nimbus-enroll", daemon=True).start()
        return True

    def _enroll_tick(self) -> None:
        e = self._enroll
        if e is not None and self.clock.now() - e["t0"] > self.ENROLL_TIMEOUT_S:
            self._enroll_end("timeout")

    def _enrolling_decision(self, utt: Utterance, tr: Transcript) -> Decision:
        return make_decision(utt.id, Verdict.IGNORE, p=0.0, text=tr.text.strip(), lang=tr.lang,
                             route="none", reasons=[Reason("enrolling", "pipeline")],
                             feats=dict(utt.feats), phase=self.pm.phase.value,
                             mode=self._mode().value, t=self.clock.now())

    def handle_command(self, line: str) -> bool:
        """One stdin line. Returns False for quit."""
        cmd = (line or "").strip()
        if not cmd:
            return True
        low = cmd.lower()
        head, _, rest = cmd.partition(" ")
        head = head.lower()
        try:
            if low == "quit":
                return False
            if low == "auto on":
                self.set_auto(True)
            elif low == "auto off":
                self.set_auto(False)
            elif low == "start":
                self.ptt_start()
            elif low == "stop":
                self.ptt_stop(True, "stop")
            elif low == "cancel":
                self.ptt_stop(False, "cancel")
            elif head == "tts_start":
                self.bus.publish("tts.start", {"text": rest.strip()})
            elif head == "tts_end":
                self.bus.publish("tts.end", {})
            elif head == "task":
                self.bus.publish("task.state", {"running": rest.strip().lower() in ("running", "run", "on", "1"),
                                                "state": rest.strip().lower()})
            elif head == "mute" and rest.strip().lower() != "off":
                arg = rest.strip()
                self.mute(float(arg) if arg else 0.0)
            elif low in ("unmute", "mute off"):
                self.bus.publish("mute", {"secs": 0.0, "unmute": True})
            elif head == "privacy":
                self.bus.publish("mute", {"privacy": rest.strip().lower() in ("on", "1", "true")})
            elif low == "why" or (head == "why" and rest.strip().isdigit()):
                self._on_why({"n": int(rest) if rest.strip().isdigit() else 1})
            elif head == "reply":
                self.bus.publish("reply", {"text": rest.strip()})
            elif head == "listen_only":
                self._on_listen_only({"on": rest.strip().lower() not in ("off", "0", "false")})
            elif head == "enroll":
                self._on_enroll({"action": "cancel" if rest.strip() == "cancel" else "start"})
            elif head == "feedback":
                self.bus.publish("feedback", {"kind": rest.strip()})
            elif low == "status":
                self.say(status=json.dumps(self.snapshot(), default=str))
            else:
                self._count("unknown_command")
        except Exception:
            self._log_exc("command")
        return True

    # ------------------------------------------------------------------
    # harness surface: feed / tick / ptt_cancel / on_reopen / submitted_ids / active_jobs
    # ------------------------------------------------------------------
    def feed(self, f: Frame) -> None:
        """Push one frame (harness / replay). In sync mode decision work runs inline."""
        self.step(f)
        if self.sync:
            self.drain()

    def ptt_cancel(self) -> None:
        self.ptt_stop(False, "cancel")

    def on_reopen(self) -> None:
        """The capture source was reopened: audio before and after are not contiguous."""
        if self.endpoint is not None:
            for u in _safe(self.endpoint.flush, "reopen", default=[]) or []:
                self.submit_utterance(u)

    def submitted_ids(self) -> list:
        return list(self._submitted)

    def active_jobs(self) -> int:
        return len(self.jobs.active())

    # ------------------------------------------------------------------
    # sync mode
    # ------------------------------------------------------------------
    def pump(self, n_frames: int = 1) -> int:
        """Deterministic single-threaded stepping: n frames from the source, one frame of
        FakeClock time each, bus drained, decisions run inline. Returns frames consumed."""
        done = 0
        it = self.capture.frames()
        for _ in range(max(0, n_frames)):
            f = next(it, None)
            if f is None:
                break
            if isinstance(self.clock, FakeClock):
                self.clock.advance(_FRAME_S)
            self.step(f)
            done += 1
            self.bus.drain()
            self.drain()
            if done % 10 == 0:
                self.tick()
        self.bus.drain()
        self.drain()
        self.tick()
        self.bus.drain()
        return done

    def advance(self, secs: float, step_s: float = 0.02) -> None:
        """Sync mode: let time pass with no audio (deadlines, timeouts, expiry)."""
        n = max(1, int(round(secs / step_s)))
        for _ in range(n):
            if isinstance(self.clock, FakeClock):
                self.clock.advance(step_s)
            self.bus.drain()
            self.drain()
            self.tick()

    # ------------------------------------------------------------------
    def snapshot(self) -> dict:
        return {"phase": self.pm.snapshot(), "ready": self.ready, "auto": self.auto,
                "degraded": list(self.degraded), "frames": self.frames_seen,
                "pending": len(self._pending), "counters": dict(self.counters),
                "missing": list(self.notes.missing), "stage_errors": dict(self.notes.errors),
                "last_errors": dict(self.last_errors),
                "stage_resets": {n: g.resets for n, g in self._guards.items()},
                "asr": self.asr.mode, "bus": self.bus.stats() if hasattr(self.bus, "stats") else {}}



# --------------------------------------------------------------------------
# build
# --------------------------------------------------------------------------
# stage name -> backends key that opts it in during sync test mode
_OPT_IN_SYNC = {"speaker": "embedder", "context": "probe", "intentgate": "llm", "asr_pool": "asr",
                "supervisor": "supervisor", "adapt": "adapt", "ptt": "ptt", "protocol": "protocol",
                "eventlog": "eventlog"}


def build(cfg: Optional[Config] = None, clock: Optional[Clock] = None, source: Any = None,
          sink: Any = None, backends: Optional[dict] = None, *, auto: bool = True,
          out=None, platform: Optional[str] = None, dirs=None,
          ctx: Optional[Ctx] = None) -> Pipeline:
    """Construct every stage by name from core.REGISTRY and wire them. Missing or broken
    stages are recorded in ``pipeline.notes`` and replaced by safe fallbacks.

    backends (all optional): ``vad`` (VadBackend), ``wake`` (WakeBackend), ``asr`` (object
    with transcribe(utt), or an asr_pool), ``aec`` (AecBackend), ``llm`` (LlmBackend),
    ``probe`` (context Probe), ``embedder`` (speaker), ``turn`` (endpoint TurnDetector),
    ``stages`` {name: stage instance, or class/factory taking ctx} overriding the registry.
    Sync test mode (cfg.test.sync, or backends["minimal"]=True for threaded tests) builds only the pure stages; the ones that touch the
    system (speaker, context, intentgate, asr_pool, supervisor, adapt, ptt, protocol,
    eventlog) are built only when their backends key is given (``backends["ptt"] = True``).
    """
    if ctx is not None:                           # harness: adopt its cfg / clock / bus / sink
        cfg, clock = ctx.cfg, ctx.clock
    cfg = cfg or Config()
    be = dict(backends or {})
    over = dict(be.get("stages") or {})
    sync = bool(cfg.test.sync)
    strict = sync or bool(be.get("minimal"))      # tests: never touch the system by default
    clock = clock or (FakeClock() if sync else RealClock())
    ring = RingSink(cfg.log.ring)
    if ctx is not None:
        log = _OnceSink(MultiSink(*([ctx.log] if ctx.log is not None else []), ring), ring)
        ctx.log = log
    else:
        log = _OnceSink(MultiSink(*([sink] if sink is not None else []), ring), ring)
        kw: dict = {"log": log}
        if platform:
            kw["platform"] = platform
        if dirs is not None:
            kw["dirs"] = dirs
        ctx = Ctx.make(cfg, clock, **kw)
    ids = IdGen()
    notes = _Notes()
    stages: dict[str, Any] = {}

    def make(name: str, **k) -> Any:
        k = {a: b for a, b in k.items() if b is not None}
        if name in over:
            o = over[name]
            if inspect.isclass(o) or inspect.isfunction(o):
                try:
                    return _call_factory(o, ctx, k)
                except Exception as e:
                    notes.errors[name] = f"{type(e).__name__}: {e}"
                    return None
            return o
        if strict and name in _OPT_IN_SYNC and not be.get(_OPT_IN_SYNC[name]):
            notes.missing.append(name + " (opt-in, not requested)")
            return None
        fac = _factory_for(name)
        if fac is None:
            notes.missing.append(name)
            return None
        try:
            return _call_factory(fac, ctx, k)
        except Exception as e:
            notes.errors[name] = f"{type(e).__name__}: {e}"
            return None

    stages["capture"] = over.get("capture") if "capture" in over else (
        None if sync else make("capture", source=source))
    vad_kw: dict = {}
    if "vad" in be:
        vad_kw = {"backend": be["vad"], "gate": False, "allow_download": False}
    elif strict:
        vad_kw = {"allow_download": False}
    stages["aec"] = make("aec", backend=be.get("aec"),
                         auto_monitor=False if (strict or "aec" in be) else None)
    stages["selfvoice"] = make("selfvoice")
    stages["vad"] = make("vad", **vad_kw)
    stages["endpoint"] = make("endpoint", id_fn=ids.next, turn=be.get("turn"))
    stages["wakeword"] = make("wakeword", backend=be.get("wake"))
    stages["speaker"] = make("speaker", embedder=be.get("embedder"))
    asr_obj = be.get("asr")
    if asr_obj is None:
        asr_obj = over.get("asr_pool") if "asr_pool" in over else make("asr_pool")
    if asr_obj is not None and callable(getattr(asr_obj, "start", None)):
        stages["asr_pool"] = asr_obj
    # The endpoint's turn check gets a quick transcript of the pause so far, so a short complete command ("volume up")
    # closes at short_ms (400 ms) instead of waiting the full silence (measured live 2026-12-21: always 600-620 ms).
    ep = stages.get("endpoint")
    if ep is not None and asr_obj is not None and getattr(ep, "partial_fn", None) is None and callable(getattr(asr_obj, "submit", None)):
        from .core import Utterance as _Utt   # noqa: PLC0415

        def _partial_text(pcm: bytes, _asr=asr_obj) -> str:
            t = _asr.submit(_Utt(-1, 0.0, 0.0, pcm, 0, "auto", {"endpoint_partial": True}, {}), mode="partial", deadline_s=0.35)
            tr = t.result(timeout=0.4)
            return str(getattr(tr, "text", "") or "")
        ep.partial_fn = _partial_text
    for n in ("hallucination", "lexical", "followup"):
        stages[n] = make(n)
    stages["context"] = make("context", probe=be.get("probe"))
    stages["intentgate"] = make("intentgate", backend=be.get("llm"))
    stages["addressee"] = make("addressee")
    pout = be["protocol"] if hasattr(be.get("protocol"), "write") else out
    stages["protocol"] = make("protocol", out=pout)
    stages["eventlog"] = make("eventlog")
    stages["ptt"] = make("ptt")
    stages["adapt"] = make("adapt")
    stages["barge"] = make("barge")
    ev = stages.get("eventlog")
    if ev is not None and callable(getattr(ev, "emit", None)):
        log.inner.sinks.append(ev)
    pl = Pipeline(ctx, stages, source=source, asr=asr_obj, ids=ids, auto=auto, out=out,
                  notes=notes, ring=ring)
    pl._want_supervisor = bool(be.get("supervisor", not sync))
    if "supervisor" in over and not (inspect.isclass(over["supervisor"]) or inspect.isfunction(over["supervisor"])):
        pl.supervisor = over["supervisor"]
    return pl


class _ScenarioAsr:
    """Oracle recogniser for harness scenarios: returns the ground-truth text of whatever
    was spoken in the utterance's time span (like the harness' own stub pipeline). Several
    user clips inside one utterance (rapid repeated wake words) come back joined, like a real
    recogniser would. The barge fast path (decode_barge, no absolute time) hears the last
    stretch of audio before `now` on the pipeline clock."""

    def __init__(self, scn: Any, clock: Any = None):
        self.scn = scn
        self.clock = clock

    def _hear(self, t0: float, t1: float) -> tuple:
        scn = self.scn
        if scn is None:
            return "", "en"
        evs = _safe(scn.truth, t0, t1, default=[]) or []
        users = sorted((e for e in evs if getattr(e, "voice", "") == "user"
                        and getattr(e, "kind", "") in ("say", "wav")), key=lambda e: e.t0)
        if users:
            return " ".join(e.text for e in users if e.text), getattr(users[0], "lang", "en") or "en"
        ev = evs[0] if evs else None
        if ev is not None and getattr(ev, "kind", "") != "music":
            return getattr(ev, "text", "") or "", getattr(ev, "lang", "en") or "en"
        return "", "en"

    def decode_barge(self, pcm: bytes, timeout_s: float = 1.0) -> Transcript:
        secs = len(pcm) / BYTES_PER_SECOND
        now = self.clock.now() if self.clock is not None else 0.0
        text, lang = "", "en"
        if self.clock is not None and self.scn is not None:
            # a real keyword model needs most of the word: a clipped tail decodes to nothing
            evs = _safe(self.scn.truth, now - secs, now, default=[]) or []
            whole = [e for e in evs if min(e.t1, now) - max(e.t0, now - secs) >= 0.6 * max(0.05, e.t1 - e.t0)]
            whole.sort(key=lambda e: (getattr(e, "voice", "") != "user", e.t0))
            if whole and getattr(whole[0], "kind", "") != "music":
                text, lang = whole[0].text or "", getattr(whole[0], "lang", "en") or "en"
        return _make_transcript(text, lang, secs)

    def transcribe(self, utt: Utterance) -> Transcript:
        text, lang = "", "en"
        if self.scn is not None and utt.id > 0:
            text, lang = self._hear(utt.t0, utt.t1)
        return _make_transcript(text, lang, utt.audio_s)


def _make_transcript(text: str, lang: str, audio_s: float) -> Transcript:
    from .core import Segment, Word
    words = text.split()
    step = max(0.05, audio_s) / max(1, len(words))
    segs = (Segment(0.0, audio_s, text, -0.3, 0.02, 1.2,
                    tuple(Word(i * step, (i + 1) * step, w, 0.9) for i, w in enumerate(words))),) \
        if text else ()
    return Transcript(text, lang, 0.97, segs, 100, audio_s)


def pipeline(ctx: Ctx, scn: Any = None, **backends) -> Pipeline:
    """Factory for voice.listening.harness (``backends=pipeline``): the real stages wired
    synchronously on the harness' ctx, with an oracle ASR reading the scenario's truth."""
    ctx.cfg.test.sync = True
    be = {"minimal": True, "asr": _ScenarioAsr(scn, getattr(ctx, "clock", None))}
    be.update(backends)
    return build(ctx=ctx, backends=be, auto=True)


# --------------------------------------------------------------------------
# entry point
# --------------------------------------------------------------------------
def _hang_file(ctx_dirs=None):
    try:
        base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        os.makedirs(base, exist_ok=True)
        return open(os.path.join(base, "nimbus-listening.hang"), "a", encoding="utf-8")
    except Exception:
        return None


def main(argv: Optional[list] = None) -> int:
    """listen.py entry: stdin commands, JSON lines on stdout, exit code 75 on supervisor
    level 3 (the shell relaunches us with back-off), 0 on quit/EOF/SIGTERM."""
    if sys.platform == "win32":
        for s in (sys.stdin, sys.stdout):
            try:
                s.reconfigure(encoding="utf-8")
            except Exception:
                pass
    real_out = sys.stdout
    sys.stdout = sys.stderr            # stray prints from libraries must not corrupt the protocol
    hang = _hang_file()
    if hang is not None:
        try:
            faulthandler.dump_traceback_later(60, repeat=True, file=hang)
        except Exception:
            pass
    try:
        cfg = _sibling("config").load()
    except Exception:
        cfg = Config()
    cfg.addressee.keep_audio = True   # owner's call: keep all audio for benchmarking
    _sibling("wakeword").SPOKEN_NAMES = frozenset({"sonic", "sonik"})   # owner 2026-12-21: "Sonic" only wakes it
    cfg.addressee.session = True   # the app: "Nimbus" opens a 20 s session, no guessing (owner's decision 2026-12-21)
    pl = build(cfg, auto=False, out=real_out)
    pl._hang_file = hang

    def on_term(signum, frame):
        pl.request_exit(0, "signal")
    for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGINT", None)):
        if sig is not None:
            try:
                signal.signal(sig, on_term)
            except Exception:
                pass
    try:
        pl.start()
    except Exception:
        pl._log_exc("start")

    reader = getattr(pl.protocol, "reader", None)
    if reader is not None and hasattr(reader, "on"):
        for name, fn in (("start", pl.ptt_start), ("stop", lambda: pl.ptt_stop(True, "stop")),
                         ("cancel", lambda: pl.ptt_stop(False, "cancel")),
                         ("auto_on", lambda: pl.set_auto(True)),
                         ("auto_off", lambda: pl.set_auto(False)),
                         ("quit", lambda: pl.request_exit(0, "quit"))):
            _safe(reader.on, name, fn)
        _safe(reader.start)
    else:
        def stdin_loop():
            try:
                for line in sys.stdin:
                    if not pl.handle_command(line):
                        break
            except Exception:
                pl._log_exc("stdin")
            pl.request_exit(0, "stdin closed")
        threading.Thread(target=stdin_loop, name="nimbus-stdin", daemon=True).start()
    try:
        while not pl.wait_exit(0.5):
            pass
    except BaseException:
        pass
    code = pl.exit_code if pl.exit_code is not None else 0
    try:
        pl.stop(SHUTDOWN_BUDGET_S)
    finally:
        try:
            faulthandler.cancel_dump_traceback_later()
        except Exception:
            pass
        try:
            real_out.flush()
        except Exception:
            pass
        os._exit(code)
    return code
