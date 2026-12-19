"""Checkout metrics: coverage, confidence, fallbacks, loops, handoffs, cart findings, refusals, time per state.

Privacy by construction: records hold counts, enum-like tokens and host names, nothing else. The sink drops any
key or string that does not fit the whitelist charsets, so a field value or a sentence of page text cannot get
into a record even by mistake (the same guard the canary test checks). Local JSONL only; the corpus harness and the
self-tuning report read it back.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional

from checkout.types import MetricsSink  # noqa: F401  (Protocol: record(event, **fields))

__all__ = [
    "JsonlMetricsSink", "MemoryMetricsSink", "NullMetricsSink", "RunMetrics", "aggregate", "read_jsonl",
    "lexicon_gap_report", "confidence_bucket", "host_label", "token", "scrub_record", "OriginStats",
]

N_BUCKETS = 10
_KEY = re.compile(r"[a-z][a-z0-9_]{0,31}")
# Enum-like words only: lowercase letters, digits, underscores. Hyphens, dots, spaces, capitals and long digit or hex
# runs (the shape of secrets, card numbers, tokens) are refused. Nothing in the API takes values; this is the backstop.
_WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")
_DKEY = re.compile(r"[a-z][a-z0-9_]{0,39}(?::[a-z][a-z0-9_]{0,39})?")
_EVENT = re.compile(r"[a-z][a-z_]{0,31}")  # letters and underscores only
_HOST = re.compile(r"(?:[a-z0-9][a-z0-9\-]{0,62}\.)+[a-z0-9\-]{2,24}|localhost|unknown|app:[a-z0-9._\-]{1,40}")
_RUN = re.compile(r"[a-f0-9]{6,16}")
_STR = _WORD
_STR_KEYS = {"origin": _HOST, "run": _RUN, "outcome": _WORD, "role": _WORD, "input_type": _WORD, "lang": _WORD,
             "inside": _WORD, "kind": _WORD, "reason": _WORD, "state": _WORD, "page": _WORD, "severity": _WORD,
             "semantic": _WORD, "handoff": _WORD, "why": _WORD, "op": _WORD, "status": _WORD, "mode": _WORD,
             "backend": _WORD, "step": _WORD}
_SECRETISH = re.compile(r"\d{4,}|[a-f0-9]{8,}")


def _wordy(s: str) -> bool:
    return bool(_WORD.fullmatch(s)) and not any(_SECRETISH.search(seg) for seg in s.split("_"))


MAX_LIST = 64
MAX_DICT = 64


def token(x: Any, default: str = "unknown") -> str:
    """Enum or already-enum-shaped string -> itself. Anything else (sentences, secrets, ids) -> ``default``. Never
    'cleaned up' into something that still carries the content."""
    if isinstance(x, Enum):
        x = (x.value if isinstance(x.value, str) else x.name).lower()
    s = str(x if x is not None else "")
    return s if _wordy(s) else default


def _event(e: Any) -> str:
    s = re.sub(r"[^a-z_]+", "_", str(e).lower()).strip("_")[:32]
    return s if _EVENT.fullmatch(s) else "other"


def host_label(origin_or_url: str) -> str:
    """Host only: no scheme, path, query, port or userinfo. Non-host input becomes 'unknown'."""
    s = (origin_or_url or "").strip().lower()
    if not s:
        return "unknown"
    if s.startswith("app:"):
        return s if re.fullmatch(r"app:[a-z0-9._\-]{1,40}", s) else "unknown"
    s = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", s)
    s = re.split(r"[/?#]", s, maxsplit=1)[0].rsplit("@", 1)[-1].split(":")[0]
    return s if _HOST.fullmatch(s) and len(s) <= 48 else "unknown"


def confidence_bucket(c: float) -> int:
    try:
        c = float(c)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(c):
        return 0
    return max(0, min(N_BUCKETS - 1, int(c * N_BUCKETS)))


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, (int, float)) and math.isfinite(v):
        return v
    return None


def scrub_record(rec: Mapping[str, Any]) -> tuple[dict[str, Any], int]:
    """Whitelist filter -> (clean record, dropped count). Values: finite numbers, bools, tokens, lists of numbers,
    flat dicts of token -> number. Everything else is dropped."""
    dropped = 0
    out: dict[str, Any] = {}
    for k, v in rec.items():
        if not isinstance(k, str) or not _KEY.fullmatch(k):
            dropped += 1
            continue
        n = _num(v)
        if n is not None:
            out[k] = n
        elif isinstance(v, str):
            rx = _EVENT if k == "event" else _STR_KEYS.get(k)
            if rx is not None and rx.fullmatch(v) and (rx is not _WORD or _wordy(v)):
                out[k] = v
            else:
                dropped += 1
        elif isinstance(v, (list, tuple)) and len(v) <= MAX_LIST and all(_num(x) is not None for x in v):
            out[k] = [_num(x) for x in v]
        elif isinstance(v, Mapping) and len(v) <= MAX_DICT:
            d: dict[str, Any] = {}
            for kk, vv in v.items():
                nn = _num(vv)
                if isinstance(kk, str) and _DKEY.fullmatch(kk) and all(_wordy(part) for part in kk.split(":")) \
                        and nn is not None:
                    d[kk] = nn
                else:
                    dropped += 1
            out[k] = d
        else:
            dropped += 1
    return out, dropped


# --------------------------------------------------------------------------------------------------------------
# sinks


class NullMetricsSink:
    def record(self, event: str, **fields: Any) -> None:
        return None


class MemoryMetricsSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.dropped = 0

    def record(self, event: str, **fields: Any) -> None:
        clean, d = scrub_record({"event": _event(event), **fields})
        self.dropped += d
        self.records.append(clean)


class JsonlMetricsSink:
    """Append-only local JSONL (0600), size-rotated. Implements MetricsSink."""

    def __init__(self, path: str, max_bytes: int = 5_000_000, clock: Callable[[], float] = time.time) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self._clock = clock
        self._lock = threading.Lock()
        self.dropped = 0
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        except OSError:
            self.dropped += 1  # record() will keep failing quietly; metrics never break a checkout

    def record(self, event: str, **fields: Any) -> None:
        clean, d = scrub_record({"event": _event(event), **fields})
        clean["ts"] = round(float(self._clock()), 3)
        line = json.dumps(clean, separators=(",", ":"), sort_keys=True)
        with self._lock:
            self.dropped += d
            try:
                if os.path.exists(self.path) and os.path.getsize(self.path) + len(line) > self.max_bytes:
                    os.replace(self.path, self.path + ".1")
                fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                with os.fdopen(fd, "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                self.dropped += 1  # metrics must never break a checkout

    def flush(self) -> None:
        return None

    def close(self) -> None:
        return None

    def read(self) -> list[dict[str, Any]]:
        return read_jsonl(self.path)


def read_jsonl(path: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    out.append(r)
    except OSError:
        pass
    return out


# --------------------------------------------------------------------------------------------------------------
# per-run collector


class RunMetrics:
    """Collects one run's numbers; ``end()`` emits a single ``run`` record (plus ``unknown_field`` records)."""

    def __init__(self, sink: Any = None, origin: str = "", run_id: str = "", clock: Optional[Callable[[], float]] =
                 None) -> None:
        self.sink = sink if sink is not None else NullMetricsSink()
        self.origin = host_label(origin)
        self.run_id = (run_id if _RUN.fullmatch(str(run_id)) else __import__("hashlib").sha1(str(run_id).encode())
                       .hexdigest()[:12]) if run_id else uuid.uuid4().hex[:12]
        c = clock
        self._now: Callable[[], float] = (c.now if hasattr(c, "now") else c) if c is not None else time.monotonic
        self.t0 = self._now()
        self.fields_total = 0
        self.fields_classified = 0
        self.fields_unknown = 0
        self.fallbacks = 0
        self.hist = [0] * N_BUCKETS
        self.steps = 0
        self.loops = 0
        self.actions = 0
        self.handoffs: Counter = Counter()
        self.findings: Counter = Counter()
        self.refusals: Counter = Counter()
        self.pages: Counter = Counter()
        self.state_s: dict[str, float] = defaultdict(float)
        self._cur: Optional[tuple[str, float]] = None
        self.ended = False

    # -- classification ------------------------------------------------------------------------
    def classification(self, total_fields: int, classified: int, confidences: Iterable[float] = (),
                       fallback: int = 0, unknown: int = 0) -> None:
        self.fields_total += max(0, int(total_fields))
        self.fields_classified += max(0, int(classified))
        self.fields_unknown += max(0, int(unknown))
        self.fallbacks += max(0, int(fallback))
        for c in confidences:
            self.hist[confidence_bucket(c)] += 1

    def unknown_field(self, role: str = "", input_type: str = "", lang: str = "", has_label: bool = False,
                      has_autocomplete: bool = False, inside: str = "") -> None:
        """Structure of a field the classifier could not place. No label text, no name, no value."""
        self.sink.record("unknown_field", run=self.run_id, origin=self.origin, role=token(role, "none"),
                         input_type=token(input_type, "none"), lang=token(lang, "und"),
                         has_label=int(bool(has_label)), has_autocomplete=int(bool(has_autocomplete)),
                         inside=token(inside, "page"))

    # -- steps and states ----------------------------------------------------------------------
    def step(self, page_kind: Any = None, actions: int = 1) -> None:
        self.steps += 1
        self.actions += max(0, int(actions))
        if page_kind is not None:
            self.pages[token(page_kind)] += 1

    def loop(self, page_kind: Any = None) -> None:
        self.loops += 1
        if page_kind is not None:
            self.pages["loop_" + token(page_kind)] += 1

    def enter_state(self, state: Any) -> None:
        self.leave_state()
        self._cur = (token(state), self._now())

    def leave_state(self) -> None:
        if self._cur is not None:
            name, t = self._cur
            self.state_s[name] += max(0.0, self._now() - t)
            self._cur = None

    @contextmanager
    def state(self, name: Any) -> Iterator[None]:
        self.enter_state(name)
        try:
            yield
        finally:
            self.leave_state()

    # -- events ----------------------------------------------------------------------------------
    def handoff(self, kind: Any) -> None:
        self.handoffs[token(kind)] += 1

    def cart_finding(self, kind: Any, severity: Any = "warn") -> None:
        self.findings[f"{token(kind)}:{token(severity)}"] += 1

    def refusal(self, reason: Any) -> None:
        self.refusals[token(reason)] += 1

    # -- finish ----------------------------------------------------------------------------------
    def summary(self, outcome: Any = "unknown") -> dict[str, Any]:
        self.leave_state()
        tot = self.fields_total
        return {
            "run": self.run_id, "origin": self.origin, "outcome": token(outcome),
            "fields_total": tot, "fields_classified": self.fields_classified, "fields_unknown": self.fields_unknown,
            "coverage": round(self.fields_classified / tot, 4) if tot else 0.0,
            "fallbacks": self.fallbacks, "fallback_rate": round(self.fallbacks / tot, 4) if tot else 0.0,
            "conf_hist": list(self.hist), "steps": self.steps, "actions": self.actions, "loops": self.loops,
            "handoffs": dict(self.handoffs), "findings": dict(self.findings), "refusals": dict(self.refusals),
            "pages": dict(self.pages), "state_ms": {k: int(v * 1000) for k, v in self.state_s.items()},
            "duration_ms": int(max(0.0, self._now() - self.t0) * 1000),
        }

    def end(self, outcome: Any = "unknown") -> dict[str, Any]:
        s = self.summary(outcome)
        if not self.ended:
            self.ended = True
            fields = {k: v for k, v in s.items()}
            self.sink.record("run", **fields)
        return s


# --------------------------------------------------------------------------------------------------------------
# aggregation and self-tuning report


@dataclass
class OriginStats:
    origin: str
    runs: int = 0
    fields_total: int = 0
    fields_classified: int = 0
    fallbacks: int = 0
    steps: int = 0
    loops: int = 0
    handoffs: Counter = field(default_factory=Counter)
    refusals: Counter = field(default_factory=Counter)
    findings: Counter = field(default_factory=Counter)
    outcomes: Counter = field(default_factory=Counter)
    state_ms: Counter = field(default_factory=Counter)
    hist: list = field(default_factory=lambda: [0] * N_BUCKETS)

    @property
    def coverage(self) -> float:
        return self.fields_classified / self.fields_total if self.fields_total else 0.0

    @property
    def fallback_rate(self) -> float:
        return self.fallbacks / self.fields_total if self.fields_total else 0.0


def aggregate(records: Iterable[Mapping[str, Any]]) -> dict[str, OriginStats]:
    out: dict[str, OriginStats] = {}
    for r in records:
        if r.get("event") != "run":
            continue
        o = str(r.get("origin", "unknown"))
        s = out.setdefault(o, OriginStats(o))
        s.runs += 1
        s.fields_total += int(r.get("fields_total", 0))
        s.fields_classified += int(r.get("fields_classified", 0))
        s.fallbacks += int(r.get("fallbacks", 0))
        s.steps += int(r.get("steps", 0))
        s.loops += int(r.get("loops", 0))
        for key, dest in (("handoffs", s.handoffs), ("refusals", s.refusals), ("findings", s.findings),
                          ("state_ms", s.state_ms)):
            for k, v in (r.get(key) or {}).items():
                dest[k] += v
        s.outcomes[str(r.get("outcome", "unknown"))] += 1
        for i, v in enumerate(r.get("conf_hist") or []):
            if i < N_BUCKETS:
                s.hist[i] += int(v)
    return out


def lexicon_gap_report(records: Iterable[Mapping[str, Any]], coverage_below: float = 0.9,
                       limit: int = 10) -> dict[str, Any]:
    """Where the classifier is weakest: origins under the coverage bar, and the structural shapes of fields it
    could not place (role / input type / language / whether a label or autocomplete existed). Hints for adding
    lexicon entries, with no page text anywhere in the input or the output."""
    recs = list(records)
    stats = aggregate(recs)
    weak = sorted((s for s in stats.values() if s.fields_total and s.coverage < coverage_below),
                  key=lambda s: (s.coverage, -s.fields_total))[:limit]
    shapes: Counter = Counter()
    by_origin: dict[str, Counter] = defaultdict(Counter)
    for r in recs:
        if r.get("event") == "unknown_field":
            key = f"{r.get('role', 'none')}/{r.get('input_type', 'none')}/{r.get('lang', 'und')}" \
                  f"/label={r.get('has_label', 0)}/ac={r.get('has_autocomplete', 0)}"
            shapes[key] += 1
            by_origin[str(r.get("origin", "unknown"))][key] += 1
    low_conf = {o: sum(s.hist[:5]) / max(1, sum(s.hist)) for o, s in stats.items() if sum(s.hist)}
    return {
        "weak_origins": [{"origin": s.origin, "coverage": round(s.coverage, 3), "fallback_rate": round(
            s.fallback_rate, 3), "runs": s.runs, "top_unknown_shapes": by_origin[s.origin].most_common(3)}
            for s in weak],
        "top_unknown_shapes": shapes.most_common(limit),
        "low_confidence_share": {o: round(v, 3) for o, v in sorted(low_conf.items(), key=lambda kv: -kv[1])[:limit]},
        "origins": len(stats),
    }
