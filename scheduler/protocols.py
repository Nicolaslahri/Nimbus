"""Interfaces the parts code against. Core owns this file; parts implement the other side.

Runner (Part 2) implements RunnerProtocol; Safety (Part 2) implements SafetyProtocol; the parser (Part 1) exposes
parse/describe/validate_spec_json with the signatures noted below.
"""
from __future__ import annotations

from concurrent.futures import Future
from typing import Any, Optional, Protocol, runtime_checkable

from .model import Job, RunResult


@runtime_checkable
class RunnerProtocol(Protocol):
    def submit(self, job: Job, reason: str, occurrence: Optional[float]) -> "Future[RunResult]":
        """Queue one run. reason: due|late|event|manual|retry. The Future resolves to a RunResult (never raises)."""

    def cancel(self, job_id: str) -> None:
        """Cancel a queued run or its countdown stage."""


@runtime_checkable
class SafetyProtocol(Protocol):
    def classify(self, text: str) -> Any:
        """-> object with .categories (set[str]) and .matched (list[str])."""

    def presence(self) -> str:
        """-> 'present' | 'idle' | 'away' | 'unknown'."""


class UnavailableRunner:
    """Used until Part 2 lands (or when its import fails): every run fails loudly instead of silently vanishing."""

    def submit(self, job: Job, reason: str, occurrence: Optional[float]) -> "Future[RunResult]":
        f: "Future[RunResult]" = Future()
        f.set_result(RunResult("failed", "the job runner is not available"))
        return f

    def cancel(self, job_id: str) -> None:
        pass


class NullSafety:
    """Conservative stand-in: nothing classified, presence unknown."""

    class _R:
        categories: set = set()
        matched: list = []

    def classify(self, text: str) -> Any:
        return self._R()

    def presence(self) -> str:
        return "unknown"


# Parser contract (scheduler/parser.py, Part 1), documented here for the other parts:
#   parse(text, now=None, tz=None, lang="auto") -> ParseResult | None
#   describe(spec, now) -> str
#   validate_spec_json(d, now, tz) -> Spec          (raises scheduler.model.ValidationError)
#   next_fire(trigger, tz, after) -> float | None   (wraps scheduler.engine.compute_next)
