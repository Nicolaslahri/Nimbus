"""Model-free periodic drivers for targets that are not a web page, and fallbacks for when the extension is absent.

Kinds
  tick_action   run a provided action dict through run_action(act) -> bool every `every` seconds
  click_every   press a key (Right / Next ...) in the pinned window every `every` seconds
  refresh_native  press F5 / ctrl+r in the pinned window every `every` seconds ('refresh' too, when the page driver
                  is not installed)

Params: every (s, floor 1, ceiling 300), count (max fires), until ({'type':'text','value':...} checked through
probe() -> str before each fire), jitter_pct (default 0), max_failures (default 3 consecutive), immediate (bool).

Scheduling is deadline based: fire k is due at start + k*every (+ a per-fire jitter that never accumulates), so a slow
action never drifts the rhythm. Changing `every` (faster / slower) re-anchors on the last fire. Anything longer than
300 s belongs to agents/scheduler (scheduler owns WHEN, loops own WHAT): plan_from_scheduler_job() turns a scheduler
job into a loop spec. Python 3.11+, standard library only, no side effects at import."""
from __future__ import annotations

import random

from .runtime import Driver, LoopError, ladder_step, speed_value

MIN_EVERY = 1.0
MAX_EVERY = 300.0
DEFAULT_FAILS = 3
DEFAULT_KEYS = {"click_every": "Right", "refresh_native": "F5", "refresh": "F5"}
KEY_WORDS = {"next": "Next", "right": "Right", "left": "Left", "down": "Down", "up": "Up", "space": "space",
             "reload": "F5", "f5": "F5", "ctrl+r": "ctrl+r"}


def clamp_every(v) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise LoopError("every must be a number of seconds")
    if v != v:
        raise LoopError("every must be a number of seconds")
    if v > MAX_EVERY:
        raise LoopError("use scheduler")
    return max(MIN_EVERY, v)


def _int(v, default=None):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


class PeriodicDriver(Driver):
    kind = "tick_action"
    label = "repeating an action"
    icon = "repeat"
    adjustable = True
    injects_input = False

    def __init__(self, registry, run_action=None, press=None, probe=None, rng=None) -> None:
        self.reg, self.run_action, self.press, self.probe = registry, run_action, press, probe
        self.rng = rng or random.random
        self.base = 10.0
        self.anchor = 0.0           # time of the last anchor
        self.k = 0                  # fires counted from the anchor
        self.fires = 0
        self.fails = 0
        self.every_seen = 10.0
        self.off = 0.0              # jitter offset of the pending fire
        self.reanchor = False
        self.last_ok: bool | None = None

    # ---- lifecycle
    def start(self, loop) -> None:
        p = loop.params
        self.every_seen = clamp_every(p.get("every", 10))
        p["every"] = self.every_seen
        self.base = self.every_seen
        p.setdefault("speed", 1.0)
        c = p.get("count")
        if c is not None and (_int(c) is None or _int(c) < 1):
            raise LoopError("count must be 1 or more")
        u = p.get("until")
        if u is not None:
            if not (isinstance(u, dict) and u.get("type") == "text" and str(u.get("value") or "")):
                raise LoopError("until must be {'type': 'text', 'value': ...}")
            if self.probe is None:
                raise LoopError("no way to read the screen for the until condition")
        self._check_target(loop)
        self.anchor = loop.clock()
        self.k = 0 if p.get("immediate") else 1
        self.off = self._jitter(loop)

    def _check_target(self, loop) -> None:
        if self.kind == "tick_action":
            a = loop.params.get("action")
            if not isinstance(a, dict) or not a.get("do"):
                raise LoopError("tick_action needs an action to repeat")
            if self.run_action is None:
                raise LoopError("nothing to run the action with")
        else:
            if self.press is None:
                raise LoopError("no way to press keys here")
            if not loop.window:
                raise LoopError("pin a window first: I only press keys in the window you pinned")

    def pause(self, loop) -> None:
        self.reanchor = True

    def resume(self, loop) -> None:
        self.reanchor = True

    # ---- schedule
    def _jitter(self, loop) -> float:
        pct = loop.params.get("jitter_pct", 0)
        try:
            pct = min(max(float(pct), 0.0), 50.0)
        except (TypeError, ValueError):
            pct = 0.0
        if not pct:
            return 0.0
        return (self.rng() * 2 - 1) * pct / 100.0 * float(loop.params["every"])

    def deadline(self) -> float:
        return self.anchor + self.k * float(self.every_seen) + self.off

    def tick(self, loop):
        now = loop.clock()
        every = clamp_every(loop.params.get("every", self.every_seen))
        if every != self.every_seen or self.reanchor:
            # keep the rhythm from now on: next fire one new interval after the last anchor point (or now)
            last = now if self.reanchor else min(now, self.anchor + max(self.k - 1, 0) * self.every_seen)
            self.every_seen, self.anchor, self.k = every, last, 1
            self.reanchor = False
            self.off = self._jitter(loop)
        due = self.deadline()
        if now < due - 1e-6:
            return due - now
        # fell behind (machine slept, long action): skip missed beats instead of bursting
        if now - due >= self.every_seen:
            self.k += int((now - due) // self.every_seen)
        why = self._until(loop)
        if why:
            self.reg.stop(loop, why)
            return 1.0
        ok = self._fire(loop)
        self.fires += 1
        loop.stats["fires"] = self.fires
        self.last_ok = ok
        self.fails = 0 if ok else self.fails + 1
        mf = _int(loop.params.get("max_failures"), DEFAULT_FAILS) or DEFAULT_FAILS
        if self.fails >= mf:
            self.reg.stop(loop, f"failed {self.fails} times in a row")
            return 1.0
        c = _int(loop.params.get("count"))
        if c is not None and self.fires >= c:
            self.reg.stop(loop, "done")
            return 1.0
        self.k += 1
        self.off = self._jitter(loop)
        return max(0.0, self.deadline() - loop.clock())

    def _until(self, loop) -> str:
        u = loop.params.get("until")
        if not u or self.probe is None:
            return ""
        try:
            text = str(self.probe() or "")
        except Exception:  # noqa: BLE001
            return ""
        return "condition met" if str(u["value"]).lower() in text.lower() else ""

    def _fire(self, loop) -> bool:
        try:
            if self.kind == "tick_action":
                return bool(self.run_action(dict(loop.params["action"])))
            return self.press(self._key(loop), loop.window) is not False
        except Exception:  # noqa: BLE001
            return False

    def _key(self, loop) -> str:
        k = str(loop.params.get("key") or DEFAULT_KEYS.get(self.kind, "Right"))
        return KEY_WORDS.get(k.lower(), k)

    # ---- faster / slower: `every` shrinks / grows on the speed ladder (speed = base / every)
    def adjust(self, loop, op: str, amount=None) -> dict:
        cur = speed_value(self.base / float(loop.params.get("every", self.every_seen)))
        half = amount == "half"
        if op in ("faster", "more"):
            s = ladder_step(cur, +1, half)
        elif op in ("slower", "less"):
            s = ladder_step(cur, -1, half)
        elif op == "set" and isinstance(amount, (int, float)) and not isinstance(amount, bool):
            return {"every": clamp_every(max(MIN_EVERY, float(amount)))}
        else:
            return {}
        every = float(loop.params.get("every", self.every_seen))
        new = min(MAX_EVERY, max(MIN_EVERY, round(self.base / s, 3)))
        # `every` may have been set far from base (speed clamped at the ladder ends): never let faster slow down
        if op in ("faster", "more") and new >= every:
            new = max(MIN_EVERY, round(every / (1.4 ** (0.5 if half else 1)), 3))
        elif op in ("slower", "less") and new <= every:
            new = min(MAX_EVERY, round(every * (1.4 ** (0.5 if half else 1)), 3))
        return {"speed": speed_value(self.base / new), "every": new}

    def status(self, loop) -> dict:
        e = loop.params.get("every", self.every_seen)
        c = loop.params.get("count")
        det = f"every {e:g}s, {self.fires}" + (f"/{c}" if c else "")
        return {"speed": speed_value(self.base / float(e)), "detail": det}


class TickAction(PeriodicDriver):
    kind = "tick_action"
    label = "repeating an action"


class ClickEvery(PeriodicDriver):
    kind = "click_every"
    label = "pressing next"
    icon = "click"
    injects_input = True


class RefreshNative(PeriodicDriver):
    kind = "refresh_native"
    label = "refreshing"
    icon = "refresh"
    injects_input = True


def register(registry, run_action=None, press=None, probe=None, rng=None) -> None:
    def mk(cls):
        return lambda: cls(registry, run_action, press, probe, rng)
    registry.drivers["tick_action"] = mk(TickAction)
    registry.drivers["click_every"] = mk(ClickEvery)
    registry.drivers["refresh_native"] = mk(RefreshNative)
    registry.drivers.setdefault("refresh", mk(RefreshNative))   # the page driver wins when it is installed


def plan_from_scheduler_job(job: dict) -> dict:
    """A loop spec from an agents/scheduler job. Accepts {'loop': spec} / {'do':'loop', ...} or a job with an
    `action` (-> tick_action) plus every/count/until/jitter_pct/name/max_s/window. every above 300 s is the
    scheduler's own business (LoopError 'use scheduler')."""
    if not isinstance(job, dict):
        raise LoopError("not a job")
    base = job.get("loop") if isinstance(job.get("loop"), dict) else (job if job.get("do") == "loop" else {})
    params = dict(base.get("params") or {})
    for k in ("every", "count", "until", "jitter_pct", "key", "max_failures", "immediate"):
        if k in job and k not in params:
            params[k] = job[k]
    kind = base.get("kind") or job.get("kind")
    act = job.get("action") or job.get("act")
    if not kind:
        if not isinstance(act, dict):
            raise LoopError("job has nothing to repeat")
        kind = "tick_action"
    if kind == "tick_action" and "action" not in params:
        if not isinstance(act, dict):
            raise LoopError("job has nothing to repeat")
        params["action"] = act
    if "every" in params:
        params["every"] = clamp_every(params["every"])
    elif kind in ("tick_action", "click_every", "refresh_native"):
        raise LoopError("job needs an every")
    limits = dict(base.get("limits") or {})
    if job.get("max_s") is not None:
        limits.setdefault("max_s", job["max_s"])
    spec = {"kind": kind, "params": params, "limits": limits}
    name = base.get("name") or job.get("name")
    if name:
        spec["name"] = str(name)
    win = base.get("window") or job.get("window")
    if win:
        spec["window"] = str(win)
    return spec
