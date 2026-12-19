"""Page loops: scroll, skip_ads, click, refresh, watch run INSIDE the browser page (extension/loops/engine.js,
kinds.js, router.js). This driver only starts/adjusts/stops them through Bridge.call and turns the extension's
events ({"loop":{id,type,why,stats}}) into registry actions. If no browser is connected, scroll falls back to the
native wheel (nativescroll.py)."""
from __future__ import annotations

import threading

from .runtime import Driver, LoopError, speed_value

PAGE_KINDS = {
    "scroll": ("scrolling", "scroll", True),
    "skip_ads": ("skipping ads", "skip", False),
    "click": ("clicking", "click", True),
    "refresh": ("refreshing", "refresh", True),
    "watch": ("watching the page", "eye", False),
}
PING_S = 20.0


class WebDriver(Driver):
    def __init__(self, bridge, kind: str, native_factory=None) -> None:
        self.bridge, self.kind = bridge, kind
        self.label, self.icon, self.adjustable = PAGE_KINDS[kind][0], PAGE_KINDS[kind][1], PAGE_KINDS[kind][2]
        self.stats: dict = {}
        self.ended_by_page = False
        self._native = None
        self._native_factory = native_factory

    # --- helpers
    def _payload(self, loop) -> dict:
        p = dict(loop.params)
        if "speed" in p:
            p["speed"] = speed_value(p["speed"])
        return p

    def start(self, loop) -> None:
        if not getattr(self.bridge, "up", False):
            return self._fallback(loop, "the browser extension is not connected")
        try:
            r = self.bridge.call("loop_start", id=loop.id, kind=self.kind, params=self._payload(loop),
                                 maxMs=int(float(loop.limits["max_s"]) * 1000), tab=loop.tab) or {}
        except Exception as e:  # noqa: BLE001
            return self._fallback(loop, str(e))
        if isinstance(r, dict):
            if r.get("tab") is not None:
                loop.tab = r["tab"]
            if r.get("error"):
                raise LoopError(str(r["error"]))
        _ping_register(self.bridge, loop)

    def _fallback(self, loop, why: str) -> None:
        if self.kind == "scroll" and self._native_factory is not None:
            self._native = self._native_factory()
            self._native.start(loop)
            self.label, self.icon = self._native.label, self._native.icon
            return
        raise LoopError(why)

    # --- the Driver interface (forwarded to the native fallback when there is one)
    def tick(self, loop):
        return self._native.tick(loop) if self._native else None

    @property
    def injects_input(self) -> bool:  # type: ignore[override]
        return bool(self._native)

    def adjust(self, loop, op, amount=None) -> dict:
        patch = (self._native.adjust if self._native else super().adjust)(loop, op, amount)
        if not self._native and patch:
            try:
                self.bridge.call("loop_set", id=loop.id, patch=patch)
            except Exception:  # noqa: BLE001
                pass
        return patch

    def pause(self, loop) -> None:
        if self._native:
            return self._native.pause(loop)
        self._set(loop, {"paused": True})

    def resume(self, loop) -> None:
        if self._native:
            return self._native.resume(loop)
        self._set(loop, {"paused": False})

    def _set(self, loop, patch: dict) -> None:
        try:
            self.bridge.call("loop_set", id=loop.id, patch=patch)
        except Exception:  # noqa: BLE001
            pass

    def stop(self, loop, why: str) -> None:
        if self._native:
            return self._native.stop(loop, why)
        if self.ended_by_page:
            return
        try:
            self.bridge.call("loop_stop", id=loop.id, why=why, timeout=3)
        except Exception:  # noqa: BLE001
            pass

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


# ---- keep-alive: while page loops run, ask the extension what it has every 20 s. That keeps the MV3 worker awake and
# notices a loop the page lost (tab closed, page reloaded).
_pingers: dict[int, "_Pinger"] = {}


class _Pinger:
    def __init__(self, bridge, interval: float = PING_S) -> None:
        self.bridge, self.interval = bridge, interval
        self.loops: dict[str, object] = {}
        self.registry = None
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True, name="loops-ping")
        self.thread.start()

    def run(self) -> None:
        while not self.stop_ev.wait(self.interval):
            self.tick()
            if not self.loops:
                return

    def tick(self) -> None:
        reg = self.registry
        live = {l.id: l for l in (reg.list() if reg else [])}
        for lid in list(self.loops):
            if lid not in live:
                self.loops.pop(lid, None)
        if not self.loops:
            return
        try:
            have = {x.get("id") for x in (self.bridge.call("loop_list", timeout=5) or {}).get("loops", [])}
        except Exception:  # noqa: BLE001
            return
        for lid in list(self.loops):
            l = live.get(lid)
            if l and lid not in have and l.driver.kind and not getattr(l.driver, "_native", None):
                reg.stop(l, "the page closed")


_REGS: dict[int, object] = {}


def _ping_register(bridge, loop) -> None:
    p = _pingers.get(id(bridge))
    if p is None or not p.thread.is_alive():
        p = _pingers[id(bridge)] = _Pinger(bridge)
    p.registry = _REGS.get(id(bridge))
    p.loops[loop.id] = loop


def on_event(registry, msg: dict) -> None:
    """The extension's {"loop":{id,type,why,stats}} frame."""
    e = msg.get("loop") if isinstance(msg, dict) and "loop" in msg else msg
    if not isinstance(e, dict):
        return
    loop = registry.find(e.get("id"))
    if loop is None:
        return
    typ, why = e.get("type"), str(e.get("why") or "")
    drv = loop.driver
    if isinstance(e.get("stats"), dict):
        loop.stats.update(e["stats"])
        if hasattr(drv, "stats"):
            drv.stats = loop.stats
    if typ == "ended":
        drv.ended_by_page = True
        registry.stop(loop, why or "finished")
    elif typ == "takeover":
        drv.ended_by_page = True
        registry.stop(loop, "you took over")
    elif typ == "hidden":
        if "blur" in loop.limits["stop_on"]:
            registry.stop(loop, "you switched away")
        else:
            registry.pause(loop, "tab hidden")
    elif typ == "paused":
        registry.pause(loop, why or "paused")
    elif typ == "resumed":
        registry.resume(loop)
    elif typ == "error":
        drv.ended_by_page = True
        registry.stop(loop, "error: " + why)
    elif typ == "tick":
        loop.ticks = int(e.get("stats", {}).get("ticks", loop.ticks))
    elif typ == "match":
        registry.note(why or "found it", loop.id)
        registry._event("match", loop, say=why)


def install(registry, bridge, native_factory=None, **_) -> None:
    _REGS[id(bridge)] = registry
    for kind in PAGE_KINDS:
        registry.drivers[kind] = lambda k=kind: WebDriver(bridge, k, native_factory)
