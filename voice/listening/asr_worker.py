"""ASR worker: the child process that owns the speech models.

Run as ``python -m voice.listening.asr_worker`` (asr_pool spawns it). Keeping
faster-whisper in its own process means a hung CUDA / CTranslate2 call can be
SIGKILLed by the parent without touching the rest of Nimbus.

Wire protocol (stdin = requests, stdout = replies; binary, both directions)
---------------------------------------------------------------------------
Every message is a frame: ``struct '<IBI'`` header = (job_id, kind, n_bytes)
followed by n_bytes of body.

* kind 1 (K_JSON): UTF-8 JSON object.
* kind 2 (K_PCM):  raw s16le 16 kHz mono PCM (side channel, no base64).

A decode request is two frames written back to back: a JSON frame
``{"op": "decode", "job_id", "mode", "lang_hint", "prev_lang", "deadline_s",
"vetted", "vad"}`` and a PCM frame with the same header job_id.
``encode_request()`` builds both.

Requests: warm, decode, ping, cancel, quit.
Replies (JSON): ready, result, error, pong.

Design points
-------------
* A reader thread answers ping at once, so a long decode never hides the
  worker's liveness. Decodes run in two lanes (big model, tiny keyword model)
  so a barge-in keyword decode never waits on the big model.
* Soft deadline: checked between segments (and before the second pass of a
  dual decode). A hard hang inside C code is the parent's job (kill -9).
* stdin EOF (parent died) exits the process immediately, even mid-decode.
* stdout is claimed for the protocol; stray prints from libraries go to stderr.
* Heavy imports (faster_whisper, ctranslate2, numpy) are lazy. Without them the
  worker reports a clear "not installed" error instead of crashing at import.
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import queue
import re
import struct
import sys
import threading
import time
from dataclasses import dataclass, field, asdict
from typing import Any, Callable, Optional, Sequence

from .core import AsrCfg, Segment, Transcript, Word

__all__ = [
    "HEADER", "K_JSON", "K_PCM", "MAX_FRAME", "MAX_JSON", "ProtocolError",
    "encode_frame", "encode_request", "read_frame", "parse_reply",
    "transcript_to_dict", "transcript_from_dict",
    "WorkerSettings", "build_argv", "DecodeRequest", "DecodeOutcome",
    "mean_word_prob", "plan_language", "LangPlan", "pick_language_result",
    "is_prompt_echo", "collect_segments", "pcm_to_float32",
    "FakeAsrBackend", "FakeAsrCrash", "WhisperBackend", "AsrServer",
    "FrameWriter", "preload_cuda_libs", "main", "HINGLISH_PROMPT",
]

RATE = 16000
HEADER = struct.Struct("<IBI")
K_JSON = 1
K_PCM = 2
MAX_FRAME = 64 << 20          # 64 MiB of PCM is ~33 minutes: anything bigger is a desync
MAX_JSON = 1 << 20
HINGLISH_PROMPT = "Hinglish: kholo browser, volume kam karo"
# The spoken wake word is "Sonic" (owner, 2026-12-21: benchmark on his voice, turbo with no hint 2.8% WER and 12/12
# wakes vs "Nimbus" 17% and 12/15). Whisper is told to expect it; the wake checks know it as a name of the assistant
# (wakeword._KNOWN_LAT, nimbusd.WAKE), and the transcript shows what was said. "Nimbus" still works.
SPOKEN_WAKE = "Sonic"
# short on purpose: on long unclear audio Whisper reads its prompt back ("Sonic, open YouTube." x7 over a video, live
# 2026-12-21), so the hint holds no command that would run
NIMBUS_PROMPT = f"{SPOKEN_WAKE}, scroll down. Faster."
_SPOKEN_WAKE_RE = re.compile(r"\b(?:sonic|sonik|sonics|sonic's)\b", re.I)


def spoken_wake_to_name(text: str) -> str:
    """'Sonic, scroll down' -> 'Nimbus, scroll down'."""
    return _SPOKEN_WAKE_RE.sub("Nimbus", text) if text else text   # spells the name for Whisper ("Then"/"Let us" otherwise)
DEFAULT_HOTWORDS = "Nimbus Claude ChatGPT Discord Spotify"
_hot = {"at": 0.0, "mtime": 0.0, "words": DEFAULT_HOTWORDS}


def _hotwords():
    """Names from nimbusd's vocab module (vocab-hotwords.txt in the config folder), re-read at most every 30 s."""
    now = time.time()
    if now - _hot["at"] > 30:
        _hot["at"] = now
        base = (os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming")) if (sys.platform == "win32") else \
            os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
        try:
            p = os.path.join(base, "nimbus", "vocab-hotwords.txt")
            m = os.path.getmtime(p)
            if m != _hot["mtime"]:
                with open(p, encoding="utf-8") as f:
                    w = f.read().strip()
                if w:
                    _hot["words"], _hot["mtime"] = w[:600], m
        except OSError:
            pass
    return _hot["words"]


EXIT_FATAL = 2
EXIT_PROTOCOL = 3


class ProtocolError(RuntimeError):
    """Bad framing on the pipe (truncated, oversized, unknown kind). The stream cannot be resynced."""


# --------------------------------------------------------------------------
# framing
# --------------------------------------------------------------------------
def encode_frame(job_id: int, kind: int, body: bytes) -> bytes:
    if kind not in (K_JSON, K_PCM):
        raise ProtocolError(f"unknown frame kind {kind}")
    return HEADER.pack(int(job_id) & 0xFFFFFFFF, kind, len(body)) + bytes(body)


def encode_request(op: str, job_id: int = 0, pcm: Optional[bytes] = None, **fields) -> bytes:
    """Bytes to write to the worker's stdin for one request (decode adds the PCM frame)."""
    meta = {"op": op, "job_id": job_id}
    meta.update(fields)
    out = encode_frame(job_id, K_JSON, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
    if op == "decode":
        out += encode_frame(job_id, K_PCM, pcm or b"")
    return out


def _read_exact(stream, n: int) -> Optional[bytes]:
    """n bytes, or None on a clean EOF before the first byte. A short read after that is truncation."""
    if n == 0:
        return b""
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            if not buf:
                return None
            raise ProtocolError(f"truncated frame: wanted {n} bytes, got {len(buf)}")
        buf += chunk
    return bytes(buf)


def read_frame(stream) -> Optional[tuple[int, int, bytes]]:
    """Blocking read of one frame -> (job_id, kind, body); None at clean EOF.

    The caller owns the timeout (parent: read in a thread / select); the child
    blocks here by design and exits on EOF."""
    head = _read_exact(stream, HEADER.size)
    if head is None:
        return None
    if len(head) != HEADER.size:
        raise ProtocolError("short header")
    job_id, kind, n = HEADER.unpack(head)
    if kind not in (K_JSON, K_PCM):
        raise ProtocolError(f"unknown frame kind {kind}")
    if n > (MAX_JSON if kind == K_JSON else MAX_FRAME):
        raise ProtocolError(f"frame too large: {n} bytes")
    body = _read_exact(stream, n)
    if body is None:
        raise ProtocolError("EOF between header and body")
    return job_id, kind, body


def parse_reply(body: bytes) -> dict:
    try:
        d = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as e:
        raise ProtocolError(f"bad JSON frame: {e}") from None
    if not isinstance(d, dict):
        raise ProtocolError("JSON frame is not an object")
    return d


class FrameWriter:
    """Thread-safe frame writer. A dead pipe marks it broken instead of raising."""

    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()
        self.broken = False

    def send(self, obj: dict, job_id: int = 0) -> bool:
        data = encode_frame(job_id if isinstance(job_id, int) else 0, K_JSON,
                            json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"))
        with self.lock:
            if self.broken:
                return False
            try:
                self.stream.write(data)
                self.stream.flush()
                return True
            except (OSError, ValueError):
                self.broken = True
                return False


# --------------------------------------------------------------------------
# Transcript <-> dict
# --------------------------------------------------------------------------
def transcript_to_dict(t: Transcript) -> dict:
    return {
        "text": t.text, "lang": t.lang, "lang_p": t.lang_p,
        "segments": [{"start": s.start, "end": s.end, "text": s.text, "avg_logprob": s.avg_logprob,
                      "no_speech_prob": s.no_speech_prob, "compression_ratio": s.compression_ratio,
                      "words": [[w.start, w.end, w.text, w.p] for w in s.words]} for s in t.segments],
        "decode_ms": t.decode_ms, "audio_s": t.audio_s, "partial": t.partial, "ok": t.ok, "err": t.err,
    }


def transcript_from_dict(d: dict) -> Transcript:
    segs = tuple(
        Segment(float(s["start"]), float(s["end"]), s["text"], float(s["avg_logprob"]),
                float(s["no_speech_prob"]), float(s["compression_ratio"]),
                tuple(Word(float(w[0]), float(w[1]), w[2], float(w[3])) for w in s.get("words", ())))
        for s in d.get("segments", ()))
    return Transcript(d.get("text", ""), d.get("lang", ""), float(d.get("lang_p", 0.0)), segs,
                      int(d.get("decode_ms", 0)), float(d.get("audio_s", 0.0)),
                      bool(d.get("partial", False)), bool(d.get("ok", True)), d.get("err", ""))


# --------------------------------------------------------------------------
# settings
# --------------------------------------------------------------------------
@dataclass
class WorkerSettings:
    model: str = "large-v3-turbo"
    cpu_model: str = "small"
    kw_model: str = "tiny"
    device: str = "auto"                  # auto | cuda | cpu
    langs: tuple = ("en", "hi")
    beam_final: int = 5
    beam_partial: int = 1
    temperatures: tuple = (0.0, 0.2, 0.4)
    hotwords: str = DEFAULT_HOTWORDS
    hotwords_on_vetted_only: bool = True
    hinglish_prompt: str = HINGLISH_PROMPT
    dual_window: float = 0.25
    lang_prior: float = 0.15
    detect_s: float = 3.0
    max_decode_s: float = 60.0
    fake: Optional[dict] = None           # run FakeAsrBackend in the child (tests)

    @classmethod
    def from_cfg(cls, asr: AsrCfg, **over) -> "WorkerSettings":
        s = cls(model=asr.model, device=asr.device, langs=tuple(asr.langs), beam_final=asr.beam,
                hotwords_on_vetted_only=asr.hotwords_on_vetted_only)
        for k, v in over.items():
            setattr(s, k, v)
        return s

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "WorkerSettings":
        d = json.loads(text) if text else {}
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        for k in ("langs", "temperatures"):
            if k in known:
                known[k] = tuple(known[k])
        return cls(**known)


def build_argv(settings: Optional[WorkerSettings] = None, python: Optional[str] = None) -> list[str]:
    """Command line asr_pool uses to spawn the worker."""
    argv = [python or sys.executable, "-u", "-m", "voice.listening.asr_worker"]
    if settings is not None:
        argv += ["--settings", settings.to_json()]
    return argv


# --------------------------------------------------------------------------
# decode types + pure language policy
# --------------------------------------------------------------------------
@dataclass
class DecodeRequest:
    job_id: int
    pcm: bytes
    mode: str = "final"                   # final | partial | keyword
    lang_hint: Optional[str] = None
    prev_lang: Optional[str] = None
    vetted: bool = False
    vad: bool = False

    @property
    def audio_s(self) -> float:
        return len(self.pcm) / (RATE * 2)


@dataclass
class DecodeOutcome:
    transcript: Transcript
    alt: Optional[dict] = None
    extra: dict = field(default_factory=dict)


def mean_word_prob(segments: Sequence[Segment]) -> float:
    """Mean per-word probability; falls back to exp(avg_logprob) when there are no words. 0 for no text."""
    ps = [w.p for s in segments for w in s.words]
    if ps:
        return sum(ps) / len(ps)
    lp = [math.exp(min(0.0, s.avg_logprob)) for s in segments if s.text.strip()]
    return sum(lp) / len(lp) if lp else 0.0


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def is_prompt_echo(text: str, prompt: Optional[str]) -> bool:
    """True when the decoder just regurgitated the whole initial prompt (a classic hallucination on noise)."""
    if not prompt or not text.strip():
        return False
    body = _norm(prompt.split(":", 1)[-1])
    t = _norm(text)
    return bool(body) and (body in t or t.startswith("hinglish"))


def _sentences(t: str) -> list[str]:
    return [s for s in (_norm(x) for x in re.split(r"[.!?]+", t or "")) if s]


def is_made_up(text: str, prompt: Optional[str], audio_s: float) -> bool:
    """Whisper inventing on unclear audio (a video, a room): the same sentence 3+ times ("Sonic, open YouTube." x7,
    "Don't worry" x12), or long audio that came out as nothing but sentences of the prompt."""
    ss = _sentences(text)
    if not ss:
        return False
    counts: dict = {}
    for s in ss:
        if len(s.split()) >= 2:
            counts[s] = counts.get(s, 0) + 1
    if counts and max(counts.values()) >= 3:
        return True
    if audio_s >= 8.0 and len(" ".join(ss).split()) / audio_s < 0.4:
        return True                                   # 12.7 s of a video came out as "Sonic, open YouTube."
    ps = set(_sentences(prompt or ""))
    return bool(ps) and audio_s >= 3.0 and all(s in ps for s in ss)


@dataclass
class LangPlan:
    kind: str                             # forced | single | dual | auto
    runs: list                            # [(lang or None, prompt or None), ...] in decode order
    probs: dict = field(default_factory=dict)
    p: float = 0.0                        # probability reported for the first run's language


def _is_auto(h: Optional[str]) -> bool:
    return h is None or str(h).strip().lower() in ("", "auto", "none")


def plan_language(lang_hint: Optional[str], prev_lang: Optional[str], probs: Optional[dict],
                  langs: Sequence[str] = ("en", "hi"), *, window: float = 0.25, prior: float = 0.15,
                  hinglish_prompt: str = HINGLISH_PROMPT) -> LangPlan:
    """Pure language policy.

    1. A forced lang_hint wins (no detection needed).
    2. Hinglish: the two most likely languages overall are exactly en and hi and
       within `window` probability of each other -> decode both (en gets the
       Hinglish prompt), caller picks with pick_language_result().
    3. Otherwise the best of `langs` after a +`prior` bonus for prev_lang.
    Detection failure (probs None/empty) falls back to prev_lang, then langs[0].
    """
    if not _is_auto(lang_hint):
        return LangPlan("forced", [(str(lang_hint).lower(), None)], {}, 1.0)
    langs = tuple(langs) or ("en",)
    if len(langs) == 1:
        return LangPlan("forced", [(langs[0], None)], {}, 1.0)
    if not probs:
        pick = prev_lang if prev_lang in langs else langs[0]
        return LangPlan("single", [(pick, None)], {}, 0.0)
    top2 = sorted(probs, key=lambda k: probs[k], reverse=True)[:2]
    if (set(top2) == {"en", "hi"} and {"en", "hi"} <= set(langs)
            and abs(probs.get("en", 0.0) - probs.get("hi", 0.0)) < window):
        first = "hi" if prev_lang == "hi" else "en"
        order = [first, "hi" if first == "en" else "en"]
        runs = [(l, hinglish_prompt if l == "en" else None) for l in order]
        return LangPlan("dual", runs, dict(probs), probs.get(first, 0.0))
    adj = {l: probs.get(l, 0.0) + (prior if l == prev_lang else 0.0) for l in langs}
    best = max(langs, key=lambda l: adj[l])
    return LangPlan("single", [(best, None)], dict(probs), probs.get(best, 0.0))


def pick_language_result(a: dict, b: dict, *, tie: float = 0.03) -> tuple[dict, Optional[dict]]:
    """Choose between two candidate decodes. Candidates are dicts with `lang`, `text`, `score`
    (mean word probability) and optional `echo` (prompt regurgitation). `a` is the preferred one
    (prior-favoured): it wins ties within `tie`. Returns (winner, alt) where alt is a plain dict
    {lang, text, score} of the loser, or None when the loser is empty."""
    def eff(c: dict) -> float:
        if c.get("echo") or not str(c.get("text", "")).strip():
            return 0.0
        return float(c.get("score", 0.0))
    ea, eb = eff(a), eff(b)
    if eb > ea + tie:
        win, lose = b, a
    else:
        win, lose = a, b
    alt = None
    if str(lose.get("text", "")).strip() and not lose.get("echo"):
        alt = {"lang": lose.get("lang"), "text": lose.get("text"), "score": round(eff(lose), 4)}
    return win, alt


def collect_segments(it, abort: Callable[[], str]) -> tuple[list, str]:
    """Drain a lazy segment iterator, checking `abort()` before each segment is decoded.
    Returns (segments, reason) with reason '' when finished, else abort's reason."""
    out: list = []
    reason = ""
    iterator = iter(it)
    try:
        while True:
            reason = abort() or ""
            if reason:
                break
            try:
                out.append(next(iterator))
            except StopIteration:
                break
    finally:
        close = getattr(iterator, "close", None)
        if close:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass
    return out, reason


def pcm_to_float32(pcm: bytes):
    """s16le bytes -> float32 numpy array in [-1, 1). Needs numpy (only the real backend does)."""
    import numpy as np
    n = len(pcm) - (len(pcm) & 1)
    return np.frombuffer(pcm[:n], dtype="<i2").astype(np.float32) / 32768.0


def _cuda_error(e: BaseException) -> bool:
    m = str(e).lower()
    return any(k in m for k in ("cuda", "cublas", "cudnn", "libcu", "out of memory", "no kernel image"))


# --------------------------------------------------------------------------
# fake backend (tests, asr_pool tests)
# --------------------------------------------------------------------------
class FakeAsrCrash(RuntimeError):
    """Raised by FakeAsrBackend for a scripted crash when not running as a real child process."""


class FakeAsrBackend:
    """Scripted backend with the same interface as WhisperBackend.

    `script` is a list consumed in order, a dict keyed by job_id, or a callable(req)->item.
    An item is a str (the text), a Transcript, an Exception (raised), or a dict:
      text, lang, lang_p, delay (s before the first segment), segments=[str|{text,delay,...}],
      words_p, no_speech, avg_logprob, alt (dict passed through), hang (True: ignore abort and
      block until release()), crash (True: hard exit in a child process, FakeAsrCrash otherwise),
      error (str: raise RuntimeError), mode_delay.
    Hangs wait on an Event with a cap (`hang_max_s`) so a leaked test thread always ends.
    """

    name = "fake"

    def __init__(self, script=None, *, default_text: str = "", sleep: Callable[[float], None] = time.sleep,
                 on_crash: Optional[Callable[[], None]] = None, load_delay: float = 0.0,
                 load_fail: str = "", hang_max_s: float = 30.0, model: str = "fake", device: str = "cpu",
                 kw_model: str = "fake-tiny"):
        self.script = script if script is not None else []
        self.default_text = default_text
        self.sleep = sleep
        self.on_crash = on_crash
        self.load_delay = load_delay
        self.load_fail = load_fail
        self.hang_max_s = hang_max_s
        self.model, self.device, self.kw_model = model, device, kw_model
        self.calls: list[dict] = []
        self.loaded = False
        self.release_evt = threading.Event()
        self._lock = threading.Lock()
        self._i = 0

    @classmethod
    def from_spec(cls, spec: dict, **kw) -> "FakeAsrBackend":
        spec = dict(spec or {})
        return cls(spec.pop("script", None), **{**spec, **kw})

    def release(self) -> None:
        self.release_evt.set()

    def load(self) -> dict:
        if self.load_delay:
            self.sleep(self.load_delay)
        if self.load_fail:
            raise RuntimeError(self.load_fail)
        self.loaded = True
        return {"model": self.model, "device": self.device, "kw_model": self.kw_model, "kw_device": self.device,
                "compute": "fake", "fallback": False, "fallback_reason": ""}

    def close(self) -> None:
        self.release_evt.set()

    def _item(self, req: DecodeRequest):
        s = self.script
        if callable(s):
            return s(req)
        if isinstance(s, dict):
            return s.get(req.job_id, self.default_text)
        with self._lock:
            if self._i < len(s):
                self._i += 1
                return s[self._i - 1]
        return self.default_text

    def decode(self, req: DecodeRequest, abort: Callable[[], str]) -> DecodeOutcome:
        self.calls.append({"job_id": req.job_id, "mode": req.mode, "lang_hint": req.lang_hint,
                           "prev_lang": req.prev_lang, "vetted": req.vetted, "vad": req.vad,
                           "n_bytes": len(req.pcm)})
        t0 = time.monotonic()
        it = self._item(req)
        if isinstance(it, BaseException):
            raise it
        if isinstance(it, Transcript):
            return DecodeOutcome(it)
        spec = {"text": it} if isinstance(it, str) else dict(it)
        if spec.get("crash"):
            if self.on_crash:
                self.on_crash()
            raise FakeAsrCrash("scripted crash")
        if spec.get("error"):
            raise RuntimeError(spec["error"])
        if spec.get("hang"):
            self.release_evt.wait(self.hang_max_s)      # deliberately ignores abort: models a stuck C call
        if spec.get("delay"):
            self.sleep(float(spec["delay"]))
        audio_s = req.audio_s
        text = spec.get("text", "")
        segspec = spec.get("segments")
        if segspec is None:
            segspec = [text] if text else []
        wp = float(spec.get("words_p", 0.9))
        lang = spec.get("lang", req.lang_hint if not _is_auto(req.lang_hint) else (req.prev_lang or "en"))
        n = max(1, len(segspec))

        def gen():
            for i, sp in enumerate(segspec):
                sd = {"text": sp} if isinstance(sp, str) else dict(sp)
                if sd.get("delay"):
                    self.sleep(float(sd["delay"]))
                st, en = audio_s * i / n, audio_s * (i + 1) / n
                toks = sd["text"].split()
                step = (en - st) / max(1, len(toks))
                words = tuple(Word(st + k * step, st + (k + 1) * step, w, wp) for k, w in enumerate(toks)) \
                    if req.mode == "final" else ()
                yield Segment(st, en, sd["text"], float(spec.get("avg_logprob", -0.3)),
                              float(spec.get("no_speech", 0.02)), float(spec.get("compression", 1.2)), words)

        segs, reason = collect_segments(gen(), abort)
        joined = " ".join(s.text.strip() for s in segs if s.text.strip())
        t = Transcript(joined, lang, float(spec.get("lang_p", 0.97)), tuple(segs),
                       int((time.monotonic() - t0) * 1000), audio_s, req.mode == "partial",
                       not reason, reason)
        return DecodeOutcome(t, spec.get("alt"), {"model": self.kw_model if req.mode == "keyword" else self.model,
                                                  "truncated": reason})


# --------------------------------------------------------------------------
# CUDA preload (moved from listen.py)
# --------------------------------------------------------------------------
def _venvs() -> tuple:
    win = sys.platform == "win32"
    return (os.environ.get("NIMBUS_VENV", ""),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "nimbus", "venv") if win else "",
            os.path.expanduser("~/.local/share/nimbus/venv"),
            os.path.expanduser("~/AI/caller/.venv"))


def preload_cuda_libs() -> list[str]:
    """Make pip's nvidia-cublas / cudnn wheels loadable by ctranslate2. Best effort; returns what it touched.
    Only called by the child entry point, never at import."""
    import ctypes
    touched: list[str] = []
    venvs = _venvs()
    if sys.platform == "win32":
        for v in venvs:
            for d in glob.glob(os.path.join(v, "Lib", "site-packages", "nvidia", "*", "bin")) if v else []:
                try:
                    os.add_dll_directory(d)
                    os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                    touched.append(d)
                except OSError:
                    pass
    else:
        base = next((os.path.join(v, "lib") for v in venvs if v and os.path.isdir(v)), sys.prefix + "/lib")
        for pat in ("*/site-packages/nvidia/cublas/lib/libcublasLt.so.12", "*/site-packages/nvidia/cublas/lib/libcublas.so.12",
                    "*/site-packages/nvidia/cudnn/lib/libcudnn*.so.9"):
            for f in sorted(glob.glob(os.path.join(base, pat))):
                try:
                    ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
                    touched.append(f)
                except OSError:
                    pass
    return touched


# --------------------------------------------------------------------------
# real backend (faster-whisper)
# --------------------------------------------------------------------------
def _default_factory(name: str, device: str, compute: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError("faster-whisper is not installed (pip install faster-whisper)") from e
    return WhisperModel(name, device=device, compute_type=compute, cpu_threads=4 if device == "cpu" else 0)


def _cuda_count() -> int:
    try:
        import ctranslate2
        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # noqa: BLE001
        return 0


class WhisperBackend:
    """faster-whisper behind the worker interface. `model_factory(name, device, compute)` and
    `cuda_count()` are injectable so the policy can be tested with fake models."""

    name = "whisper"

    def __init__(self, settings: Optional[WorkerSettings] = None, *, model_factory=None, cuda_count=None):
        self.s = settings or WorkerSettings()
        self.factory = model_factory or _default_factory
        self.cuda_count = cuda_count or _cuda_count
        self.big = None
        self.kw = None
        self.device = ""
        self.model_name = ""
        self.compute = ""
        self.fallback = False
        self.fallback_reason = ""
        self._lock = threading.RLock()
        self._kw_lock = threading.Lock()
        self._kw_failed = ""
        self._pcm_conv = pcm_to_float32

    # ---- loading ----
    def _load_big(self, force_cpu: bool = False) -> None:
        dev = self.s.device
        if force_cpu:
            dev = "cpu"
        elif dev == "auto":
            dev = "cuda" if self.cuda_count() > 0 else "cpu"
            if dev == "cpu":
                self.fallback, self.fallback_reason = True, "no CUDA device"
        if dev == "cuda":
            name = os.environ.get("NIMBUS_WHISPER") or self.s.model
            try:
                self.big = self.factory(name, "cuda", "float16")
                self.device, self.model_name, self.compute = "cuda", name, "float16"
                return
            except Exception as e:  # noqa: BLE001  (no cuBLAS/cuDNN: fall back rather than stay deaf)
                self.fallback, self.fallback_reason = True, f"GPU load failed: {e}"
        name = self.s.cpu_model
        self.big = self.factory(name, "cpu", "int8")
        self.device, self.model_name, self.compute = "cpu", name, "int8"

    def _to_cpu(self, why: str) -> None:
        with self._lock:
            self.fallback, self.fallback_reason = True, why
            self.big = None
            with self._kw_lock:
                self.kw = None
            self._load_big(force_cpu=True)
            self.fallback, self.fallback_reason = True, why

    def _ensure_big(self):
        with self._lock:
            if self.big is None:
                self._load_big()
            return self.big

    def _ensure_kw(self):
        with self._kw_lock:
            if self.kw is None:
                if self._kw_failed:
                    raise RuntimeError(self._kw_failed)
                self._ensure_big()
                dev = self.device or "cpu"
                try:
                    self.kw = self.factory(self.s.kw_model, dev, "float16" if dev == "cuda" else "int8")
                except Exception as e:  # noqa: BLE001
                    self._kw_failed = f"keyword model unavailable: {e}"
                    raise RuntimeError(self._kw_failed) from None
            return self.kw

    def load(self) -> dict:
        """Load the big model (idempotent), warm it with 0.5 s of silence (shakes out missing CUDA libs and
        compiles kernels), then the keyword model. Raises if no model could be loaded at all."""
        self._ensure_big()
        try:
            self.decode(DecodeRequest(0, b"\x00" * (RATE // 2 * 2), "partial", "en"), lambda: "")
        except Exception as e:  # noqa: BLE001
            if self.big is None:
                raise
            print(f"asr_worker warm-up decode failed: {e}", file=sys.stderr)
        kw_err = ""
        try:
            self._ensure_kw()
        except Exception as e:  # noqa: BLE001
            kw_err = str(e)
        return {"model": self.model_name, "device": self.device, "compute": self.compute,
                "kw_model": self.s.kw_model if self.kw is not None else "", "kw_device": self.device if self.kw else "",
                "kw_error": kw_err, "fallback": self.fallback, "fallback_reason": self.fallback_reason}

    def close(self) -> None:
        self.big = self.kw = None

    # ---- decoding ----
    def decode(self, req: DecodeRequest, abort: Callable[[], str]) -> DecodeOutcome:
        try:
            return self._decode(req, abort)
        except Exception as e:  # noqa: BLE001
            if self.device == "cuda" and _cuda_error(e):
                self._to_cpu(f"CUDA failed at decode: {e}")
                return self._decode(req, abort)
            raise

    def _detect(self, model, audio) -> dict:
        clip = audio[: int(self.s.detect_s * RATE)]
        try:
            r = model.detect_language(clip)
            probs = r[-1] if isinstance(r, (tuple, list)) else r
            return dict(probs)
        except Exception:  # noqa: BLE001
            return {}

    def _kwargs(self, req: DecodeRequest, lang, prompt) -> dict:
        final = req.mode == "final"
        kw = dict(language=lang, task="transcribe", beam_size=self.s.beam_final if final else self.s.beam_partial,
                  best_of=1, vad_filter=bool(req.vad), condition_on_previous_text=False,
                  word_timestamps=final,
                  temperature=list(self.s.temperatures) if final else 0.0)
        if not prompt and lang == "en" and req.mode != "keyword":
            prompt = NIMBUS_PROMPT   # benchmark 2026-12-21 (20 real commands): wake caught 12/15 -> 14/15, WER 17% -> 7%
        if prompt:
            kw["initial_prompt"] = prompt
        if req.mode != "keyword" and self.s.hotwords and (req.vetted or not self.s.hotwords_on_vetted_only):
            # the default list is extended by nimbusd's vocab module (app names, contacts, corrections)
            kw["hotwords"] = _hotwords() if self.s.hotwords == DEFAULT_HOTWORDS else self.s.hotwords
        return kw

    @staticmethod
    def _conv(s) -> Segment:
        words = tuple(Word(float(w.start), float(w.end), str(w.word).strip(), float(w.probability))
                      for w in (getattr(s, "words", None) or ()))
        return Segment(float(s.start), float(s.end), str(s.text).strip(), float(s.avg_logprob),
                       float(s.no_speech_prob), float(s.compression_ratio), words)

    def _run(self, model, audio, req, lang, prompt, abort):
        kw = self._kwargs(req, lang, prompt)
        gen, info = model.transcribe(audio, **kw)
        segs, reason = collect_segments((self._conv(s) for s in gen), abort)
        text = " ".join(s.text for s in segs if s.text).strip()
        used = lang or getattr(info, "language", None) or ""
        sent = kw.get("initial_prompt") or prompt        # the prompt Whisper really got (the Sonic hint is added in _kwargs)
        return {"lang": used, "text": text, "segs": tuple(segs), "reason": reason, "score": mean_word_prob(segs),
                "echo": is_prompt_echo(text, sent) or is_made_up(text, sent, float(getattr(req, "audio_s", 0) or 0))}

    def _decode(self, req: DecodeRequest, abort) -> DecodeOutcome:
        t0 = time.monotonic()
        audio = self._pcm_conv(req.pcm)
        keyword = req.mode == "keyword"
        model = self._ensure_kw() if keyword else self._ensure_big()
        t_lang = time.monotonic()
        if keyword:
            lang = None if _is_auto(req.lang_hint) and not req.prev_lang else \
                (req.lang_hint if not _is_auto(req.lang_hint) else req.prev_lang)
            plan = LangPlan("forced" if lang else "auto", [(lang, None)], {}, 1.0 if lang else 0.0)
        elif req.mode == "partial" and _is_auto(req.lang_hint) and req.prev_lang in self.s.langs:
            plan = LangPlan("single", [(req.prev_lang, None)], {}, 0.0)     # partials skip detection: speed
        elif _is_auto(req.lang_hint) and len(self.s.langs) > 1:
            plan = plan_language(None, req.prev_lang, self._detect(model, audio), self.s.langs,
                                 window=self.s.dual_window, prior=self.s.lang_prior,
                                 hinglish_prompt=self.s.hinglish_prompt)
            if req.mode == "partial" and plan.kind == "dual":              # no double decode for partials
                plan = LangPlan("single", [(plan.runs[0][0], None)], plan.probs, plan.p)
        else:
            plan = plan_language(req.lang_hint, req.prev_lang, None, self.s.langs)
        lang_ms = int((time.monotonic() - t_lang) * 1000)
        first = self._run(model, audio, req, plan.runs[0][0], plan.runs[0][1], abort)
        cand, alt, dual = first, None, False
        if plan.kind == "dual" and not first["reason"] and not abort():
            second = self._run(model, audio, req, plan.runs[1][0], plan.runs[1][1], abort)
            if not second["reason"]:
                dual = True
                cand, alt = pick_language_result(first, second)
        lang = cand["lang"] or "en"
        lang_p = plan.probs.get(lang, plan.p) if plan.probs else (1.0 if plan.kind == "forced" else plan.p)
        if cand.get("echo"):
            text, segs = "", ()
        else:
            text, segs = cand["text"], cand["segs"]
        reason = cand["reason"]
        t = Transcript(text, lang, float(lang_p), tuple(segs), int((time.monotonic() - t0) * 1000),
                       req.audio_s, req.mode == "partial", not reason, reason)
        return DecodeOutcome(t, alt, {"model": self.s.kw_model if keyword else self.model_name,
                                      "device": self.device, "dual": dual, "plan": plan.kind,
                                      "lang_ms": lang_ms, "truncated": reason,
                                      "fallback": self.fallback})


# --------------------------------------------------------------------------
# server
# --------------------------------------------------------------------------
class AsrServer:
    """Protocol loop around a backend. In-process testable: give it any pair of binary streams."""

    def __init__(self, backend, reader, writer, *, settings: Optional[WorkerSettings] = None,
                 now: Callable[[], float] = time.monotonic, on_fatal: Optional[Callable[[int], None]] = None):
        self.backend = backend
        self.reader = reader
        self.out = writer if isinstance(writer, FrameWriter) else FrameWriter(writer)
        self.s = settings or WorkerSettings()
        self.now = now
        self.on_fatal = on_fatal
        self.big_q: queue.Queue = queue.Queue(maxsize=8)
        self.kw_q: queue.Queue = queue.Queue(maxsize=4)
        self.cancelled: set = set()
        self.busy: dict = {}
        self.started = now()
        self.exit_code = 0
        self.stopping = threading.Event()
        self._threads: list[threading.Thread] = []
        self._pending: Optional[tuple[int, dict]] = None

    # ---- output helpers ----
    def error(self, job_id: int, msg: str, fatal: bool = False) -> None:
        self.out.send({"type": "error", "job_id": job_id, "msg": msg, "fatal": fatal}, job_id)

    def _fatal(self, code: int) -> None:
        self.exit_code = code
        self.stopping.set()
        if self.on_fatal:
            self.on_fatal(code)

    # ---- lanes ----
    def _start_lanes(self) -> None:
        for name, q in (("big", self.big_q), ("kw", self.kw_q)):
            t = threading.Thread(target=self._lane, args=(name, q), name=f"asr-{name}", daemon=True)
            t.start()
            self._threads.append(t)

    def _lane(self, lane: str, q: queue.Queue) -> None:
        while not self.stopping.is_set():
            try:
                item = q.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                return
            try:
                if item[0] == "warm":
                    self._do_warm()
                else:
                    self._do_decode(lane, item)
            except BaseException as e:  # noqa: BLE001  a lane must survive any single job
                jid = item[1] if item[0] == "decode" else 0
                self.error(jid, f"{type(e).__name__}: {e}")
            finally:
                self.busy.pop(lane, None)

    def _do_warm(self) -> None:
        self.busy["big"] = (0, self.now())
        try:
            info = self.backend.load()
        except BaseException as e:  # noqa: BLE001
            self.error(0, f"model load failed: {e}", fatal=True)
            self._fatal(EXIT_FATAL)
            return
        self.out.send({"type": "ready", "pid": os.getpid(), **info})

    def _abort_fn(self, job_id: int, deadline_at: float) -> Callable[[], str]:
        def abort() -> str:
            if self.stopping.is_set():
                return "stopping"
            if job_id in self.cancelled:
                return "cancelled"
            if self.now() >= deadline_at:
                return "deadline"
            return ""
        return abort

    def _do_decode(self, lane: str, item: tuple) -> None:
        _, job_id, meta, pcm, deadline_at = item
        abort = self._abort_fn(job_id, deadline_at)
        why = abort()
        if why:
            self.error(job_id, "deadline_expired" if why == "deadline" else why)
            self.cancelled.discard(job_id)
            return
        self.busy[lane] = (job_id, self.now())
        req = DecodeRequest(job_id, pcm, meta.get("mode", "final"), meta.get("lang_hint"),
                            meta.get("prev_lang"), bool(meta.get("vetted")), bool(meta.get("vad")))
        out = self.backend.decode(req, abort)
        self.cancelled.discard(job_id)
        reply = {"type": "result", "job_id": job_id, "mode": req.mode, "alt": out.alt}
        reply.update(transcript_to_dict(out.transcript))
        reply.update(out.extra)
        self.out.send(reply, job_id)

    # ---- request loop ----
    def _enqueue_decode(self, job_id: int, meta: dict, pcm: bytes, recv: float) -> None:
        mode = meta.get("mode", "final")
        if mode not in ("final", "partial", "keyword"):
            self.error(job_id, f"bad mode {mode!r}")
            return
        d = meta.get("deadline_s")
        budget = self.s.max_decode_s if not d or d <= 0 else min(float(d), self.s.max_decode_s)
        item = ("decode", job_id, meta, pcm, recv + budget)
        q = self.kw_q if mode == "keyword" else self.big_q
        try:
            q.put_nowait(item)
        except queue.Full:
            self.error(job_id, "queue_full")

    def run(self) -> int:
        """Serve until quit / EOF / fatal. Returns the process exit code."""
        self._start_lanes()
        try:
            while not self.stopping.is_set():
                try:
                    fr = read_frame(self.reader)
                except ProtocolError as e:
                    self.error(0, f"protocol: {e}", fatal=True)
                    self.exit_code = EXIT_PROTOCOL
                    break
                except (OSError, ValueError):
                    break
                if fr is None:                      # parent closed stdin: it is gone, so are we
                    break
                job_id, kind, body = fr
                if kind == K_JSON:
                    if self._pending is not None:
                        self.error(self._pending[0], "decode request without PCM")
                        self._pending = None
                    try:
                        meta = parse_reply(body)
                    except ProtocolError as e:
                        self.error(job_id, str(e))
                        continue
                    op = meta.get("op")
                    if op == "decode":
                        self._pending = (job_id, meta)
                    elif op == "ping":
                        self.out.send({"type": "pong", "seq": meta.get("seq"),
                                       "busy": [v[0] for v in list(self.busy.values())],
                                       "queued": self.big_q.qsize() + self.kw_q.qsize(),
                                       "up_s": round(self.now() - self.started, 3)}, job_id)
                    elif op == "warm":
                        try:
                            self.big_q.put_nowait(("warm",))
                        except queue.Full:
                            self.error(0, "queue_full")
                    elif op == "cancel":
                        try:
                            if len(self.cancelled) >= 256:      # cancels for jobs that already finished never drain
                                self.cancelled.clear()
                            self.cancelled.add(int(meta.get("job_id", job_id)))
                        except (TypeError, ValueError):
                            self.error(job_id, "bad cancel job_id")
                    elif op == "quit":
                        break
                    else:
                        self.error(job_id, f"unknown op {op!r}")
                else:
                    if self._pending is None or self._pending[0] != job_id:
                        self.error(job_id, "PCM frame without matching decode request")
                        continue
                    _, meta = self._pending
                    self._pending = None
                    try:
                        real_id = int(meta.get("job_id", job_id))
                    except (TypeError, ValueError):
                        real_id = job_id
                    self._enqueue_decode(real_id, meta, body, self.now())
        finally:
            self.stopping.set()
            for q in (self.big_q, self.kw_q):
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
        return self.exit_code


# --------------------------------------------------------------------------
# process entry
# --------------------------------------------------------------------------
def _claim_stdio():
    """Keep fd 1 for the protocol only; anything a library prints goes to stderr."""
    out_fd = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    if sys.platform == "win32":
        import msvcrt
        msvcrt.setmode(out_fd, os.O_BINARY)
        msvcrt.setmode(0, os.O_BINARY)
    return sys.stdin.buffer, os.fdopen(out_fd, "wb", buffering=0)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m voice.listening.asr_worker")
    ap.add_argument("--settings", default="", help="WorkerSettings as JSON")
    ap.add_argument("--fake", default="", help="FakeAsrBackend spec as JSON (tests)")
    args = ap.parse_args(argv)
    settings = WorkerSettings.from_json(args.settings)
    if args.fake:
        settings.fake = json.loads(args.fake)
    rin, rout = _claim_stdio()
    if settings.fake is not None:
        backend = FakeAsrBackend.from_spec(settings.fake, on_crash=lambda: os._exit(13))
    else:
        try:
            preload_cuda_libs()
        except Exception as e:  # noqa: BLE001
            print(f"cuda preload failed: {e}", file=sys.stderr)
        backend = WhisperBackend(settings)
    srv = AsrServer(backend, rin, rout, settings=settings, on_fatal=lambda c: os._exit(c))
    code = srv.run()
    try:
        rout.flush()
    except Exception:  # noqa: BLE001
        pass
    os._exit(code)      # daemon threads may be stuck in C code: never wait for them


if __name__ == "__main__":
    main()
