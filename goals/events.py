"""Plain data types shared by the goal loop, deciders and observers."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

POLICIES = ("auto", "draft_only", "confirm_each")


@dataclass
class Obs:
    """What the observer saw. digest changes only when something that matters changed."""
    digest: str
    data: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


@dataclass
class Decision:
    kind: str                      # act | wait | ask | done
    summary: str = ""              # one line for the status pill
    actions: list[dict] = field(default_factory=list)
    needs_yes: bool = False        # ask the user before acting
    cost: float = 0.0              # USD spent deciding (0 for local and engine deciders)
    expected_digest: str = ""      # what we expect to see after acting (tells our change from theirs)
    refused: bool = False          # a rule stopped it (fair play): end the goal, say why
    reason: str = ""               # spoken explanation when refused


@dataclass
class GoalSpec:
    kind: str                      # chess | generic | ...
    text: str = ""                 # the user's words
    policy: str = "auto"           # auto | draft_only | confirm_each
    observer: str = "poll"         # dom | shot | poll
    params: dict[str, Any] = field(default_factory=dict)   # style, pace, elo, human, settle_ms, ...


def pill_text(kind: str, cycle: int, summary: str, cost: float = 0.0, max_cost: float = 0.0) -> str:
    """One line per cycle: counter on the left, cost on the right when a paid model is in use."""
    left = f"{kind.capitalize()} #{cycle}: {summary}" if cycle else f"{kind.capitalize()}: {summary}"
    return f"{left}  ${cost:.2f}/{max_cost:.2f}" if max_cost and cost else left
