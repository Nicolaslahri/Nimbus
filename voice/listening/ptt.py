"""Push-to-talk controller: replaces the racy start/reader/partials/stop code.

Guarantees
  * stop() snapshots the audio of the session IMMEDIATELY under one small lock
    and returns at once; a later start() can never steal or truncate it
    (generation token per session).
  * EXACTLY ONE {"final": text} is emitted per stop(): on success, on decode
    error/timeout/crash (text "" plus an {"error": ...}), when no audio exists
    (mic failed, never started), when the pool is dead, and, as the last line
    of defence, from a hard watchdog (cfg ptt.hard_s, default 10 s).
  * A session ended by the controller itself (60 s cap, capture death, forced
    idle) emits its final on its own; the user's matching stop() that follows
    is then a no-op, so the UI never sees two finals for one press.
  * cancel() drops the current session's audio and emits {"listening": false}
    and no final. Stops already pending keep their one final.
  * PTT utterances are never IGNOREd: they are logged as route "ptt" with the
    reason "ptt" and bypass hallucination hard drops (a would-be hit is only
    logged as a reason).
  * Nothing here blocks: the lock guards only snapshot/swap, emitter and pool
    calls happen outside it, every wait is bounded and runs on the ctx clock.

Collaborators are duck-typed so the module has no import-time dependency on
its siblings:
  capture   .since(seq) -> list[Frame]; .ring.next_seq; .health() -> Health
            (all optional; PttController.feed(frame) is the push alternative)
  asr_pool  .submit(utt, *, deadline_s, priority, cb) with priority "final" |
            "partial" and cb(result) called once with a Transcript, str or an
            Exception; may raise. .alive() -> bool is optional. An object with
            only .transcribe(utt) is wrapped in a thread (tests, FakeAsr).
  emitter   callable(dict) or an object with .emit(dict) / .say(**kw)
  phase     core.PhaseMachine (optional)
  eventlog  object with .event(kind, **fields) or a callable(kind, fields)
            (optional); decisions also go to ctx.log
Extra config is read with getattr from cfg.ptt if a PttCfg exists:
max_s (default timeouts.ptt_s), partial_every_s 0.9, partial_window_s 25,
hard_s 10, stall_s 3, min_audio_s 0.3.
"""
from __future__ import annotations

import array
import itertools
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .core import (BYTES_PER_SECOND, Ctx, Event, Frame, Health, Phase, Reason,
                   Transcript, Utterance, Verdict, make_decision, register,
                   FRAME_BYTES, F_GAP)

__all__ = ["PttController", "PttStats"]

_POLL_S = 0.05            # real-time poll of the worker/watchdog threads
_PARTIAL_STUCK_S = 12.0   # a partial that never answers stops blocking new ones
_ID_BASE = 7_000_000      # utterance ids for PTT audio


@dataclass
class PttStats:
    starts: int = 0
    stops: int = 0
    cancels: int = 0
    finals: int = 0
    partials: int = 0
    errors: int = 0
    watchdog_fires: int = 0
    caps: int = 0
    capture_deaths: int = 0
    partials_skipped: int = 0


@dataclass(eq=False)
class _Session:
    gen: int
    t0: float
    buf: bytearray = field(default_factory=bytearray)
    next_seq: Optional[int] = None
    last_frame_t: float = 0.0
    last_partial_t: float = 0.0
    last_partial_text: str = ""
    partial_inflight_t: Optional[float] = None
    phase_ok: bool = False
    last_level_t: float = -1.0


@dataclass(eq=False)
class _Stop:
    id: int
    gen: int
    t_stop: float
    pcm: bytes
    why: str
    emitted: bool = False
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def audio_s(self) -> float:
        return len(self.pcm) / BYTES_PER_SECOND


class _ThreadPool:
    """Wraps an object that only has transcribe(utt) (FakeAsr, a local model)."""

    def __init__(self, asr: Any):
        self.asr = asr

    def alive(self) -> bool:
        return True

    def submit(self, utt: Utterance, *, deadline_s: float, priority: str,
               cb: Callable[[Any], None]) -> None:
        def run():
            try:
                res: Any = self.asr.transcribe(utt)
            except BaseException as e:  # noqa: BLE001
                res = e if isinstance(e, Exception) else RuntimeError(repr(e))
            cb(res)
        threading.Thread(target=run, name="ptt-asr", daemon=True).start()


class PttController:
    name = "ptt"

    def __init__(self, ctx: Ctx, capture: Any = None, asr_pool: Any = None,
                 emitter: Any = None, phase: Any = None, eventlog: Any = None, *,
                 autothread: bool = True):
        self.ctx = ctx
        self.capture = capture
        self.pool = asr_pool
        self.emitter = emitter
        self.phase = phase
        self.eventlog = eventlog
        self.autothread = autothread
        self.stats = PttStats()
        self._lock = threading.Lock()
        self._gen = 0
        self._sess: Optional[_Session] = None
        self._pending: dict[int, _Stop] = {}
        self._ack_auto = False          # an auto-ended session awaits the user's stop()
        self._ids = itertools.count(_ID_BASE)
        self._stop_ids = itertools.count(1)
        self._closed = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_partial_text_by_gen: dict[int, str] = {}
        self.hall_check: Optional[Callable[[str], bool]] = None
        self.finals: list[tuple[int, str]] = []     # (stop id, text) history, small ring

    # ------------------------------------------------------------ config
    def _c(self, key: str, default: float) -> float:
        p = getattr(self.ctx.cfg, "ptt", None)
        v = getattr(p, key, None) if p is not None else None
        return default if v is None else float(v)

    @property
    def max_s(self) -> float:
        return self._c("max_s", float(self.ctx.cfg.timeouts.ptt_s))

    # ----------------------------------------------------------- plumbing
    def attach(self, *, capture: Any = None, asr_pool: Any = None, emitter: Any = None,
               phase: Any = None, eventlog: Any = None) -> "PttController":
        if capture is not None:
            self.capture = capture
        if asr_pool is not None:
            self.pool = asr_pool
        if emitter is not None:
            self.emitter = emitter
        if phase is not None:
            self.phase = phase
        if eventlog is not None:
            self.eventlog = eventlog
        return self

    def _say(self, **kw: Any) -> None:
        em = self.emitter
        if em is None:
            return
        try:
            if callable(em):
                em(dict(kw))
            elif hasattr(em, "emit"):
                em.emit(dict(kw))
            elif hasattr(em, "say"):
                em.say(**kw)
        except Exception:  # noqa: BLE001 - a broken UI pipe must not wedge PTT
            self.stats.errors += 1

    def _log(self, kind: str, **fields: Any) -> None:
        el = self.eventlog
        if el is None:
            return
        try:
            if hasattr(el, "event"):
                el.event(kind, **fields)
            elif callable(el):
                el(kind, fields)
        except Exception:  # noqa: BLE001
            self.stats.errors += 1

    def _fire(self, ev: Event, why: str) -> None:
        if self.phase is None:
            return
        try:
            self.phase.fire(ev, why)
        except Exception:  # noqa: BLE001
            self.stats.errors += 1

    def _phase_is_ptt(self) -> bool:
        try:
            return self.phase is not None and self.phase.phase is Phase.PTT
        except Exception:  # noqa: BLE001
            return False

    def _pool_ok(self) -> bool:
        p = self.pool
        if p is None:
            return False
        try:
            al = getattr(p, "alive", None)
            if al is not None:
                return bool(al() if callable(al) else al)
        except Exception:  # noqa: BLE001
            return False
        return True

    def _submit(self, utt: Utterance, deadline_s: float, priority: str,
                cb: Callable[[Any], None]) -> None:
        p = self.pool
        if p is None:
            raise RuntimeError("no asr pool")
        if not hasattr(p, "submit"):
            p = self.pool = _ThreadPool(p)
        p.submit(utt, deadline_s=deadline_s, priority=priority, cb=cb)

    # -------------------------------------------------------------- state
    @property
    def recording(self) -> bool:
        return self._sess is not None

    @property
    def generation(self) -> int:
        return self._gen

    @property
    def pending(self) -> int:
        with self._lock:
            return len(self._pending)

    def audio_s(self) -> float:
        s = self._sess
        return 0.0 if s is None else len(s.buf) / BYTES_PER_SECOND

    # -------------------------------------------------------------- start
    def start(self) -> Optional[int]:
        """Begin a session. Returns its generation token, or None if a session
        is already running or the microphone is unusable (error emitted; the
        later stop() then emits final "" immediately)."""
        err = self._capture_problem()
        with self._lock:
            if self._sess is not None:
                return None
            self._ack_auto = False
            if err:
                self.stats.errors += 1
                bad = True
            else:
                bad = False
                self._gen += 1
                g = self._gen
                now = self.ctx.clock.now()
                s = _Session(g, now, last_frame_t=now, last_partial_t=now)
                s.next_seq = self._ring_next()
                self._sess = s
                self.stats.starts += 1
        if bad:
            self._say(error=f"microphone failed: {err}")
            self._log("ptt_start_failed", err=err)
            return None
        self._fire(Event.ptt_start, "ptt_start")
        s.phase_ok = self._phase_is_ptt()
        self._say(listening=True)
        self._log("ptt_start", gen=g)
        if self.autothread:
            self._ensure_thread()
        return g

    def _capture_problem(self) -> str:
        cap = self.capture
        if cap is None:
            return "no capture"
        try:
            h = cap.health() if hasattr(cap, "health") else None
            if isinstance(h, Health) and not h.ok:
                return h.state or "capture down"
        except Exception as e:  # noqa: BLE001
            return f"capture health failed: {e}"
        return ""

    def _ring_next(self) -> Optional[int]:
        try:
            ring = getattr(self.capture, "ring", None)
            n = getattr(ring, "next_seq", None)
            return int(n) if n is not None else None
        except Exception:  # noqa: BLE001
            return None

    # --------------------------------------------------------------- feed
    def feed(self, f: Frame) -> None:
        """Push one frame (the pipeline's frame thread may call this instead
        of the controller pulling from Capture)."""
        cap_hit = False
        with self._lock:
            s = self._sess
            if s is None:
                return
            cap_hit = self._ingest_locked(s, f)
        if cap_hit:
            self._auto_stop("cap", Event.utt_cap, "recording cap reached")

    def _ingest_locked(self, s: _Session, f: Frame) -> bool:
        if s.next_seq is None and f.t > 0 and f.t < s.t0 - 0.05:
            return False                # ring position unknown: skip audio from before the press
        if s.next_seq is not None and f.seq < s.next_seq:
            return False
        if s.next_seq is not None and f.seq > s.next_seq and s.buf:
            gap = (f.seq - s.next_seq) * FRAME_BYTES
            gap = min(gap, 5 * BYTES_PER_SECOND)       # a silence pad, never a flood
            s.buf.extend(bytes(gap))
        s.next_seq = f.seq + 1
        s.buf.extend(f.pcm)
        s.last_frame_t = self.ctx.clock.now()
        cap = int(self.max_s * BYTES_PER_SECOND) & ~1
        if len(s.buf) >= cap:
            del s.buf[cap:]
            return True
        return False

    # --------------------------------------------------------------- tick
    def tick(self) -> None:
        """Pull frames, watch for death/cap/forced idle, schedule partials.
        Called by the worker thread; tests call it directly."""
        s = self._sess
        if s is None:
            return
        self._pull(s)
        s = self._sess
        if s is None:
            return
        now = self.ctx.clock.now()
        # session ended from outside the controller (forced idle, phase timeout)
        if s.phase_ok and self.phase is not None:
            try:
                if self.phase.phase is Phase.IDLE:
                    self._auto_stop("forced_idle", None, "phase forced to idle")
                    return
            except Exception:  # noqa: BLE001
                pass
        if self._capture_dead(s, now):
            self.stats.capture_deaths += 1
            self._auto_stop("capture_died", Event.ptt_stop,
                            "microphone stopped delivering audio", error=True)
            return
        if now - s.t0 >= self.max_s + 0.5:       # belt and braces if frames stop
            self._auto_stop("cap", Event.utt_cap, "recording cap reached")
            return
        self._level(s, now)
        self._maybe_partial(s, now)

    def _pull(self, s: _Session) -> None:
        cap = self.capture
        if cap is None or not hasattr(cap, "since"):
            return
        try:
            seq = s.next_seq if s.next_seq is not None else 0
            frames = cap.since(seq)
        except Exception:  # noqa: BLE001
            self.stats.errors += 1
            return
        hit = False
        with self._lock:
            if self._sess is not s:
                return
            for f in frames:
                if self._ingest_locked(s, f):
                    hit = True
                    break
        if hit:
            self._auto_stop("cap", Event.utt_cap, "recording cap reached")

    def _capture_dead(self, s: _Session, now: float) -> bool:
        try:
            h = self.capture.health() if hasattr(self.capture, "health") else None
            if isinstance(h, Health) and not h.ok:
                return True
        except Exception:  # noqa: BLE001
            return True
        return now - s.last_frame_t >= self._c("stall_s", 3.0)

    def _level(self, s: _Session, now: float) -> None:
        if now - s.last_level_t < 0.05 or not s.buf:
            return
        s.last_level_t = now
        tail = bytes(s.buf[-1600:])
        a = array.array("h")
        a.frombytes(tail[: len(tail) & ~1])
        if sys.byteorder == "big":
            a.byteswap()
        if not a:
            return
        r = (sum(x * x for x in a) / len(a)) ** 0.5 / 32768.0
        self._say(level=round(min(1.0, r * 6), 3))

    # ----------------------------------------------------------- partials
    def _maybe_partial(self, s: _Session, now: float) -> None:
        if now - s.last_partial_t < self._c("partial_every_s", 0.9):
            return
        s.last_partial_t = now
        if s.partial_inflight_t is not None:
            if now - s.partial_inflight_t < _PARTIAL_STUCK_S:
                self.stats.partials_skipped += 1
                return
            s.partial_inflight_t = None              # pool never answered: unstick
        with self._lock:
            final_waiting = bool(self._pending)
            n = len(s.buf)
            win = int(self._c("partial_window_s", 25.0) * BYTES_PER_SECOND) & ~1
            pcm = bytes(s.buf[-win:]) if n >= 0.6 * BYTES_PER_SECOND else b""
        if final_waiting or not pcm or not self._pool_ok():
            self.stats.partials_skipped += 1
            return
        utt = self._utt(pcm, now)
        s.partial_inflight_t = now
        gen = s.gen
        try:
            self._submit(utt, 8.0, "partial", lambda r, s=s, gen=gen: self._on_partial(s, gen, r))
        except Exception:  # noqa: BLE001
            s.partial_inflight_t = None
            self.stats.errors += 1

    def _on_partial(self, s: _Session, gen: int, res: Any) -> None:
        s.partial_inflight_t = None
        text = _text_of(res)
        if isinstance(res, BaseException) or not text:
            return
        with self._lock:
            live = self._sess is s and self._gen == gen
            fresh = text != s.last_partial_text
            if live and fresh:
                s.last_partial_text = text
        if live and fresh:
            self.stats.partials += 1
            self._say(partial=text)

    def _utt(self, pcm: bytes, now: float) -> Utterance:
        secs = len(pcm) / BYTES_PER_SECOND
        return Utterance(next(self._ids), now - secs, now, pcm, 0, "ptt", {"ptt": True}, {})

    # --------------------------------------------------------------- stop
    def stop(self, gen: Optional[int] = None) -> Optional[int]:
        """End the session and arrange exactly one final. Returns at once.
        Returns the stop id, or None when nothing is owed (stale gen, or the
        controller already ended the session itself and emitted its final)."""
        return self._stop(gen, "user", Event.ptt_stop, auto=False)

    def _auto_stop(self, why: str, ev: Optional[Event], msg: str, error: bool = False) -> None:
        if error:
            self.stats.errors += 1
            self._say(error=msg)
        if why == "cap":
            self.stats.caps += 1
        self._stop(None, why, ev, auto=True)

    def _stop(self, gen: Optional[int], why: str, ev: Optional[Event], *, auto: bool) -> Optional[int]:
        with self._lock:
            s = self._sess
            if s is None:
                if auto:
                    return None              # the user's stop() got there first
                if self._ack_auto:
                    self._ack_auto = False
                    return None
                if gen is not None and gen != self._gen:
                    return None
                pcm, g = b"", self._gen
                recorded = False
            else:
                if gen is not None and gen != s.gen:
                    return None
                pcm = bytes(s.buf)           # snapshot under the lock, before anything else
                g = s.gen
                self._sess = None
                self._gen += 1               # a start() after this is a NEW generation
                self._ack_auto = auto
                recorded = True
            st = _Stop(next(self._stop_ids), g, self.ctx.clock.now(), pcm, why)
            self._pending[st.id] = st
            self.stats.stops += 1
        if recorded:
            if ev is not None:
                self._fire(ev, why)
            self._say(listening=False)
        self._log("ptt_stop", stop=st.id, gen=g, why=why, audio_s=round(st.audio_s, 3))
        if st.audio_s < self._c("min_audio_s", 0.3):
            self._finish(st, "", None)           # no audio: never wait for a decode
            return st.id
        threading.Thread(target=self._stop_main, args=(st,), name="ptt-stop", daemon=True).start()
        threading.Thread(target=self._watchdog, args=(st,), name="ptt-watchdog", daemon=True).start()
        return st.id

    def _stop_main(self, st: _Stop) -> None:
        try:
            if _is_silent(st.pcm):
                # digital silence only invites "Thank you for watching": skip the decode
                self._finish(st, "", None)
                return
            if not self._pool_ok():
                self._finish(st, "", "speech engine unavailable")
                return
            deadline = max(2.0, min(8.0, 3.0 * st.audio_s))
            utt = self._utt(st.pcm, st.t_stop)
            self._submit(utt, deadline, "final", lambda r, st=st: self._on_final(st, r))
        except BaseException as e:  # noqa: BLE001
            self._finish(st, "", f"decode failed: {e}")

    def _on_final(self, st: _Stop, res: Any) -> None:
        try:
            if isinstance(res, BaseException):
                self._finish(st, "", f"decode failed: {res}")
            elif isinstance(res, Transcript):
                text = (res.text or "").strip()
                err = "" if res.ok else (res.err or "decode failed")
                self._finish(st, text, err or None, res)
            elif res is None:
                self._finish(st, "", "decode returned nothing")
            else:
                self._finish(st, str(res).strip(), None)
        except BaseException as e:  # noqa: BLE001
            self._finish(st, "", f"decode failed: {e}")

    def _watchdog(self, st: _Stop) -> None:
        hard = self._c("hard_s", 10.0)
        while not st.done.wait(_POLL_S):
            if self._closed.is_set():
                return
            if self.ctx.clock.now() - st.t_stop >= hard:
                if self._finish(st, "", "transcription timed out"):
                    self.stats.watchdog_fires += 1
                return

    # ------------------------------------------------------------- finish
    def _finish(self, st: _Stop, text: str, err: Optional[str], tr: Optional[Transcript] = None) -> bool:
        """The ONLY place a final is emitted. Idempotent per stop."""
        with self._lock:
            if st.emitted:
                return False
            st.emitted = True
            self._pending.pop(st.id, None)
            self.stats.finals += 1
            self.finals.append((st.id, text))
            del self.finals[:-50]
        st.done.set()
        if err:
            self.stats.errors += 1
            self._say(error=err)
        self._record(st, text, err, tr)
        self._say(final=text)
        return True

    def _record(self, st: _Stop, text: str, err: Optional[str], tr: Optional[Transcript]) -> None:
        """Log the PTT utterance as a Decision (route ptt, never IGNORE)."""
        try:
            reasons = [Reason("ptt", "ptt", 1.0, st.why)]
            feats: dict[str, float] = {"asr.dur": round(st.audio_s, 3)}
            if not text:
                reasons.append(Reason("empty", "ptt", 0.0, err or ""))
                if err and "timed out" in err:
                    reasons.append(Reason("decode_timeout", "ptt", 0.0, err))
            elif self._is_hallucination(text):
                reasons.append(Reason("hallucination", "ptt", 0.0, "bypassed for ptt"))
                feats["hall.p"] = 1.0
            lang = tr.lang if tr is not None else ""
            now = self.ctx.clock.now()
            d = make_decision(
                st.id + _ID_BASE, Verdict.ACT if text else Verdict.WAKE_ONLY, p=1.0, text=text,
                lang=lang, route="ptt", reasons=reasons, feats=feats, phase="ptt",
                mode="", latency_ms=int(max(0.0, now - st.t_stop) * 1000), t=now)
            self.ctx.log.emit(d)
        except Exception:  # noqa: BLE001
            self.stats.errors += 1
        self._log("ptt_final", stop=st.id, text=text, err=err or "")

    def _is_hallucination(self, text: str) -> bool:
        """Logging only: PTT never drops. The pipeline may set hall_check to a
        callable(text)->bool (e.g. HallucinationFilter.in_bag); siblings are
        never imported from here."""
        fn = self.hall_check
        try:
            return bool(fn is not None and fn(text))
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------- cancel
    def cancel(self) -> bool:
        """Drop the running session: no final. Pending stops are unaffected."""
        with self._lock:
            s = self._sess
            self._ack_auto = False
            if s is None:
                return False
            self._sess = None
            self._gen += 1
            s.buf = bytearray()
            self.stats.cancels += 1
        self._fire(Event.ptt_cancel, "ptt_cancel")
        self._say(listening=False)
        self._log("ptt_cancel", gen=s.gen)
        return True

    # ------------------------------------------------------------- thread
    def _ensure_thread(self) -> None:
        # under the lock: _run() deregisters itself under the same lock, so a
        # start() can never see a tick thread that has already decided to exit
        with self._lock:
            t = self._thread
            if t is not None and t.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="ptt-tick", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        idle_since: Optional[float] = None
        while not self._closed.wait(_POLL_S):
            try:
                if self._sess is None:
                    idle_since = idle_since if idle_since is not None else self.ctx.clock.now()
                    if self.ctx.clock.now() - idle_since > 1.0:
                        with self._lock:
                            if self._sess is None:  # restarted by the next start()
                                if self._thread is threading.current_thread():
                                    self._thread = None
                                return
                        idle_since = None
                    continue
                idle_since = None
                self.tick()
            except Exception:  # noqa: BLE001 - a bad tick must never kill the loop
                self.stats.errors += 1

    # --------------------------------------------------------- lifecycle
    def reset(self) -> None:
        """Supervisor hook: drop any session, never blocks."""
        self.cancel()

    def shutdown(self) -> None:
        self._closed.set()
        self.cancel()

    def health(self) -> Health:
        c = {k: int(v) for k, v in vars(self.stats).items()}
        c["pending"] = len(self._pending)
        c["recording"] = int(self._sess is not None)
        return Health(True, "recording" if self._sess is not None else "idle",
                      self.ctx.clock.now(), c)

    def snapshot(self) -> dict:
        return {"recording": self.recording, "gen": self._gen, "pending": self.pending,
                "audio_s": round(self.audio_s(), 2), **vars(self.stats)}


def _is_silent(pcm: bytes, rms_floor: float = 12.0) -> bool:
    """True for (near) digital silence: RMS below ~-68 dBFS. A real microphone
    noise floor is far above this, so a quiet-but-live room is never skipped."""
    n = len(pcm) & ~1
    if n == 0:
        return True
    a = array.array("h")
    a.frombytes(pcm[:n])
    if sys.byteorder == "big":
        a.byteswap()
    step = max(1, len(a) // 16000)          # at most ~16k samples looked at
    v = a[::step]
    return (sum(x * x for x in v) / len(v)) ** 0.5 < rms_floor


def _text_of(res: Any) -> str:
    if isinstance(res, Transcript):
        return (res.text or "").strip() if res.ok else ""
    if isinstance(res, str):
        return res.strip()
    return ""


@register("ptt")
def _make(ctx: Ctx) -> PttController:
    return PttController(ctx)
