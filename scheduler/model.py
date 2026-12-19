"""Scheduler data model: Job, Trigger, HistoryEntry, enums, (de)serialisation and structural validation.

Pure data. No dateutil, no daemon imports. Time is UTC epoch seconds (float) plus an IANA tz name.
"""
from __future__ import annotations

import secrets
import time
from base64 import b32encode
from dataclasses import dataclass, field, fields
from enum import Enum
from typing import Any, Optional

SCHEMA_VERSION = 1

# Limits. Mutable on purpose: scheduler.configure() overrides them from config.toml [scheduler].
MAX_ACTIVE = 50
MIN_INTERVAL_S = 60
HISTORY_CAP = 20
MAX_AHEAD_S = int(5 * 365.25 * 86400)
PRUNE_AFTER_S = 7 * 86400
GRACE_TASK_S = 3600
GRACE_NOTIFY_S = 86400
FAIL_PAUSE_AFTER = 3


def configure(**kw: Any) -> None:
    """Override limits: max_active, min_interval_s, history_cap, prune_after_s, grace_task_s, grace_notify_s."""
    g = globals()
    names = {"max_active": "MAX_ACTIVE", "min_interval_s": "MIN_INTERVAL_S", "history_cap": "HISTORY_CAP",
             "prune_after_s": "PRUNE_AFTER_S", "grace_task_s": "GRACE_TASK_S", "grace_notify_s": "GRACE_NOTIFY_S"}
    for k, v in kw.items():
        if k in names and v is not None:
            g[names[k]] = int(v)


class State(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    RUNNING = "running"
    HELD = "held"
    DONE = "done"
    MISSED = "missed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Kind(str, Enum):
    TASK = "task"
    NOTIFY = "notify"
    ROUTINE = "routine"


class Origin(str, Enum):
    VOICE = "voice"
    TEXT = "text"
    MODEL = "model"
    UI = "ui"
    IMPORT = "import"
    TRIGGER = "trigger"


# States that count against MAX_ACTIVE and show as "scheduled".
LIVE_STATES = frozenset({State.ACTIVE, State.PAUSED, State.RUNNING, State.HELD})
# Terminal states, pruned after PRUNE_AFTER_S.
TERMINAL_STATES = frozenset({State.DONE, State.CANCELLED})


class ValidationError(ValueError):
    """A job or trigger is structurally invalid (the message is safe to say out loud)."""


def default_grace(kind: "Kind | str") -> int:
    return GRACE_NOTIFY_S if Kind(kind) == Kind.NOTIFY else GRACE_TASK_S


def new_id() -> str:
    """6 chars of lowercase base32, e.g. 'k3x9qa' (the store guarantees uniqueness)."""
    return b32encode(secrets.token_bytes(4)).decode().lower()[:6]


@dataclass
class Trigger:
    """Exactly one of at / rrule / event / interval_s is set."""
    at: Optional[float] = None
    rrule: Optional[str] = None
    dtstart: Optional[float] = None
    event: Optional[dict] = None
    until: Optional[float] = None
    count: Optional[int] = None
    interval_s: Optional[int] = None

    @property
    def kind(self) -> str:
        if self.at is not None:
            return "at"
        if self.event is not None:
            return "event"
        if self.rrule:
            return "rrule"
        if self.interval_s:
            return "interval"
        return "none"

    @property
    def recurring(self) -> bool:
        return self.kind in ("rrule", "interval")

    def validate(self) -> None:
        kinds = [x for x in (self.at is not None, bool(self.rrule), self.event is not None, bool(self.interval_s)) if x]
        if len(kinds) != 1:
            raise ValidationError("a trigger needs exactly one of: a time, a repeat rule, an interval, or an event")
        if self.until is not None and self.count is not None:
            raise ValidationError("a repeat can end by date or by count, not both")
        if self.count is not None and int(self.count) < 1:
            raise ValidationError("count must be at least 1")
        if self.interval_s is not None and int(self.interval_s) < MIN_INTERVAL_S:
            raise ValidationError(f"interval must be at least {MIN_INTERVAL_S} seconds")
        if self.event is not None:
            if not isinstance(self.event, dict) or not self.event.get("type"):
                raise ValidationError("an event trigger needs a type")
            if not isinstance(self.event.get("match", {}), dict):
                raise ValidationError("event match must be an object")
        if self.rrule and "FREQ=" not in self.rrule.upper():
            raise ValidationError("repeat rule has no FREQ")
        if (self.count is not None or self.until is not None) and not (self.rrule or self.interval_s):
            raise ValidationError("count/until only apply to repeating triggers")

    def to_dict(self) -> dict:
        global _TRIG_FIELDS
        if _TRIG_FIELDS is None:
            _TRIG_FIELDS = tuple(f.name for f in fields(self))
        return {n: v for n in _TRIG_FIELDS if (v := getattr(self, n)) is not None}

    @classmethod
    def from_dict(cls, d: dict) -> "Trigger":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names})


@dataclass
class HistoryEntry:
    ts: float
    outcome: str  # created|edited|rescheduled|ran|ok|failed|held|missed|skipped|cancelled|interrupted|late
    detail: str = ""
    duration_s: float = 0.0
    result_text: str = ""

    def to_dict(self) -> dict:
        return {"ts": self.ts, "outcome": self.outcome, "detail": self.detail,
                "duration_s": self.duration_s, "result_text": self.result_text}

    @classmethod
    def from_dict(cls, d: dict) -> "HistoryEntry":
        return cls(ts=float(d.get("ts", 0)), outcome=str(d.get("outcome", "")), detail=str(d.get("detail", "")),
                   duration_s=float(d.get("duration_s", 0) or 0), result_text=str(d.get("result_text", "")))


@dataclass
class RunResult:
    """What a Runner reports back for one run."""
    outcome: str  # ok|failed|held|cancelled|busy_timeout
    text: str = ""
    held_reason: Optional[str] = None
    duration_s: float = 0.0


_JOB_FIELDS: Optional[tuple] = None
_TRIG_FIELDS: Optional[tuple] = None


@dataclass
class Job:
    id: str
    name: str
    request: str
    trigger: Trigger
    tz: str
    kind: Kind = Kind.TASK
    routine: Optional[str] = None
    state: State = State.ACTIVE
    created_at: float = 0.0
    created_by: Origin = Origin.VOICE
    created_while_away: bool = False
    next_run: Optional[float] = None
    last_run: Optional[float] = None
    run_count: int = 0
    grace_s: Optional[int] = None  # None => default_grace(kind)
    needs_confirm: bool = False
    risk: list = field(default_factory=list)
    confirmed_at: Optional[float] = None
    resolved: Optional[dict] = None  # cache hint only, never trusted
    os_wake: bool = False
    pause_until: Optional[float] = None
    history: list = field(default_factory=list)
    version: int = 1
    # Core bookkeeping
    fail_streak: int = 0
    retries: int = 0
    last_claim: Optional[float] = None  # occurrence ts claimed (double-fire guard across processes)
    finished_at: Optional[float] = None

    @property
    def live(self) -> bool:
        return self.state in LIVE_STATES

    @property
    def effective_grace(self) -> int:
        return int(self.grace_s) if self.grace_s is not None else default_grace(self.kind)

    def add_history(self, outcome: str, detail: str = "", ts: Optional[float] = None, duration_s: float = 0.0,
                    result_text: str = "") -> HistoryEntry:
        e = HistoryEntry(ts=time.time() if ts is None else ts, outcome=outcome, detail=detail,
                         duration_s=duration_s, result_text=(result_text or "")[:400])
        self.history.append(e)
        if len(self.history) > HISTORY_CAP:
            del self.history[: len(self.history) - HISTORY_CAP]
        return e

    def validate(self) -> None:
        if not self.id:
            raise ValidationError("job has no id")
        if not (self.request or "").strip() and Kind(self.kind) != Kind.ROUTINE:
            raise ValidationError("job has nothing to do")
        if Kind(self.kind) == Kind.ROUTINE and not self.routine:
            raise ValidationError("routine job needs a routine name")
        self.trigger.validate()

    def to_dict(self) -> dict:
        global _JOB_FIELDS
        if _JOB_FIELDS is None:  # dataclasses.fields() per call made saving 1,000 jobs take seconds
            _JOB_FIELDS = tuple(f.name for f in fields(self))
        d: dict = {}
        for name in _JOB_FIELDS:
            v = getattr(self, name)
            if name == "trigger":
                v = v.to_dict()
            elif name == "history":
                v = [h.to_dict() for h in v]
            elif isinstance(v, Enum):
                v = v.value
            d[name] = v
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        names = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in names}
        try:
            kw["trigger"] = Trigger.from_dict(kw.get("trigger") or {})
            kw["kind"] = Kind(kw.get("kind", "task"))
            kw["state"] = State(kw.get("state", "active"))
            kw["created_by"] = Origin(kw.get("created_by", "voice"))
            kw["history"] = [HistoryEntry.from_dict(h) for h in kw.get("history") or []]
            kw["risk"] = list(kw.get("risk") or [])
            return cls(**kw)
        except (TypeError, ValueError, KeyError) as e:
            raise ValidationError(f"bad job record: {e}") from e

    def summary(self) -> dict:
        """Small dict for logs and UI builders."""
        return {"id": self.id, "name": self.name, "state": self.state.value, "next_run": self.next_run,
                "kind": self.kind.value, "trigger": self.trigger.kind, "needs_confirm": self.needs_confirm}
