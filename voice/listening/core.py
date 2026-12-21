"""Nimbus listening v2: core contract.

Stdlib only. No I/O and no threads at import time. Every other listening module
imports ONLY from here (plus the specific modules named in its spec) and is
built by name through the registry, so modules never import each other.

Rules this file enforces for the whole package:
  * every phase has a deadline, a timeout is a normal event, never an exception
  * illegal state transitions are counted and ignored, never raised
  * the bus never blocks a publisher and never lets one slow handler starve the rest
  * every utterance, wake/barge hit and timeout yields exactly one Decision
"""
from __future__ import annotations

import collections
import dataclasses
import enum
import math
import os
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import (Any, Callable, Iterator, Literal, Optional, Protocol,
                    runtime_checkable)

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------
SR = 16000
FRAME_MS = 20
FRAME_SAMPLES = 320
FRAME_BYTES = 640            # s16le mono
BYTES_PER_SECOND = SR * 2

F_GAP = 1                    # audio dropped before this frame
F_AEC = 2                    # echo-cancelled
F_REPLAY = 4                 # injected by the harness

EXIT_RESTART = 75            # exit code that asks the shell to relaunch us
LOG_VERSION = 1
BACKOFF_S = (0.25, 0.5, 1.0, 2.0, 5.0)
HANDLER_BUDGET_S = 0.2       # bus per-handler budget

# Named fault points (FaultHook.hit). Modules may add more; these are the
# ones the harness arms by default.
FAULT_POINTS = (
    "capture.read", "capture.open", "aec.process", "vad.process",
    "endpoint.feed", "asr.decode", "asr.spawn", "decide.run",
    "protocol.write", "wake.process", "speaker.embed", "context.poll",
    "intentgate.query", "bus.handler", "barge.decode",
)

# Shared feature vocabulary. All 0..1 unless noted; absent means unknown.
FEATURE_KEYS = (
    "wake.hit", "wake.score", "wake.text",
    "spk.sim",                      # -1..1
    "spk.enrolled",
    "play.corr", "tts.overlap", "tts.active",
    "asr.avg_logprob",              # raw
    "asr.no_speech",
    "asr.compress",                 # raw
    "asr.cps",                      # raw
    "asr.vad_overlap",
    "asr.dur",                      # seconds
    "asr.nwords",                   # raw
    "asr.lang_p",
    "hall.p",
    "lex.cmd", "lex.other_addressee", "lex.incomplete", "lex.question", "lex.presence",
    "lex.continuation",
    "conv.followup_open",
    "conv.since_reply_s",           # raw
    "conv.pending_q",
    "ctx.media", "ctx.call", "ctx.game", "ctx.headset",
    "llm.p", "turn.complete_p", "barge.word",
)
FEATURE_SET = frozenset(FEATURE_KEYS)
RAW_FEATURES = frozenset({
    "asr.avg_logprob", "asr.compress", "asr.cps", "asr.dur", "asr.nwords",
    "conv.since_reply_s", "spk.sim",
})

REASONS = frozenset({
    "wake_text", "wake_hit", "followup_open", "followup_expired", "cmd_like",
    "other_addressee", "incomplete", "hallucination", "hint_echo", "tts_echo",
    "play_corr", "spk_low", "spk_high", "call_mode", "media_mode", "low_conf",
    "too_short", "empty", "stale", "barge_word", "ptt", "llm_yes", "llm_no",
    "user_corrected", "queue_drop", "decode_timeout", "forced_idle", "enrolling",
})

BUS_TOPICS = (
    "tts.start", "tts.end", "task.state", "mode.changed", "device.changed",
    "wake.hit", "phase.changed", "job.state", "feedback", "mute", "fault",
    "status", "level", "vad.bias", "tts.pcm", "tts.interrupt", "aec.erle", "aec.delay",
    "aec.chirp", "protocol.event", "barge.decision", "conv.state", "listen.state",
)

# --------------------------------------------------------------------------
# Clocks
# --------------------------------------------------------------------------
@runtime_checkable
class Clock(Protocol):
    def now(self) -> float: ...
    def wall(self) -> float: ...
    def sleep(self, s: float) -> None: ...


class RealClock:
    __slots__ = ()

    def now(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, s: float) -> None:
        if s > 0:
            time.sleep(s)


class ClockStuck(RuntimeError):
    """FakeClock.sleep waited a long real time and nobody advanced the clock."""


class FakeClock:
    """Deterministic clock. Time only moves when advance() is called.

    sleep() blocks until advance() passes its deadline. advance() wakes
    sleepers in deadline order and sets now() to each deadline as it goes, so
    a sleeper always observes the time it asked for.
    """

    def __init__(self, start: float = 0.0, wall_epoch: float = 1_700_000_000.0,
                 real_timeout: float = 30.0):
        self._t = float(start)
        self._wall0 = float(wall_epoch) - float(start)
        self._lock = threading.Lock()
        self._sleepers: list[tuple[float, int, threading.Event, threading.Event]] = []
        self._ctr = 0
        self._cv = threading.Condition(self._lock)
        self.real_timeout = real_timeout

    def now(self) -> float:
        return self._t

    def wall(self) -> float:
        return self._wall0 + self._t

    def sleep(self, s: float) -> None:
        if s <= 0:
            return
        wake, done = threading.Event(), threading.Event()
        with self._cv:
            self._ctr += 1
            self._sleepers.append((self._t + s, self._ctr, wake, done))
            self._cv.notify_all()
        ok = wake.wait(self.real_timeout)
        done.set()
        if not ok:
            raise ClockStuck(f"FakeClock.sleep({s}) never reached; advance() was not called")

    def sleepers(self) -> int:
        with self._lock:
            return len(self._sleepers)

    def wait_for_sleepers(self, n: int = 1, timeout: float = 5.0) -> bool:
        """Block (real time) until at least n threads are sleeping on this clock."""
        end = time.monotonic() + timeout
        with self._cv:
            while len(self._sleepers) < n:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cv.wait(left)
        return True

    def advance(self, dt: float) -> float:
        if dt < 0:
            raise ValueError("FakeClock cannot go backwards")
        target = self._t + dt
        while True:
            with self._lock:
                due = [x for x in self._sleepers if x[0] <= target]
                if not due:
                    self._t = target
                    return self._t
                due.sort(key=lambda x: (x[0], x[1]))
                nxt = due[0]
                self._sleepers.remove(nxt)
                self._t = max(self._t, nxt[0])
            nxt[2].set()
            nxt[3].wait(5.0)

    def tick(self, n: int, step: float) -> float:
        for _ in range(n):
            self.advance(step)
        return self._t


# --------------------------------------------------------------------------
# Enums
# --------------------------------------------------------------------------
class Mode(enum.Enum):
    ACTIVE = "active"
    MEDIA = "media"
    CALL = "call"
    GAME = "game"
    PAUSED = "paused"
    PRIVACY = "privacy"


class Verdict(enum.Enum):
    ACT = "act"
    ASK = "ask"
    IGNORE = "ignore"
    INTERRUPT = "interrupt"
    WAKE_ONLY = "wake_only"


class Phase(enum.Enum):
    BOOT = "boot"
    IDLE = "idle"
    SPEECH = "speech"
    FOLLOWUP = "followup"
    PTT = "ptt"
    SUSPENDED = "suspended"
    RECOVER = "recover"


class Event(enum.Enum):
    boot_ok = "boot_ok"
    speech_start = "speech_start"
    speech_end = "speech_end"
    utt_cap = "utt_cap"
    followup_open = "followup_open"
    followup_close = "followup_close"
    ptt_start = "ptt_start"
    ptt_stop = "ptt_stop"
    ptt_cancel = "ptt_cancel"
    suspend = "suspend"
    resume = "resume"
    fault = "fault"
    recovered = "recovered"
    timeout = "timeout"


class JobState(enum.Enum):
    QUEUED = "queued"
    DECODING = "decoding"
    DECIDING = "deciding"
    DISPATCH = "dispatch"
    DONE = "done"
    DROPPED = "dropped"
    EXPIRED = "expired"


# --------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------
@dataclass(slots=True)
class Frame:
    seq: int
    t: float
    pcm: bytes
    flags: int = 0


@dataclass(slots=True)
class Utterance:
    id: int
    t0: float
    t1: float
    pcm: bytes
    preroll_ms: int
    source: Literal["auto", "ptt", "barge", "wake"]
    ctx: dict
    feats: dict[str, float]
    truncated: bool = False
    complete_p: Optional[float] = None

    @property
    def audio_s(self) -> float:
        return len(self.pcm) / BYTES_PER_SECOND


@dataclass(slots=True)
class Word:
    start: float
    end: float
    text: str
    p: float


@dataclass(slots=True)
class Segment:
    start: float
    end: float
    text: str
    avg_logprob: float
    no_speech_prob: float
    compression_ratio: float
    words: tuple[Word, ...] = ()


@dataclass(slots=True)
class Transcript:
    text: str
    lang: str
    lang_p: float
    segments: tuple[Segment, ...]
    decode_ms: int
    audio_s: float
    partial: bool = False
    ok: bool = True
    err: str = ""


@dataclass(slots=True)
class Reason:
    code: str
    stage: str
    weight: float = 0.0
    detail: str = ""

    def __post_init__(self):
        if self.code not in REASONS:
            raise ValueError(f"unknown reason code {self.code!r}")

    def to_json(self) -> dict:
        d = {"code": self.code, "stage": self.stage, "weight": round(self.weight, 4)}
        if self.detail:
            d["detail"] = self.detail
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Reason":
        return cls(d["code"], d.get("stage", ""), float(d.get("weight", 0.0)), d.get("detail", ""))


@dataclass(slots=True)
class Health:
    ok: bool
    state: str
    last_beat: float
    counters: dict[str, int]


@dataclass(slots=True)
class ConvState:
    followup_open: bool = False
    since_reply_s: float = 1e9
    pending_q: bool = False
    last_text: str = ""
    last_reply: str = ""
    task_running: bool = False
    tts_active: bool = False
    ignore_streak: int = 0


@dataclass(slots=True)
class Evidence:
    utt: Utterance
    tr: Optional[Transcript]
    conv: ConvState
    mode: Mode
    feats: dict[str, float]


@dataclass(slots=True)
class FeatureSet:
    values: dict[str, float]
    reasons: tuple[Reason, ...] = ()
    hard: Optional[tuple[Verdict, str]] = None


@dataclass(slots=True)
class Decision:
    utt_id: int
    verdict: Verdict
    p: float
    text: str
    lang: str
    route: Literal["wake", "followup", "command", "barge", "ptt", "pending", "none"]
    reasons: tuple[Reason, ...]
    feats: dict[str, float]
    phase: str
    mode: str
    latency_ms: int
    t: float

    def to_json(self) -> dict:
        return {
            "utt_id": self.utt_id, "verdict": self.verdict.value,
            "p": round(float(self.p), 4), "text": self.text, "lang": self.lang,
            "route": self.route, "reasons": [r.to_json() for r in self.reasons],
            "feats": {k: round(float(v), 4) for k, v in self.feats.items()},
            "phase": self.phase, "mode": self.mode,
            "latency_ms": int(self.latency_ms), "t": self.t,
        }

    @classmethod
    def from_json(cls, d: dict) -> "Decision":
        return cls(
            utt_id=int(d["utt_id"]), verdict=Verdict(d["verdict"]), p=float(d["p"]),
            text=d.get("text", ""), lang=d.get("lang", ""), route=d.get("route", "none"),
            reasons=tuple(Reason.from_json(r) for r in d.get("reasons", ())),
            feats={k: float(v) for k, v in d.get("feats", {}).items()},
            phase=d.get("phase", ""), mode=d.get("mode", ""),
            latency_ms=int(d.get("latency_ms", 0)), t=float(d.get("t", 0.0)),
        )

    def codes(self) -> tuple[str, ...]:
        return tuple(r.code for r in self.reasons)


def log_line(d: Decision, ts: float) -> dict:
    """JSONL record: Decision.to_json() plus ts and v=1."""
    rec = d.to_json()
    rec["ts"] = ts
    rec["v"] = LOG_VERSION
    return rec


def make_decision(utt_id: int, verdict: Verdict, *, p: float = 0.0, text: str = "",
                  lang: str = "", route: str = "none", reasons=(), feats=None,
                  phase: str = "", mode: str = "", latency_ms: int = 0,
                  t: float = 0.0) -> Decision:
    """Convenience constructor with sane defaults (timeouts, forced idle, etc.)."""
    return Decision(utt_id, verdict, p, text, lang, route, tuple(reasons),
                    dict(feats or {}), phase, mode, latency_ms, t)  # type: ignore[arg-type]


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
@dataclass
class AudioCfg:
    source: str = "default"
    frame_ms: int = 20
    stall_s: float = 1.0
    ring_s: int = 10


@dataclass
class AecCfg:
    mode: str = "auto"
    filter_ms: int = 250
    gain_control: bool = False


@dataclass
class VadCfg:
    engine: str = "silero"
    on: float = 0.5
    off: float = 0.35
    min_speech_ms: int = 250
    floor_ratio: float = 2.8
    floor_min: float = 0.012


@dataclass
class EndpointCfg:
    silence_ms: int = 600
    silence_max_ms: int = 1200
    preroll_ms: int = 300
    pad_ms: int = 150
    max_utt_s: float = 15.0
    min_utt_ms: int = 250
    smart_turn: bool = True


@dataclass
class WakeCfg:
    engine: str = "oww"
    threshold: float = 0.5
    media_bonus: float = 0.12
    patience: int = 2
    text_fallback: bool = True


@dataclass
class SpeakerCfg:
    enabled: bool = True
    model: str = "wespeaker"
    soft_thr: float = 0.40
    required: bool = False      # "listen to me only": a clearly different voice is not addressed to us


@dataclass
class AsrCfg:
    model: str = "large-v3-turbo"
    device: str = "auto"
    langs: tuple = ("en",)       # English only (owner, 2026-12-21): no detection pass, no Hindi mix-ups
    beam: int = 5
    workers: int = 1
    prewarm: bool = True
    hotwords_on_vetted_only: bool = True


@dataclass
class FilterCfg:
    hall_drop: float = 0.9
    cps_max: float = 25.0
    cps_min: float = 2.0
    lp_floor: float = -1.5
    comp_max: float = 2.4


@dataclass
class AddrCfg:
    act: float = 0.70
    ask: float = 0.40
    followup_act: float = 0.50
    media_bonus: float = 0.10
    game_bonus: float = 0.15
    session: bool = False      # "Nimbus" opens a session_s session, no addressee guessing (the live app turns it on)
    session_s: float = 20.0
    keep_audio: bool = False   # save every utterance to ~/.cache/nimbus-audio (the live app turns it on)


@dataclass
class FollowCfg:
    base_s: float = 8.0
    min_s: float = 5.0
    max_s: float = 12.0


@dataclass
class BargeCfg:
    words: tuple = ()            # empty -> barge.py supplies the en/hi default list
    window_ms: int = 1500
    vad_on: float = 0.6
    grace_ms: int = 300


@dataclass
class ContextCfg:
    poll_s: float = 1.5
    call_enter_s: float = 2.0
    call_exit_s: float = 5.0


@dataclass
class TimeoutsCfg:
    boot_s: float = 120.0
    speech_s: float = 15.0
    followup_s: float = 8.0
    ptt_s: float = 60.0
    recover_s: float = 10.0
    suspend_s: Optional[float] = None
    # per-job deadlines
    queued_s: float = 6.0
    decode_min_s: float = 4.0
    decode_mult: float = 3.0
    deciding_s: float = 1.5
    dispatch_s: float = 2.0
    queue_depth: int = 3


@dataclass
class LogCfg:
    path: str = "~/.cache/nimbus-listening.jsonl"
    max_mb: int = 20
    ring: int = 500


@dataclass
class TestCfg:
    __test__ = False             # keep pytest/unittest from collecting this
    seed: int = 1234
    sync: bool = False           # no threads; Pipeline.pump() steps everything


@dataclass
class IntentCfg:
    enabled: bool = True
    url: str = "http://192.168.0.62:8090"
    model: str = "qwen3.8-27b"
    key_file: str = "~/AI/qwen/api-key.txt"
    timeout_s: float = 1.5
    max_tokens: int = 8
    think: bool = False
    band_lo: float = 0.30
    band_hi: float = 0.75
    cache_size: int = 200
    breaker_fails: int = 3
    breaker_open_s: float = 60.0
    resolve_s: float = 0.6
    max_text: int = 240


@dataclass
class Config:
    audio: AudioCfg = field(default_factory=AudioCfg)
    aec: AecCfg = field(default_factory=AecCfg)
    vad: VadCfg = field(default_factory=VadCfg)
    endpoint: EndpointCfg = field(default_factory=EndpointCfg)
    wake: WakeCfg = field(default_factory=WakeCfg)
    speaker: SpeakerCfg = field(default_factory=SpeakerCfg)
    asr: AsrCfg = field(default_factory=AsrCfg)
    filters: FilterCfg = field(default_factory=FilterCfg)
    addressee: AddrCfg = field(default_factory=AddrCfg)
    followup: FollowCfg = field(default_factory=FollowCfg)
    barge: BargeCfg = field(default_factory=BargeCfg)
    intent: IntentCfg = field(default_factory=IntentCfg)
    context: ContextCfg = field(default_factory=ContextCfg)
    timeouts: TimeoutsCfg = field(default_factory=TimeoutsCfg)
    log: LogCfg = field(default_factory=LogCfg)
    test: TestCfg = field(default_factory=TestCfg)

    def to_dict(self) -> dict:
        return _to_plain(self)

    @classmethod
    def from_dict(cls, d: dict, unknown: Optional[list] = None) -> "Config":
        """Overlay d on the defaults. Unknown keys are appended to `unknown`
        (dotted paths) instead of raising, so a stale config file never stops boot."""
        return _from_plain(cls, d or {}, unknown if unknown is not None else [], "")

    def overlay(self, d: dict, unknown: Optional[list] = None) -> "Config":
        base = self.to_dict()
        _deep_update(base, d or {})
        return Config.from_dict(base, unknown)


def _to_plain(o):
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: _to_plain(getattr(o, f.name)) for f in dataclasses.fields(o)}
    if isinstance(o, tuple):
        return list(o)
    return o


def _deep_update(a: dict, b: dict) -> None:
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            _deep_update(a[k], v)
        else:
            a[k] = v


def _from_plain(cls, d: dict, unknown: list, path: str):
    obj = cls()
    names = {f.name for f in dataclasses.fields(cls)}
    for k, v in d.items():
        if k not in names:
            unknown.append(path + k)
            continue
        cur = getattr(obj, k)
        if dataclasses.is_dataclass(cur):
            if isinstance(v, dict):
                v = _from_plain(type(cur), v, unknown, path + k + ".")
            else:
                unknown.append(path + k)
                continue
        elif isinstance(cur, tuple):
            v = tuple(v) if isinstance(v, (list, tuple)) else (v,)
        elif isinstance(cur, bool):
            v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
        elif isinstance(cur, int):
            v = int(v)
        elif isinstance(cur, float):
            v = float(v)
        elif cur is None and isinstance(v, (int, float)) and not isinstance(v, bool):
            v = float(v)
        setattr(obj, k, v)
    return obj


def config_problems(cfg: Config) -> list[str]:
    """Cheap sanity checks. Returns human-readable problems (empty = fine)."""
    p: list[str] = []
    if cfg.vad.off > cfg.vad.on:
        p.append("vad.off must be <= vad.on")
    if cfg.addressee.ask > cfg.addressee.act:
        p.append("addressee.ask must be <= addressee.act")
    if cfg.endpoint.silence_ms > cfg.endpoint.silence_max_ms:
        p.append("endpoint.silence_ms must be <= silence_max_ms")
    if cfg.followup.min_s > cfg.followup.max_s:
        p.append("followup.min_s must be <= max_s")
    t = cfg.timeouts
    for n in ("boot_s", "speech_s", "followup_s", "ptt_s", "recover_s"):
        if not getattr(t, n) > 0:
            p.append(f"timeouts.{n} must be > 0")
    if cfg.endpoint.max_utt_s > t.speech_s:
        p.append("endpoint.max_utt_s must be <= timeouts.speech_s (the endpointer caps first)")
    return p


# --------------------------------------------------------------------------
# Directories, fault hook, sinks
# --------------------------------------------------------------------------
@dataclass
class Dirs:
    """Paths only. Nothing is created until a module calls ensure()."""
    config: Path
    cache: Path
    data: Path
    runtime: Path

    @classmethod
    def default(cls, platform: str = "linux") -> "Dirs":
        home = Path(os.path.expanduser("~"))
        if platform == "win":
            base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
            loc = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
            return cls(base / "nimbus", loc / "nimbus" / "cache", base / "nimbus" / "data",
                       loc / "nimbus" / "run")
        xdg = lambda k, d: Path(os.environ.get(k) or home / d)
        run = os.environ.get("XDG_RUNTIME_DIR")
        if run:
            runtime = Path(run) / "nimbus"
        elif hasattr(os, "getuid"):
            runtime = Path("/tmp") / f"nimbus-{os.getuid()}"
        else:
            runtime = home / ".cache" / "nimbus-run"
        return cls(xdg("XDG_CONFIG_HOME", ".config") / "nimbus", xdg("XDG_CACHE_HOME", ".cache"),
                   xdg("XDG_DATA_HOME", ".local/share") / "nimbus", runtime)

    @classmethod
    def under(cls, root: Path) -> "Dirs":
        root = Path(root)
        return cls(root / "config", root / "cache", root / "data", root / "run")

    def ensure(self) -> None:
        for p in (self.config, self.cache, self.data, self.runtime):
            p.mkdir(parents=True, exist_ok=True)


class InjectedFault(RuntimeError):
    pass


class FaultHook:
    """No-op unless armed. The harness arms named points to raise, sleep or hang.

    Production code calls ctx.fault.hit("capture.read") at risky points; with
    nothing armed that is one attribute read and a return.
    """

    def __init__(self, clock: Optional[Clock] = None):
        self._clock = clock
        self._lock = threading.Lock()
        self._armed: dict[str, list[dict]] = {}
        self._release = threading.Event()
        self.hits: collections.Counter = collections.Counter()
        self.fired: collections.Counter = collections.Counter()

    def arm(self, point: str, kind: str = "raise", n: int = 1, secs: float = 0.0) -> None:
        if kind not in ("raise", "sleep", "hang"):
            raise ValueError(f"unknown fault kind {kind!r}")
        with self._lock:
            self._armed.setdefault(point, []).append({"kind": kind, "n": n, "secs": secs})
            self._release.clear()

    def disarm(self, point: Optional[str] = None) -> None:
        with self._lock:
            if point is None:
                self._armed.clear()
            else:
                self._armed.pop(point, None)
        self._release.set()          # frees anything currently hanging

    def release(self) -> None:
        self._release.set()

    def armed(self, point: str) -> bool:
        return bool(self._armed.get(point))

    def hit(self, point: str) -> None:
        if not self._armed:
            return
        with self._lock:
            self.hits[point] += 1
            lst = self._armed.get(point)
            if not lst:
                return
            spec = lst[0]
            if spec["n"] > 0:
                spec["n"] -= 1
                if spec["n"] == 0:
                    lst.pop(0)
            if not lst:
                self._armed.pop(point, None)
            self.fired[point] += 1
            kind, secs = spec["kind"], spec["secs"]
        if kind == "raise":
            raise InjectedFault(point)
        if kind == "sleep":
            (self._clock or RealClock()).sleep(secs)
        else:
            self._release.wait(secs if secs > 0 else None)


@runtime_checkable
class Sink(Protocol):
    def emit(self, d: Decision) -> None: ...


class NullSink:
    def emit(self, d: Decision) -> None:
        pass


class RingSink:
    """Bounded in-memory decision ring; backs the 'why did you ignore that?' query."""

    def __init__(self, size: int = 500):
        self._ring: collections.deque = collections.deque(maxlen=max(1, size))
        self.total = 0

    def emit(self, d: Decision) -> None:
        self._ring.append(d)
        self.total += 1

    def recent(self, n: int = 10) -> list[Decision]:
        return list(self._ring)[-n:]

    def find(self, utt_id: int) -> list[Decision]:
        return [d for d in list(self._ring) if d.utt_id == utt_id]

    def last_ignored(self) -> Optional[Decision]:
        for d in reversed(list(self._ring)):
            if d.verdict is Verdict.IGNORE:
                return d
        return None


class MultiSink:
    """Fan out to several sinks. One failing sink never affects the others."""

    def __init__(self, *sinks: Sink):
        self.sinks = list(sinks)
        self.errors = 0

    def emit(self, d: Decision) -> None:
        for s in self.sinks:
            try:
                s.emit(d)
            except Exception:
                self.errors += 1


# --------------------------------------------------------------------------
# Bus
# --------------------------------------------------------------------------
class _Sub:
    __slots__ = ("id", "topic", "fn", "q", "busy", "drops", "errors", "slow", "name")

    def __init__(self, sid: int, topic: str, fn: Callable[[dict], None], depth: int):
        self.id, self.topic, self.fn = sid, topic, fn
        self.q: collections.deque = collections.deque(maxlen=depth)
        self.busy = False
        self.drops = self.errors = self.slow = 0
        self.name = getattr(fn, "__qualname__", repr(fn))


class Bus:
    """Non-blocking pub/sub.

    publish() only appends to bounded per-subscriber deques (drop-oldest, drops
    counted) and never runs a handler. Handlers run on one dispatcher thread
    (after start()) or inline via drain() (sync/test mode). If a handler runs
    past the 200 ms budget it is quarantined (its own queue waits, others keep
    flowing) and a replacement dispatcher thread takes over, so a hung handler
    can never stall the bus.

    Handlers receive a fresh dict copy of the payload with "_topic" added.
    Subscribe to "*" to see everything.
    """

    DEPTH = 256

    def __init__(self, budget_s: float = HANDLER_BUDGET_S, depth: int = DEPTH):
        self._lock = threading.Lock()
        self._subs: list[_Sub] = []
        self._ids = 0
        self._wake = threading.Event()
        self._depth = depth
        self.budget_s = budget_s
        self._gen = 0
        self._thread: Optional[threading.Thread] = None
        self._stopped = True
        self._cur: Optional[tuple[_Sub, float]] = None   # (sub, real start)
        self.published = 0
        self.replaced = 0

    # -- subscription -------------------------------------------------
    def subscribe(self, topic: str, fn: Callable[[dict], None]) -> Callable[[], None]:
        with self._lock:
            self._ids += 1
            sub = _Sub(self._ids, topic, fn, self._depth)
            self._subs.append(sub)

        def unsub() -> None:
            with self._lock:
                if sub in self._subs:
                    self._subs.remove(sub)
        return unsub

    # -- publish ------------------------------------------------------
    def publish(self, topic: str, payload: Optional[dict] = None) -> None:
        payload = payload or {}
        with self._lock:
            self.published += 1
            for s in self._subs:
                if s.topic == topic or s.topic == "*":
                    if len(s.q) == s.q.maxlen:
                        s.drops += 1
                    s.q.append((topic, payload))
        self._wake.set()
        self._rescue_if_stuck()

    # -- dispatch -----------------------------------------------------
    def drain(self, max_items: int = 10_000) -> int:
        """Run pending handlers in the calling thread. Returns how many ran."""
        return self._drain(self._gen, max_items)

    def _drain(self, gen: int, max_items: int) -> int:
        ran = 0
        while ran < max_items and gen == self._gen:
            progressed = False
            with self._lock:
                subs = list(self._subs)
            for s in subs:
                with self._lock:
                    if s.busy or not s.q:
                        continue
                    topic, payload = s.q.popleft()
                    s.busy = True
                    self._cur = (s, time.monotonic())
                t0 = time.monotonic()
                try:
                    s.fn(dict(payload, _topic=topic))
                except Exception:
                    s.errors += 1
                finally:
                    dt = time.monotonic() - t0
                    with self._lock:
                        s.busy = False
                        if self._cur and self._cur[0] is s:
                            self._cur = None
                    if dt > self.budget_s:
                        s.slow += 1
                ran += 1
                progressed = True
                if gen != self._gen:
                    return ran
            if not progressed:
                break
        return ran

    def _loop(self, gen: int) -> None:
        while gen == self._gen and not self._stopped:
            self._wake.wait(0.1)
            self._wake.clear()
            self._drain(gen, 10_000)

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive() and not self._stopped:
                return
            self._stopped = False
            self._spawn_locked()

    def _spawn_locked(self) -> None:
        self._gen += 1
        self._thread = threading.Thread(target=self._loop, args=(self._gen,),
                                        name=f"nimbus-bus-{self._gen}", daemon=True)
        self._thread.start()

    def _rescue_if_stuck(self) -> None:
        if self._stopped:
            return
        with self._lock:
            cur = self._cur
            if cur and time.monotonic() - cur[1] > self.budget_s and not self._stopped:
                cur[0].slow += 1
                self._cur = None
                self.replaced += 1
                self._spawn_locked()

    def check(self) -> bool:
        """Supervisor hook. Returns True if the bus is healthy."""
        self._rescue_if_stuck()
        t = self._thread
        if not self._stopped and (t is None or not t.is_alive()):
            with self._lock:
                self._spawn_locked()
            return False
        return True

    def stop(self) -> None:
        self._stopped = True
        self._gen += 1
        self._wake.set()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "published": self.published, "replaced": self.replaced,
                "drops": sum(s.drops for s in self._subs),
                "errors": sum(s.errors for s in self._subs),
                "slow": sum(s.slow for s in self._subs),
                "pending": sum(len(s.q) for s in self._subs),
                "subscribers": len(self._subs),
            }


# --------------------------------------------------------------------------
# Heartbeats and supervision interface
# --------------------------------------------------------------------------
class Heartbeats:
    def __init__(self, clock: Optional[Clock] = None):
        self._clock = clock or RealClock()
        self._lock = threading.Lock()
        self._d: dict[str, dict] = {}

    def register(self, name: str, stale_after: float,
                 restart: Optional[Callable[[int], None]] = None) -> None:
        with self._lock:
            self._d[name] = {"stale": float(stale_after), "restart": restart,
                             "last": self._clock.now(), "paused": False}

    def unregister(self, name: str) -> None:
        with self._lock:
            self._d.pop(name, None)

    def beat(self, name: str) -> None:
        e = self._d.get(name)
        if e is not None:
            e["last"] = self._clock.now()

    def age(self, name: str) -> float:
        e = self._d.get(name)
        return float("inf") if e is None else self._clock.now() - e["last"]

    def pause(self, name: str) -> None:
        """Component is intentionally idle (e.g. SUSPENDED); never report stale."""
        e = self._d.get(name)
        if e is not None:
            e["paused"] = True

    def resume(self, name: str) -> None:
        e = self._d.get(name)
        if e is not None:
            e["paused"] = False
            e["last"] = self._clock.now()

    def stale(self) -> list[str]:
        now = self._clock.now()
        with self._lock:
            return [n for n, e in self._d.items()
                    if not e["paused"] and now - e["last"] > e["stale"]]

    def restart_fn(self, name: str) -> Optional[Callable[[int], None]]:
        e = self._d.get(name)
        return e["restart"] if e else None

    def names(self) -> list[str]:
        with self._lock:
            return list(self._d)


@runtime_checkable
class Supervisable(Protocol):
    name: str

    def restart(self, level: int) -> None:
        """0 = reset, 1 = restart component, 2 = restart component + dependencies."""


@dataclass(slots=True)
class Action:
    component: str
    level: int
    why: str


@runtime_checkable
class SupervisorLike(Protocol):
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def tick(self) -> list[Action]: ...


class TickThread:
    """Daemon thread that calls fn() every interval_s (real time). Used for the
    supervisor in production; tests call supervisor.tick() directly instead.
    A failing fn is counted, never fatal."""

    def __init__(self, fn: Callable[[], Any], interval_s: float = 0.25, name: str = "nimbus-tick"):
        self.fn, self.interval_s, self.name = fn, interval_s, name
        self.errors = 0
        self.ticks = 0
        self._stop = threading.Event()
        self._t: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._t and self._t.is_alive():
            return
        self._stop.clear()
        self._t = threading.Thread(target=self._run, name=self.name, daemon=True)
        self._t.start()

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.fn()
            except Exception:
                self.errors += 1
            self.ticks += 1

    def stop(self) -> None:
        self._stop.set()


# --------------------------------------------------------------------------
# Phase machine
# --------------------------------------------------------------------------
P, E = Phase, Event
PHASE_TABLE: dict[tuple[Phase, Event], Phase] = {
    (P.BOOT, E.boot_ok): P.IDLE,
    (P.BOOT, E.suspend): P.SUSPENDED,
    (P.BOOT, E.fault): P.RECOVER,
    (P.BOOT, E.timeout): P.RECOVER,

    (P.IDLE, E.speech_start): P.SPEECH,
    (P.IDLE, E.followup_open): P.FOLLOWUP,
    (P.IDLE, E.ptt_start): P.PTT,
    (P.IDLE, E.suspend): P.SUSPENDED,
    (P.IDLE, E.fault): P.RECOVER,

    (P.SPEECH, E.speech_end): P.IDLE,
    (P.SPEECH, E.utt_cap): P.IDLE,
    (P.SPEECH, E.followup_open): P.FOLLOWUP,
    (P.SPEECH, E.ptt_start): P.PTT,
    (P.SPEECH, E.suspend): P.SUSPENDED,
    (P.SPEECH, E.fault): P.RECOVER,
    (P.SPEECH, E.timeout): P.IDLE,

    (P.FOLLOWUP, E.speech_start): P.SPEECH,
    (P.FOLLOWUP, E.followup_close): P.IDLE,
    (P.FOLLOWUP, E.ptt_start): P.PTT,
    (P.FOLLOWUP, E.suspend): P.SUSPENDED,
    (P.FOLLOWUP, E.fault): P.RECOVER,
    (P.FOLLOWUP, E.timeout): P.IDLE,

    (P.PTT, E.ptt_stop): P.IDLE,
    (P.PTT, E.ptt_cancel): P.IDLE,
    (P.PTT, E.utt_cap): P.IDLE,
    (P.PTT, E.suspend): P.SUSPENDED,
    (P.PTT, E.fault): P.RECOVER,
    (P.PTT, E.timeout): P.IDLE,

    (P.SUSPENDED, E.resume): P.IDLE,
    (P.SUSPENDED, E.fault): P.RECOVER,
    (P.SUSPENDED, E.timeout): P.IDLE,       # only when suspend_s is set

    (P.RECOVER, E.recovered): P.IDLE,
    (P.RECOVER, E.suspend): P.SUSPENDED,
    (P.RECOVER, E.fault): P.RECOVER,        # deadline is NOT extended by repeat faults
    (P.RECOVER, E.timeout): P.RECOVER,      # re-armed; the caller escalates
}
del P, E


class PhaseMachine:
    """Front-end phase machine. Every phase except IDLE (and SUSPENDED when
    suspend_s is None) has a deadline; check_deadlines() fires the timeout
    event. Thread-safe: one RLock held only while reading/writing state,
    never across a publish or any callback."""

    def __init__(self, clock: Clock, cfg: Config, bus: Optional[Bus] = None):
        self.clock, self.cfg, self.bus = clock, cfg, bus
        self._lock = threading.RLock()
        self._phase = Phase.BOOT
        self._since = clock.now()
        self._deadline: Optional[float] = None
        self.illegal: collections.Counter = collections.Counter()
        self.transitions = 0
        self.timeouts = 0
        self.forced = 0
        self._arm(Phase.BOOT, None)

    @property
    def phase(self) -> Phase:
        return self._phase

    @property
    def since(self) -> float:
        return self._since

    def _limit(self, ph: Phase) -> Optional[float]:
        t = self.cfg.timeouts
        return {Phase.BOOT: t.boot_s, Phase.SPEECH: t.speech_s, Phase.FOLLOWUP: t.followup_s,
                Phase.PTT: t.ptt_s, Phase.RECOVER: t.recover_s,
                Phase.SUSPENDED: t.suspend_s}.get(ph)

    def _arm(self, ph: Phase, override: Optional[float]) -> None:
        lim = override if override is not None else self._limit(ph)
        self._deadline = None if lim is None else self.clock.now() + lim

    def remaining(self) -> Optional[float]:
        d = self._deadline
        return None if d is None else max(0.0, d - self.clock.now())

    def fire(self, ev: Event, why: str = "", *, deadline_s: Optional[float] = None) -> Phase:
        """Apply an event. Illegal pairs are counted and ignored. deadline_s
        overrides the new phase's default deadline (e.g. adaptive follow-up)."""
        with self._lock:
            old = self._phase
            new = PHASE_TABLE.get((old, ev))
            if new is None:
                self.illegal[f"{old.value}+{ev.value}"] += 1
                return old
            self.transitions += 1
            if ev is Event.timeout:
                self.timeouts += 1
            keep_deadline = (new is old and ev is Event.fault)
            self._phase = new
            if new is not old or ev is Event.timeout:
                self._since = self.clock.now()
            if not keep_deadline:
                self._arm(new, deadline_s)
        self._announce(old, new, why or ev.value)
        return new

    def _announce(self, old: Phase, new: Phase, why: str) -> None:
        if self.bus is not None and (old is not new or why in ("timeout", "forced_idle")):
            try:
                self.bus.publish("phase.changed", {"old": old.value, "new": new.value, "why": why})
            except Exception:
                pass

    def check_deadlines(self) -> list[tuple[Phase, Event]]:
        with self._lock:
            d, ph = self._deadline, self._phase
            if d is None or self.clock.now() < d:
                return []
        self.fire(Event.timeout, "timeout")
        return [(ph, Event.timeout)]

    def force_idle(self, why: str = "forced_idle") -> None:
        """Always succeeds, from any phase. Clears the deadline."""
        with self._lock:
            old = self._phase
            self._phase = Phase.IDLE
            self._deadline = None
            self._since = self.clock.now()
            self.forced += 1
        self._announce(old, Phase.IDLE, "forced_idle" if why == "forced_idle" else why)

    def snapshot(self) -> dict:
        with self._lock:
            return {"phase": self._phase.value, "since": self._since,
                    "remaining": self.remaining(), "illegal": dict(self.illegal),
                    "transitions": self.transitions, "timeouts": self.timeouts,
                    "forced": self.forced}


# --------------------------------------------------------------------------
# Jobs
# --------------------------------------------------------------------------
_TERMINAL = (JobState.DONE, JobState.DROPPED, JobState.EXPIRED)
_ORDER = {JobState.QUEUED: 0, JobState.DECODING: 1, JobState.DECIDING: 2,
          JobState.DISPATCH: 3, JobState.DONE: 4, JobState.DROPPED: 4, JobState.EXPIRED: 4}


@dataclass
class Job:
    id: int
    utt: Optional[Utterance]
    state: JobState
    t_submit: float
    t_state: float
    audio_s: float
    barge: bool = False
    dropped_ids: list = field(default_factory=list)

    @property
    def terminal(self) -> bool:
        return self.state in _TERMINAL


class JobTracker:
    """Per-utterance deadlines so a slow decode never blocks listening.

    submit() bounds the queue (default depth 3): at the limit it drops the
    oldest QUEUED non-barge job (or the newcomer if nothing is droppable).
    expired() marks overdue jobs EXPIRED exactly once and returns them; the
    caller emits the matching Decision (decode_timeout / stale).
    """

    HISTORY = 64

    def __init__(self, clock: Clock, cfg: Config, bus: Optional[Bus] = None):
        self.clock, self.cfg, self.bus = clock, cfg, bus
        self._lock = threading.Lock()
        self._active: dict[int, Job] = {}
        self._done: collections.OrderedDict = collections.OrderedDict()
        self.dropped_total = 0
        self.expired_total = 0

    def _pub(self, job: Job, extra: Optional[dict] = None) -> None:
        if self.bus is not None:
            p = {"id": job.id, "state": job.state.value}
            if extra:
                p.update(extra)
            try:
                self.bus.publish("job.state", p)
            except Exception:
                pass

    def _finish_locked(self, job: Job) -> None:
        self._active.pop(job.id, None)
        self._done[job.id] = job
        while len(self._done) > self.HISTORY:
            self._done.popitem(last=False)

    def submit(self, utt: Utterance) -> Job:
        now = self.clock.now()
        audio_s = len(utt.pcm) / BYTES_PER_SECOND if utt.pcm else max(0.0, utt.t1 - utt.t0)
        job = Job(utt.id, utt, JobState.QUEUED, now, now, audio_s, barge=(utt.source == "barge"))
        dropped: list[Job] = []
        with self._lock:
            depth = max(1, self.cfg.timeouts.queue_depth)
            while len(self._active) >= depth:
                queued = sorted((j for j in self._active.values() if j.state is JobState.QUEUED),
                                key=lambda j: j.t_submit)
                victim = next((j for j in queued if not j.barge), None)
                if victim is None and job.barge and queued:
                    victim = queued[0]
                if victim is None:
                    victim = job       # nothing droppable: the newcomer loses
                victim.state, victim.t_state = JobState.DROPPED, now
                dropped.append(victim)
                if victim is job:
                    break
                self._finish_locked(victim)
            if job.state is JobState.QUEUED:
                self._active[job.id] = job
            else:
                self._finish_locked(job)
            self.dropped_total += len(dropped)
        job.dropped_ids = [j.id for j in dropped]
        for j in dropped:
            self._pub(j, {"reason": "queue_drop"})
        self._pub(job) if job.state is JobState.QUEUED else None
        return job

    def advance(self, jid: int, state: JobState) -> None:
        with self._lock:
            job = self._active.get(jid)
            if job is None or _ORDER[state] < _ORDER[job.state] and state not in _TERMINAL:
                return
            job.state, job.t_state = state, self.clock.now()
            if job.terminal:
                self._finish_locked(job)
        self._pub(job)

    def get(self, jid: int) -> Optional[Job]:
        with self._lock:
            return self._active.get(jid) or self._done.get(jid)

    def active(self) -> list[Job]:
        with self._lock:
            return list(self._active.values())

    def limit_for(self, job: Job) -> Optional[float]:
        t = self.cfg.timeouts
        return {JobState.QUEUED: t.queued_s,
                JobState.DECODING: max(t.decode_min_s, t.decode_mult * job.audio_s),
                JobState.DECIDING: t.deciding_s,
                JobState.DISPATCH: t.dispatch_s}.get(job.state)

    def expired(self) -> list[Job]:
        now = self.clock.now()
        out: list[Job] = []
        with self._lock:
            for job in list(self._active.values()):
                lim = self.limit_for(job)
                if lim is not None and now - job.t_state > lim:
                    job.state, job.t_state = JobState.EXPIRED, now
                    self._finish_locked(job)
                    out.append(job)
            self.expired_total += len(out)
        for j in out:
            self._pub(j, {"reason": "deadline"})
        return out


# --------------------------------------------------------------------------
# Stage interfaces
# --------------------------------------------------------------------------
@runtime_checkable
class Stage(Protocol):
    name: str

    def start(self, ctx: "Ctx") -> None: ...
    def stop(self) -> None: ...
    def reset(self) -> None:
        """Idempotent, returns in under 100 ms, never blocks on I/O."""
    def health(self) -> Health: ...


@runtime_checkable
class FrameStage(Stage, Protocol):
    def process(self, f: Frame) -> Optional[Frame]: ...


@runtime_checkable
class Segmenter(Stage, Protocol):
    def feed(self, f: Frame) -> list[Utterance]: ...
    def flush(self, reason: str) -> list[Utterance]: ...


@runtime_checkable
class FeatureProvider(Stage, Protocol):
    def compute(self, ev: Evidence) -> FeatureSet: ...


@runtime_checkable
class Decider(Protocol):
    def decide(self, ev: Evidence) -> Decision: ...


@runtime_checkable
class Source(Protocol):
    def frames(self) -> Iterator[Frame]: ...
    def close(self) -> None: ...


# --------------------------------------------------------------------------
# Context and registry
# --------------------------------------------------------------------------
@dataclass
class Ctx:
    cfg: Config
    clock: Clock
    bus: Bus
    beats: Heartbeats
    log: Sink
    fault: FaultHook
    rng: random.Random
    platform: Literal["linux", "win"]
    dirs: Dirs

    @classmethod
    def make(cls, cfg: Optional[Config] = None, clock: Optional[Clock] = None, *,
             platform: Optional[str] = None, dirs: Optional[Dirs] = None,
             log: Optional[Sink] = None, bus: Optional[Bus] = None) -> "Ctx":
        """Wire a context with defaults. Starts no threads and touches no disk."""
        cfg = cfg or Config()
        clock = clock or RealClock()
        platform = platform or ("win" if os.name == "nt" else "linux")
        return cls(cfg=cfg, clock=clock, bus=bus or Bus(), beats=Heartbeats(clock),
                   log=log if log is not None else RingSink(cfg.log.ring),
                   fault=FaultHook(clock), rng=random.Random(cfg.test.seed),
                   platform=platform, dirs=dirs or Dirs.default(platform))  # type: ignore[arg-type]


class StageBase:
    """Optional convenience base: counters, heartbeat and a default health().
    Concrete stages override what they need."""

    name = "stage"

    def __init__(self, ctx: Optional["Ctx"] = None):
        self.ctx: Optional[Ctx] = ctx
        self.counters: collections.Counter = collections.Counter()
        self._last_beat = 0.0
        self._started = False

    def start(self, ctx: "Ctx") -> None:
        self.ctx = ctx
        self._started = True
        self._last_beat = ctx.clock.now()

    def stop(self) -> None:
        self._started = False

    def reset(self) -> None:
        pass

    def beat(self) -> None:
        if self.ctx is not None:
            self._last_beat = self.ctx.clock.now()
            self.ctx.beats.beat(self.name)

    def health(self) -> Health:
        return Health(self._started, "running" if self._started else "stopped",
                      self._last_beat, dict(self.counters))


class UnknownStage(KeyError):
    pass


REGISTRY: dict[str, Callable[["Ctx"], Any]] = {}


def register(name: str):
    """Decorator: @register("vad") on a class (or factory) taking ctx."""
    def deco(factory):
        REGISTRY[name] = factory
        return factory
    return deco


def build(name: str, ctx: "Ctx"):
    try:
        factory = REGISTRY[name]
    except KeyError:
        raise UnknownStage(f"no stage registered as {name!r}; known: {sorted(REGISTRY)}") from None
    return factory(ctx)


# --------------------------------------------------------------------------
__all__ = [
    # constants
    "SR", "FRAME_MS", "FRAME_SAMPLES", "FRAME_BYTES", "BYTES_PER_SECOND",
    "F_GAP", "F_AEC", "F_REPLAY", "EXIT_RESTART", "LOG_VERSION", "BACKOFF_S",
    "HANDLER_BUDGET_S", "FAULT_POINTS", "FEATURE_KEYS", "FEATURE_SET",
    "RAW_FEATURES", "REASONS", "BUS_TOPICS",
    # clocks
    "Clock", "RealClock", "FakeClock", "ClockStuck",
    # enums
    "Mode", "Verdict", "Phase", "Event", "JobState",
    # types
    "Frame", "Utterance", "Word", "Segment", "Transcript", "Reason", "Health",
    "ConvState", "Evidence", "FeatureSet", "Decision", "log_line", "make_decision",
    # config
    "Config", "AudioCfg", "AecCfg", "VadCfg", "EndpointCfg", "WakeCfg", "SpeakerCfg",
    "AsrCfg", "FilterCfg", "AddrCfg", "IntentCfg", "FollowCfg", "BargeCfg", "ContextCfg",
    "TimeoutsCfg", "LogCfg", "TestCfg", "config_problems", "Dirs",
    # infrastructure
    "InjectedFault", "FaultHook", "Sink", "NullSink", "RingSink", "MultiSink",
    "Bus", "Heartbeats", "Supervisable", "Action", "SupervisorLike", "TickThread",
    "PHASE_TABLE", "PhaseMachine", "Job", "JobTracker",
    # interfaces
    "Stage", "FrameStage", "Segmenter", "FeatureProvider", "Decider", "Source",
    "Ctx", "StageBase", "UnknownStage", "REGISTRY", "register", "build",
]
