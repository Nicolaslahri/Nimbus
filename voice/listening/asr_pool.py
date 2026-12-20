"""asr_pool: parent-side manager for ASR worker processes.

The pool never decodes in the shell process. Each *slot* owns one worker
subprocess (its own process group) that holds the model:

  main   final and partial decodes (cfg.asr.model, falls back to small int8 CPU)
  barge  keyword-mode decodes only, tiny model, so barge-in never queues behind
         a long main decode

Guarantees (every one is covered by tests/test_listening_asr_pool.py):
  * submit() never blocks and never raises: it returns a Ticket. Each ticket
    resolves exactly once with a Transcript, ok=False and an err code when the
    job could not be decoded (queue_drop, stale, decode_timeout, worker_crash,
    decode_error, reset, stopped, not_running).
  * A job that overruns max(decode_min_s, decode_mult * audio_s) gets its
    worker SIGKILLed (whole process group), the job fails with decode_timeout,
    a fault{asr,timeout} event is published and the worker respawns with
    exponential backoff (0.5 .. 10 s) and is prewarmed with 1 s of silence.
  * Idle workers are pinged every 2 s; two missed replies (1 s each) restart
    the worker. A crash (EOF or non-zero exit) takes the same path; the job
    that was in flight is retried once, then fails.
  * Model-load failure never crash-loops: the pool falls back to a small int8
    CPU model, reports 'asr: degraded' (health().ok False) and retries the full
    model every 5 minutes with a side-by-side candidate process, swapping only
    when the candidate is warm and the slot is idle.
  * Queue is bounded (cfg.timeouts.queue_depth, 3): the oldest non-barge job is
    dropped, partials first; a queued final purges queued partials; queued
    jobs older than cfg.timeouts.queued_s expire as 'stale'.
  * No lock is held across I/O, a kill, a callback or a bus publish.

Worker wire protocol: exactly the one voice/listening/asr_worker.py speaks.
  argv: python -u -m voice.listening.asr_worker --settings <WorkerSettings json>
  Every message is a frame: struct '<IBI' (job_id, kind, n) + n bytes; kind 1 is
  a UTF-8 JSON object, kind 2 raw s16le 16 kHz PCM.
  parent -> worker: {"op":"warm"} | {"op":"ping","seq":n} | {"op":"quit"} |
     {"op":"decode","job_id","mode","lang_hint","prev_lang","vetted","vad",
      "deadline_s"} followed by a PCM frame with the same job_id.
  worker -> parent (JSON): {"type":"ready",...} | {"type":"result","job_id",
     <transcript fields>} | {"type":"error","job_id","msg","fatal"} |
     {"type":"pong","seq"}.
  A worker that cannot load a model sends a fatal error and exits non-zero.
  A worker's soft deadline (deadline_s, 90% of the pool deadline) returns a
  result with err 'deadline'; the pool maps that to decode_timeout without a
  kill. The hard deadline (SIGKILL) covers a worker stuck inside C code.

FakeAsrBackend, InProcessAsr and fake_worker_main exist for tests and for
cfg.test.sync; they load no model and need no download.
"""
from __future__ import annotations

import collections
import dataclasses
import itertools
import json
import os
import queue
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .core import (BYTES_PER_SECOND, Ctx, Health, InjectedFault, Segment, TickThread,
                   Transcript, Utterance, Word, register)

__all__ = [
    "AsrPool", "InProcessAsr", "FakeAsrBackend", "Ticket", "fake_worker_main",
    "tr_to_json", "tr_from_json", "BACKOFF_S_ASR", "MODES",
]

MODES = ("final", "partial", "keyword")
BACKOFF_S_ASR = (0.5, 1.0, 2.0, 4.0, 8.0, 10.0)
PING_EVERY_S = 2.0
PING_REPLY_S = 1.0
PING_MISSES = 2
RETRY_FULL_S = 300.0
WARM_S = 30.0                 # warm decode deadline (first GPU decode is slow)
LOAD_MIN_S = 600.0              # the model loader gets at least this long before it is declared dead (winfix-r5)
STABLE_UPTIME_S = 60.0        # a worker that lived this long resets the backoff
FALLBACK = ("small", "cpu", "int8")
BARGE_SPEC = ("tiny", "cpu", "int8")
BARGE_DECODE_MIN_S = 2.0
BARGE_STALE_S = 1.5
WARM_ID = 0x7FFFFFF0
HEADER = struct.Struct("<IBI")
K_JSON, K_PCM = 1, 2


def _frame(job_id: int, kind: int, body: bytes) -> bytes:
    return HEADER.pack(int(job_id) & 0xFFFFFFFF, kind, len(body)) + body


def _request(op: str, job_id: int = 0, pcm: Optional[bytes] = None, **fields) -> bytes:
    meta = {"op": op, "job_id": job_id, **fields}
    out = _frame(job_id, K_JSON, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    if op == "decode":
        out += _frame(job_id, K_PCM, pcm or b"")
    return out


def _read_frame(stream) -> Optional[tuple]:
    """(job_id, kind, body) or None at EOF / truncation."""
    head = _read_exact(stream, HEADER.size)
    if len(head) != HEADER.size:
        return None
    job_id, kind, n = HEADER.unpack(head)
    if n > (64 << 20) or kind not in (K_JSON, K_PCM):
        return None
    body = _read_exact(stream, n)
    if len(body) != n:
        return None
    return job_id, kind, body


# --------------------------------------------------------------------------
# Transcript <-> json (shared by pool, fake worker and any real worker)
# --------------------------------------------------------------------------
def tr_to_json(tr: Transcript) -> dict:
    return {
        "text": tr.text, "lang": tr.lang, "lang_p": tr.lang_p,
        "segments": [{
            "start": s.start, "end": s.end, "text": s.text, "avg_logprob": s.avg_logprob,
            "no_speech_prob": s.no_speech_prob, "compression_ratio": s.compression_ratio,
            "words": [[w.start, w.end, w.text, w.p] for w in s.words],
        } for s in tr.segments],
        "decode_ms": tr.decode_ms, "audio_s": tr.audio_s, "partial": tr.partial,
        "ok": tr.ok, "err": tr.err,
    }


def tr_from_json(d: dict) -> Transcript:
    segs = []
    for s in d.get("segments", ()) or ():
        words = tuple(Word(float(w[0]), float(w[1]), str(w[2]), float(w[3]))
                      for w in s.get("words", ()) or ())
        segs.append(Segment(float(s.get("start", 0.0)), float(s.get("end", 0.0)),
                            str(s.get("text", "")), float(s.get("avg_logprob", 0.0)),
                            float(s.get("no_speech_prob", 0.0)),
                            float(s.get("compression_ratio", 1.0)), words))
    return Transcript(str(d.get("text", "")), str(d.get("lang", "")), float(d.get("lang_p", 0.0)),
                      tuple(segs), int(d.get("decode_ms", 0)), float(d.get("audio_s", 0.0)),
                      bool(d.get("partial", False)), bool(d.get("ok", True)), str(d.get("err", "")))


# --------------------------------------------------------------------------
# Ticket
# --------------------------------------------------------------------------
class Ticket:
    """Future-like handle. Resolves exactly once; result() always has a timeout."""

    def __init__(self, utt_id: int, mode: str):
        self.utt_id, self.mode = utt_id, mode
        self._ev = threading.Event()
        self._tr: Optional[Transcript] = None
        self._cbs: list[Callable[[Transcript], None]] = []
        self._lock = threading.Lock()

    def done(self) -> bool:
        return self._ev.is_set()

    def result(self, timeout: float = 30.0) -> Transcript:
        if not self._ev.wait(timeout):
            raise TimeoutError(f"ticket for utt {self.utt_id} not done after {timeout}s")
        assert self._tr is not None
        return self._tr

    def add_done_callback(self, fn: Callable[[Transcript], None]) -> None:
        with self._lock:
            if self._tr is None:
                self._cbs.append(fn)
                return
            tr = self._tr
        _safe(fn, tr)

    def _set(self, tr: Transcript) -> bool:
        with self._lock:
            if self._tr is not None:
                return False
            self._tr = tr
            cbs, self._cbs = self._cbs, []
        self._ev.set()
        for fn in cbs:
            _safe(fn, tr)
        return True


def _safe(fn, *a) -> None:
    try:
        fn(*a)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Fake backend (tests, cfg.test.sync) and the fake worker process
# --------------------------------------------------------------------------
class FakeAsrBackend:
    """Deterministic recogniser. pcm starting with b'TEXT:' returns the rest as
    text (up to a NUL); pure silence returns empty text; anything else returns
    `default_text`. Never loads a model."""

    def __init__(self, default_text: str = "ok", lang: str = "en", model: str = "fake"):
        self.default_text, self.lang, self.model = default_text, lang, model
        self.calls = 0

    def transcribe(self, pcm: bytes, mode: str = "final", lang: Optional[str] = None) -> Transcript:
        self.calls += 1
        if pcm.startswith(b"TEXT:"):
            text = pcm[5:].split(b"\x00", 1)[0].decode("utf-8", "replace")
        elif not any(pcm):
            text = ""
        else:
            text = self.default_text
        dur = len(pcm) / BYTES_PER_SECOND
        n = max(1, len(text.split()))
        words = tuple(Word(i * dur / n, (i + 1) * dur / n, w, 0.9)
                      for i, w in enumerate(text.split()))
        segs = (Segment(0.0, dur, text, -0.3, 0.02, 1.2, words),) if text else ()
        return Transcript(text, lang or self.lang, 0.97, segs, 5, dur, mode == "partial", True, "")


def _read_exact(f, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = f.read(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


def fake_worker_main(argv: Optional[list] = None, stdin=None, stdout=None) -> int:
    """Stand-in for asr_worker speaking the same framed protocol, so the pool is
    tested over real pipes. Behaviour comes from the audio payload:
      HANG... block forever     DIE... exit hard      DIE1... exit hard once
      SLEEP:<s>... sleep then answer   ERR... answer with an error
      TEXT:<t> answer t         anything else: 'ok' (silence: empty text)
    env: FAKE_ASR_FAIL_MODELS=a,b  FAKE_ASR_FAIL_FILE=<file with a,b, re-read per start>
         FAKE_ASR_LOAD_S  FAKE_ASR_NOPONG=1  FAKE_ASR_STATE=<dir> (DIE1 sentinel)
         FAKE_ASR_LOG=<file> (appends the model name on load)"""
    argv = list(sys.argv[1:] if argv is None else argv)
    settings: dict = {}
    for i, a in enumerate(argv[:-1]):
        if a == "--settings":
            try:
                settings = json.loads(argv[i + 1])
            except ValueError:
                settings = {}
    model = str(settings.get("model", "fake"))
    inp = stdin or sys.stdin.buffer
    out = stdout or sys.stdout.buffer

    def send(msg: dict, jid: int = 0) -> None:
        out.write(_frame(jid, K_JSON, json.dumps(msg).encode()))
        out.flush()

    backend = FakeAsrBackend(model=model)
    while True:
        fr = _read_frame(inp)
        if fr is None:
            return 0
        jid, kind, body = fr
        if kind != K_JSON:
            continue
        try:
            hdr = json.loads(body)
        except ValueError:
            continue
        op = hdr.get("op")
        if op == "quit":
            return 0
        if op == "warm":
            failing = os.environ.get("FAKE_ASR_FAIL_MODELS", "")
            ff = os.environ.get("FAKE_ASR_FAIL_FILE")
            if ff and os.path.exists(ff):
                failing += "," + open(ff, encoding="utf-8").read().strip()
            if model in [m for m in failing.split(",") if m]:
                send({"type": "error", "job_id": 0, "msg": f"model load failed: {model}", "fatal": True})
                return 2
            time.sleep(float(os.environ.get("FAKE_ASR_LOAD_S", "0") or 0))
            log = os.environ.get("FAKE_ASR_LOG")
            if log:
                with open(log, "a", encoding="utf-8") as fh:
                    fh.write(f"{model}\n")
            send({"type": "ready", "pid": os.getpid(), "model": model, "device": settings.get("device", "cpu")})
            continue
        if op == "ping":
            if os.environ.get("FAKE_ASR_NOPONG") != "1":
                send({"type": "pong", "seq": hdr.get("seq")}, jid)
            continue
        if op != "decode":
            continue
        pf = _read_frame(inp)
        if pf is None:
            return 0
        pcm = pf[2]
        jid = hdr.get("job_id", jid)
        if pcm.startswith(b"HANG"):
            while True:
                time.sleep(3600)
        if pcm.startswith(b"DIE1"):
            sentinel = Path(os.environ.get("FAKE_ASR_STATE", ".")) / "die1"
            if not sentinel.exists():
                sentinel.write_text("x", encoding="utf-8")
                os._exit(9)
        elif pcm.startswith(b"DIE"):
            os._exit(7)
        if pcm.startswith(b"SLEEP:"):
            try:
                time.sleep(float(pcm[6:20].split(b"\x00", 1)[0] or 0))
            except ValueError:
                pass
        if pcm.startswith(b"ERR"):
            send({"type": "error", "job_id": jid, "msg": "boom", "fatal": False}, jid)
            continue
        tr = backend.transcribe(pcm, hdr.get("mode", "final"), hdr.get("lang_hint"))
        send({"type": "result", "job_id": jid, "mode": hdr.get("mode", "final"), **tr_to_json(tr),
              "model": model}, jid)


# --------------------------------------------------------------------------
# Internals
# --------------------------------------------------------------------------
class _Job:
    __slots__ = ("jid", "utt", "mode", "lang", "ticket", "t_submit", "t_start", "deadline",
                 "attempts", "seq", "barge", "done", "limit", "cb")

    def __init__(self, jid, utt, mode, lang, ticket, now, seq, limit=None, cb=None):
        self.jid, self.utt, self.mode, self.lang, self.ticket = jid, utt, mode, lang, ticket
        self.limit, self.cb = limit, cb
        self.t_submit, self.t_start, self.deadline = now, 0.0, 0.0
        self.attempts, self.seq = 0, seq
        self.barge = utt.source == "barge" or mode == "keyword"
        self.done = False

    @property
    def prio(self) -> int:
        return 0 if self.barge else (2 if self.mode == "partial" else 1)


class _Proc:
    """One worker process plus its writer and reader threads."""

    def __init__(self, pool: "AsrPool", slot: "_Slot", spec: tuple, popen, cand: bool, now: float):
        self.pool, self.slot, self.spec, self.popen, self.cand = pool, slot, spec, popen, cand
        self.state = "starting"          # starting warming ready dead
        self.t_start = self.t_state = self.last_ping = now
        self.current: Optional[_Job] = None
        self.ping_seq = 0
        self.ping_sent: Optional[float] = None
        self.missed = 0
        self.err_streak = 0
        self.outq: queue.Queue = queue.Queue()
        self.warm_pending = False
        self.threads: list[threading.Thread] = []

    def send(self, data: bytes, job: Optional[_Job] = None) -> None:
        self.outq.put((data, job))

    def set_state(self, st: str, now: float) -> None:
        self.state, self.t_state = st, now

    def start_threads(self) -> None:
        for fn, nm in ((self._writer, "w"), (self._reader, "r")):
            t = threading.Thread(target=fn, name=f"asr-{self.slot.name}-{nm}", daemon=True)
            self.threads.append(t)
            t.start()

    def _writer(self) -> None:
        pool = self.pool
        try:
            while True:
                item = self.outq.get()
                if item is None:
                    return
                data, job = item
                if job is not None:
                    try:
                        pool.ctx.fault.hit("asr.decode")
                    except Exception:
                        pool._on_inject_fail(self, job)
                        continue
                try:
                    stdin = self.popen.stdin
                    stdin.write(data)
                    stdin.flush()
                except (OSError, ValueError):
                    return          # reader sees EOF and recovers
        except Exception:
            return

    def _reader(self) -> None:
        pool = self.pool
        try:
            out = self.popen.stdout
            while True:
                fr = _read_frame(out)
                if fr is None:
                    break
                if fr[1] != K_JSON:
                    continue
                try:
                    msg = json.loads(fr[2])
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    pool._on_msg(self, msg)
        except Exception:
            pass
        finally:
            try:
                self.popen.wait(timeout=5)
            except Exception:
                pass
            pool._on_exit(self)
            self.outq.put(None)
            for f in (self.popen.stdin, self.popen.stdout):
                try:
                    f.close()
                except Exception:
                    pass


class _Slot:
    def __init__(self, name: str, spec: tuple):
        self.name = name
        self.kind = name
        self.spec = spec
        self.queue: list[_Job] = []
        self.proc: Optional[_Proc] = None
        self.cand: Optional[_Proc] = None
        self.current: Optional[_Job] = None
        self.degraded = False
        self.degraded_since = 0.0
        self.next_full_try = 0.0
        self.next_spawn: Optional[float] = 0.0
        self.spawning = False
        self.fails = 0
        self.ever_ready = False


# --------------------------------------------------------------------------
# The pool
# --------------------------------------------------------------------------
class AsrPool:
    name = "asr_pool"

    def __init__(self, ctx: Optional[Ctx] = None, callback: Optional[Callable] = None, *,
                 worker_argv: Optional[Callable[[tuple, str], list]] = None,
                 worker_env: Optional[dict] = None, barge_slot: bool = True,
                 backoff: tuple = BACKOFF_S_ASR, fallback: Optional[tuple] = FALLBACK,
                 barge_spec: tuple = BARGE_SPEC, ping_every_s: float = PING_EVERY_S,
                 ping_reply_s: float = PING_REPLY_S, retry_full_s: float = RETRY_FULL_S,
                 warm_s: float = WARM_S, load_s: Optional[float] = None,
                 autotick: bool = True, tick_s: float = 0.1, retry_crash: bool = True,
                 stderr=None):
        self.ctx: Optional[Ctx] = ctx
        self.callback = callback
        self._argv_fn = worker_argv
        self._env_extra = dict(worker_env or {})
        self._use_barge = barge_slot
        self.backoff = tuple(backoff)
        self.fallback = fallback
        self.barge_spec = barge_spec
        self.ping_every_s, self.ping_reply_s = ping_every_s, ping_reply_s
        self.retry_full_s, self.warm_s, self.load_s = retry_full_s, warm_s, load_s
        self.autotick, self.tick_s, self.retry_crash = autotick, tick_s, retry_crash
        self._stderr = stderr
        self._lock = threading.RLock()
        self._slots: dict[str, _Slot] = {}
        self._jids = itertools.count(1)
        self._seq = itertools.count(1)
        self._popens: collections.deque = collections.deque(maxlen=128)
        self._running = False
        self._stopping = False
        self._ticker: Optional[TickThread] = None
        self.ready = threading.Event()
        self.counters: collections.Counter = collections.Counter()
        self._last_beat = 0.0
        self._prev_lang: Optional[str] = None

    # -- config helpers ---------------------------------------------------
    def _cfg(self):
        return self.ctx.cfg

    def _main_spec(self) -> tuple:
        a = self._cfg().asr
        return (a.model, a.device, "auto")

    def _limit(self, job: _Job) -> float:
        if job.limit:
            return float(job.limit)
        t = self._cfg().timeouts
        audio = len(job.utt.pcm) / BYTES_PER_SECOND
        if job.mode == "keyword":
            return max(BARGE_DECODE_MIN_S, t.decode_mult * audio)
        return max(t.decode_min_s, t.decode_mult * audio)

    def _stale(self, job: _Job) -> float:
        q = self._cfg().timeouts.queued_s
        return min(q, BARGE_STALE_S) if job.mode == "keyword" else q

    # -- lifecycle ----------------------------------------------------------
    def start(self, ctx: Optional[Ctx] = None) -> None:
        if ctx is not None:
            self.ctx = ctx
        assert self.ctx is not None, "AsrPool needs a Ctx"
        with self._lock:
            if self._running:
                return
            self._running, self._stopping = True, False
            self._last_beat = self.ctx.clock.now()
            self._slots = {"main": _Slot("main", self._main_spec())}
            if self._use_barge:
                self._slots["barge"] = _Slot("barge", self.barge_spec)
            if self.load_s is None:
                # winfix-r5: the first model load can take minutes on a laptop that is also starting Qt, the daemon and
                # a download; killing the loader at boot_s (120 s) restarted it from zero, forever. Wait much longer.
                self.load_s = max(float(self._cfg().timeouts.boot_s), LOAD_MIN_S)
        try:
            self.ctx.beats.register(self.name, 10.0, self.restart)
        except Exception:
            pass
        self.tick()                                   # spawns the workers
        if self.autotick and not self._cfg().test.sync:
            self._ticker = TickThread(self.tick, self.tick_s, "asr-pool-tick")
            self._ticker.start()

    def stop(self) -> None:
        fx: list = []
        procs: list[_Proc] = []
        with self._lock:
            if not self._running:
                return
            self._running, self._stopping = False, True
            for slot in self._slots.values():
                for j in list(slot.queue) + ([slot.current] if slot.current else []):
                    self._fail(j, "stopped", fx)
                slot.queue.clear()
                slot.current = None
                for p in (slot.proc, slot.cand):
                    if p is not None and p.state != "dead":
                        p.state = "dead"
                        procs.append(p)
                slot.proc = slot.cand = None
            self.ready.clear()
        if self._ticker:
            self._ticker.stop()
        try:
            self.ctx.beats.unregister(self.name)
        except Exception:
            pass
        self._flush(fx)
        for p in procs:
            p.send(_request("quit"))
        deadline = time.monotonic() + 0.4
        for p in procs:
            try:
                p.popen.wait(timeout=max(0.0, deadline - time.monotonic()))
            except Exception:
                pass
            self._kill(p)
        for p in procs:
            for t in p.threads:
                t.join(1.0)

    def reset(self) -> None:
        """Drop everything queued (in-flight work keeps running). Never blocks."""
        fx: list = []
        with self._lock:
            for slot in self._slots.values():
                for j in slot.queue:
                    self._fail(j, "reset", fx)
                slot.queue.clear()
        self._flush(fx)

    def restart(self, level: int = 1) -> None:
        """Supervisable hook: 0 reset, 1 restart main worker, 2+ restart all workers."""
        if level <= 0:
            self.reset()
            return
        fx: list = []
        with self._lock:
            for slot in self._slots.values():
                if slot.proc is not None and (level >= 2 or slot.name == "main"):
                    self._proc_died(slot.proc, "restart", fx)
        self._flush(fx)

    # -- status -------------------------------------------------------------
    def wait_ready(self, timeout: float = 60.0) -> bool:
        return self.ready.wait(timeout)

    def status(self) -> str:
        with self._lock:
            main = self._slots.get("main")
            if main is None or not self._running:
                return "asr: stopped"
            up = main.proc is not None and main.proc.state == "ready"
            if main.degraded:
                return "asr: degraded"
            if up:
                return "asr: ok"
            if not main.ever_ready:
                return "asr: down" if main.fails else "asr: starting"
            return "asr: restarting"

    def health(self) -> Health:
        st = self.status()
        with self._lock:
            c = dict(self.counters)
            for s in self._slots.values():
                c[f"queued_{s.name}"] = len(s.queue)
        return Health(st == "asr: ok", st, self._last_beat, c)

    def snapshot(self) -> dict:
        with self._lock:
            out: dict[str, Any] = {"status": self.status(), "counters": dict(self.counters)}
            for n, s in self._slots.items():
                out[n] = {"state": s.proc.state if s.proc else ("backoff" if s.next_spawn is not None else "down"),
                          "model": s.spec[0], "degraded": s.degraded, "queued": len(s.queue),
                          "busy": s.current is not None, "fails": s.fails,
                          "pid": s.proc.popen.pid if s.proc else None,
                          "cand": s.cand.state if s.cand else None,
                          "next_spawn": s.next_spawn}
            return out

    def spawned_popens(self) -> list:
        return list(self._popens)

    # -- submit -------------------------------------------------------------
    def alive(self) -> bool:
        return self._running

    def submit(self, utt: Utterance, mode: Optional[str] = None, lang_hint: Optional[str] = None, *,
               deadline_s: Optional[float] = None, priority: Optional[str] = None,
               cb: Optional[Callable[[Transcript], None]] = None) -> Ticket:
        """Queue one decode. mode final|partial|keyword (priority is an alias of
        mode for callers that say final|partial); deadline_s overrides the decode
        deadline; cb(Transcript) fires once, like the ticket."""
        mode = mode or priority or "final"
        mode = mode if mode in MODES else "final"
        ticket = Ticket(utt.id, mode)
        fx: list = []
        try:
            now = self.ctx.clock.now() if self.ctx else 0.0
            job = _Job(next(self._jids), utt, mode, lang_hint, ticket, now, next(self._seq),
                       deadline_s, cb)
            with self._lock:
                self.counters["submitted"] += 1
                if not self._running:
                    self._fail(job, "not_running", fx)
                elif not utt.pcm:
                    self._finish(job, Transcript("", lang_hint or "", 0.0, (), 0, 0.0,
                                                 mode == "partial", True, ""), fx)
                else:
                    slot = self._slots.get("barge") if mode == "keyword" else None
                    slot = slot or self._slots["main"]
                    self._enqueue(slot, job, fx)
                    self._pump(slot, fx)
        except Exception as e:                       # submit must never raise
            _safe(ticket._set, Transcript("", "", 0.0, (), 0, 0.0, mode == "partial", False,
                                          f"submit_error:{type(e).__name__}"))
        self._flush(fx)
        return ticket

    # internals below run with self._lock held unless noted -------------------
    def _enqueue(self, slot: _Slot, job: _Job, fx: list) -> None:
        q = slot.queue
        if job.mode == "partial":
            if any(j.mode != "partial" for j in q):
                self._drop(job, fx)
                return
        else:
            for j in [j for j in q if j.mode == "partial"]:
                q.remove(j)
                self._drop(j, fx)
        depth = max(1, self._cfg().timeouts.queue_depth)
        while len(q) >= depth:
            victim = next((j for j in q if j.mode == "partial"), None)
            victim = victim or next((j for j in sorted(q, key=lambda j: j.seq) if not j.barge), None)
            if victim is None:
                victim = sorted(q, key=lambda j: j.seq)[0] if job.barge else job
            if victim is job:
                self._drop(job, fx)
                return
            q.remove(victim)
            self._drop(victim, fx)
        q.append(job)

    def _drop(self, job: _Job, fx: list) -> None:
        self.counters["dropped"] += 1
        self._fail(job, "queue_drop", fx)
        self._publish("job.state", {"id": job.utt.id, "state": "dropped", "reason": "queue_drop",
                                    "stage": "asr", "mode": job.mode}, fx)

    def _fail(self, job: _Job, err: str, fx: list) -> None:
        now = self.ctx.clock.now() if self.ctx else 0.0
        ms = int(max(0.0, now - job.t_start) * 1000) if job.t_start else 0
        tr = Transcript("", job.lang or "", 0.0, (), ms, job.utt.audio_s,
                        job.mode == "partial", False, err)
        self._finish(job, tr, fx)

    def _finish(self, job: _Job, tr: Transcript, fx: list) -> None:
        if job.done:
            return
        job.done = True
        self.counters["done" if tr.ok else "failed"] += 1
        fx.append(lambda: self._complete(job, tr))

    def _complete(self, job: _Job, tr: Transcript) -> None:
        cb = self.callback
        if cb is not None:
            _safe(cb, job.utt, tr)
        job.ticket._set(tr)
        if job.cb is not None:
            _safe(job.cb, tr)

    def _publish(self, topic: str, payload: dict, fx: list) -> None:
        bus = self.ctx.bus if self.ctx else None
        if bus is not None:
            fx.append(lambda: _safe(bus.publish, topic, payload))

    def _fault(self, kind: str, fx: list, **extra) -> None:
        self._publish("fault", {"component": "asr", "stage": "asr", "kind": kind, **extra}, fx)

    @staticmethod
    def _flush(fx: list) -> None:
        for f in fx:
            try:
                f()
            except Exception:
                pass

    def _pump(self, slot: _Slot, fx: list) -> None:
        p = slot.proc
        if p is None or p.state != "ready" or slot.current is not None or not slot.queue:
            return
        job = min(slot.queue, key=lambda j: (j.prio, j.seq))
        slot.queue.remove(job)
        now = self.ctx.clock.now()
        job.t_start, job.deadline = now, now + self._limit(job)
        job.attempts += 1
        slot.current = p.current = job
        p.ping_sent = None
        limit = job.deadline - now
        vetted = job.utt.source in ("wake", "ptt") or bool(job.utt.feats.get("wake.hit"))
        p.send(_request("decode", job.jid, job.utt.pcm, mode=job.mode, lang_hint=job.lang,
                        prev_lang=self._prev_lang, vetted=vetted, vad=False,
                        deadline_s=round(max(0.2, limit * 0.9), 3)), job)

    # -- worker messages (reader / writer threads) -------------------------------
    def _on_msg(self, proc: _Proc, msg: dict) -> None:
        fx: list = []
        t = msg.get("type")
        with self._lock:
            if proc.state == "dead":
                return
            now = self.ctx.clock.now()
            if t == "ready":
                if proc.state == "starting":
                    if self._cfg().asr.prewarm:
                        proc.set_state("warming", now)
                        proc.send(_request("decode", WARM_ID, bytes(BYTES_PER_SECOND), mode="final",
                                           lang_hint="en", vetted=False, vad=False,
                                           deadline_s=self.warm_s))
                    else:
                        self._proc_ready(proc, fx)
            elif t == "pong":
                if msg.get("seq") == proc.ping_seq:
                    proc.ping_sent, proc.missed = None, 0
            elif t == "result":
                self._on_result(proc, msg, True, fx)
            elif t == "error":
                if msg.get("fatal") or msg.get("job_id") == WARM_ID or proc.state != "ready":
                    self._proc_died(proc, "load_error", fx)
                else:
                    self._on_result(proc, msg, False, fx)
        self._flush(fx)

    def _on_result(self, proc: _Proc, msg: dict, good: bool, fx: list) -> None:
        if msg.get("job_id") == WARM_ID:
            if proc.state == "warming":
                if good:
                    self._proc_ready(proc, fx)
                else:
                    self._proc_died(proc, "load_error", fx)
            return
        job, slot = proc.current, proc.slot
        if job is None or msg.get("job_id") != job.jid or proc is not slot.proc:
            return
        proc.current = slot.current = None
        if good:
            try:
                tr = tr_from_json(msg)
            except Exception:
                tr = Transcript("", "", 0.0, (), 0, job.utt.audio_s, False, False, "bad_result")
            if job.mode == "partial":
                tr = dataclasses.replace(tr, partial=True)
            if not tr.ok:
                # soft deadline inside the worker: healthy worker, job lost
                err = "decode_timeout" if tr.err == "deadline" else "decode_error"
                tr = dataclasses.replace(tr, err=err)
                if err == "decode_timeout":
                    self.counters["soft_timeouts"] += 1
                    self._fault("timeout", fx, utt_id=job.utt.id, soft=True)
            else:
                proc.err_streak = 0
                slot.fails = 0
                if job.mode == "final" and tr.lang and tr.lang_p >= 0.8:
                    self._prev_lang = tr.lang
            self._finish(job, tr, fx)
        else:
            proc.err_streak += 1
            self._fail(job, "decode_error", fx)
            if proc.err_streak >= 3:
                self._proc_died(proc, "error_streak", fx)
                return
        self._pump(slot, fx)

    def _on_inject_fail(self, proc: _Proc, job: _Job) -> None:
        """asr.decode fault raised in the writer thread: fail the job, keep the worker."""
        fx: list = []
        with self._lock:
            slot = proc.slot
            if proc.current is job and proc is slot.proc:
                proc.current = slot.current = None
                self.counters["inject_fail"] += 1
                self._fail(job, "decode_error", fx)
                self._pump(slot, fx)
        self._flush(fx)

    def _on_exit(self, proc: _Proc) -> None:
        fx: list = []
        with self._lock:
            if proc.state != "dead" and not self._stopping:
                self._proc_died(proc, "exit", fx)
        self._flush(fx)

    # -- state transitions -------------------------------------------------------
    def _proc_ready(self, proc: _Proc, fx: list) -> None:
        now = self.ctx.clock.now()
        proc.set_state("ready", now)
        proc.last_ping = now
        slot = proc.slot
        if proc.cand:
            self._maybe_swap(slot, fx)
            return
        slot.ever_ready = True
        if slot.name == "main":
            self.ready.set()
        self._pump(slot, fx)

    def _maybe_swap(self, slot: _Slot, fx: list) -> None:
        c = slot.cand
        if c is None or c.state != "ready" or slot.current is not None or slot.proc is None:
            return
        old, slot.proc, slot.cand = slot.proc, c, None
        c.cand = False
        old.state = "dead"
        slot.spec, slot.degraded, slot.fails = c.spec, False, 0
        self.counters["restored_full"] += 1
        fx.append(lambda: (old.send(_request("quit")), self._kill(old)))
        self._fault("recovered", fx)
        self._pump(slot, fx)

    def _proc_died(self, proc: _Proc, why: str, fx: list) -> None:
        if proc.state == "dead":
            return
        was_loading = proc.state in ("starting", "warming")
        now = self.ctx.clock.now()
        uptime = now - proc.t_start
        print(f"nimbus voice: speech worker stopped ({why}) after {uptime:.0f}s, state {proc.state}", file=sys.stderr, flush=True)
        proc.state = "dead"
        fx.append(lambda p=proc: self._kill(p))
        slot = proc.slot
        if proc is slot.cand:
            slot.cand = None
            slot.next_full_try = now + self.retry_full_s
            self.counters["full_retry_failed"] += 1
            return
        if proc is not slot.proc:
            return
        job, slot.current, slot.proc, proc.current = slot.current, None, None, None
        self.counters["worker_down"] += 1
        if was_loading:
            self.counters["load_failures"] += 1
            if slot.kind == "main" and not slot.degraded and self.fallback:
                slot.degraded, slot.degraded_since = True, now
                slot.spec = self.fallback
                slot.next_full_try = now + self.retry_full_s
                slot.next_spawn = now + self.backoff[0]
                self._fault("degraded", fx, why=why)
            else:
                self._backoff(slot, now, uptime)
        else:
            self._backoff(slot, now, uptime)
        if job is not None:
            if why == "timeout":
                self.counters["timeouts"] += 1
                self._fail(job, "decode_timeout", fx)
            elif why in ("restart", "ping") or (self.retry_crash and job.attempts < 2):
                self.counters["retries"] += 1
                job.t_start = 0.0
                slot.queue.append(job)
            else:
                self.counters["crashes"] += 1
                self._fail(job, "worker_crash", fx)
        if why == "timeout":
            self._fault("timeout", fx, utt_id=job.utt.id if job else None)
        else:
            self._fault(why if why in ("exit", "ping", "load_error", "restart") else "worker", fx)

    def _backoff(self, slot: _Slot, now: float, uptime: float) -> None:
        if uptime > STABLE_UPTIME_S:
            slot.fails = 0
        slot.next_spawn = now + self.backoff[min(slot.fails, len(self.backoff) - 1)]
        slot.fails += 1

    # -- spawn / kill (no lock held) ---------------------------------------------
    def _argv(self, spec: tuple, role: str) -> list:
        if self._argv_fn is not None:
            return list(self._argv_fn(spec, role))
        a = self._cfg().asr
        settings = {"model": spec[0], "device": spec[1], "kw_model": "tiny", "langs": list(a.langs),
                    "beam_final": a.beam, "hotwords_on_vetted_only": a.hotwords_on_vetted_only}
        if spec[1] == "cpu":
            settings["cpu_model"] = spec[0]
        return [sys.executable, "-u", "-m", "voice.listening.asr_worker",
                "--settings", json.dumps(settings)]

    def _spawn(self, slot: _Slot, spec: tuple, cand: bool = False) -> None:
        fx: list = []
        try:
            self.ctx.fault.hit("asr.spawn")
            env = dict(os.environ)
            root = str(Path(__file__).resolve().parents[2])
            env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
            env["PYTHONUNBUFFERED"] = "1"
            env.update(self._env_extra)
            kw: dict = {}
            if os.name == "nt":
                kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                kw["start_new_session"] = True
            popen = subprocess.Popen(self._argv(spec, slot.kind), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=self._stderr or subprocess.DEVNULL, env=env, **kw)
        except Exception:
            with self._lock:
                slot.spawning = False
                self.counters["spawn_failed"] += 1
                now = self.ctx.clock.now()
                if cand:
                    slot.next_full_try = now + self.retry_full_s
                else:
                    self._backoff(slot, now, 0.0)
                    if slot.kind == "main" and not slot.degraded and self.fallback:
                        slot.degraded, slot.spec = True, self.fallback
                        slot.degraded_since, slot.next_full_try = now, now + self.retry_full_s
                        slot.next_spawn = now + self.backoff[0]
                        slot.fails = 0
                    self._fault("spawn_failed", fx)
            self._flush(fx)
            return
        now = self.ctx.clock.now()
        proc = _Proc(self, slot, spec, popen, cand, now)
        with self._lock:
            slot.spawning = False
            if self._stopping or not self._running:
                keep = False
            elif cand:
                keep = slot.cand is None
            else:
                keep = slot.proc is None
            if keep:
                if cand:
                    slot.cand = proc
                else:
                    slot.proc = proc
                    slot.next_spawn = None
                self._popens.append(popen)
                self.counters["spawned"] += 1
        if not keep:
            proc.state = "dead"
            self._kill(proc)
            return
        proc.start_threads()
        proc.send(_request("warm"))

    def _kill(self, proc: _Proc) -> None:
        """SIGKILL the whole process group and reap. Idempotent, bounded."""
        pid = proc.popen.pid
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True,
                               timeout=3)
                proc.popen.kill()
            else:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.popen.kill()
        except Exception:
            try:
                proc.popen.kill()
            except Exception:
                pass
        try:
            proc.popen.wait(timeout=2.0)
        except Exception:
            pass

    # -- the tick -------------------------------------------------------------------
    def tick(self) -> None:
        """Deadlines, stale expiry, respawn, pings, candidate swap. Call from one
        thread (the pool's TickThread, or a test). Never raises."""
        if self.ctx is None:
            return
        spawn: list[tuple] = []
        fx: list = []
        try:
            with self._lock:
                if not self._running:
                    return
                now = self.ctx.clock.now()
                self._last_beat = now
                for slot in self._slots.values():
                    self._tick_slot(slot, now, fx, spawn)
            try:
                self.ctx.beats.beat(self.name)
            except Exception:
                pass
            self._flush(fx)
            for slot, spec, cand in spawn:
                self._spawn(slot, spec, cand)
        except Exception:
            self.counters["tick_errors"] += 1

    def _tick_slot(self, slot: _Slot, now: float, fx: list, spawn: list) -> None:
        # 1. stale queued jobs
        for j in [j for j in slot.queue if now - j.t_submit > self._stale(j)]:
            slot.queue.remove(j)
            self.counters["stale"] += 1
            self._fail(j, "stale", fx)
            self._publish("job.state", {"id": j.utt.id, "state": "expired", "reason": "stale",
                                        "stage": "asr"}, fx)
        # 2. deadlines of the active and candidate processes
        p = slot.proc
        if p is not None and p.state != "dead":
            if p.state == "starting" and now - p.t_start > (self.load_s or 120.0):
                self._proc_died(p, "load_timeout", fx)
            elif p.state == "warming" and now - p.t_state > self.warm_s:
                self._proc_died(p, "load_timeout", fx)
            elif slot.current is not None and now > slot.current.deadline:
                self._proc_died(p, "timeout", fx)
        c = slot.cand
        if c is not None and c.state != "dead":
            if (c.state == "starting" and now - c.t_start > (self.load_s or 120.0)) or \
               (c.state == "warming" and now - c.t_state > self.warm_s):
                self._proc_died(c, "load_timeout", fx)
        # 3. pings (only idle ready workers; the worker is single threaded)
        p = slot.proc
        if p is not None and p.state == "ready" and slot.current is None:
            if p.ping_sent is not None:
                if now - p.ping_sent >= self.ping_reply_s:
                    p.missed += 1
                    p.ping_sent = None
                    self.counters["ping_missed"] += 1
                    if p.missed >= PING_MISSES:
                        self._proc_died(p, "ping", fx)
            elif now - p.last_ping >= self.ping_every_s:
                p.ping_seq += 1
                p.ping_sent = p.last_ping = now
                p.send(_request("ping", 0, seq=p.ping_seq))
        # 4. respawn
        if slot.proc is None and not slot.spawning and slot.next_spawn is not None \
                and now >= slot.next_spawn and not self._stopping:
            slot.spawning = True
            if slot.ever_ready or slot.fails:
                self.counters["respawns"] += 1
            spawn.append((slot, slot.spec, False))
        # 5. try the full model again while degraded (side-by-side candidate)
        if slot.degraded and slot.proc is not None and slot.proc.state == "ready" \
                and slot.cand is None and not slot.spawning and now >= slot.next_full_try:
            slot.spawning = True
            slot.next_full_try = now + self.retry_full_s
            spawn.append((slot, self._main_spec(), True))
        self._maybe_swap(slot, fx)
        self._pump(slot, fx)


# --------------------------------------------------------------------------
# In-process backend for tests and cfg.test.sync
# --------------------------------------------------------------------------
class InProcessAsr(AsrPool):
    """Same API as AsrPool, no processes and no threads: submit() decodes inline
    with a backend (default FakeAsrBackend) and resolves the ticket before it
    returns. A raised asr.decode fault becomes err='decode_error'; use
    kind='raise' with this class (a hang would block the calling thread)."""

    def __init__(self, ctx: Optional[Ctx] = None, callback: Optional[Callable] = None,
                 backend: Optional[Any] = None, **kw):
        super().__init__(ctx, callback, **kw)
        self.backend = backend or FakeAsrBackend()

    def start(self, ctx: Optional[Ctx] = None) -> None:
        if ctx is not None:
            self.ctx = ctx
        assert self.ctx is not None
        with self._lock:
            self._running, self._stopping = True, False
            self._slots = {"main": _Slot("main", self._main_spec())}
            self._slots["main"].ever_ready = True
            self._last_beat = self.ctx.clock.now()
        self.ready.set()

    def stop(self) -> None:
        with self._lock:
            self._running = False
        self.ready.clear()

    def tick(self) -> None:
        if self.ctx is not None:
            self._last_beat = self.ctx.clock.now()

    def restart(self, level: int = 1) -> None:
        pass

    def status(self) -> str:
        return "asr: ok" if self._running else "asr: stopped"

    def submit(self, utt: Utterance, mode: Optional[str] = None, lang_hint: Optional[str] = None, *,
               deadline_s: Optional[float] = None, priority: Optional[str] = None,
               cb: Optional[Callable[[Transcript], None]] = None) -> Ticket:
        mode = mode or priority or "final"
        mode = mode if mode in MODES else "final"
        ticket = Ticket(utt.id, mode)
        job = _Job(next(self._jids), utt, mode, lang_hint, ticket,
                   self.ctx.clock.now() if self.ctx else 0.0, next(self._seq), deadline_s, cb)
        fx: list = []
        self.counters["submitted"] += 1
        if not self._running:
            self._fail(job, "not_running", fx)
        elif not utt.pcm:
            self._finish(job, Transcript("", lang_hint or "", 0.0, (), 0, 0.0, mode == "partial",
                                         True, ""), fx)
        else:
            try:
                self.ctx.fault.hit("asr.decode")
                tr = self.backend.transcribe(utt.pcm, mode, lang_hint)
                if mode == "partial":
                    tr = dataclasses.replace(tr, partial=True)
                self._finish(job, tr, fx)
            except Exception:
                self._fail(job, "decode_error", fx)
        self._flush(fx)
        return ticket


register("asr_pool")(lambda ctx: InProcessAsr(ctx) if ctx.cfg.test.sync else AsrPool(ctx))
