"""Nimbus continuous loops: the runtime.

A loop is NOT a Task. It lives in a LoopRegistry, runs on its own thread (or inside the browser page), never blocks
the model task and never calls the model after it was planned. Drivers (page scroll, native wheel, keep-awake...)
subclass Driver and register a factory with register_driver(). Python 3.11+, standard library only, no side effects
at import.
"""
from __future__ import annotations

import itertools
import math
import threading
import time
from typing import Callable

# One lock for every native-input driver and for Hands callers, so two loops never interleave events.
INPUT_LOCK = threading.RLock()

SPEED_LADDER = [0.25, 0.35, 0.5, 0.7, 1.0, 1.4, 2.0, 2.8, 4.0]
SPEED_WORDS = {"crawl": 0.25, "very slow": 0.25, "very slowly": 0.25, "slow": 0.5, "slowly": 0.5, "gentle": 0.5,
               "gently": 0.5, "normal": 1.0, "medium": 1.0, "steady": 1.0, "fast": 2.0, "quick": 2.0, "quickly": 2.0,
               "very fast": 4.0, "very quickly": 4.0, "rapid": 4.0}
MAX_LOOPS = 6
MIN_DELAY = 0.005          # 200 Hz hard cap
MAX_DELAY = 30.0           # a driver asking for longer still wakes to re-check guards (stop is instant anyway)
DEFAULT_MAX_S = 1800
HARD_MAX_S = 24 * 3600     # no loop outlives a day, whatever the spec says
MAX_PAUSE_S = 1800         # a loop paused this long is forgotten about: stop it
STOP_WAIT_S = 0.15         # stop() never waits longer than this for a driver's own cleanup
OPPOSITE = {"faster": "slower", "slower": "faster", "more": "less", "less": "more"}


def speed_value(x, default: float = 1.0) -> float:
    """A speed multiplier from a number or a word ('slowly')."""
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return min(max(float(x), SPEED_LADDER[0]), SPEED_LADDER[-1])
    if isinstance(x, str):
        s = x.strip().lower().rstrip("x")
        if s in SPEED_WORDS:
            return SPEED_WORDS[s]
        try:
            return speed_value(float(s))
        except ValueError:
            pass
    return default


def ladder_step(value: float, direction: int, half: bool = False) -> float:
    """The next speed up (+1) or down (-1). half = a half step (geometric square root of the ladder's ~1.4x)."""
    lo, hi = SPEED_LADDER[0], SPEED_LADDER[-1]
    value = min(max(float(value), lo), hi)
    if half:
        return round(min(max(value * 1.4 ** (0.5 * (1 if direction > 0 else -1)), lo), hi), 3)
    if direction > 0:
        for s in SPEED_LADDER:
            if s > value * 1.001:
                return s
        return hi
    for s in reversed(SPEED_LADDER):
        if s < value / 1.001:
            return s
    return lo


def _clamp_s(v, default: float, hi: float) -> float:
    """A positive, finite number of seconds no larger than hi (a bad value falls back to the default)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return float(default)
    if x != x or x <= 0:
        return float(default)
    return min(x, float(hi))


class LoopError(Exception):
    """A loop could not start (unknown kind, too many loops, duplicate name, nothing to act on)."""


class Driver:
    """What a kind of loop does. One instance per Loop."""
    kind: str = ""
    label: str = ""
    icon: str = "loop"
    adjustable: bool = False
    injects_input: bool = False   # True: fakes mouse/keyboard input (paused by game mode, stopped on user takeover)

    def start(self, loop: "Loop") -> None: ...
    def tick(self, loop: "Loop") -> float | None:
        return None
    def pause(self, loop: "Loop") -> None: ...
    def resume(self, loop: "Loop") -> None: ...
    def stop(self, loop: "Loop", why: str) -> None: ...

    def adjust(self, loop: "Loop", op: str, amount=None) -> dict:
        """Default: speed on the ladder, direction by 'dir' (+1/-1). amount: None, 'half', a number (set) or a dict."""
        p = loop.params
        half = amount == "half"
        cur = speed_value(p.get("speed", 1.0))
        if op in ("faster", "more"):
            return {"speed": ladder_step(cur, +1, half)}
        if op in ("slower", "less"):
            return {"speed": ladder_step(cur, -1, half)}
        if op == "reverse":
            return {"dir": -1 if p.get("dir", 1) >= 0 else 1}
        if op == "set":
            if isinstance(amount, dict):
                return dict(amount)
            if amount is not None:
                return {"speed": speed_value(amount)}
        return {}

    def status(self, loop: "Loop") -> dict:
        sp = loop.params.get("speed")
        return {"speed": speed_value(sp) if sp is not None else None, "detail": ""}


_DRIVERS: dict[str, Callable[[], Driver]] = {}


def register_driver(kind: str, factory: Callable[[], Driver]) -> None:
    _DRIVERS[kind] = factory


def driver_kinds() -> list[str]:
    return sorted(_DRIVERS)


class Loop:
    def __init__(self, id: str, name: str, kind: str, params: dict, limits: dict, driver: Driver, clock,
                 tab=None, window: str = "") -> None:
        self.id, self.name, self.kind = id, name, kind
        self.params = dict(params)
        self.limits = {"max_s": DEFAULT_MAX_S, "stop_on": [], **limits}
        self.limits["stop_on"] = list(self.limits.get("stop_on") or [])
        self.limits["max_s"] = _clamp_s(self.limits.get("max_s"), DEFAULT_MAX_S, HARD_MAX_S)
        self.limits["max_pause_s"] = _clamp_s(self.limits.get("max_pause_s"), MAX_PAUSE_S, HARD_MAX_S)
        self.state = "running"
        self.why = ""
        self.driver = driver
        self.tab, self.window = tab, window
        self.clock = clock
        self.started = clock()
        self.ticks = 0
        self.last_adjust: tuple | None = None
        self.stats: dict = {}
        self.warned = False
        self._paused_total = 0.0
        self._paused_at: float | None = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._finished = False
        self.thread: threading.Thread | None = None

    @property
    def label(self) -> str:
        return self.driver.label or self.kind.replace("_", " ")

    @property
    def elapsed_s(self) -> float:
        end = self._paused_at if self._paused_at is not None else self.clock()
        return max(0.0, end - self.started - self._paused_total)

    @property
    def remaining_s(self) -> float:
        return max(0.0, float(self.limits["max_s"]) - self.elapsed_s)

    @property
    def adjustable(self) -> bool:
        return bool(self.driver.adjustable)

    def to_dict(self) -> dict:
        try:
            st = self.driver.status(self) or {}
        except Exception:  # noqa: BLE001
            st = {}
        return {"id": self.id, "name": self.name, "kind": self.kind, "label": self.label, "state": self.state,
                "speed": st.get("speed"), "elapsed_s": round(self.elapsed_s, 1),
                "remaining_s": round(self.remaining_s, 1), "why": self.why, "icon": self.driver.icon,
                "detail": st.get("detail", "")}


class LoopRegistry:
    NOTE_SECONDS = 3.0

    def __init__(self, emit: Callable[[dict], None] | None = None, clock=time.monotonic, drivers: dict | None = None,
                 max_loops: int = MAX_LOOPS, watchdog_hz: float = 4.0) -> None:
        self._emit = emit or (lambda d: None)
        self.clock = clock
        self.drivers = _DRIVERS if drivers is None else drivers
        self.max_loops = max_loops
        self._loops: dict[str, Loop] = {}
        self._order: list[str] = []
        self._guards: list[Callable[[Loop], str | None]] = []
        self._cbs: list[Callable[[dict], None]] = []
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._note: tuple[dict, float] | None = None
        self._watch: threading.Thread | None = None
        self._watch_period = 1.0 / watchdog_hz
        self._last_snap = 0.0
        # per-kind limits applied under whatever the spec says (safety.install fills this in)
        self.kind_defaults: dict[str, dict] = {}

    # ---- lookup
    def list(self) -> list[Loop]:
        with self._lock:
            return [self._loops[i] for i in self._order if i in self._loops]

    def active(self) -> bool:
        return bool(self.list())

    def find(self, sel) -> Loop | None:
        if isinstance(sel, Loop):
            return sel
        loops = self.list()
        if not loops:
            return None
        if sel in (None, ""):
            return loops[-1]
        s = str(sel).strip().lower()
        for l in loops:
            if l.id.lower() == s:
                return l
        for l in reversed(loops):
            if l.name.lower() == s:
                return l
        for l in reversed(loops):
            if l.kind.lower() == s:
                return l
        return None

    def find_all(self, sel) -> list[Loop]:
        l = self.find(sel)
        if l is None:
            return []
        if sel not in (None, "") and str(sel).strip().lower() == l.kind.lower() and l.id.lower() != str(sel).lower():
            return [x for x in self.list() if x.kind.lower() == l.kind.lower()]
        return [l]

    def recent_adjustable(self) -> Loop | None:
        for l in reversed(self.list()):
            if l.adjustable and l.state in ("running", "paused"):
                return l
        return None

    # ---- hooks
    def add_guard(self, fn: Callable[[Loop], str | None]) -> None:
        self._guards.append(fn)

    def on_event(self, cb: Callable[[dict], None]) -> None:
        self._cbs.append(cb)

    def _event(self, type_: str, loop: Loop | None = None, **kw) -> None:
        ev = {"type": type_, **kw}
        if loop is not None:
            ev["loop"] = loop.to_dict()
        for cb in list(self._cbs):
            try:
                cb(ev)
            except Exception:  # noqa: BLE001
                pass

    def snapshot(self) -> dict:
        note = None
        if self._note and self.clock() - self._note[1] < self.NOTE_SECONDS:
            note = self._note[0]
        return {"ev": "loops", "loops": [l.to_dict() for l in self.list()], "note": note}

    def _push(self) -> None:
        self._last_snap = self.clock()
        try:
            self._emit(self.snapshot())
        except Exception:  # noqa: BLE001
            pass

    def note(self, text: str, id: str | None = None) -> None:
        self._note = ({"text": text, "id": id}, self.clock())
        self._push()

    # ---- start
    def start(self, spec: dict) -> Loop:
        kind = str(spec.get("kind") or "").strip()
        factory = self.drivers.get(kind)
        if factory is None:
            raise LoopError(f"I don't know how to keep doing '{kind}'")
        with self._lock:
            if len(self._loops) >= self.max_loops:
                raise LoopError(f"{self.max_loops} loops are already running; stop one first")
            name = str(spec.get("name") or "").strip() or kind
            taken = {l.name.lower() for l in self._loops.values()}
            if spec.get("name") and name.lower() in taken:
                raise LoopError(f"a loop named '{name}' is already running")
            if name.lower() in taken:
                n = 2
                while f"{kind}-{n}" in taken:
                    n += 1
                name = f"{kind}-{n}"
            limits = {**self.kind_defaults.get(kind, {}), **(spec.get("limits") or {})}
            lid = f"L{next(self._ids)}"
            driver = factory()
            loop = Loop(lid, name, kind, spec.get("params") or {}, limits, driver, self.clock,
                        tab=spec.get("tab"), window=str(spec.get("window") or ""))
            # Registered before driver.start so the slot and name are reserved, but start() itself (which may wait
            # on the browser) runs OUTSIDE the lock: a 'stop' must never queue behind a slow start.
            self._loops[lid] = loop
            self._order.append(lid)
        try:
            driver.start(loop)
        except BaseException:
            self._drop(loop)
            raise
        if loop._finished:      # stopped by the user while it was still starting
            try:
                driver.stop(loop, loop.why or "stopped")
            except Exception:  # noqa: BLE001
                pass
            raise LoopError("stopped before it started")
        loop.thread = threading.Thread(target=self._run, args=(loop,), daemon=True, name=f"loop-{loop.name}")
        loop.thread.start()
        self._ensure_watchdog()
        self._event("started", loop)
        self.note(f"Started {loop.label}", loop.id)
        return loop

    def _drop(self, loop: Loop) -> None:
        with self._lock:
            self._loops.pop(loop.id, None)
            if loop.id in self._order:
                self._order.remove(loop.id)

    # ---- the per-loop thread
    def _run(self, loop: Loop) -> None:
        try:
            while not loop._stop.is_set():
                if loop.state == "paused":
                    loop._wake.wait()
                    loop._wake.clear()
                    continue
                why = self._guard(loop)
                if why:
                    self._guard_action(loop, why)
                    continue
                delay = self.step(loop)
                if delay is None:      # self-driven (in the page): nothing to tick, just wait to be stopped
                    loop._wake.wait()
                    loop._wake.clear()
                    continue
                loop._wake.wait(_delay(delay))
                loop._wake.clear()
        except Exception as e:  # noqa: BLE001
            self._finish(loop, f"error: {e}")

    def step(self, loop: Loop) -> float | None:
        """One tick (public so tests can drive a loop by hand). A driver exception stops only this loop."""
        try:
            with loop._lock:
                d = loop.driver.tick(loop)
            loop.ticks += 1
            return d
        except Exception as e:  # noqa: BLE001
            self._finish(loop, f"error: {e}")
            loop._stop.set()
            return 1.0

    def _guard(self, loop: Loop) -> str | None:
        for g in list(self._guards):
            try:
                r = g(loop)
            except Exception:  # noqa: BLE001
                continue
            if r:
                return r
        if loop.state == "running" and loop.elapsed_s >= float(loop.limits["max_s"]):
            return "time limit"
        pa = loop._paused_at
        if loop.state == "paused" and pa is not None and self.clock() - pa >= float(loop.limits["max_pause_s"]):
            return "paused too long"
        return None

    def _guard_action(self, loop: Loop, why: str) -> None:
        if why.startswith("pause:"):
            if loop.state == "running":
                self.pause(loop, why[6:].strip() or "paused")
            return
        self.stop(loop, why)

    # ---- the watchdog: one thread for all loops
    def _ensure_watchdog(self) -> None:
        with self._lock:
            if self._watch is not None:
                return
            self._watch = threading.Thread(target=self._watchdog, daemon=True, name="loops-watchdog")
            self._watch.start()

    def _watchdog(self) -> None:
        ev = threading.Event()
        while True:
            ev.wait(self._watch_period)
            with self._lock:          # decide to exit under the lock so a concurrent start() can't be missed
                if not self._loops:
                    self._watch = None
                    return
            try:
                self.poll()
            except Exception:  # noqa: BLE001  one bad probe must not end the watchdog for every loop
                pass

    def poll(self) -> None:
        """Guards, the 90% warning and the 1 Hz snapshot (the watchdog calls this 4x a second; tests call it)."""
        for l in self.list():
            why = self._guard(l)
            if why:
                self._guard_action(l, why)
                continue
            if not l.warned and l.state == "running" and l.elapsed_s >= 0.9 * float(l.limits["max_s"]):
                l.warned = True
                self._event("warn", l, say=f"{l.name} will stop in {int(l.remaining_s)} seconds")
                self.note(f"{l.name} stops soon", l.id)
        if self.list() and self.clock() - self._last_snap >= 1.0:
            self._push()

    # ---- control
    def _targets(self, sel) -> list[Loop]:
        return self.find_all(sel)

    def stop(self, sel=None, why: str = "stopped") -> list[Loop]:
        out = []
        for l in self._targets(sel):
            if self._finish(l, why):
                out.append(l)
        return out

    def stop_all(self, why: str = "stopped") -> list[Loop]:
        out = []
        for l in self.list():
            if self._finish(l, why):
                out.append(l)
        return out

    def _finish(self, loop: Loop, why: str) -> bool:
        with self._lock:
            if loop._finished:
                return False
            loop._finished = True
        loop.state, loop.why = "stopping", why
        loop._stop.set()
        loop._wake.set()
        self._stop_driver(loop, why)
        loop.state = "done"
        with self._lock:
            self._loops.pop(loop.id, None)
            if loop.id in self._order:
                self._order.remove(loop.id)
        self._event("stopped", loop, why=why)
        self._note = ({"text": f"{loop.name} stopped: {why}", "id": loop.id}, self.clock())
        self._push()
        return True

    def _stop_driver(self, loop: Loop, why: str) -> None:
        """driver.stop on a helper thread, waited for at most STOP_WAIT_S: a driver that blocks (a browser that does
        not answer) must not delay the user's 'stop' or the watchdog."""
        def run() -> None:
            try:
                loop.driver.stop(loop, why)
            except Exception:  # noqa: BLE001
                pass
        t = threading.Thread(target=run, daemon=True, name=f"loop-stop-{loop.name}")
        t.start()
        t.join(STOP_WAIT_S)

    def pause(self, sel=None, why: str = "paused") -> list[Loop]:
        out = []
        for l in self._targets(sel):
            with self._lock:
                if l.state != "running":
                    continue
                l._paused_at = self.clock()
                l.state = "paused"
                l.why = why
            try:
                l.driver.pause(l)
            except Exception:  # noqa: BLE001
                pass
            self._event("paused", l)
            out.append(l)
        if out:
            self._push()
        return out

    def pause_all(self, why: str = "paused", only_input: bool = False) -> list[Loop]:
        out = []
        for l in self.list():
            if only_input and not l.driver.injects_input:
                continue
            out += self.pause(l, why)
        return out

    def resume(self, sel=None) -> list[Loop]:
        out = []
        for l in self._targets(sel):
            with self._lock:
                if l.state != "paused":
                    continue
                if l._paused_at is not None:
                    l._paused_total += self.clock() - l._paused_at
                    l._paused_at = None
                l.state, l.why = "running", ""
            try:
                l.driver.resume(l)
            except Exception:  # noqa: BLE001
                pass
            l._wake.set()
            self._event("resumed", l)
            out.append(l)
        if out:
            self._push()
        return out

    def resume_all(self) -> list[Loop]:
        out = []
        for l in self.list():
            out += self.resume(l)
        return out

    def adjust(self, sel, op: str, amount=None) -> Loop | None:
        """faster|slower|reverse|more|less|set. sel None = the most recent adjustable loop.
        'more'/'less' repeat the last relative adjust at half size (less goes the other way)."""
        loop = self.recent_adjustable() if sel in (None, "") else self.find(sel)
        if loop is None or not loop.adjustable or loop.state == "done":
            return None
        real, amt = op, amount
        if op in ("more", "less"):
            last = loop.last_adjust
            base = last[0] if last and last[0] in ("faster", "slower", "reverse") else "faster"
            real = base if op == "more" else OPPOSITE.get(base, base)
            amt = "half"
        try:
            patch = loop.driver.adjust(loop, real, amt) or {}
        except Exception as e:  # noqa: BLE001
            self.note(f"couldn't adjust: {e}", loop.id)
            return loop
        loop.params.update(patch)
        if op != "less" and real in ("faster", "slower", "reverse"):
            loop.last_adjust = (real, amount if op not in ("more",) else "half")
        elif op == "set":
            loop.last_adjust = None
        loop._wake.set()
        self._event("adjusted", loop, op=op, patch=patch)
        self.note(f"{loop.name}: {_describe(real, patch)}", loop.id)
        return loop


def _delay(d) -> float:
    try:
        d = float(d)
    except (TypeError, ValueError):
        return MIN_DELAY
    if d != d:
        return MIN_DELAY
    return min(MAX_DELAY, max(MIN_DELAY, d))


def _describe(op: str, patch: dict) -> str:
    if "speed" in patch:
        return f"{op}, {patch['speed']:g}x"
    if "dir" in patch:
        return "going up" if patch["dir"] < 0 else "going down"
    return op
