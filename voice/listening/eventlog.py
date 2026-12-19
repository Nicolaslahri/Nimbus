"""EventLog: explains every accept/ignore decision, and never blocks or raises.

Sink implementation with four outputs:

1. in-memory ring (queryable: recent / find / why / last_ignored),
2. append-only JSONL file with size rotation (Decision.to_json + ts, v, audio_ref),
3. optional clip store (16 kHz wav of ignored/ASK utterances, off by default),
4. counters (per verdict / reason / phase timeout, forced idles, restarts, drops).

Design rules:
* emit() is O(1), takes no I/O and never raises. One daemon writer thread (started
  lazily, healed if it dies) does all disk work.
* The write queue is bounded (1000). Overflow drops the OLDEST item and counts it.
* Any disk error disables the file/clip sinks for 60 s (by the injected clock);
  the ring and counters keep working.
* Non-utterance events (forced idle, decode timeout, queue drop, stale) are logged
  as Decisions with route "none" via event() or through the bus.
* Feedback (bus topic "feedback" {utt_id, label}) is appended as a follow-on line
  {"kind": "feedback", ...}; earlier lines are never rewritten.

Stdlib only. No threads or I/O at import.
"""
from __future__ import annotations

import collections
import json
import os
import shlex
import sys
import threading
import wave
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from .core import (Config, Ctx, Decision, Dirs, Health, LOG_VERSION,
                   Reason, RealClock, Verdict, log_line, make_decision, register, SR)

__all__ = ["EventLog", "FEEDBACK_LABELS", "REASON_PHRASES", "explain", "iter_log",
           "QUEUE_MAX", "DISABLE_S"]

QUEUE_MAX = 1000
DISABLE_S = 60.0
PENDING_AUDIO_MAX = 16
KEEP_ROTATED = 3
FEEDBACK_LABELS = ("wrong_ignore", "wrong_accept")
_KIND_LABEL = {"ignored": "wrong_ignore", "wrong": "wrong_accept"}

# Reason code -> human phrase. {d} is replaced by the reason detail (if any).
REASON_PHRASES: dict[str, str] = {
    "wake_text": "the wake word was in the transcript",
    "wake_hit": "the wake-word detector fired",
    "followup_open": "a follow-up window was open",
    "followup_expired": "the follow-up window had already closed",
    "cmd_like": "it sounded like a command",
    "other_addressee": "it was addressed to someone else",
    "incomplete": "it was an unfinished sentence",
    "hallucination": "it looked like a speech-to-text hallucination",
    "hint_echo": "it just echoed the recognizer's prompt hint",
    "tts_echo": "it was Nimbus's own voice coming back through the mic",
    "play_corr": "it matched audio playing on the speakers (TV, music or video)",
    "spk_low": "the voice did not match the enrolled speaker",
    "spk_high": "the voice matched the enrolled speaker",
    "call_mode": "a call was in progress",
    "media_mode": "media was playing",
    "low_conf": "recognition confidence was low",
    "too_short": "it was too short",
    "empty": "no speech was recognized",
    "stale": "it arrived too late to be useful",
    "barge_word": "it contained an interrupt word",
    "ptt": "push-to-talk was held",
    "llm_yes": "the intent check said it was for Nimbus",
    "llm_no": "the intent check said it was not for Nimbus",
    "user_corrected": "you corrected an earlier decision",
    "queue_drop": "a queued item was dropped because the queue was full",
    "decode_timeout": "speech recognition timed out",
    "forced_idle": "the listener was forced back to idle",
    "enrolling": "it was used to learn your voice",
}

# Codes that describe a system event rather than a judgement about speech.
_SYSTEM_CODES = frozenset({"queue_drop", "decode_timeout", "forced_idle", "stale"})

_VERB = {
    Verdict.ACT: "Acted on",
    Verdict.ASK: "Asked you to confirm",
    Verdict.IGNORE: "Ignored",
    Verdict.INTERRUPT: "Interrupted for",
    Verdict.WAKE_ONLY: "Heard only the wake word in",
}


def _phrase(r: Reason) -> str:
    base = REASON_PHRASES.get(r.code, r.code.replace("_", " "))
    if r.detail:
        return f"{base} ({r.detail})"
    return base


def explain(d: Decision, mark: Optional[str] = None) -> str:
    """One plain-English sentence for a Decision, built only from its reasons."""
    rs = sorted(d.reasons, key=lambda r: -abs(r.weight))[:3]
    why = "; ".join(_phrase(r) for r in rs) if rs else "no reason was recorded"
    codes = {r.code for r in d.reasons}
    if d.route == "none" and (codes & _SYSTEM_CODES or not d.text):
        s = f"System event: {why}."
        if d.utt_id:
            s = f"System event for #{d.utt_id}: {why}."
    else:
        text = d.text.strip() or "(no speech)"
        s = f'{_VERB.get(d.verdict, "Handled")} "{text}" (p={d.p:.2f}): {why}.'
    if mark:
        s += f" You marked this {mark}."
    return s


def iter_log(path, include_rotated: bool = False) -> Iterator[dict]:
    """Yield records from a JSONL log, oldest first, skipping malformed lines."""
    p = Path(os.path.expanduser(str(path)))
    files = []
    if include_rotated:
        files = [Path(f"{p}.{i}") for i in range(KEEP_ROTATED, 0, -1)]
    files.append(p)
    for f in files:
        try:
            fh = open(f, "r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec


class EventLog:
    """Decision sink. See module docstring."""

    name = "eventlog"

    def __init__(self, cfg: Any = None, *, clock=None, bus=None, dirs: Optional[Dirs] = None,
                 path=None, clip_dir=None, sync: Optional[bool] = None,
                 keep_audio: Optional[bool] = None, max_bytes: Optional[int] = None,
                 ring: Optional[int] = None, queue_max: int = QUEUE_MAX):
        full = cfg if hasattr(cfg, "log") else None
        lcfg = cfg.log if full is not None else (cfg if cfg is not None else Config().log)
        self.clock = clock or RealClock()
        self.bus = bus
        self.dirs = dirs
        self.path = Path(os.path.expanduser(str(path if path is not None else lcfg.path)))
        self.max_bytes = int(max_bytes if max_bytes is not None
                             else max(1, float(lcfg.max_mb)) * 1024 * 1024)
        self.keep_audio = bool(keep_audio if keep_audio is not None
                               else getattr(lcfg, "keep_audio", False))
        self.clip_ring = int(getattr(lcfg, "clip_ring", 100))
        if clip_dir is not None:
            self.clip_dir = Path(os.path.expanduser(str(clip_dir)))
        else:
            base = dirs.cache if dirs is not None else Dirs.default(
                "win" if os.name == "nt" else "linux").cache
            self.clip_dir = Path(base) / "nimbus" / "clips"
        self.sync = bool(sync if sync is not None
                         else (full.test.sync if full is not None else False))
        self._ring: collections.deque = collections.deque(
            maxlen=max(1, int(ring if ring is not None else lcfg.ring)))
        self._queue: collections.deque = collections.deque()
        self._queue_max = max(1, int(queue_max))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._busy = 0
        self._closed = False
        self._thread: Optional[threading.Thread] = None
        self._pending_pcm: collections.OrderedDict = collections.OrderedDict()
        self._refs: dict[int, str] = {}
        self._marks: dict[int, str] = {}
        self._unsubs: list[Callable[[], None]] = []
        # file state (touched by writer / sync path only)
        self._fh = None
        self._size = 0
        self._io_lock = threading.Lock()
        self._disabled_until = 0.0
        self._clips: collections.deque = collections.deque()
        self._clips_scanned = False
        self.last_error = ""
        self.c: dict[str, Any] = {
            "total": 0, "verdicts": {}, "reasons": {}, "phase_timeouts": {},
            "forced_idles": 0, "decode_timeouts": 0, "queue_drops": 0, "restarts": 0,
            "faults": 0, "log_overflow": 0, "written": 0, "rotations": 0,
            "disk_errors": 0, "file_skipped": 0, "clips": 0, "emit_errors": 0,
            "feedback": {}, "feedback_unknown": 0,
        }
        if bus is not None:
            self.attach(bus)

    # ------------------------------------------------------------------ factory
    @classmethod
    def from_ctx(cls, ctx: Ctx, **kw) -> "EventLog":
        return cls(ctx.cfg, clock=ctx.clock, bus=kw.pop("bus", ctx.bus), dirs=ctx.dirs, **kw)

    # ------------------------------------------------------------------ emit
    def emit(self, d: Decision, utt=None) -> None:
        """Record a decision. Non-blocking, never raises. utt is optional: pass the
        Utterance to let an ignored/ASK clip be stored (when keep_audio is on)."""
        try:
            self._emit(d, utt)
        except Exception as e:  # pragma: no cover - defensive
            try:
                self.c["emit_errors"] += 1
                self.last_error = f"emit: {e!r}"
            except Exception:
                pass

    def offer_audio(self, utt) -> None:
        """Remember an utterance's PCM (bounded) so emit() can store its clip. No-op
        unless keep_audio is on."""
        if not self.keep_audio:
            return
        try:
            with self._lock:
                self._pending_pcm[int(utt.id)] = bytes(utt.pcm)
                while len(self._pending_pcm) > PENDING_AUDIO_MAX:
                    self._pending_pcm.popitem(last=False)
        except Exception:
            pass

    def _emit(self, d: Decision, utt) -> None:
        ts = self.clock.wall()
        codes = d.codes()
        pcm = None
        ref = None
        with self._lock:
            if self._closed:
                return
            self._count(d, codes)
            self._ring.append(d)
            p = self._pending_pcm.pop(d.utt_id, None)
            if utt is not None and self.keep_audio and getattr(utt, "id", None) == d.utt_id:
                p = bytes(utt.pcm)
            if (self.keep_audio and p and d.verdict in (Verdict.IGNORE, Verdict.ASK)
                    and d.route != "none"):
                pcm = p
                ref = str(self.clip_dir / f"utt{d.utt_id}-{int(ts * 1000)}.wav")
                self._refs[d.utt_id] = ref
                if len(self._refs) > 4 * self._ring.maxlen:
                    for k in list(self._refs)[: len(self._refs) // 2]:
                        self._refs.pop(k, None)
            self._enqueue_locked(("dec", d, ts, pcm, ref))
        self._kick()

    def _count(self, d: Decision, codes) -> None:
        c = self.c
        c["total"] += 1
        v = d.verdict.value
        c["verdicts"][v] = c["verdicts"].get(v, 0) + 1
        for code in set(codes):
            c["reasons"][code] = c["reasons"].get(code, 0) + 1
        if "forced_idle" in codes:
            c["forced_idles"] += 1
        if "decode_timeout" in codes:
            c["decode_timeouts"] += 1
        if "queue_drop" in codes:
            c["queue_drops"] += 1

    def _enqueue_locked(self, item) -> None:
        if len(self._queue) >= self._queue_max:
            self._queue.popleft()
            self.c["log_overflow"] += 1
        self._queue.append(item)
        self._cond.notify()

    def _kick(self) -> None:
        if self.sync:
            self._drain_once()
            return
        self._ensure_thread()

    # ------------------------------------------------------------------ events
    def event(self, code: str, detail: str = "", *, utt_id: int = 0, phase: str = "",
              mode: str = "", stage: str = "eventlog") -> Decision:
        """Log a non-utterance event as a route-'none' Decision."""
        d = make_decision(utt_id, Verdict.IGNORE, route="none",
                          reasons=(Reason(code, stage, 1.0, detail),),
                          phase=phase, mode=mode, t=self.clock.now())
        self.emit(d)
        return d

    # ------------------------------------------------------------------ bus
    def attach(self, bus) -> None:
        self.bus = bus
        self.detach()
        for topic, fn in (("feedback", self._on_feedback), ("phase.changed", self._on_phase),
                          ("job.state", self._on_job), ("fault", self._on_fault)):
            try:
                self._unsubs.append(bus.subscribe(topic, fn))
            except Exception:
                pass

    def detach(self) -> None:
        for u in self._unsubs:
            try:
                u()
            except Exception:
                pass
        self._unsubs = []

    def _on_feedback(self, p: dict) -> None:
        try:
            label, uid = str(p.get("label", "")), p.get("utt_id")
            if not label and p.get("kind") in _KIND_LABEL:
                # shell form "feedback ignored|wrong": mark the latest matching decision
                label = _KIND_LABEL[p["kind"]]
                want = ((Verdict.IGNORE,) if label == "wrong_ignore"
                        else (Verdict.ACT, Verdict.ASK, Verdict.INTERRUPT))
                with self._lock:
                    hit = [d for d in self._ring if d.verdict in want and d.route != "none"]
                uid = hit[-1].utt_id if hit else None
                if uid is None:
                    with self._lock:
                        self.c["feedback_unknown"] += 1
                    return
            self.feedback(int(uid or 0), label)
        except Exception:
            self.c["emit_errors"] += 1

    def _on_phase(self, p: dict) -> None:
        why = str(p.get("why", ""))
        old = str(p.get("old", ""))
        if why == "timeout":
            with self._lock:
                pt = self.c["phase_timeouts"]
                pt[old] = pt.get(old, 0) + 1
            if old == "recover":
                self.event("forced_idle", f"recover timed out in {old}", phase=old)
        elif why.startswith("forced_idle") or why == "forced_idle":
            self.event("forced_idle", f"from {old}", phase=old)

    def _on_job(self, p: dict) -> None:
        reason = str(p.get("reason", ""))
        if reason == "queue_drop":
            self.event("queue_drop", f"job {p.get('id')}", utt_id=int(p.get("id") or 0))
        elif reason == "deadline":
            self.event("stale", f"job {p.get('id')} exceeded its deadline",
                       utt_id=int(p.get("id") or 0))

    def _on_fault(self, p: dict) -> None:
        text = " ".join(str(p.get(k, "")) for k in ("kind", "action", "why")).lower()
        with self._lock:
            self.c["faults"] += 1
            if p.get("restart") or "restart" in text:
                self.c["restarts"] += 1

    def note_restart(self) -> None:
        with self._lock:
            self.c["restarts"] += 1

    # ------------------------------------------------------------------ feedback
    def feedback(self, utt_id: int, label: str) -> bool:
        """Mark a decision. Returns False for an unknown label. Append-only."""
        if label not in FEEDBACK_LABELS:
            with self._lock:
                self.c["feedback_unknown"] += 1
            return False
        ts = self.clock.wall()
        with self._lock:
            if self._marks.get(utt_id) == label:       # same label twice (shell + adapt): once
                return True
            self._marks[utt_id] = label
            if len(self._marks) > 4 * self._ring.maxlen:
                for k in list(self._marks)[: len(self._marks) // 2]:
                    self._marks.pop(k, None)
            fb = self.c["feedback"]
            fb[label] = fb.get(label, 0) + 1
            rec = {"v": LOG_VERSION, "kind": "feedback", "utt_id": utt_id, "label": label,
                   "ts": ts}
            ref = self._refs.get(utt_id)
            if ref:
                rec["audio_ref"] = ref
            self._enqueue_locked(("raw", rec))
        self._kick()
        return True

    def mark_of(self, utt_id: int) -> Optional[str]:
        with self._lock:
            return self._marks.get(utt_id)

    # ------------------------------------------------------------------ queries
    def recent(self, n: int = 10, verdict=None) -> list[Decision]:
        v = self._verdict(verdict)
        with self._lock:
            items = list(self._ring)
        if v is not None:
            items = [d for d in items if d.verdict is v]
        return items[-n:] if n > 0 else []

    def find(self, utt_id: int) -> list[Decision]:
        with self._lock:
            return [d for d in self._ring if d.utt_id == utt_id]

    def last_ignored(self) -> Optional[Decision]:
        r = self.recent(1, Verdict.IGNORE)
        return r[0] if r else None

    def why(self, n: int = 1, verdict=None, utt_id: Optional[int] = None) -> list[str]:
        """Sentences explaining the last n decisions (newest first)."""
        if utt_id is not None:
            ds = self.find(utt_id)[-n:]
        else:
            ds = self.recent(n, verdict)
        out = []
        for d in reversed(ds):
            out.append(explain(d, self.mark_of(d.utt_id)))
        return out

    def audio_ref(self, utt_id: int) -> Optional[str]:
        with self._lock:
            return self._refs.get(utt_id)

    @staticmethod
    def _verdict(v) -> Optional[Verdict]:
        if v is None or isinstance(v, Verdict):
            return v
        return Verdict(str(v).lower())

    # ------------------------------------------------------------------ replay
    def replay_args(self, utt_id: int) -> list[str]:
        """argv that replays a logged utterance through the harness."""
        ref = self.audio_ref(utt_id)
        base = [sys.executable or "python3", "-m", "voice.listening.harness"]
        if ref:
            return base + ["replay", "--wav", ref, "--utt-id", str(utt_id)]
        return base + ["replay", "--log", str(self.path), "--utt-id", str(utt_id)]

    def replay_cmd(self, utt_id: int) -> str:
        return " ".join(shlex.quote(a) for a in self.replay_args(utt_id))

    # ------------------------------------------------------------------ metrics
    def snapshot(self) -> dict:
        with self._lock:
            c = self.c
            snap = {k: (dict(v) if isinstance(v, dict) else v) for k, v in c.items()}
            snap["ring"] = len(self._ring)
            snap["queued"] = len(self._queue)
        snap["file_enabled"] = self.clock.now() >= self._disabled_until
        snap["keep_audio"] = self.keep_audio
        snap["last_error"] = self.last_error
        snap["path"] = str(self.path)
        return snap

    def summary(self) -> str:
        s = self.snapshot()
        v = s["verdicts"]
        parts = [f"{s['total']} decisions"]
        parts += [f"{k} {v[k]}" for k in sorted(v, key=lambda k: -v[k])]
        top = sorted(s["reasons"].items(), key=lambda kv: -kv[1])[:3]
        line = "listening log: " + ", ".join(parts)
        if top:
            line += " | top: " + ", ".join(f"{k} {n}" for k, n in top)
        line += (f" | forced_idle {s['forced_idles']} restarts {s['restarts']} "
                 f"drops {s['queue_drops'] + s['log_overflow']}")
        line += " | file ok" if s["file_enabled"] and not s["disk_errors"] else \
            (" | file off" if not s["file_enabled"] else f" | disk errors {s['disk_errors']}")
        return line

    # ------------------------------------------------------------------ lifecycle (Stage-like)
    def start(self, ctx: Optional[Ctx] = None) -> None:
        if ctx is not None and self.bus is None:
            self.attach(ctx.bus)
        with self._lock:
            self._closed = False
        if not self.sync:
            self._ensure_thread()

    def stop(self) -> None:
        self.close()

    def reset(self) -> None:
        with self._lock:
            self._ring.clear()
            self._pending_pcm.clear()

    def health(self) -> Health:
        s = self.snapshot()
        t = self._thread
        alive = self.sync or (t is not None and t.is_alive())
        ok = not self._closed and s["file_enabled"]
        state = "closed" if self._closed else ("ok" if ok else "file_disabled")
        if not alive and not self._closed and not self.sync and s["queued"]:
            state = "writer_dead"
            ok = False
        return Health(ok, state, self.clock.now(),
                      {"total": s["total"], "queued": s["queued"],
                       "overflow": s["log_overflow"], "disk_errors": s["disk_errors"]})

    def flush(self, timeout: float = 2.0) -> bool:
        """Wait (bounded, real time) until the queue is written. True if drained."""
        if self.sync:
            self._drain_once()
            return True
        self._ensure_thread()
        end = _real_now() + max(0.0, timeout)
        with self._cond:
            while self._queue or self._busy:
                left = end - _real_now()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.05))
        return True

    def close(self, timeout: float = 2.0) -> None:
        self.detach()
        self.flush(timeout)
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
        if self._io_lock.acquire(timeout=timeout):      # a writer hung on a dead disk must not hang close()
            try:
                self._close_fh()
            finally:
                self._io_lock.release()

    # ------------------------------------------------------------------ writer
    def _ensure_thread(self) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            return
        with self._lock:
            t = self._thread
            if self._closed or (t is not None and t.is_alive()):
                return
            t = threading.Thread(target=self._run, name="nimbus-eventlog", daemon=True)
            try:
                t.start()
            except Exception:
                self.c["emit_errors"] += 1
                return
            self._thread = t

    def _run(self) -> None:
        while True:
            with self._cond:
                if not self._queue and not self._closed:
                    self._cond.wait(1.0)
                if self._closed and not self._queue:
                    return
            try:
                self._drain_once()
            except Exception as e:  # never die
                self.last_error = f"writer: {e!r}"
            with self._cond:
                self._cond.notify_all()

    def _drain_once(self) -> None:
        with self._lock:
            if not self._queue:
                return
            items = list(self._queue)
            self._queue.clear()
            self._busy += 1
        try:
            with self._io_lock:
                for it in items:
                    try:
                        self._write_item(it)
                    except Exception as e:
                        self._disk_error(e)
                self._flush_fh()
        finally:
            with self._cond:
                self._busy -= 1
                self._cond.notify_all()

    def _file_ok(self) -> bool:
        return self.clock.now() >= self._disabled_until

    def _disk_error(self, e: BaseException) -> None:
        self.c["disk_errors"] += 1
        self.last_error = f"disk: {e!r}"
        self._disabled_until = self.clock.now() + DISABLE_S
        self._close_fh()

    def _write_item(self, it) -> None:
        if it[0] == "dec":
            _, d, ts, pcm, ref = it
            rec = log_line(d, ts)
            if ref:
                rec["audio_ref"] = ref
            if pcm is not None and ref and self._file_ok():
                self._save_clip(Path(ref), pcm)
        else:
            rec = it[1]
        if not self._file_ok():
            self.c["file_skipped"] += 1
            return
        line = (json.dumps(rec, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        self._append(line)

    def _append(self, line: bytes) -> None:
        if self._fh is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(self.path, "ab")
            try:
                self._size = os.path.getsize(self.path)
            except OSError:
                self._size = 0
        if self._size > 0 and self._size + len(line) > self.max_bytes:
            self._rotate()
            self._fh = open(self.path, "ab")
            self._size = 0
        self._fh.write(line)
        self._size += len(line)
        self.c["written"] += 1

    def _rotate(self) -> None:
        self._close_fh()
        p = self.path
        last = Path(f"{p}.{KEEP_ROTATED}")
        try:
            last.unlink()
        except FileNotFoundError:
            pass
        for i in range(KEEP_ROTATED - 1, 0, -1):
            src = Path(f"{p}.{i}")
            if src.exists():
                os.replace(src, Path(f"{p}.{i + 1}"))
        os.replace(p, Path(f"{p}.1"))
        self.c["rotations"] += 1

    def _flush_fh(self) -> None:
        if self._fh is not None:
            try:
                self._fh.flush()
            except Exception as e:
                self._disk_error(e)

    def _close_fh(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass

    def _save_clip(self, path: Path, pcm: bytes) -> None:
        if not self._clips_scanned:
            self._clips_scanned = True
            try:
                old = sorted(self.clip_dir.glob("utt*.wav"), key=lambda p: p.stat().st_mtime)
                self._clips.extend(old)
            except OSError:
                pass
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SR)
            w.writeframes(pcm)
        self._clips.append(path)
        self.c["clips"] += 1
        while len(self._clips) > max(1, self.clip_ring):
            old = self._clips.popleft()
            try:
                old.unlink()
            except OSError:
                pass

    def reenable(self) -> None:
        """Clear a disk-error cooldown (e.g. after the user freed space)."""
        self._disabled_until = 0.0


def _real_now() -> float:
    import time
    return time.monotonic()


@register("eventlog")
def _factory(ctx: Ctx) -> EventLog:
    return EventLog.from_ctx(ctx)
