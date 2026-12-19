"""Test helpers: a fake clock and a scriptable fake runner. Used by the scheduler tests and by the parts' tests."""
from __future__ import annotations

from concurrent.futures import Future
from typing import Callable, Optional

from .model import Job, RunResult


class FakeClock:
    """wall + monotonic clocks you move by hand. advance() moves both; suspend() moves wall only (laptop lid)."""

    def __init__(self, start: float = 1_800_000_000.0) -> None:
        self.wall = float(start)
        self.mon = 1000.0

    def time(self) -> float:
        return self.wall

    def monotonic(self) -> float:
        return self.mon

    def advance(self, s: float) -> None:
        self.wall += s
        self.mon += s

    def suspend(self, s: float) -> None:
        self.wall += s  # monotonic stands still while suspended

    def set_wall(self, t: float) -> None:
        self.wall = float(t)  # NTP step / manual change: monotonic unaffected


class FakeRunner:
    """Records submissions. By default resolves immediately with `default`; set manual=True to resolve by hand."""

    def __init__(self, default: Optional[RunResult] = None, manual: bool = False,
                 script: Optional[Callable[[Job, str], RunResult]] = None) -> None:
        self.default = default or RunResult("ok", "done")
        self.manual = manual
        self.script = script
        self.calls: list[tuple[str, str, Optional[float]]] = []  # (job_id, reason, occurrence)
        self.jobs: list[Job] = []
        self.pending: list[Future] = []
        self.cancelled: list[str] = []

    def submit(self, job: Job, reason: str, occurrence: Optional[float]) -> "Future[RunResult]":
        self.calls.append((job.id, reason, occurrence))
        self.jobs.append(job)
        f: "Future[RunResult]" = Future()
        if self.manual:
            self.pending.append(f)
        else:
            f.set_result(self.script(job, reason) if self.script else self.default)
        return f

    def resolve(self, result: Optional[RunResult] = None, index: int = 0) -> None:
        self.pending.pop(index).set_result(result or self.default)

    def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)
