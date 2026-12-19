"""GoalManager: one goal at a time, started from a spoken goal, steered by live phrases. The daemon's only entry point."""
from __future__ import annotations

import threading
from typing import Callable

from . import phrases
from .events import GoalSpec
from .loop import GoalLoop


class GoalManager:
    def __init__(self, emit: Callable[[str, dict], None], env_factory: Callable[[GoalSpec], GoalLoop | str]) -> None:
        """env_factory(spec) builds the GoalLoop with real observer/actor/decider, or returns a string reason it cannot."""
        self.emit, self.env_factory = emit, env_factory
        self.loop: GoalLoop | None = None
        self.thread: threading.Thread | None = None
        self.n = 0

    @property
    def active(self) -> bool:
        return bool(self.loop and self.loop.state in ("running", "paused") and self.thread and self.thread.is_alive())

    def start(self, spec: GoalSpec) -> str:
        """Returns '' on success, else the reason it did not start (spoken by the caller)."""
        if self.active:
            return "A goal is already running. Say stop first."
        self.n += 1
        loop = self.env_factory(spec)
        if isinstance(loop, str):
            return loop
        loop.id = f"g{self.n}"
        self.loop = loop
        self.thread = threading.Thread(target=loop.run, daemon=True, name=f"goal-{loop.id}")
        self.thread.start()
        return ""

    def stop(self, why: str = "stopped") -> None:
        if self.loop:
            self.loop.stop(why)

    def control(self, op: str, params: dict | None = None) -> str:
        """Run a control op ('stop' 'pause' 'resume' 'set' 'status'); returns a line to say, '' if none."""
        l = self.loop
        if not l or not self.active:
            return ""
        if op == "stop":
            l.stop("you said stop")
        elif op == "pause":
            l.pause()
        elif op == "resume":
            l.resume()
        elif op == "set":
            return l.adjust(params or {})
        elif op == "status":
            return l.status_line()
        return ""

    def handle_phrase(self, text: str) -> tuple[bool, str]:
        """While a goal runs: yes/no for a pending ask, else a live command. Returns (handled, line to say)."""
        l = self.loop
        if not l or not self.active:
            return False, ""
        if l._asking:
            yn = phrases.parse_yes_no(text)
            if yn is not None:
                l.answer(yn)
                return True, ""
        c = phrases.parse_control(text)
        if not c:
            return False, ""
        return True, self.control(*c)
