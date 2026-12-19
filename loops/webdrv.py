"""Page loops: scroll, skip_ads, refresh, click_every, watch_page run INSIDE the browser page (extension/loops/engine.js,
kinds.js, router.js). These drivers only start, adjust and stop them through Bridge.call and turn the extension's
frames ({"loop":{id,type,why,stats}}) into registry actions. Nothing here calls the model; speed changes are one
Bridge.call(loop_set) away, so "faster" is applied within a frame or two.

If no browser is connected, scroll falls back to the native wheel (nativescroll.py); every other kind says
"browser extension not connected".

Kind names: scroll, skip_ads, refresh, click_every, watch_page. "click" and "watch" are accepted as aliases (the
phrase table and the extension use them); on the wire the extension always sees "click" / "watch".

Scroll speed: the extension scrolls BASE_PX_PER_S (120) * speed pixels per second. SLOW/NORMAL/FAST_PX_PER_S are the
reference speeds (40 / 120 / 400); params may carry "speedPxPerSec" and it is converted to a multiplier on the wire.
Python 3.11+, standard library only, no side effects at import.
"""
from __future__ import annotations

import threading

from .runtime import Driver, LoopError, ladder_step, speed_value

BASE_PX_PER_S = 120.0       # must match extension/loops/kinds.js
SLOW_PX_PER_S, NORMAL_PX_PER_S, FAST_PX_PER_S = 40.0, 120.0, 400.0
START_TIMEOUT_S = 5.0       # the registry lock is held while a loop starts, so keep this short
SET_TIMEOUT_S = 2.0         # loop_set (faster/pause/resume) runs on the caller's thread
STOP_TIMEOUT_S = 0.15       # loop_stop is fire-and-forget: the frame is already sent when the wait begins, so
                            # stop never waits on the browser (stoppable well within 200 ms)
PING_S = 20.0               # keepalive: keeps the MV3 worker awake and notices a loop the page lost
NOT_CONNECTED = "browser extension not connected"

# kind -> (label, icon, adjustable, kind name the extension knows)
PAGE_KINDS = {
    "scroll": ("scrolling", "scroll", True, "scroll"),
    "skip_ads": ("skipping ads", "skip", False, "skip_ads"),
    "refresh": ("refreshing", "refresh", True, "refresh"),
    "click_every": ("clicking", "click", True, "click"),
    "watch_page": ("watching the page", "eye", False, "watch"),
    # aliases
    "click": ("clicking", "click", True, "click"),
    "watch": ("watching the page", "eye", False, "watch"),
}
ALIAS_DEFAULTS = {   # same limits safety.py gives the base kind, for the names safety does not know
    "click_every": {"max_s": 3600, "stop_on": ["blur", "takeover"]},
    "watch_page": {"max_s": 8 * 3600, "stop_on": []},
}


def px_to_speed(px_per_s: float) -> float:
    return speed_value(float(px_per_s) / BASE_PX_PER_S)


def speed_to_px(speed) -> float:
    return round(speed_value(speed) * BASE_PX_PER_S, 1)


def _not_connected(e: Exception) -> bool:
    return "not connected" in str(e).lower()


class PageDriver(Driver):
    """Base for every in-page loop. kind = the registry kind; wire_kind = what the extension runs."""

    def __init__(self, bridge, kind: str, registry=None, native_factory=None) -> None:
        label, icon, adjustable, wire = PAGE_KINDS[kind]
        self.bridge, self.kind, self.wire_kind = bridge, kind, wire
        self.label, self.icon, self.adjustable = label, icon, adjustable
        self.registry = registry
        self.stats: dict = {}
        self.ended_by_page = False     # the page already ended it: don't send loop_stop back
        self.quiet = False             # an event from the page is being applied: don't echo loop_set back
        self._native = None
        self._native_factory = native_factory
        self._last_ping: float | None = None

    # ---- start
    def _payload(self, loop) -> dict:
        p = dict(loop.params)
        if "speedPxPerSec" in p:
            p["speed"] = px_to_speed(p.pop("speedPxPerSec"))
            loop.params["speed"] = p["speed"]
            loop.params.pop("speedPxPerSec", None)
        elif "speed" in p:
            p["speed"] = speed_value(p["speed"])
        return p

    def start(self, loop) -> None:
        if not getattr(self.bridge, "up", True):
            return self._fallback(loop, NOT_CONNECTED)
        try:
            r = self.bridge.call("loop_start", id=loop.id, kind=self.wire_kind, params=self._payload(loop),
                                 maxMs=int(float(loop.limits["max_s"]) * 1000), tab=loop.tab, timeout=START_TIMEOUT_S)
        except TimeoutError:
            self._quiet_stop(loop, "start timed out")
            raise LoopError("the browser did not answer, so I could not start")
        except Exception as e:  # noqa: BLE001
            if _not_connected(e):
                return self._fallback(loop, NOT_CONNECTED)
            raise LoopError(str(e) or "the browser could not start that")
        r = r if isinstance(r, dict) else {}
        if r.get("error"):
            raise LoopError(str(r["error"]))
        if r.get("tab") is not None:       # pin the tab the extension picked: later ops go to the same one
            loop.tab = r["tab"]
        self._last_ping = loop.clock()
        _ping_register(self.bridge, loop)

    def _fallback(self, loop, why: str) -> None:
        if self.kind == "scroll" and self._native_factory is not None:
            self._native = self._native_factory()
            self._native.start(loop)
            self.label, self.icon = self._native.label, self._native.icon
            return
        raise LoopError(why)

    def _quiet_stop(self, loop, why: str) -> None:
        try:
            self.bridge.call("loop_stop", id=loop.id, why=why, timeout=STOP_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            pass

    # ---- the Driver interface (forwarded to the native fallback when there is one)
    def tick(self, loop):
        """Self-driven in the page: None, except a keepalive every PING_S (also notices a loop the page lost)."""
        if self._native:
            return self._native.tick(loop)
        now = loop.clock()
        if self._last_ping is None:
            self._last_ping = now
        due = PING_S - (now - self._last_ping)
        if due > 0.05:
            return due
        self._last_ping = now
        if _lost(self.bridge, [loop.id]):
            self._lose(loop)
        return PING_S

    def _lose(self, loop) -> None:
        reg = self.registry
        if reg is not None:
            self.ended_by_page = True
            reg.stop(loop, "the page closed")

    @property
    def injects_input(self) -> bool:  # type: ignore[override]
        return bool(self._native)

    def _send(self, loop, op: str, **kw) -> bool:
        """One Bridge.call without waiting on the model. A timeout stops the loop, a missing browser too."""
        if self.quiet:
            return True
        try:
            self.bridge.call(op, id=loop.id, timeout=SET_TIMEOUT_S, **kw)
            return True
        except TimeoutError:
            self._abort(loop, "the browser stopped answering")
        except Exception as e:  # noqa: BLE001
            if _not_connected(e):
                self._abort(loop, NOT_CONNECTED)
        return False

    def _abort(self, loop, why: str) -> None:
        self.ended_by_page = True      # nothing to tell the page: it can't hear us
        reg = self.registry
        if reg is not None:
            reg.stop(loop, why)

    def adjust(self, loop, op, amount=None) -> dict:
        if self._native:
            return self._native.adjust(loop, op, amount)
        patch = self._patch(loop, op, amount)
        if patch:
            self._send(loop, "loop_set", patch=patch)
        return patch

    def _patch(self, loop, op: str, amount) -> dict:
        p = loop.params
        half = amount == "half"
        cur = speed_value(p.get("speed", 1.0))
        if op in ("faster", "more"):
            return {"speed": ladder_step(cur, +1, half)}
        if op in ("slower", "less"):
            return {"speed": ladder_step(cur, -1, half)}
        if op == "reverse" and self.wire_kind == "scroll":
            return {"dir": -1 if p.get("dir", 1) >= 0 else 1}
        if op == "set":
            if isinstance(amount, dict):
                d = dict(amount)
                if "speedPxPerSec" in d:
                    d["speed"] = px_to_speed(d.pop("speedPxPerSec"))
                elif "speed" in d:
                    d["speed"] = speed_value(d["speed"])
                return d
            if amount is not None:
                return {"speed": speed_value(amount)}
        return {}

    def pause(self, loop) -> None:
        if self._native:
            return self._native.pause(loop)
        self._send(loop, "loop_set", patch={"paused": True})

    def resume(self, loop) -> None:
        if self._native:
            return self._native.resume(loop)
        self._send(loop, "loop_set", patch={"paused": False})

    def stop(self, loop, why: str) -> None:
        _pingers_forget(self.bridge, loop.id)
        if self._native:
            return self._native.stop(loop, why)
        if self.ended_by_page:
            return
        self._quiet_stop(loop, why)

    def status(self, loop) -> dict:
        if self._native:
            return self._native.status(loop)
        sp = loop.params.get("speed")
        d = {"speed": speed_value(sp) if sp is not None else None, "detail": ""}
        s = self.stats
        if "clicks" in s:
            d["detail"] = f"{s['clicks']} clicks"
        elif "skipped" in s:
            d["detail"] = f"{s['skipped']} ads skipped"
        elif "reloads" in s:
            d["detail"] = f"{s['reloads']} refreshes"
        elif "pct" in s:
            d["detail"] = f"{s['pct']}%"
        return d


class ScrollPageDriver(PageDriver):
    def status(self, loop) -> dict:
        d = super().status(loop)
        if not self._native and d.get("speed") is not None and not d["detail"]:
            d["detail"] = f"{int(speed_to_px(d['speed']))} px/s"
        return d


# Back-compat name used by older callers.
WebDriver = PageDriver


# ---- keepalive helpers. The per-loop tick() does the pinging; _pingers is a thread-less handle kept so a caller can
# force a check of every page loop of a bridge at once (and so tests can drive it without waiting 20 s).
def _lost(bridge, ids: list) -> bool:
    """True when the extension answered and no longer knows one of these loops. An unanswered ping is not a loss."""
    try:
        r = bridge.call("loop_list", timeout=3)
    except Exception:  # noqa: BLE001
        return False
    have = {x.get("id") for x in ((r or {}).get("loops") or [])} if isinstance(r, dict) else set()
    return any(i not in have for i in ids)


_pingers: dict[int, "_Pinger"] = {}
_REGS: dict[int, object] = {}


class _Pinger:
    def __init__(self, bridge) -> None:
        self.bridge = bridge
        self.loops: dict[str, object] = {}
        self.registry = None

    def tick(self) -> None:
        reg = self.registry
        live = {l.id: l for l in (reg.list() if reg else [])}
        for lid in list(self.loops):
            if lid not in live:
                self.loops.pop(lid, None)
        for lid, l in list(live.items()):
            if lid in self.loops and isinstance(l.driver, PageDriver) and not l.driver._native \
                    and _lost(self.bridge, [lid]):
                l.driver._lose(l)


def _ping_register(bridge, loop) -> None:
    p = _pingers.setdefault(id(bridge), _Pinger(bridge))
    p.registry = _REGS.get(id(bridge))
    p.loops[loop.id] = loop


def _pingers_forget(bridge, lid: str) -> None:
    p = _pingers.get(id(bridge))
    if p:
        p.loops.pop(lid, None)


# ---- the extension's frames -> registry actions
def on_event(registry, msg: dict) -> None:
    """The extension's {"loop":{id,type,why,stats}} frame. Types: ended, takeover, hidden, visible, paused, resumed,
    error, tick, match."""
    e = msg.get("loop") if isinstance(msg, dict) and "loop" in msg else msg
    if not isinstance(e, dict) or not e.get("id"):
        return                       # never guess a loop: find(None) would pick the newest one
    loop = registry.find(e.get("id"))
    if loop is None or loop.id.lower() != str(e["id"]).lower():
        return
    typ, why = e.get("type"), str(e.get("why") or "")
    drv = loop.driver
    stats = e.get("stats")
    if isinstance(stats, dict):
        loop.stats.update(stats)
        if hasattr(drv, "stats"):
            drv.stats = loop.stats
    ending = typ in ("ended", "takeover", "error")
    if ending and hasattr(drv, "ended_by_page"):
        drv.ended_by_page = True
    if typ == "ended":
        registry.stop(loop, why or "finished")
    elif typ == "takeover":
        registry.stop(loop, "you took over")
    elif typ == "error":
        registry.stop(loop, "error: " + why)
    elif typ == "hidden":
        if "blur" in loop.limits.get("stop_on", []):
            registry.stop(loop, "you switched away")
        else:
            _quiet(drv, registry.pause, loop, "tab hidden")
    elif typ == "visible":
        if loop.state == "paused" and loop.why == "tab hidden":
            _quiet(drv, registry.resume, loop)
    elif typ == "paused":
        _quiet(drv, registry.pause, loop, why or "paused")
    elif typ == "resumed":
        _quiet(drv, registry.resume, loop)
    elif typ == "tick":
        try:
            loop.ticks = int((stats or {}).get("ticks", loop.ticks))
        except (TypeError, ValueError):
            pass
    elif typ == "match":
        registry.note(why or "found it", loop.id)
        registry._event("match", loop, say=why)


def _quiet(drv, fn, *a) -> None:
    prev = getattr(drv, "quiet", False)
    drv.quiet = True                 # the page did this itself: don't send it back
    try:
        fn(*a)
    finally:
        drv.quiet = prev


# ---- registration
def register(registry, bridge, native_factory=None) -> None:
    """Register every page kind with the runtime (and into this registry's driver table)."""
    from .runtime import register_driver
    _REGS[id(bridge)] = registry
    for kind in PAGE_KINDS:
        cls = ScrollPageDriver if kind == "scroll" else PageDriver
        factory = (lambda k=kind, c=cls: c(bridge, k, registry, native_factory))
        registry.drivers[kind] = factory
        register_driver(kind, factory)
    for k, v in ALIAS_DEFAULTS.items():
        registry.kind_defaults.setdefault(k, dict(v))


def install(registry, bridge, native_factory=None, **_) -> None:
    """Name the package's install() calls."""
    register(registry, bridge, native_factory)
