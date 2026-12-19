"""Generic smart decider: one fresh single-turn prompt per cycle from {goal, observation, change, last cycles}.
The conversation is never kept, so context cannot grow. `ask(prompt[, images=[b64,...]]) -> (reply, usage|None)`.

What makes it cheap and safe (the loop already calls us only when the observer's digest changed):
- second change gate: volatile fields (clocks, timestamps, counters) are stripped; if what is left equals what the
  model last saw, no call is made;
- the model sees a compact diff of the visible text (added / removed lines) next to the trimmed observation;
- action budget per cycle: only known action kinds, at most `max_actions` (default 3), text length capped;
- memory of the last N cycles (summary, kind, action names, outcome) kept here and fed back each turn;
- cost cap: no call when it would cross `max_cost`; a repeat-stuck guard stops identical act loops;
- model errors and unclear answers back off, then ask the user instead of burning calls.

Obs.data keys understood (all optional): url, title, text (visible text or DOM summary), elements (list of
{sel, text, ...}), mutation ({added, removed, changed} counts or lists), shot_changed (bool), image (base64 PNG/JPEG),
anything else is passed through trimmed."""
from __future__ import annotations

import inspect
import json
import re
import time
from collections import deque
from typing import Callable

from ..events import Decision, GoalSpec, Obs
from .. import fairplay, registry

PROMPT = """You are driving a computer for a user who gave a standing goal. Each turn you get the goal, what is on \
screen now (JSON, with what changed since last turn) and your last cycles. Choose the next step. Reply with ONE JSON \
object only:
{"kind": "act|wait|done|ask", "summary": "<=8 words for a status line", "actions": [...], "needs_yes": false}
kind wait: nothing to do yet (the usual answer when nothing relevant changed). done: the goal is finished. \
ask: you need the user's answer first (put the question in summary). At most %d actions per turn.
Actions use the usual vocabulary (click, web_click_selector, type, key, scroll, wait). Never send, post or delete \
anything without needs_yes true. Do not repeat an action that had no effect: change approach or choose ask. \
Policy for this goal: %s."""

ACTION_KINDS = {"click", "double_click", "right_click", "web_click_selector", "web_click", "web_click_at", "type",
                "web_type", "key", "scroll", "web_scroll", "wait", "drag", "move", "hover", "open_url", "web_navigate"}
VOLATILE = re.compile(r"^(ts|time|timestamp|clock|now|elapsed|fps|frame|tick|seq|counter|rand|nonce)$", re.I)
CLOCK_TEXT = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\s?(?:[ap]m)?\b", re.I)


def _strip_volatile(v, depth: int = 0):
    """Drop clock-like keys; recurse so nested DOM summaries are cleaned too."""
    if depth > 6:
        return v
    if isinstance(v, dict):
        return {k: _strip_volatile(x, depth + 1) for k, x in v.items() if not VOLATILE.match(str(k))}
    if isinstance(v, list):
        return [_strip_volatile(x, depth + 1) for x in v]
    return v


def _lines(text) -> list[str]:
    return [CLOCK_TEXT.sub("", l).strip() for l in str(text or "").splitlines() if l.strip()]


def text_diff(old, new, cap: int = 12) -> dict:
    """Added / removed visible lines between two texts (order-free, capped); {} when equal."""
    a, b = _lines(old), _lines(new)
    sa, sb = set(a), set(b)
    added = [l for l in b if l not in sa][:cap]
    removed = [l for l in a if l not in sb][:cap]
    return {"added": added, "removed": removed} if added or removed else {}


def compact(data: dict, max_text: int = 4000, max_elements: int = 40, elem_text: int = 80) -> dict:
    """Trim an observation for the prompt: no image bytes, bounded text and element list."""
    d = _strip_volatile({k: v for k, v in (data or {}).items() if k != "image"})
    if isinstance(d.get("text"), str) and len(d["text"]) > max_text:
        d["text"] = d["text"][:max_text] + " ...[trimmed]"
    els = d.get("elements")
    if isinstance(els, list):
        d["elements"] = [({k: (str(x)[:elem_text] if k == "text" else x) for k, x in e.items()} if isinstance(e, dict) else str(e)[:elem_text])
                         for e in els[:max_elements]]
        if len(els) > max_elements:
            d["elements_more"] = len(els) - max_elements
    return d


def sanitize_actions(raw, limit: int, max_text: int = 500) -> tuple[list[dict], int]:
    """Keep dict actions of a known kind, cap count and typed text. Returns (kept, dropped_count)."""
    out, dropped = [], 0
    for a in raw if isinstance(raw, list) else []:
        if not isinstance(a, dict) or str(a.get("do", "")) not in ACTION_KINDS:
            dropped += 1
            continue
        if len(out) >= limit:
            dropped += 1
            continue
        a = dict(a)
        for k in ("text", "keys", "key"):
            if isinstance(a.get(k), str) and len(a[k]) > max_text:
                a[k] = a[k][:max_text]
        out.append(a)
    return out, dropped


def parse_reply(reply) -> dict | None:
    """Accept a dict, or a string holding (or wrapping) one JSON object; None when unusable."""
    if isinstance(reply, dict):
        return reply
    if isinstance(reply, str):
        m = re.search(r"\{.*\}", reply, re.S)
        if m:
            try:
                d = json.loads(m.group(0))
                return d if isinstance(d, dict) else None
            except ValueError:
                return None
    return None


class GenericDecider:
    def __init__(self, ask: Callable | None = None, meter=None, max_actions: int = 3, memory_n: int = 6,
                 max_cost: float = 0.0, min_gap_s: float = 0.0, max_fail: int = 3, max_repeat: int = 3,
                 clock: Callable[[], float] = time.time, **_) -> None:
        self.ask, self.meter = ask, meter
        self.max_actions, self.memory_n, self.max_cost = max_actions, memory_n, max_cost
        self.min_gap_s, self.max_fail, self.max_repeat, self.clock = min_gap_s, max_fail, max_repeat, clock
        self.cycles: deque = deque(maxlen=memory_n)   # {n, kind, summary, acts, changed}
        self.calls = 0
        self.spent = 0.0
        self._seen_key = ""       # compact observation the model last saw
        self._seen_text = ""
        self._fails = 0
        self._last_call = 0.0
        self._accepts_images: bool | None = None

    # ---- helpers
    def _takes_images(self) -> bool:
        if self._accepts_images is None:
            try:
                ps = inspect.signature(self.ask).parameters
                self._accepts_images = "images" in ps or any(p.kind == p.VAR_KEYWORD for p in ps.values())
            except (TypeError, ValueError):
                self._accepts_images = False
        return self._accepts_images

    def _cap(self, spec: GoalSpec) -> float:
        return float(spec.params.get("max_cost", self.max_cost) or 0.0)

    def _avg_call_cost(self) -> float:
        return self.spent / self.calls if self.calls else 0.0

    def _stuck(self, acts: list[dict], changed: str) -> bool:
        """Same actions N times in a row while no visible text or screen change followed: stop clicking at nothing."""
        key = json.dumps(acts, sort_keys=True, default=str)
        recent = [c for c in self.cycles if c["kind"] == "act"][-(self.max_repeat - 1):]
        return (not changed and len(recent) >= self.max_repeat - 1
                and all(c["acts_key"] == key and not c["changed"] for c in recent))

    def _remember(self, kind: str, summary: str, acts: list[dict], changed: str) -> None:
        self.cycles.append({"n": self.calls, "kind": kind, "summary": summary,
                            "acts": [a.get("do") for a in acts], "changed": changed,
                            "acts_key": json.dumps(acts, sort_keys=True, default=str)})

    def _memory_view(self, loop_memory) -> list[dict]:
        mine = [{k: v for k, v in c.items() if k != "acts_key"} for c in self.cycles]
        if mine:
            return mine
        return [dict(m) if isinstance(m, dict) else {"summary": str(m)} for m in list(loop_memory)[-self.memory_n:]]

    # ---- decide
    def decide(self, obs: Obs, spec: GoalSpec, memory) -> Decision:
        if self.ask is None:
            return Decision("done", "No model available for this goal")
        data = obs.data or {}
        why = fairplay.generic_guard(str(data.get("url", "")))
        if why:      # the model must not play a chess game around the chess goal's fair-play gate
            return Decision("done", "Refused: chess game", refused=True, reason=why)
        view = compact(data)
        quiet = {k: v for k, v in view.items() if k not in ("shot_changed", "mutation")}
        if isinstance(quiet.get("text"), str):
            quiet["text"] = "\n".join(_lines(quiet["text"]))      # a clock ticking inside the page text is not a change
        key = json.dumps(quiet, sort_keys=True, default=str)
        image_changed = bool(data.get("shot_changed"))
        # second gate: the digest moved but nothing the model cares about did (clock tick, hover, animation frame)
        if self.calls and key == self._seen_key and not image_changed:
            return Decision("wait", "Nothing relevant changed")
        cap = self._cap(spec)
        if cap and self.meter is not None and self.meter.total + self._avg_call_cost() >= cap:
            return Decision("done", "Cost limit reached", reason="cost limit")
        gap = self.min_gap_s * float(spec.params.get("pace_scale", 1.0))
        if gap and self._last_call and self.clock() - self._last_call < gap:
            return Decision("wait", "Pausing between turns")   # loop retries on the next change; no call spent
        diff = text_diff(self._seen_text, data.get("text", "")) if self.calls else {}
        payload = {"goal": spec.text, "style": {k: v for k, v in spec.params.items() if k in ("style", "hint")},
                   "observation": view, "changed_since_last": diff or ("screen changed" if image_changed else "first look" if not self.calls else "details changed"),
                   "last_cycles": self._memory_view(memory)}
        prompt = PROMPT % (self.max_actions, spec.policy) + "\n\n" + json.dumps(payload, default=str)[:12000]
        images = [data["image"]] if isinstance(data.get("image"), str) and data["image"] and self._takes_images() else None
        self._last_call = self.clock()
        try:
            reply, usage = self.ask(prompt, images=images) if images else self.ask(prompt)
        except Exception as e:   # model down, timeout, network
            self._fails += 1
            if self._fails >= self.max_fail:
                return Decision("done", "Model keeps failing", reason=f"model unavailable ({type(e).__name__})")
            return Decision("wait", "Model error, retrying")
        self.calls += 1
        cost = self.meter.add(usage) if self.meter else 0.0
        self.spent += cost
        self._seen_key, self._seen_text = key, str(data.get("text", ""))
        reply = parse_reply(reply)
        kind = reply.get("kind") if reply else None
        if kind not in ("act", "wait", "done", "ask"):
            self._fails += 1
            if self._fails >= self.max_fail:
                self._fails = 0
                return Decision("ask", "I can't tell what to do next. Help?", needs_yes=True, cost=cost)
            return Decision("wait", "Unclear answer, retrying", cost=cost)
        self._fails = 0
        summary = str(reply.get("summary", ""))[:80]
        acts, dropped = sanitize_actions(reply.get("actions"), self.max_actions) if kind == "act" else ([], 0)
        if kind == "act" and not acts:
            self._remember("wait", summary or "no valid action", [], "")
            return Decision("wait", summary or "No valid action", cost=cost)
        changed = "text" if diff else "screen" if image_changed else "first" if self.calls == 1 else ""
        if kind == "act" and self._stuck(acts, changed):
            self._remember("stuck", summary, acts, changed)
            return Decision("ask", "Same step keeps failing. What now?", needs_yes=True, cost=cost)
        if dropped:
            summary = (summary + f" (+{dropped} skipped)")[:80]
        self._remember(kind, summary, acts, changed)
        return Decision(kind, summary, acts, bool(reply.get("needs_yes")) or kind == "ask", cost)


registry.register("generic", lambda **env: GenericDecider(**env))
