"""Learning policy: modes, incognito, per-app switches, and tunable thresholds.

Semantics (op = 'read' | 'write' | 'trace'):
  off      no reads, no writes, no traces
  observe  reads yes; traces only (no item writes); core still lets low-trust model candidates through
  ask      reads yes; writes allowed but every proposal must surface a card first (needs_card)
  on       normal
  incognito (global switch or ctx.incognito)  reads yes, writes and traces no
  per-app disabled list: nothing is read, written or traced for that app

Stored through Store.kv: 'mode' and 'incognito' (the same keys core uses), 'policy.apps_disabled' (list) and
'policy.thresholds' (dict of overrides). Other modules import DEFAULTS and call thresholds()/threshold().

Service contract: core calls policy.allow(ctx, draft) -> True | reason str. The spec form
allow(mode_or_none, ctx, op) -> bool is accepted by the same method (dispatch on the first argument).
"""
from __future__ import annotations

import threading
from typing import Any

MODES = ("on", "ask", "observe", "off")
OPS = ("read", "write", "trace")

# key -> (default, min, max). One place for every tunable number.
_SPEC: dict[str, tuple[float, float, float]] = {
    "promote_probation_uses": (2, 1, 20),        # successful uses before a candidate enters probation
    "promote_active_uses": (3, 1, 50),           # successful uses before probation becomes active
    "promote_min_confidence": (0.6, 0.0, 1.0),
    "replay_min_successes": (2, 1, 20),          # a skill replays without the model only after this many wins
    "half_life_days_fact": (180, 1, 3650),
    "half_life_days_rule": (180, 1, 3650),
    "half_life_days_skill": (90, 1, 3650),
    "half_life_days_lesson": (60, 1, 3650),
    "half_life_days_candidate": (14, 1, 365),
    "quarantine_ttl_days": (14, 1, 365),
    "max_items_per_kind": (500, 10, 100000),
    "max_active_skills": (200, 1, 10000),
    "max_steps_per_skill": (40, 1, 200),
    "max_episodes": (300, 10, 5000),
    "max_proposals_per_turn": (3, 1, 20),
    "max_proposals_per_day": (50, 1, 1000),
    "idle_seconds": (30, 5, 3600),
    "snapshots_kept": (7, 1, 60),
}
DEFAULTS: dict[str, float] = {k: v[0] for k, v in _SPEC.items()}

K_APPS = "policy.apps_disabled"
K_THRESH = "policy.thresholds"


def _app_key(app: Any) -> str:
    return str(app or "").strip().lower()


def _scope_app(scope: Any) -> str:
    s = str(scope or "")
    return _app_key(s[4:]) if s.startswith("app:") else ""


class Policy:
    def __init__(self, L: Any = None) -> None:
        self.L = L
        self._lock = threading.RLock()          # read-modify-write of the kv lists/dicts

    # ---- storage
    def _kv_get(self, k: str, default: Any) -> Any:
        try:
            return self.L.store.kv_get(k, default) if self.L is not None else default
        except Exception:  # noqa: BLE001  a broken store must fail closed in allow(), see below
            return default

    def _kv_strict(self, k: str, default: Any, closed: Any) -> Any:
        """Like _kv_get, but an unreadable store (error or corrupt JSON) returns `closed`, the safe value."""
        if self.L is None:
            return default
        try:
            return self.L.store.kv_get(k, default)
        except Exception:  # noqa: BLE001
            return closed

    def _kv_set(self, k: str, v: Any) -> None:
        self.L.store.kv_set(k, v)

    # ---- mode
    def get_mode(self) -> str:
        m = self._kv_strict("mode", "on", "off")
        return m if m in MODES else "off"           # an unreadable/corrupt value fails closed

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            raise ValueError("mode must be one of " + ", ".join(MODES))
        self._kv_set("mode", mode)
        return mode

    # ---- incognito
    def incognito(self, ctx: Any = None, on: bool | None = None) -> bool:
        """incognito(ctx) -> is this turn incognito; incognito(on=True/False) flips the global switch."""
        if on is not None:
            self._kv_set("incognito", bool(on))
        return bool(getattr(ctx, "incognito", False)) or bool(self._kv_strict("incognito", False, True))

    # ---- per-app switches
    def disabled_apps(self) -> list[str]:
        v = self._kv_strict(K_APPS, [], None)
        if v is None:                                # unreadable store: treat every app as disabled
            return ["*"]
        return sorted({_app_key(a) for a in v if _app_key(a)}) if isinstance(v, list) else []

    def set_app_disabled(self, app: str, disabled: bool = True) -> list[str]:
        key = _app_key(app)
        if not key:
            raise ValueError("app name required")
        with self._lock:
            cur = set(self.disabled_apps()) - {"*"}
            (cur.add if disabled else cur.discard)(key)
            self._kv_set(K_APPS, sorted(cur))
            return sorted(cur)

    def app_disabled(self, app: str) -> bool:
        key = _app_key(app)
        dis = self.disabled_apps()
        return bool(key) and (key in dis or "*" in dis)

    # ---- thresholds
    def thresholds(self) -> dict[str, float]:
        out = dict(DEFAULTS)
        ov = self._kv_get(K_THRESH, {})
        if isinstance(ov, dict):
            for k, v in ov.items():
                if k in _SPEC:
                    c = self._coerce(k, v)
                    if c is not None:
                        out[k] = c
        return out

    def threshold(self, key: str) -> float:
        if key not in _SPEC:
            raise KeyError(key)
        return self.thresholds()[key]

    def set_threshold(self, key: str, value: Any) -> float:
        if key not in _SPEC:
            raise ValueError(f"unknown threshold {key}")
        c = self._coerce(key, value)
        if c is None:
            raise ValueError(f"{key} must be a number between {_SPEC[key][1]} and {_SPEC[key][2]}")
        with self._lock:
            ov = self._kv_get(K_THRESH, {})
            ov = dict(ov) if isinstance(ov, dict) else {}
            ov[key] = c
            self._kv_set(K_THRESH, ov)
        return c

    def reset_threshold(self, key: str | None = None) -> None:
        if key is None:
            self._kv_set(K_THRESH, {})
            return
        with self._lock:
            ov = self._kv_get(K_THRESH, {})
            if isinstance(ov, dict) and key in ov:
                ov = {k: v for k, v in ov.items() if k != key}
                self._kv_set(K_THRESH, ov)

    @staticmethod
    def _coerce(key: str, value: Any) -> float | None:
        d, lo, hi = _SPEC[key]
        if isinstance(value, bool):
            return None
        try:
            f = float(value)
        except (TypeError, ValueError):
            return None
        if f != f or f < lo or f > hi:             # NaN or out of range
            return None
        return int(f) if isinstance(d, int) and f == int(f) else f

    # ---- the decision
    def _decide(self, mode: str, ctx: Any, op: str, scope: Any = "") -> tuple[bool, str]:
        if op not in OPS:
            return False, f"unknown op {op}"
        if mode not in MODES:
            return False, "bad mode"
        if mode == "off":
            return False, "learning is off"
        apps = {_app_key(getattr(ctx, "app", "")), _scope_app(scope)} - {""}
        dis = set(self.disabled_apps())
        if "*" in dis or apps & dis:
            return False, "learning is disabled for this app"
        if op == "read":
            return True, ""
        if self.incognito(ctx):
            return False, "incognito"
        if mode == "observe" and op == "write":
            return False, "learning is observe-only"
        return True, ""

    def allow(self, *args: Any) -> Any:
        """allow(mode_or_none, ctx, op) -> bool   (spec form)
        allow(ctx, draft)               -> True | reason str   (what core.propose calls)"""
        if args and (args[0] is None or isinstance(args[0], str)):
            mode, ctx, op = (list(args) + [None, "write"])[:3] if len(args) < 3 else args[:3]
            mode = self.get_mode() if mode is None else mode
            return self._decide(mode, ctx, op or "write")[0]
        ctx = args[0] if args else None
        draft = args[1] if len(args) > 1 else None
        mode = self.get_mode()
        ok, why = self._decide(mode, ctx, "write", getattr(draft, "scope", ""))
        if not ok and mode == "observe" and why == "learning is observe-only":
            trust = self._trust(ctx)
            if trust is not None and trust <= 1:      # core's rule: observe still keeps model-observed candidates
                ok, why = self._decide("on", ctx, "write", getattr(draft, "scope", ""))
        return True if ok else why

    @staticmethod
    def _trust(ctx: Any) -> int | None:
        try:
            from .core import trust_for
            return int(trust_for(ctx))
        except Exception:  # noqa: BLE001
            return None

    def needs_card(self, ctx: Any = None) -> bool:
        """True when a write must first surface a confirmation card (mode 'ask')."""
        return self.get_mode() == "ask"

    def status(self) -> dict:
        return {"mode": self.get_mode(), "incognito": self.incognito(), "apps_disabled": self.disabled_apps(),
                "thresholds": self.thresholds()}


# ---- module-level API (bound to the learner passed to register)
_POLICY = Policy()


def _p() -> Policy:
    return _POLICY


def allow(mode_or_none, ctx=None, op: str = "write") -> bool:
    return _p().allow(mode_or_none, ctx, op)


def get_mode() -> str:
    return _p().get_mode()


def set_mode(mode: str) -> str:
    return _p().set_mode(mode)


def incognito(ctx=None, on: bool | None = None) -> bool:
    return _p().incognito(ctx, on)


def set_app_disabled(app: str, disabled: bool = True) -> list[str]:
    return _p().set_app_disabled(app, disabled)


def thresholds() -> dict:
    return _p().thresholds()


def register(L) -> None:
    global _POLICY
    _POLICY = Policy(L)
    L.register_service("policy", _POLICY)
