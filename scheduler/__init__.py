"""Nimbus scheduler: run requests later, on a schedule, or when something happens.

Public API (core):
    start(daemon=None, emit=None, runner=None, path=None, tz=None, thread=True) -> Scheduler   # idempotent
    stop()
    SCHED                      singleton Scheduler: .store (JobStore), .engine (Engine), .runner, .emit
    configure(cfg: dict)       apply config.toml [scheduler] (limits, tz)
    match(text) -> action|None run_action(action, emit)         # delegate to scheduler.commands (Part 3)
Pieces: model (Job, Trigger, State...), store (JobStore), engine (Engine, compute_next), protocols, testing.
"""
from __future__ import annotations

import importlib
import threading
from typing import Any, Callable, Optional

from . import model
from .engine import Engine, compute_next, system_tz_name
from .model import (HistoryEntry, Job, Kind, Origin, RunResult, State, Trigger, ValidationError)
from .protocols import NullSafety, RunnerProtocol, SafetyProtocol, UnavailableRunner
from .store import JobStore, LimitError, default_state_dir

__all__ = ["SCHED", "Scheduler", "start", "stop", "configure", "match", "run_action", "Engine", "JobStore", "Job",
           "Trigger", "State", "Kind", "Origin", "HistoryEntry", "RunResult", "ValidationError", "LimitError",
           "compute_next", "model"]


class Scheduler:
    def __init__(self) -> None:
        self.store: Optional[JobStore] = None
        self.engine: Optional[Engine] = None
        self.runner: Optional[RunnerProtocol] = None
        self.safety: Any = NullSafety()
        self.emit: Callable[[dict], None] = lambda ev: None
        self.started = False
        self._lock = threading.Lock()

    def _build_runner(self, daemon: Any) -> RunnerProtocol:
        """Part 2's Runner if present, else a runner that fails loudly."""
        try:
            runner_mod = importlib.import_module(".runner", __name__)
        except ImportError:
            return UnavailableRunner()
        try:
            safety_mod = importlib.import_module(".safety", __name__)
            self.safety = getattr(safety_mod, "SAFETY", None) or getattr(safety_mod, "Safety", lambda: NullSafety())()
        except ImportError:
            pass
        return runner_mod.Runner(daemon, self.store, self.emit, self.safety)

    def start(self, daemon: Any = None, emit: Optional[Callable[[dict], None]] = None,
              runner: Optional[RunnerProtocol] = None, path: Optional[str] = None, tz: Optional[str] = None,
              thread: bool = True, **engine_kw: Any) -> "Scheduler":
        with self._lock:
            if self.started:
                return self
            if emit:
                self.emit = emit
            self.store = JobStore(path)
            self.engine = Engine(self.store, None, lambda ev: self.emit(ev), tz=tz, **engine_kw)
            self.runner = runner or self._build_runner(daemon)
            self.engine.set_runner(self.runner)
            self.engine.start(thread=thread)
            self.started = True
        return self

    def stop(self) -> None:
        with self._lock:
            if self.engine:
                self.engine.stop()
            self.started = False


SCHED = Scheduler()


def start(*a: Any, **kw: Any) -> Scheduler:
    return SCHED.start(*a, **kw)


def stop() -> None:
    SCHED.stop()


def configure(cfg: Optional[dict] = None) -> None:
    """Apply a config.toml [scheduler] table. Unknown keys are ignored."""
    cfg = cfg or {}
    if not cfg.get("enabled", True):
        return
    model.configure(**{k: cfg.get(k) for k in ("max_active", "min_interval_s", "history_cap", "prune_after_s",
                                               "grace_task_s", "grace_notify_s")})
    if cfg.get("tz") and cfg["tz"] != "auto" and SCHED.engine:
        SCHED.engine.set_tz(cfg["tz"])


def _commands() -> Any:
    try:
        c = importlib.import_module(".commands", __name__)
    except ImportError:
        return None
    try:
        importlib.import_module(".create", __name__).install()  # the "add" op and the creation matcher (idempotent)
    except Exception:  # noqa: BLE001
        pass
    return c


def match(text: str) -> Optional[dict]:
    """quick.match hook: a {"do":"schedule",...} action for scheduling/management phrases, else None."""
    from . import safety
    if safety.in_scheduled_run():  # a stored request is never parsed again: no loops, no job from stored text
        return None
    c = _commands()
    return c.match(text) if c and hasattr(c, "match") else None


def run_action(action: dict, emit: Callable[[dict], Any]) -> Any:
    """quick.run hook for do:"schedule"."""
    c = _commands()
    if not c or not hasattr(c, "run_action"):
        raise NotImplementedError("scheduler.commands is not installed")
    from . import safety
    # a scheduled job (nobody answering) must never get to ask, confirm or create: anything needing a yes holds
    return c.run_action(action, emit, attended=not safety.in_scheduled_run())
