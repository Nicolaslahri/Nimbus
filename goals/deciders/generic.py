"""Generic smart decider: one fresh single-turn prompt per cycle from {goal, observation, last decisions}.
The conversation is never kept, so context cannot grow. `ask(prompt) -> (reply_dict, usage_dict_or_None)`."""
from __future__ import annotations

import json
from typing import Callable

from ..events import Decision, GoalSpec, Obs
from .. import registry

PROMPT = """You are driving a computer for a user who gave a standing goal. Each turn you get the goal, what is on \
screen now (JSON) and your last decisions. Choose ONE next step. Reply with ONE JSON object only:
{"kind": "act|wait|done|ask", "summary": "<=8 words for a status line", "actions": [...], "needs_yes": false}
kind wait: nothing to do yet. done: the goal is finished. ask: you need the user's answer first (put the question in summary).
Actions use the usual vocabulary (click, web_click_selector, type, key, scroll). Never send, post or delete anything \
without needs_yes true. Policy for this goal: %s."""


class GenericDecider:
    def __init__(self, ask: Callable[[str], tuple[dict, dict | None]] | None = None, meter=None, **_) -> None:
        self.ask, self.meter = ask, meter

    def decide(self, obs: Obs, spec: GoalSpec, memory) -> Decision:
        if self.ask is None:
            return Decision("done", "No model available for this goal")
        prompt = PROMPT % spec.policy + "\n\n" + json.dumps(
            {"goal": spec.text, "style": {k: v for k, v in spec.params.items() if k in ("style", "hint")},
             "observation": obs.data, "last_decisions": list(memory)[-5:]}, default=str)[:12000]
        reply, usage = self.ask(prompt)
        cost = self.meter.add(usage) if self.meter else 0.0
        kind = reply.get("kind") if isinstance(reply, dict) else None
        if kind not in ("act", "wait", "done", "ask"):
            return Decision("wait", "Unclear answer, retrying", cost=cost)
        acts = [a for a in reply.get("actions", []) if isinstance(a, dict)] if kind == "act" else []
        return Decision(kind, str(reply.get("summary", ""))[:80], acts, bool(reply.get("needs_yes")) or kind == "ask", cost)


registry.register("generic", lambda **env: GenericDecider(**env))
