"""Helpers for module tests: a temp learner, fake task transcripts, a scripted brain. No network, deterministic clock.

    with temp_learner() as L:          # L.host is a FakeHost, L.clock a FakeClock
        L.propose(user_ctx(L, "remember that I like tea"), Draft(...))
"""
from __future__ import annotations

import contextlib
import shutil
import tempfile
from typing import Iterator

from .core import (Draft, Episode, FakeClock, FakeHost, Kind, Learner, Origin, TurnCtx, make_test_learner,
                   make_turn_ctx)


@contextlib.contextmanager
def temp_learner(*, register=None, load_modules: bool = False, **host_kw) -> Iterator[Learner]:
    """A learner on a throwaway dir. `register` = a module (or its register fn) to wire in alone."""
    d = tempfile.mkdtemp(prefix="nimbus-learn-")
    L = make_test_learner(d, load_modules=load_modules, **host_kw)
    try:
        if register is not None:
            (getattr(register, "register", register))(L)
        yield L
    finally:
        L.close()
        shutil.rmtree(d, ignore_errors=True)


def user_ctx(L: Learner, text: str, origin: Origin | str = Origin.user_voice, app: str = "", **kw) -> TurnCtx:
    return make_turn_ctx(text, origin, app=app, now=L.clock(), **kw)


def tainted_ctx(L: Learner, text: str = "", reason: str = "screen", app: str = "") -> TurnCtx:
    c = user_ctx(L, text, Origin.model, app=app)
    c.taint(reason)
    return c


def model_ctx(L: Learner, text: str = "", app: str = "") -> TurnCtx:
    return user_ctx(L, text, Origin.model, app=app)


def skill_draft(trigger: str, steps: list | None = None, text: str = "", scope: str = "global", **body) -> Draft:
    steps = steps if steps is not None else [{"do": "open", "args": {"target": "firefox"}}]
    return Draft(Kind.skill, text or f"when I say {trigger}", trigger, {"steps": steps, **body}, scope, "test")


def fake_episode(L: Learner, request: str = "open firefox", app: str = "", steps: list | None = None,
                 outcome: str = "ok", tainted: bool = False, **kw) -> Episode:
    from .core import new_id
    ep = Episode(new_id(L.clock()), request, app, L.clock(), steps if steps is not None else
                 [{"do": "open", "args": {"target": "firefox"}, "ok": True}], outcome, tainted, **kw)
    L.store.add_episode(ep)
    L.clock.advance(1) if hasattr(L.clock, "advance") else None
    return ep


class FakeBrain:
    """Scripted model replies; use as FakeHost(brain_replies=...) or FakeBrain([...]).install(L.host)."""

    def __init__(self, replies: list[str]) -> None:
        self.replies, self.calls = list(replies), []

    def __call__(self, prompt: str, *, system: str = "", max_tokens: int = 800) -> str:
        self.calls.append(prompt)
        if not self.replies:
            raise RuntimeError("fake brain exhausted")
        return self.replies.pop(0)

    def install(self, host: FakeHost) -> "FakeBrain":
        host.brain = self  # type: ignore[assignment]
        return self
