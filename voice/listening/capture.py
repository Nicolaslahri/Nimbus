"""Supervised microphone capture: the only thing the pipeline touches for audio.

    source (parec / sounddevice / injected)  ->  reader thread  ->  Ring  ->  frames()

Design rules
  * The reader never waits on a consumer. Frames go into a bounded drop-oldest
    Ring; a consumer that falls behind loses the oldest audio and its next
    frame carries F_GAP.
  * Opening the source, reading it and closing it can all block. None of that
    happens on the supervisor thread: opening and reading live in a reader
    thread per session, closing happens in a throwaway thread. If a reader
    hangs, the supervisor abandons it (its output is ignored from then on) and
    opens a fresh session. The supervisor thread itself never exits.
  * Failures (EOF, exception, stall, underrun, device.changed) close the
    source, wait BACKOFF_S (0.25, 0.5, 1, 2, 5 s; reset after 60 s healthy) and
    reopen. Five failures inside 60 s means "degraded": health().ok is False,
    a fault{capture} event is published, and retries continue every 5 s
    forever.
  * Frames are re-stamped here (seq/t from ctx.clock) so the whole listening
    stack, TTS and AEC alignment included, shares one timeline. Source gaps
    and reopen downtime show up as seq jumps plus F_GAP.
  * Time is read only from ctx.clock; waiting uses short real-time polls so
    FakeClock tests can drive backoff by advancing the clock.

Bus: publishes "status" {component, text, ok} ("mic: reconnecting", "mic: ok",
"mic: unavailable, retrying", "mic: silent (muted?)") and "fault" {component:
"capture", ...}; subscribes to "device.changed".
"""
from __future__ import annotations

import collections
import importlib
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Optional

from .core import (BACKOFF_S, BYTES_PER_SECOND, FRAME_BYTES, FRAME_MS, F_GAP, Ctx,
                   Frame, Health, StageBase, register)

__all__ = ["Capture", "Ring", "CaptureStall"]

FRAME_S = FRAME_MS / 1000.0
POLL_S = 0.01                 # real-time poll of the supervisor
WINDOW_S = 5.0                # frame-clock check window
WINDOW_MIN_RATIO = 0.90
FAIL_WINDOW_S = 60.0
FAIL_MAX = 5
HEALTHY_RESET_S = 60.0
DEGRADED_CLEAR_S = 2.0        # streaming this long clears degraded
FIRST_FRAME_GRACE = 3.0       # x stall_s, devices are slow to open
DEAD_AIR_S = 10.0             # continuous digital silence before a status note
CLOSE_JOIN_S = 0.5
MAX_ZOMBIES = 12              # abandoned readers still alive; past this, stop spawning more
_ZERO_FRAME = bytes(FRAME_BYTES)


class CaptureStall(RuntimeError):
    """A source may raise this when its own read timed out. Treated like any error."""


# --------------------------------------------------------------------------
# Ring
# --------------------------------------------------------------------------
class Ring:
    """Bounded drop-oldest store of recent frames. Thread-safe.

    Used for pre-roll (last), TTS/AEC alignment (since, since_t) and the
    consumer cursor (read_next).
    """

    def __init__(self, seconds: float = 10.0):
        self.cap_bytes = max(FRAME_BYTES, int(seconds * BYTES_PER_SECOND))
        self._dq: collections.deque[Frame] = collections.deque()
        self._bytes = 0
        self._cv = threading.Condition(threading.Lock())
        self._next = 0                 # one past the newest seq written
        self._evicted = -1             # highest seq ever dropped
        self.written = 0
        self.evictions = 0

    # -- writing ------------------------------------------------------
    def write(self, f: Frame) -> int:
        """Append a frame, dropping the oldest to stay in budget. Returns drops."""
        dropped = 0
        with self._cv:
            self._dq.append(f)
            self._bytes += len(f.pcm)
            self.written += 1
            while self._bytes > self.cap_bytes and len(self._dq) > 1:
                old = self._dq.popleft()
                self._bytes -= len(old.pcm)
                self._evicted = old.seq
                dropped += 1
            self.evictions += dropped
            self._next = f.seq + 1
            self._cv.notify_all()
        return dropped

    def clear(self) -> None:
        with self._cv:
            if self._dq:
                self._evicted = max(self._evicted, self._dq[-1].seq)
            self._dq.clear()
            self._bytes = 0
            self._cv.notify_all()

    def wake(self) -> None:
        with self._cv:
            self._cv.notify_all()

    # -- reading ------------------------------------------------------
    @property
    def next_seq(self) -> int:
        return self._next

    @property
    def oldest_seq(self) -> Optional[int]:
        with self._cv:
            return self._dq[0].seq if self._dq else None

    @property
    def nbytes(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._dq)

    def last(self, seconds: float) -> bytes:
        """The most recent `seconds` of audio as pcm. Missing frames (source
        gaps, reopen downtime) are filled with silence so the timeline holds.
        Returns less if the ring does not hold that much."""
        want = int(seconds * BYTES_PER_SECOND) & ~1
        if want <= 0:
            return b""
        parts: list[bytes] = []
        got = 0
        with self._cv:
            prev: Optional[int] = None
            for f in reversed(self._dq):
                if prev is not None and prev - f.seq > 1:
                    pad = min((prev - f.seq - 1) * FRAME_BYTES, want - got)
                    if pad > 0:
                        parts.append(bytes(pad))
                        got += pad
                if got >= want:
                    break
                parts.append(f.pcm)
                got += len(f.pcm)
                prev = f.seq
        pcm = b"".join(reversed(parts))
        return pcm[-want:] if len(pcm) > want else pcm

    def since(self, seq: int) -> list[Frame]:
        """Frames with f.seq >= seq, oldest first."""
        out: list[Frame] = []
        with self._cv:
            for f in reversed(self._dq):
                if f.seq < seq:
                    break
                out.append(f)
        out.reverse()
        return out

    def since_t(self, t: float) -> list[Frame]:
        """Frames with f.t >= t (capture timeline = ctx.clock), oldest first."""
        out: list[Frame] = []
        with self._cv:
            for f in reversed(self._dq):
                if f.t < t:
                    break
                out.append(f)
        out.reverse()
        return out

    def read_next(self, cursor: int, timeout: float) -> tuple[Optional[Frame], bool]:
        """First frame with seq >= cursor, waiting up to `timeout` real seconds.
        Second value is True if frames at/after the cursor were already dropped."""
        end = time.monotonic() + max(0.0, timeout)
        with self._cv:
            while True:
                cand: Optional[Frame] = None
                for f in reversed(self._dq):
                    if f.seq >= cursor:
                        cand = f
                    else:
                        break
                if cand is not None:
                    return cand, self._evicted >= cursor
                left = end - time.monotonic()
                if left <= 0:
                    return None, False
                self._cv.wait(left)


# --------------------------------------------------------------------------
# Session bookkeeping
# --------------------------------------------------------------------------
@dataclass(eq=False)
class _Sess:
    gen: int
    opened_at: float
    last_rx: float
    src: Any = None
    thread: Optional[threading.Thread] = None
    ended: Optional[tuple] = None           # (kind, exception | None)
    abandoned: bool = False
    first_t: Optional[float] = None         # clock time of first frame
    win_start: Optional[float] = None
    win_bytes: int = 0
    src_prev: Optional[int] = None
    carry: bytes = b""
    anchor_t: float = 0.0
    anchor_seq: int = 0
    zero_run: int = 0
    dead_noted: bool = False
    frames: int = 0


# --------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------
@register("capture")
class Capture(StageBase):
    """Supervised capture facade. See module docstring."""

    name = "capture"

    def __init__(self, ctx: Optional[Ctx] = None, source: Any = None,
                 source_factory: Optional[Callable[[], Any]] = None):
        super().__init__(ctx)
        if source_factory is None and source is not None:
            if hasattr(source, "frames"):
                source_factory = lambda s=source: s          # noqa: E731
            elif callable(source):
                source_factory = source
        self._factory = source_factory
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._zombies: list[threading.Thread] = []
        self.ring = Ring()
        self._sess: Optional[_Sess] = None
        self._gen = 0
        # sequence / timeline
        self._next_seq = 0
        self._had_frames = False
        self._last_frame_t = 0.0
        # failure accounting
        self._failures: collections.deque[float] = collections.deque()
        self._consecutive = 0
        self._retry_at = 0.0
        self._degraded = False
        self._state = "stopped"
        self._reopen_req: Optional[str] = None
        self._status_text: Optional[str] = None
        self._unsub: Optional[Callable[[], None]] = None
        self.backoffs: list[float] = []          # every backoff chosen, for tests/diagnosis
        self.last_error: str = ""

    # -- Stage --------------------------------------------------------
    def start(self, ctx: Ctx) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive() and not self._stop_evt.is_set():
                self.ctx = ctx
                return
            super().start(ctx)
            self.ring = Ring(float(ctx.cfg.audio.ring_s or 10))
            self._stop_evt = threading.Event()
            self._retry_at = ctx.clock.now()
            self._state = "starting"
            self._sess = None
            self._failures.clear()
            self._consecutive = 0
            self._degraded = False
            self._reopen_req = None
            stale = max(5.0, 3.0 * float(ctx.cfg.audio.stall_s))
            ctx.beats.register(self.name, stale, self.restart)
            ctx.beats.pause(self.name)                 # until the first frame arrives
            try:
                self._unsub = ctx.bus.subscribe("device.changed", self._on_device)
            except Exception:
                self._unsub = None
            self._thread = threading.Thread(target=self._run, args=(self._stop_evt,),
                                            name="nimbus-capture", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        evt = self._stop_evt
        evt.set()
        self.ring.wake()
        with self._lock:
            sess, self._sess = self._sess, None
            self._state = "stopped"
        if sess:
            self._end_session(sess)
        t = self._thread
        if t and t is not threading.current_thread():
            t.join(2.0)
        if self._unsub:
            try:
                self._unsub()
            except Exception:
                pass
            self._unsub = None
        if self.ctx is not None:
            try:
                self.ctx.beats.unregister(self.name)
            except Exception:
                pass
        super().stop()

    def reset(self) -> None:
        """Forget failure history so the next hiccup starts from the short
        backoff. Does not touch the open source; returns immediately."""
        with self._lock:
            self._failures.clear()
            self._consecutive = 0
            s = self._sess
            if s is not None and s.first_t is not None:
                # restart the underrun window; clearing it to None would switch the
                # underrun check off for the rest of this session
                s.win_start, s.win_bytes = self.ctx.clock.now() if self.ctx else None, 0

    def restart(self, level: int = 1) -> None:
        """Supervisable hook. 0 = reset, 1+ = drop the source and reopen."""
        if level <= 0:
            self.reset()
            return
        if level >= 2:
            self.reset()
        with self._lock:
            self._reopen_req = "restart"
            if self._sess is None:
                self._retry_at = 0.0           # in backoff: do not wait it out

    def health(self) -> Health:
        with self._lock:
            c = dict(self.counters)
            c["consecutive_failures"] = self._consecutive
            c["ring_bytes"] = self.ring.nbytes
            c["zombie_readers"] = sum(1 for t in self._zombies if t.is_alive())
            ok = self._started and not self._degraded and self._state != "stopped"
            return Health(ok, self._state, self._last_beat, c)

    # -- consumer API -------------------------------------------------
    def frames(self, from_seq: Optional[int] = None) -> Iterator[Frame]:
        """Live frames, oldest first. Each call has its own cursor, starting at
        the next frame written (or from_seq). A frame that follows dropped
        audio carries F_GAP. Ends when the capture is stopped."""
        cursor = self.ring.next_seq if from_seq is None else from_seq
        while not self._stop_evt.is_set():
            f, lost = self.ring.read_next(cursor, 0.1)
            if f is None:
                continue
            if lost:
                self._inc("consumer_gaps")
                self._inc("consumer_dropped", max(1, f.seq - cursor))
                f = Frame(f.seq, f.t, f.pcm, f.flags | F_GAP)
            cursor = f.seq + 1
            yield f

    def tap(self, n_seconds: float) -> bytes:
        """The last n seconds of audio (silence-filled across gaps)."""
        return self.ring.last(n_seconds)

    def since(self, seq: int) -> list[Frame]:
        return self.ring.since(seq)

    # -- internals: helpers -------------------------------------------
    def _inc(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.counters[key] += n

    def _status(self, text: str, ok: bool) -> None:
        if text == self._status_text or self.ctx is None:
            return
        self._status_text = text
        try:
            self.ctx.bus.publish("status", {"component": self.name, "text": text, "ok": ok})
        except Exception:
            pass

    def _on_device(self, payload: dict) -> None:
        with self._lock:
            self.counters["device_changes"] += 1
            self._reopen_req = "device"

    def _make_source(self):
        if self._factory is not None:
            return self._factory()
        ctx = self.ctx
        mod, cls = ((".capture_win", "SoundDeviceSource") if ctx.platform == "win"
                    else (".capture_linux", "ParecSource"))
        try:
            klass = getattr(importlib.import_module(mod, __package__), cls)
        except (ImportError, AttributeError) as e:
            raise RuntimeError(f"capture backend {mod[1:]}.{cls} not available: {e}") from e
        last: Optional[TypeError] = None
        for args in ((ctx,), (ctx.cfg.audio,), ()):
            try:
                return klass(*args)
            except TypeError as e:
                last = e
        raise last                                  # type: ignore[misc]

    def _close_quiet(self, src: Any) -> None:
        """Close a source without ever blocking the caller for long."""
        if src is None:
            return

        def _c():
            try:
                src.close()
            except Exception:
                pass
        t = threading.Thread(target=_c, name="nimbus-capture-close", daemon=True)
        t.start()
        t.join(CLOSE_JOIN_S)

    def _end_session(self, sess: _Sess) -> None:
        with self._lock:
            sess.abandoned = True
            src = sess.src
        self._close_quiet(src)
        th = sess.thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(0.05)
            if th.is_alive():
                with self._lock:
                    self._zombies = [z for z in self._zombies if z.is_alive()] + [th]
                self._inc("abandoned_readers")
        ctx = self.ctx
        if ctx is not None:
            try:
                ctx.beats.pause(self.name)
            except Exception:
                pass

    # -- internals: reader thread -------------------------------------
    def _reader(self, sess: _Sess) -> None:
        ctx = self.ctx
        end: tuple = ("eof", None)
        try:
            try:
                ctx.fault.hit("capture.open")
                src = self._make_source()
            except BaseException as e:
                end = ("open_error", e)
                raise
            with self._lock:
                sess.src = src
                gone = sess.abandoned
            if gone:
                self._close_quiet(src)
                return
            for f in src.frames():
                if sess.abandoned:
                    break
                ctx.fault.hit("capture.read")
                if sess.abandoned:
                    break
                self._ingest(sess, f)
        except BaseException as e:
            if end[0] != "open_error":
                end = ("stall" if type(e).__name__ == "CaptureStall" else "error", e)
        with self._lock:
            if not sess.abandoned and sess.ended is None:
                sess.ended = end

    def _ingest(self, sess: _Sess, f: Frame) -> None:
        ctx = self.ctx
        now = ctx.clock.now()
        pcm = f.pcm
        if sess.carry:
            pcm = sess.carry + pcm
        n = len(pcm) // FRAME_BYTES
        sess.carry = pcm[n * FRAME_BYTES:]
        if n == 0:
            return
        gap = bool(f.flags & F_GAP)
        with self._lock:
            if sess.abandoned:
                return
            missing = 0
            if sess.src_prev is not None and f.seq > sess.src_prev + 1:
                missing, gap = f.seq - sess.src_prev - 1, True
            sess.src_prev = f.seq
            if sess.first_t is None:
                sess.first_t = now
                sess.win_start = now
                if self._had_frames:
                    missing += int(max(0.0, now - self._last_frame_t) / FRAME_S)
                    gap = True
                sess.anchor_t = now
                sess.anchor_seq = self._next_seq + missing
                self._on_first_frame()
            self._next_seq += missing
            flags0 = f.flags | (F_GAP if gap else 0)
            for i in range(n):
                seq = self._next_seq
                self._next_seq += 1
                t = sess.anchor_t + (seq - sess.anchor_seq) * FRAME_S
                chunk = pcm[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]
                dropped = self.ring.write(Frame(seq, t, chunk, flags0 if i == 0 else f.flags & ~F_GAP))
                if dropped:
                    self.counters["ring_overwrites"] += dropped
                if chunk == _ZERO_FRAME:
                    sess.zero_run += 1
                else:
                    if sess.dead_noted:
                        sess.dead_noted = False
                        self._status("mic: ok", True)
                    sess.zero_run = 0
            sess.frames += n
            sess.win_bytes += n * FRAME_BYTES
            sess.last_rx = now
            self._last_frame_t = now
            self._had_frames = True
            self.counters["frames"] += n
            self.counters["bytes"] += n * FRAME_BYTES
            if sess.zero_run * FRAME_S >= DEAD_AIR_S and not sess.dead_noted:
                sess.dead_noted = True
                self.counters["dead_air"] += 1
                self._status("mic: silent (muted?)", True)
        self.beat()

    def _on_first_frame(self) -> None:
        # called with self._lock held
        self._state = "degraded" if self._degraded else "running"
        self.counters["opens"] += 1
        if self._gen > 1:
            self.counters["reopens"] += 1
        try:
            self.ctx.beats.resume(self.name)
        except Exception:
            pass
        self._status("mic: ok", True)

    # -- internals: supervisor thread ---------------------------------
    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self._step(stop)
            except Exception as e:                  # the supervisor never dies
                self._inc("supervisor_errors")
                self.last_error = f"supervisor: {type(e).__name__}: {e}"
            stop.wait(POLL_S)

    def _backoff(self, count: bool) -> float:
        idx = min(self._consecutive, len(BACKOFF_S) - 1)
        if self._degraded:
            idx = len(BACKOFF_S) - 1
        if count:
            self._consecutive += 1
        return BACKOFF_S[idx]

    def _begin(self, now: float) -> None:
        with self._lock:
            live = sum(1 for t in self._zombies if t.is_alive())
            if live >= MAX_ZOMBIES:
                # Every abandoned reader is stuck inside the driver. More threads
                # would not help and would leak without bound: wait for one to die.
                self.counters["zombie_cap"] += 1
                self.last_error = f"{live} stuck readers, not opening another"
                self._retry_at = now + BACKOFF_S[-1]
                self._state = "degraded"
                self._degraded = True
                capped = True
            else:
                capped = False
        if capped:
            self._status("mic: unavailable, retrying", False)
            return
        with self._lock:
            self._gen += 1
            sess = _Sess(self._gen, now, now)
            self._sess = sess
        th = threading.Thread(target=self._reader, args=(sess,),
                              name=f"nimbus-capture-rd{sess.gen}", daemon=True)
        sess.thread = th
        th.start()

    def _fail(self, sess: _Sess, kind: str, exc: Optional[BaseException], now: float,
              count: bool = True) -> None:
        """Close the session and schedule the reopen."""
        self._end_session(sess)
        with self._lock:
            self._sess = None
            self.counters[kind] += 1
            if exc is not None:
                self.last_error = f"{kind}: {type(exc).__name__}: {exc}"
            else:
                self.last_error = kind
            if count:
                self.counters["failures"] += 1
                self._failures.append(now)
                while self._failures and now - self._failures[0] > FAIL_WINDOW_S:
                    self._failures.popleft()
                if len(self._failures) >= FAIL_MAX and not self._degraded:
                    self._degraded = True
                    self.counters["degraded_entries"] += 1
                    self._announce_degraded(kind)
            self._note_failure(kind, exc)
            delay = self._backoff(count)
            self.backoffs.append(delay)
            self._retry_at = now + delay
            self._state = "degraded" if self._degraded else "reconnecting"
            degraded = self._degraded
        self._status("mic: unavailable, retrying" if degraded else "mic: reconnecting", False)

    def _note_failure(self, kind: str, exc: Optional[BaseException]) -> None:
        """One line on stderr (voice-errors.log on Windows) per failure kind and message, so a mic that never opens
        leaves its reason behind. Counted per distinct text: the same failure repeating does not flood the log."""
        text = f"{kind}: {type(exc).__name__}: {exc}" if exc is not None else kind
        seen = self.__dict__.setdefault("_noted", {})
        n = seen[text] = seen.get(text, 0) + 1
        if n <= 2 or n % 50 == 0:
            try:
                sys.stderr.write(f"[nimbus-capture] mic failure #{n}: {text}\n")
                sys.stderr.flush()
            except Exception:
                pass

    def _announce_degraded(self, why: str) -> None:
        try:
            self.ctx.bus.publish("fault", {"component": self.name, "kind": "degraded",
                                           "why": why, "failures": len(self._failures)})
        except Exception:
            pass

    def _step(self, stop: threading.Event) -> None:
        ctx = self.ctx
        now = ctx.clock.now()
        with self._lock:
            sess = self._sess
            req, self._reopen_req = self._reopen_req, None
        if req and sess is not None:
            self._fail(sess, "device_change" if req == "device" else "restart_req",
                       None, now, count=False)
            return
        if sess is None:
            if now >= self._retry_at and not stop.is_set():
                self._begin(now)
            return
        with self._lock:
            ended = sess.ended
            first_t, last_rx = sess.first_t, sess.last_rx
            win_start, win_bytes = sess.win_start, sess.win_bytes
        if ended is not None:
            kind, exc = ended
            self._fail(sess, kind, exc, now)
            return
        grace = FIRST_FRAME_GRACE if first_t is None else 1.0
        limit = float(ctx.cfg.audio.stall_s) * grace
        if first_t is None:
            # A source that is slow to open on purpose (Windows: PortAudio import, a Bluetooth headset waking up, the
            # WASAPI start bound of 5 s) says how long it needs: 3 s killed every attempt before its first frame.
            try:
                limit = max(limit, float(getattr(sess.src, "first_frame_s", 0) or 0))
            except (TypeError, ValueError):
                pass
        if now - last_rx > limit:
            self._fail(sess, "stall", None, now)
            return
        if win_start is not None and now - win_start >= WINDOW_S:
            expected = (now - win_start) * BYTES_PER_SECOND
            if win_bytes < WINDOW_MIN_RATIO * expected:
                self._inc("underrun")
                self._fail(sess, "underrun_reopen", None, now)
                return
            with self._lock:
                # keep bytes that landed after the snapshot above; zeroing would
                # lose them and make the next window look short
                sess.win_start, sess.win_bytes = now, max(0, sess.win_bytes - win_bytes)
        if first_t is not None:
            streamed = now - first_t
            with self._lock:
                if streamed >= HEALTHY_RESET_S and self._consecutive:
                    self._consecutive = 0
                if self._degraded and streamed >= DEGRADED_CLEAR_S:
                    self._degraded = False
                    self._state = "running"
                    self._status("mic: ok", True)
