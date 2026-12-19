"""Lessons: ExpeL-style insights ("when X, Y is needed / avoid Y / Y makes no difference") with votes.

A lesson is a Kind.lesson item whose body is
    {condition, relation: necessary|avoid|no_effect, claim, ups, downs, importance, support:[episode ids],
     voters:[episode ids], user_marked, key, sig, removed}
Importance starts at 2, +1 per UPVOTE, -1 per DOWNVOTE, and the lesson is removed at 0. A reflection may carry at
most 4 ops. A lesson only reaches the prompt (eligible_for_prompt) when >= 2 distinct real, untainted episodes
support it, or the user marked it.

Every write goes through L.propose (so policy, secret, injection and provenance gates all apply); the single
exception is that a REMOVE tombstones the item afterwards with the reversible L.forget. Building the reflection
prompt that yields these ops lives in reflect.py, not here.

    apply_ops([{"op": "ADD", "condition": "...", "relation": "avoid", "claim": "..."},
               {"op": "UPVOTE", "id": "<lesson id>"}], ctx, L)        -> [Verdict, ...]
    propose_from_failure(episode, ctx)                                -> Draft | None
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from .core import Draft, Episode, Item, Kind, Op, Origin, Status, Trust, TurnCtx, Verdict, normalize, trust_for

MAX_OPS = 4
START_IMPORTANCE = 2
MIN_SUPPORT = 2
RELATIONS = ("necessary", "avoid", "no_effect")
OPS = ("ADD", "EDIT", "UPVOTE", "DOWNVOTE", "REMOVE")
_MAX_COND, _MAX_CLAIM, _MAX_LIST = 160, 240, 50
_DEAD = (Status.tombstone, Status.archived, Status.disabled, Status.quarantine)
_PROMPT_OK = (Status.active, Status.probation, Status.candidate)
_FAIL_OUTCOMES = ("fail", "failed", "error", "errored", "stopped", "aborted")


# ---------------------------------------------------------------- small helpers
def _L(L: Any = None):
    if L is not None:
        return L
    from . import core
    got = core.get()
    if got is None:
        raise RuntimeError("learner is not open")
    return got


def _clean(s: Any, limit: int) -> str:
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(s or ""))
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit].strip()


def _relation(r: Any) -> str | None:
    r = re.sub(r"[\s-]+", "_", str(r or "").strip().lower())
    return r if r in RELATIONS else None


def _sig(condition: str, relation: str, claim: str) -> str:
    return hashlib.sha1(f"{normalize(condition)}|{relation}|{normalize(claim)}".encode()).hexdigest()[:16]


def _key(sig: str) -> str:
    return "k" + sig[:10]


def _body_of(lesson: Any) -> dict:
    if isinstance(lesson, Item):
        return dict(lesson.body or {})
    if isinstance(lesson, dict):
        return dict(lesson.get("body", lesson)) if isinstance(lesson.get("body", None), dict) else dict(lesson)
    return {}


def _support(body: dict) -> list:
    return [s for s in dict.fromkeys(body.get("support") or []) if isinstance(s, str)]


def importance(lesson: Any) -> int:
    b = _body_of(lesson)
    if isinstance(b.get("importance"), int):
        return max(0, b["importance"])
    return max(0, START_IMPORTANCE + int(b.get("ups", 0) or 0) - int(b.get("downs", 0) or 0))


def is_user_marked(lesson: Any) -> bool:
    """The body flag decides (set only when a user turn ADDed the lesson). Item.trust alone does not: a user vote on
    a model's lesson raises the item's trust, and that must not turn "it seems" into "you told me"."""
    b = _body_of(lesson)
    if "user_marked" in b:
        return bool(b["user_marked"])
    return isinstance(lesson, Item) and lesson.trust >= Trust.USER_CONFIRMED


def view(lesson: Any) -> dict:
    b = _body_of(lesson)
    return {"id": getattr(lesson, "id", None), "condition": b.get("condition", ""), "relation": b.get("relation", ""),
            "claim": b.get("claim", ""), "ups": int(b.get("ups", 0) or 0), "downs": int(b.get("downs", 0) or 0),
            "importance": importance(lesson), "support": _support(b), "user_marked": is_user_marked(lesson)}


# ---------------------------------------------------------------- render / eligibility
def render(lesson: Any) -> str:
    """Hedged one-line wording: never states a lesson as certain unless the user marked it."""
    v = view(lesson)
    cond = re.sub(r"^(?:when|if)\s+", "", v["condition"].strip().rstrip(".,;:!"), flags=re.I) or "this comes up"
    claim = v["claim"].strip().rstrip(".,;:!")
    n = len(v["support"])
    if v["user_marked"]:
        hedge = "You told me"
    elif n >= 3 and v["ups"] >= v["downs"]:
        hedge = "Usually"
    elif n >= 2:
        hedge = "It seems"
    else:
        hedge = "Possibly"
    verb = {"necessary": "tends to be needed", "avoid": "is best avoided",
            "no_effect": "seems not to matter"}.get(v["relation"], "may matter")
    runs = f" (seen in {n} run{'s' if n != 1 else ''})" if n and not v["user_marked"] else ""
    return f"{hedge}: when {cond}, {claim} {verb}.{runs}"[:600]


def eligible_for_prompt(lesson: Any) -> bool:
    """>= 2 supporting episodes, or marked by the user; never removed, dead or at importance 0."""
    b = _body_of(lesson)
    if b.get("removed") or importance(lesson) <= 0 or _relation(b.get("relation")) is None:
        return False
    if not (b.get("condition") and b.get("claim")):
        return False
    if isinstance(lesson, Item) and lesson.status not in _PROMPT_OK:
        return False
    return is_user_marked(lesson) or len(_support(b)) >= MIN_SUPPORT


def prompt_lines(L: Any = None, ctx: TurnCtx | None = None, limit: int = 5) -> list[str]:
    """Rendered eligible lessons for this app (global + app scope), most important first."""
    L = _L(L)
    app = f"app:{normalize(ctx.app).replace(' ', '-')}" if ctx is not None and ctx.app else ""
    items = [i for i in L.store.find(kind=Kind.lesson, limit=300)
             if i.scope in ("global", app) and eligible_for_prompt(i)]
    items.sort(key=lambda i: (importance(i), i.last_used or i.created), reverse=True)
    return [render(i) for i in items[:limit]]


# ---------------------------------------------------------------- support
def _real_support(L: Any, ids: list) -> list[str]:
    """Only episodes that exist and are untainted count as evidence."""
    out = []
    for e in ids or []:
        if isinstance(e, str) and e and e not in out:
            ep = L.store.get_episode(e)
            if ep is not None and not ep.tainted:
                out.append(e)
    return out


# ---------------------------------------------------------------- writing
def _resolve(L: Any, ref: Any) -> Item | None:
    it = L.store.get(str(ref or ""))
    hops = 0
    while it is not None and it.superseded_by and hops < 5:
        it, hops = L.store.get(it.superseded_by), hops + 1
    return it if it is not None and it.kind == Kind.lesson else None


def _scope_for(ctx: TurnCtx, op: dict) -> str | None:
    s = str(op.get("scope") or "global").strip().lower()
    if s == "global":
        return "global"
    if s == "app" or s == "app:":
        return f"app:{normalize(ctx.app).replace(' ', '-')}" if ctx.app else "global"
    return s if re.fullmatch(r"app:[^\s]{1,60}", s) else None


def _stored_text(body: dict) -> str:
    """render() plus a short reference tag. Core drops a write whose text equals the old text and merges near-identical
    lesson texts, so the tag (sig chunks + vote tally) keeps distinct lessons apart and lets every vote land."""
    sig = str(body.get("sig") or "")
    tag = "-".join(sig[i:i + 4] for i in (0, 4, 8)) + f".{body.get('ups', 0)}u{body.get('downs', 0)}d"
    if body.get("removed"):
        tag += ".gone"
    return f"{render(body)[:560]} [#{tag}]"


def _write(L: Any, ctx: TurnCtx, body: dict, scope: str) -> Verdict:
    body = dict(body)
    body["importance"] = max(0, START_IMPORTANCE + body["ups"] - body["downs"])
    draft = Draft(Kind.lesson, _stored_text(body), f"lesson {body['lkey']}", body, scope, "lessons")
    return L.propose(ctx, draft)


def _guard(it: Item | None, ctx: TurnCtx) -> str | None:
    if it is None:
        return "no such lesson"
    if it.status in _DEAD:
        return f"lesson is {it.status.value}"
    if is_user_marked(it) and trust_for(ctx) < Trust.USER_CONFIRMED:
        return "user-marked lessons change only by the user"
    return None


def _vote(L: Any, ctx: TurnCtx, it: Item, delta: int, op: str) -> Verdict:
    b = _body_of(it)
    ep = ctx.episode_id
    if ep in (b.get("voters") or []):
        return Verdict(Op.NOOP, it.id, "this episode already voted")
    ups, downs = int(b.get("ups", 0) or 0), int(b.get("downs", 0) or 0)
    ups, downs = (ups + 1, downs) if delta > 0 else (ups, downs + 1)
    b.update(ups=ups, downs=downs, voters=((b.get("voters") or []) + [ep])[-_MAX_LIST:])
    if delta > 0:
        b["support"] = (_support(b) + _real_support(L, [ep]))[-_MAX_LIST:]
        b["support"] = list(dict.fromkeys(b["support"]))
    if START_IMPORTANCE + ups - downs <= 0:
        return _remove(L, ctx, it, b, "importance reached 0")
    return _write(L, ctx, b, it.scope)


def _remove(L: Any, ctx: TurnCtx, it: Item, b: dict, why: str) -> Verdict:
    b = dict(b, removed=True, ups=int(b.get("ups", 0) or 0), downs=int(b.get("downs", 0) or 0))
    v = _write(L, ctx, b, it.scope)
    if v.op in (Op.UPDATE, Op.SUPERSEDE, Op.ADD) and v.item_id:
        L.forget(v.item_id)                                   # reversible tombstone (restore / undo)
        return Verdict(Op.UPDATE, v.item_id, "removed: " + why)
    return v


def _add(L: Any, ctx: TurnCtx, op: dict) -> Verdict:
    cond, claim = _clean(op.get("condition"), _MAX_COND), _clean(op.get("claim"), _MAX_CLAIM)
    rel = _relation(op.get("relation"))
    if not cond or not claim:
        return Verdict(Op.REJECT, None, "needs a condition and a claim")
    if rel is None:
        return Verdict(Op.REJECT, None, f"relation must be one of {', '.join(RELATIONS)}")
    scope = _scope_for(ctx, op)
    if scope is None:
        return Verdict(Op.REJECT, None, "bad scope")
    sig = _sig(cond, rel, claim)
    for it in L.store.find(kind=Kind.lesson, scope=scope, status=list(Status), limit=2000):
        if it.body.get("sig") != sig or it.superseded_by:
            continue
        if it.status == Status.tombstone:
            return Verdict(Op.REJECT, it.id, "you asked me to forget this")
        if it.status in _DEAD:
            return Verdict(Op.REJECT, it.id, f"already known and {it.status.value}")
        bad = _guard(it, ctx)
        if bad:
            return Verdict(Op.NOOP, it.id, "already known; " + bad)
        return _vote(L, ctx, it, +1, "UPVOTE")                # same lesson learned again = a vote
    marked = trust_for(ctx) >= Trust.USER_CONFIRMED
    ep = ctx.episode_id
    support = _real_support(L, list(op.get("support") or []) + [ep])
    body = {"condition": cond, "relation": rel, "claim": claim, "ups": 0, "downs": 0, "importance": START_IMPORTANCE,
            "support": support, "voters": [ep] if ep else [], "user_marked": marked, "lkey": _key(sig), "sig": sig,
            "removed": False}
    return _write(L, ctx, body, scope)


def _edit(L: Any, ctx: TurnCtx, it: Item, op: dict) -> Verdict:
    b = _body_of(it)
    cond = _clean(op.get("condition"), _MAX_COND) or b.get("condition", "")
    claim = _clean(op.get("claim"), _MAX_CLAIM) or b.get("claim", "")
    rel = _relation(op.get("relation")) if op.get("relation") else b.get("relation")
    if rel is None:
        return Verdict(Op.REJECT, it.id, f"relation must be one of {', '.join(RELATIONS)}")
    if not (op.get("condition") or op.get("claim") or op.get("relation")):
        return Verdict(Op.REJECT, it.id, "nothing to edit")
    if (cond, rel, claim) == (b.get("condition"), b.get("relation"), b.get("claim")):
        return Verdict(Op.NOOP, it.id, "unchanged")
    sig = _sig(cond, rel, claim)
    # an edit changes the claim, so earlier votes and support no longer vouch for it: restart the tally
    ep = ctx.episode_id
    nb = dict(b, condition=cond, relation=rel, claim=claim, sig=sig, ups=0, downs=0,
              support=_real_support(L, [ep]), voters=[ep] if ep else [], removed=False)
    return _write(L, ctx, nb, it.scope)


def apply_ops(ops: Any, ctx: TurnCtx, L: Any = None) -> list[Verdict]:
    """Apply a reflection's lesson ops; returns one Verdict per op, in order. Never raises."""
    try:
        L = _L(L)
    except Exception:  # noqa: BLE001
        return [Verdict(Op.REJECT, None, "learner is not open")]
    if isinstance(ops, dict):
        ops = [ops]
    if not isinstance(ops, (list, tuple)):
        return [Verdict(Op.REJECT, None, "ops must be a list")]
    out: list[Verdict] = []
    for n, op in enumerate(ops):
        if n >= MAX_OPS:
            out.append(Verdict(Op.REJECT, None, f"over the cap of {MAX_OPS} ops per reflection"))
            continue
        try:
            with L.store.lock:                                # vote = read, change, write: never interleave two
                out.append(_apply_one(L, ctx, op))
        except Exception:  # noqa: BLE001
            L._err("lessons.apply_ops")
            out.append(Verdict(Op.REJECT, None, "internal error"))
    return out


def _apply_one(L: Any, ctx: TurnCtx, op: Any) -> Verdict:
    if not isinstance(op, dict):
        return Verdict(Op.REJECT, None, "op must be an object")
    name = str(op.get("op") or "").strip().upper()
    if name not in OPS:
        return Verdict(Op.REJECT, None, f"unknown op {name or '(none)'}")
    if name == "ADD":
        return _add(L, ctx, op)
    if ctx.tainted:                                           # content from screens/pages never moves a lesson
        return Verdict(Op.REJECT, None, "tainted context cannot change lessons")
    it = _resolve(L, op.get("id"))
    bad = _guard(it, ctx)
    if bad:
        return Verdict(Op.REJECT, it.id if it else None, bad)
    if name == "EDIT":
        return _edit(L, ctx, it, op)
    if name == "UPVOTE":
        return _vote(L, ctx, it, +1, name)
    if name == "DOWNVOTE":
        return _vote(L, ctx, it, -1, name)
    return _remove(L, ctx, it, _body_of(it), "removed by reflection")


# ---------------------------------------------------------------- failure -> candidate lesson
def propose_from_failure(episode: Episode, ctx: TurnCtx | None = None) -> Draft | None:
    """A cheap, model-free candidate: 'when <request> in <app>, <failing action> is best avoided'.
    Returns None for good, tainted or step-less episodes. Pass the Draft to L.propose (or fold it into apply_ops)."""
    if episode is None or episode.tainted or (ctx is not None and ctx.tainted):
        return None
    steps = [s for s in (episode.steps or []) if isinstance(s, dict)]
    bad = next((s for s in steps if s.get("ok") is False), None)
    if bad is None and str(episode.outcome or "").lower() not in _FAIL_OUTCOMES:
        return None
    if bad is None and not steps:
        return None
    step = bad or steps[-1]
    do = _clean(step.get("do") or step.get("call"), 40)
    if not do:
        return None
    args = step.get("args") if isinstance(step.get("args"), dict) else {}
    target = next((_clean(args[k], 40) for k in ("target", "app", "name") if isinstance(args.get(k), str)), "")
    # error text comes from tools and screens: keep a short plain-word summary, never raw sentences that could carry
    # instructions into a future prompt
    err = _clean(re.sub(r"[^A-Za-z0-9 _.:/-]+", " ", str(step.get("error") or step.get("err") or "")), 60)
    cond = _clean(episode.request, _MAX_COND)
    if episode.app:
        cond = _clean(f"{cond} in {episode.app}", _MAX_COND)
    if not cond:
        return None
    claim = f"the '{do}' action" + (f" on {target}" if target else "") + (f" (it failed: {err})" if err else " (it failed)")
    sig = _sig(cond, "avoid", claim)
    body = {"condition": cond, "relation": "avoid", "claim": claim, "ups": 0, "downs": 0,
            "importance": START_IMPORTANCE, "support": [episode.id], "voters": [episode.id], "user_marked": False,
            "lkey": _key(sig), "sig": sig, "removed": False}
    scope = f"app:{normalize(episode.app).replace(' ', '-')}" if episode.app else "global"
    return Draft(Kind.lesson, _stored_text(body), f"lesson {body['lkey']}", body, scope, "lessons-failure")


def learn_from_failure(episode: Episode, L: Any = None) -> Verdict | None:
    """Convenience: build the candidate and run it through apply_ops-style dedupe (a repeat failure = an upvote)."""
    d = propose_from_failure(episode)
    if d is None:
        return None
    L = _L(L)
    ctx = L.ctx_for_episode(episode)
    return apply_ops([{"op": "ADD", "condition": d.body["condition"], "relation": "avoid",
                       "claim": d.body["claim"], "scope": d.scope, "support": [episode.id]}], ctx, L)[0]


class _Service:
    apply_ops = staticmethod(apply_ops)
    render = staticmethod(render)
    eligible_for_prompt = staticmethod(eligible_for_prompt)
    propose_from_failure = staticmethod(propose_from_failure)
    learn_from_failure = staticmethod(learn_from_failure)
    prompt_lines = staticmethod(prompt_lines)
    view = staticmethod(view)
    importance = staticmethod(importance)


def register(L: Any) -> None:
    L.register_service("lessons", _Service())
