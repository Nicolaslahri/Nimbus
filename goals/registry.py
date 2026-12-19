"""Deciders by goal kind. A decider is any object with decide(obs, spec, memory) -> Decision."""
from __future__ import annotations

from typing import Callable

_FACTORIES: dict[str, Callable[..., object]] = {}


def register(kind: str, factory: Callable[..., object]) -> None:
    _FACTORIES[kind] = factory


def make(kind: str, **env):
    """Build the decider for a goal kind; unknown kinds fall back to the generic one."""
    if not _FACTORIES:
        from .deciders import chess, generic  # noqa: F401  (they register themselves)
        from . import templates  # noqa: F401  (generic goals with a hint get their template)
    return _FACTORIES.get(kind, _FACTORIES["generic"])(**env)
