"""Provenance: trust and taint decisions, made in code from the TurnCtx, never by the model.

    trust_for(ctx)                   -> Trust (delegates to core)
    cap_trust(trust, ctx)            -> Trust never above what the context's origin and taint allow
    mark_tainted(ctx, reason, L=None)-> taint a turn (reason should be one of TAINT_SOURCES)
    grounding_ratio / grounding_check(draft, utterance) -> >= 60% of the draft's content tokens are in the utterance
    decide(ctx, draft, trust=None, grounded=None, confirmed=False) -> Decision (target status, trust)

Decision table (untainted unless noted; a tainted turn or an EXTERNAL source is always quarantine):
    USER_VOICE, explicit teach  -> active          (inferred from a user turn -> candidate)
    USER_DEMO                   -> candidate       (active once the user confirms the card: confirmed=True)
    USER_CONFIRMED              -> probation
    MODEL_OBS                   -> candidate       (promotion to probation happens after a verifier pass, elsewhere)
    EXTERNAL / tainted          -> quarantine
A draft that is not grounded in what the user said steps down one level (active -> probation -> candidate).
A skill whose steps include a never_replay action never starts above probation.

decide() returns a Decision: a str subclass whose value is the target Status (so core's Status(result) works) that
also unpacks as the pair `status, trust = decide(ctx, draft)`.

Core wants the 4-argument form decide(ctx, draft, trust, grounded); both are accepted.
"""
from __future__ import annotations

import re
import sys
import threading

from .core import (Draft, Kind, Origin, Risk, Status, TurnCtx, Trust, content_tokens, trust_for as _core_trust_for)

TAINT_SOURCES = ["screen", "web", "clipboard", "file", "run"]
GROUNDING_MIN_PCT = 60
# draft.source values meaning "the learner worked this out", as opposed to the user stating it
INFERRED_SOURCES = {"induced", "inferred", "reflect", "reflection", "induce", "auto", "model", "lesson", "repair"}

_LADDER = [Status.candidate, Status.probation, Status.active]


class Decision(str):
    """The target Status as a str (what core consumes) that also unpacks as (status, trust)."""
    status: Status
    trust: Trust

    def __new__(cls, status: Status, trust: Trust):
        o = super().__new__(cls, Status(status).value)
        o.status, o.trust = Status(status), Trust(trust)
        return o

    def __iter__(self):
        return iter((self.status, self.trust))

    def __len__(self):
        return 2

    def __getitem__(self, i):
        return (self.status, self.trust)[i]

    def __eq__(self, other):
        if isinstance(other, tuple):
            return (self.status, self.trust) == other
        return str.__eq__(self, other)

    def __hash__(self):
        return str.__hash__(self)


def trust_for(ctx: TurnCtx) -> Trust:
    return _core_trust_for(ctx)


def cap_trust(trust: Trust, ctx: TurnCtx) -> Trust:
    """Whatever trust anything claims, it can't exceed what the context's origin and taint earn."""
    try:
        want = Trust(int(trust))
    except (TypeError, ValueError):
        return Trust.EXTERNAL
    ceiling = trust_for(ctx)
    if ctx.origin == Origin.model:
        ceiling = min(ceiling, Trust.MODEL_OBS)
    return Trust(min(want, ceiling))


def mark_tainted(ctx: TurnCtx, reason: str, L=None) -> None:
    """Taint a turn. Goes through the learner when given (so on_taint fires), else straight on the context.
    Unknown reasons still taint (fail closed); the on_taint hook notes them."""
    reason = (reason or "unknown").strip().lower() or "unknown"
    if L is not None:
        L.taint(ctx, reason)
    else:
        ctx.taint(reason)


def _tokens(draft: Draft) -> set[str]:
    return content_tokens(f"{draft.text} {' '.join(draft.triggers())}")


def grounding_ratio(draft: Draft, utterance: str) -> float:
    want = _tokens(draft)
    if not want:
        return 1.0
    return len(want & content_tokens(utterance)) / len(want)


def grounding_check(draft: Draft, utterance: str) -> bool:
    """True when at least 60% of the draft's content tokens appear in the user's utterance (integer maths)."""
    want = _tokens(draft)
    if not want:
        return True
    hit = len(want & content_tokens(utterance))
    return hit * 100 >= GROUNDING_MIN_PCT * len(want)


def _inferred(source) -> bool:
    """True when draft.source names an inference path ('induced', 'reflect:2', 'auto-induce'), not the user's words."""
    words = set(re.split(r"[^a-z]+", str(source or "").lower())) - {""}
    return bool(words & INFERRED_SOURCES)


def _down(status: Status) -> Status:
    if status in _LADDER:
        return _LADDER[max(0, _LADDER.index(status) - 1)]
    return status


def _cap(status: Status, ceiling: Status) -> Status:
    if status in _LADDER and _LADDER.index(status) > _LADDER.index(ceiling):
        return ceiling
    return status


def _decide(ctx: TurnCtx, draft: Draft, trust, grounded, confirmed: bool, risk: Risk) -> Decision:
    t = trust_for(ctx) if trust is None else cap_trust(trust, ctx)
    if ctx.tainted or ctx.origin == Origin.system or t <= Trust.EXTERNAL:
        return Decision(Status.quarantine, Trust.EXTERNAL)
    if t == Trust.MODEL_OBS:
        return Decision(Status.candidate, t)                   # grounding can't lower it further
    if grounded is None:
        grounded = grounding_check(draft, draft.evidence_text or ctx.text)
    explicit = not _inferred(draft.source)
    if t == Trust.USER_VOICE:
        st = Status.active if explicit else Status.candidate
    elif t == Trust.USER_DEMO:
        st = Status.active if confirmed else Status.candidate
        grounded = grounded or confirmed                       # the user watched and approved the card itself
    else:                                                       # USER_CONFIRMED
        st = Status.probation
    if not grounded:
        st = _down(st)
    if Kind(draft.kind) == Kind.skill and risk == Risk.never_replay:
        st = _cap(st, Status.probation)
    return Decision(st, t)


def _draft_risk(draft: Draft, risk_of=None) -> Risk:
    body = draft.body if isinstance(draft.body, dict) else {}
    try:
        r = Risk(body.get("risk", "safe"))
    except ValueError:
        r = Risk.never_replay                                  # unreadable risk -> assume the worst
    if risk_of:
        for s in body.get("steps") or []:
            if isinstance(s, dict) and "do" in s:
                try:
                    got = risk_of(s)
                    if got == Risk.never_replay:
                        r = Risk.never_replay
                except Exception:  # noqa: BLE001
                    pass
    return r


def decide(ctx: TurnCtx, draft: Draft, trust=None, grounded=None, confirmed: bool = False) -> Decision:
    return _decide(ctx, draft, trust, grounded, confirmed, _draft_risk(draft))


class _Service:
    """Bound to one learner so decide() can ask the risk service about steps."""

    def __init__(self, L) -> None:
        self.L = L

    trust_for = staticmethod(trust_for)
    cap_trust = staticmethod(cap_trust)
    grounding_check = staticmethod(grounding_check)
    grounding_ratio = staticmethod(grounding_ratio)
    mark_tainted = staticmethod(mark_tainted)
    TAINT_SOURCES = TAINT_SOURCES

    def decide(self, ctx, draft, trust=None, grounded=None, confirmed=False):
        risk_of = getattr(self.L, "_risk_of", None)
        return _decide(ctx, draft, trust, grounded, confirmed, _draft_risk(draft, risk_of))


_KV_LOCK = threading.Lock()


def on_taint(L, ctx=None, reason: str = "", **_kw) -> None:
    """Record sources the integrator hasn't listed, so they show up in stats (the turn stays tainted regardless)."""
    base = (reason or "").split(":", 1)[0]
    base = base[:40]
    if base and base not in TAINT_SOURCES:
        with _KV_LOCK:                                         # read-modify-write: two threads must not drop one
            seen = L.store.kv_get("provenance.unknown_taint", []) or []
            if base not in seen:
                L.store.kv_set("provenance.unknown_taint", (list(seen) + [base])[-20:])


def register(L) -> None:
    L.register_service("provenance", _Service(L))
    L.on("on_taint", on_taint, 10)
