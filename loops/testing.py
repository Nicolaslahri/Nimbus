"""Fakes for the loop tests: clock, emit sink, browser bridge, native input, a scripted driver. No real input,
no network."""
from __future__ import annotations

import threading

from .runtime import Driver


class FakeClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> float:
        self.t += s
        return self.t


class FakeEmit:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def __call__(self, d: dict) -> None:
        self.events.append(d)

    @property
    def last(self) -> dict | None:
        return self.events[-1] if self.events else None


class FakeBridge:
    """Stands in for Bridge: records call(op, **kw); `results[op]` may be a value or a callable(kw)."""
    def __init__(self, up: bool = True) -> None:
        self.up = up
        self.calls: list[tuple[str, dict]] = []
        self.results: dict = {}
        self.fail: dict[str, Exception] = {}
        self.clients = {1: {}} if up else {}

    def call(self, op: str, timeout: float = 12, **kw):
        self.calls.append((op, kw))
        if op in self.fail:
            raise self.fail[op]
        if not self.up:
            raise RuntimeError("the browser extension is not connected")
        r = self.results.get(op, {})
        return r(kw) if callable(r) else r

    def ops(self) -> list[str]:
        return [c[0] for c in self.calls]


class FakeInput:
    """A native wheel sink: collects every delta sent."""
    def __init__(self) -> None:
        self.deltas: list[float] = []
        self.closed = False
        self.lock = threading.Lock()

    def __call__(self, delta: float) -> None:
        with self.lock:
            self.deltas.append(delta)

    def close(self) -> None:
        self.closed = True

    @property
    def total(self) -> float:
        return sum(self.deltas)


class FakeDriver(Driver):
    kind = "fake"
    label = "fake loop"
    adjustable = True

    def __init__(self, delay: float | None = 0.01, fail_on: str | None = None) -> None:
        self.delay, self.fail_on = delay, fail_on
        self.log: list[str] = []

    def start(self, loop) -> None:
        self.log.append("start")
        if self.fail_on == "start":
            from .runtime import LoopError
            raise LoopError("nope")

    def tick(self, loop):
        self.log.append("tick")
        if self.fail_on == "tick":
            raise RuntimeError("boom")
        return self.delay

    def pause(self, loop) -> None:
        self.log.append("pause")

    def resume(self, loop) -> None:
        self.log.append("resume")

    def stop(self, loop, why: str) -> None:
        self.log.append("stop:" + why)


def fake_registry(**kw):
    """A registry with a fake clock/emit and a 'fake' kind registered in its own driver table."""
    from .runtime import LoopRegistry
    clock, emit = FakeClock(), FakeEmit()
    drivers = {"fake": FakeDriver, **kw.pop("drivers", {})}
    reg = LoopRegistry(emit=emit, clock=clock, drivers=drivers, **kw)
    return reg, clock, emit
