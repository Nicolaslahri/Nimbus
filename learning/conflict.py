"""Conflict: the dedupe / supersede resolver for new drafts (step 8 of Learner.propose).

    resolve(draft, neighbours, trust=..., judge=None) -> Verdict      (also: resolve(ctx, draft, neighbours), core's form)

Verdict ops: ADD (new), NOOP (already known), UPDATE (refinement of one item), SUPERSEDE (replaces one item, which
core archives with valid_to + superseded_by so history is kept), QUARANTINE (held for the user, never applied).

How a draft is compared with each live neighbour of the same kind and scope:
  duplicate      identical normalised text, or same trigger + same action                      -> NOOP
  refinement     same trigger, same action steps, different parameters                         -> UPDATE
  contradiction  same trigger but a different action, or the same attribute key with a
                 different value ("my editor is vim" / "my editor is code", Celsius / Fahrenheit,
                 "I like tea" / "I do not like tea")                                           -> SUPERSEDE
  near duplicate word overlap >= 0.7 and no contradiction                                      -> UPDATE (newer wins)

Trust decides who wins: a higher or equal trust draft (it is the newer one) supersedes; a LOWER trust draft that
contradicts or refines a more trusted item is QUARANTINEd and never supersedes. Pinned items yield only to
USER_VOICE. When several neighbours conflict, any blocking one wins: nothing is superseded unless all may be.

Grey zone: word overlap in [0.4, 0.7) with no structural conflict may ask an optional `judge(draft, item)` callable.
The judge can only answer NOOP or QUARANTINE (anything else, an error, or no judge means ADD). It is never asked
about items of trust >= USER_DEMO (T3), and never about drafts of that trust, so an LLM can neither delete nor veto
what the user demonstrated or said. It is asked at most once per draft and never deletes anything either way.

Text is normalised with trigger_match.normalise when that module exists, otherwise core.normalize. The word-overlap
measure comes from memory.py (_words) through a guarded adapter, with a local fallback.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .core import Draft, Item, Kind, Op, Status, Trust, Verdict, normalize as _core_normalize, trust_for

LIVE = (Status.active, Status.probation, Status.candidate, Status.suspect)
TRIGGER_KINDS = (Kind.skill, Kind.rule, Kind.concept)   # kinds where one trigger means one behaviour
GREY_LOW, GREY_HIGH = 0.4, 0.7
NEAR_DUP = 0.7
NEGATIONS = {"not", "no", "never", "dont", "don't", "doesnt", "doesn't", "without", "stop", "isnt", "isn't", "cant",
             "can't", "wont", "won't", "avoid"}
# values that exclude each other ("temperature in celsius" vs "temperature in fahrenheit")
EXCLUSIVE_GROUPS = (
    frozenset({"celsius", "fahrenheit", "kelvin"}),
    frozenset({"metric", "imperial"}),
    frozenset({"dark", "light"}),
    frozenset({"kilometers", "kilometres", "km", "miles"}),
    frozenset({"formal", "casual"}),
)


# ---------------------------------------------------------------- guarded adapters
def _normalise(text: str) -> str:
    try:
        from . import trigger_match as tm
        fn = getattr(tm, "normalise", None) or getattr(tm, "normalize", None)
        if callable(fn):
            return str(fn(text))
    except Exception:  # noqa: BLE001  (module missing or half-written: use the core normaliser)
        pass
    return _core_normalize(text)


def _local_words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 2}


_MEM_WORDS: Any = False          # False = not looked up yet, None = unavailable, else memory._words


def _memory_words():
    """Look memory._words up once: a failed import must not be retried (and re-scanned) on every comparison."""
    global _MEM_WORDS
    if _MEM_WORDS is False:
        try:
            import memory
            fn = getattr(memory, "_words", None)
            _MEM_WORDS = fn if callable(fn) else None
        except Exception:  # noqa: BLE001
            _MEM_WORDS = None
    return _MEM_WORDS


def words(s: str) -> set[str]:
    """memory.py's word helper when importable (one definition of "a word" across Nimbus), else a local copy."""
    fn = _memory_words()
    if fn is not None:
        try:
            got = fn(s)
            if isinstance(got, (set, frozenset)):
                return set(got)
        except Exception:  # noqa: BLE001
            pass
    return _local_words(s)


def overlap(a: str, b: str) -> float:
    """memory.py's measure: shared words over the smaller side."""
    wa, wb = words(_normalise(a)), words(_normalise(b))
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / min(len(wa), len(wb))


# ---------------------------------------------------------------- comparison helpers
def _canon_trigger(t: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", _normalise(t))


def trigger_set(trigger: Any) -> set[str]:
    if isinstance(trigger, str):
        parts = trigger.split("\n")
    else:
        parts = list(trigger or [])
    return {c for c in (_canon_trigger(p) for p in parts if p and str(p).strip()) if c}


def _args_key(args: Any) -> str:
    return json.dumps(args or {}, sort_keys=True, default=str, ensure_ascii=False).lower()


def action_of(body: dict | None, kind: Kind | None = None) -> tuple[tuple, tuple] | None:
    """(skeleton, args) of what a behaviour does, or None when the body has no action. Skeleton = the verbs only."""
    body = body or {}
    steps = body.get("steps")
    if isinstance(steps, list) and steps:
        skel, args = [], []
        for s in steps:
            if not isinstance(s, dict):
                s = {"do": str(s)}
            skel.append(str(s.get("do") or s.get("call") or "?").lower())
            args.append(_args_key(s.get("args")))
        return tuple(skel), tuple(args)
    for k in ("action", "do", "say", "response", "meaning"):
        if body.get(k):
            v = body[k]
            if isinstance(v, dict):
                return (str(v.get("do", k)).lower(),), (_args_key(v.get("args", v)),)
            return (k, _normalise(str(v))), ()
    return None


_ATTR_RES = (
    re.compile(r"^(?:remember that |note that )?(?:my|the|our)\s+([a-z0-9' -]{2,40}?)\s+(?:is|are|=|:)\s+(.+)$"),
    re.compile(r"^(?:remember that )?(?:please )?call me\s+(.+)$"),
)


def attribute_of(text: str, body: dict | None = None) -> tuple[str, str] | None:
    """(key, value) when the item states one value for one attribute, else None."""
    body = body or {}
    for kk in ("attr", "attribute", "key"):
        if body.get(kk) and "value" in body:
            return _normalise(str(body[kk])), _normalise(str(body["value"]))
    t = _normalise(text).rstrip(". ")
    m = _ATTR_RES[0].match(t)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    m = _ATTR_RES[1].match(t)
    if m:
        return "name", m.group(1).strip()
    return None


def _exclusive_pick(text: str) -> tuple[frozenset, set, set] | None:
    """(group, members present, remaining context words) for the first exclusive group the text mentions."""
    ws = words(_normalise(text))
    for g in EXCLUSIVE_GROUPS:
        hit = ws & g
        if hit:
            return g, hit, ws - g
    return None


def _negated(text: str) -> bool:
    toks = set(re.findall(r"[a-z']+", _normalise(text)))
    return bool(toks & NEGATIONS) or any(t.endswith("n't") for t in toks)


def values_conflict(a_text: str, b_text: str, a_body: dict | None = None, b_body: dict | None = None) -> str | None:
    """A reason when the two statements cannot both be true, else None."""
    ka, kb = attribute_of(a_text, a_body), attribute_of(b_text, b_body)
    if ka and kb and ka[0] == kb[0] and ka[1] != kb[1]:
        va, vb = words(ka[1]), words(kb[1])
        if va and vb and (va <= vb or vb <= va):         # "neovim" vs "neovim these days" is a refinement
            return None
        return f"same attribute '{ka[0]}', different value"
    pa, pb = _exclusive_pick(a_text), _exclusive_pick(b_text)
    if pa and pb and pa[0] == pb[0] and not (pa[1] & pb[1]):
        ctx_a, ctx_b = pa[2], pb[2]
        if ctx_a and ctx_b and len(ctx_a & ctx_b) / min(len(ctx_a), len(ctx_b)) >= 0.5:
            return "mutually exclusive values (" + "/".join(sorted(pa[1] | pb[1])) + ")"
    if overlap(a_text, b_text) >= NEAR_DUP and _negated(a_text) != _negated(b_text):
        return "one statement negates the other"
    return None


# ---------------------------------------------------------------- the resolver
def _trust_of(draft: Draft, trust: Any) -> Trust:
    if trust is not None:
        return Trust(int(trust))
    t = (draft.body or {}).get("trust") if isinstance(draft.body, dict) else None
    try:
        return Trust(int(t)) if t is not None else Trust.MODEL_OBS   # unknown provenance = least trusted non-external
    except (ValueError, TypeError):
        return Trust.MODEL_OBS


def _eligible(draft: Draft, nb: list[Item]) -> list[Item]:
    scope = draft.scope or "global"
    kind = Kind(draft.kind)
    return [i for i in nb or [] if isinstance(i, Item) and Kind(i.kind) == kind and (i.scope or "global") == scope
            and Status(i.status) in LIVE and i.valid_to is None and not i.superseded_by and i.deleted_at is None]


def _blocked(old: Item, t: Trust) -> bool:
    return t < Trust(old.trust) or (old.pinned and t < Trust.USER_VOICE)


def _ask_judge(judge: Callable | None, draft: Draft, item: Item) -> Verdict | None:
    if judge is None:
        return None
    try:
        got = judge(draft, item)
    except Exception:  # noqa: BLE001  (a broken judge never blocks learning)
        return None
    if isinstance(got, Verdict):
        got = got.op
    s = str(getattr(got, "value", got) or "").strip().upper()
    if s == "NOOP":
        return Verdict(Op.NOOP, item.id, "judge: already covered")
    if s == "QUARANTINE":
        return Verdict(Op.QUARANTINE, item.id, "judge: unsure, held for review")
    return None                                         # anything else, including SUPERSEDE or delete, is ignored


def resolve(*args, trust: Any = None, judge: Callable | None = None) -> Verdict:
    """resolve(draft, neighbours, trust=Trust.X, judge=None)  or  resolve(ctx, draft, neighbours, judge=None)."""
    ctx = None
    if len(args) == 3:
        ctx, draft, nb = args
    elif len(args) == 2:
        draft, nb = args
    else:
        raise TypeError("resolve(draft, neighbours) or resolve(ctx, draft, neighbours)")
    if ctx is not None and trust is None:
        trust = trust_for(ctx)
    t = _trust_of(draft, trust)
    cands = _eligible(draft, list(nb or []))
    if not cands:
        return Verdict(Op.ADD, None, "new")
    text_n = _normalise(draft.text)
    d_trig = trigger_set(draft.trigger)
    d_act = action_of(draft.body)
    uses_trigger = Kind(draft.kind) in TRIGGER_KINDS and bool(d_trig)

    # 1. exact duplicates win outright (text, or same trigger + same action)
    for i in cands:
        if _normalise(i.text) == text_n:
            return Verdict(Op.NOOP, i.id, "already known")
        if uses_trigger and d_trig & trigger_set(i.trigger_norm):
            i_act = action_of(i.body)
            if d_act and i_act and d_act == i_act:
                return Verdict(Op.NOOP, i.id, "same trigger and action")

    # 2. classify against every neighbour: refine, contradict, near-duplicate
    hits: list[tuple[str, Item, float, str]] = []      # (class, item, similarity, reason)
    for i in cands:
        sim = overlap(draft.text, i.text)
        if uses_trigger and d_trig & trigger_set(i.trigger_norm):
            i_act = action_of(i.body)
            if d_act and i_act and d_act[0] == i_act[0]:
                hits.append(("refine", i, 1.0, "same trigger, new parameters"))
            else:
                hits.append(("contradict", i, 1.0, "same trigger, different action"))
            continue
        if uses_trigger:                                # different trigger = different behaviour, whatever the wording
            continue
        why = values_conflict(draft.text, i.text, draft.body, i.body)
        if why:
            hits.append(("contradict", i, sim, why))
        elif sim >= NEAR_DUP:
            hits.append(("near", i, sim, "near duplicate"))
    if hits:
        blockers = [h for h in hits if h[0] != "near" and _blocked(h[1], t)]
        if blockers:
            c, i, _s, why = blockers[0]
            return Verdict(Op.QUARANTINE, i.id, f"{why}; contradicts a more trusted item" if c == "contradict"
                           else f"{why}; a more trusted item already says otherwise")
        # strongest, then newest, and the first of equals
        hits.sort(key=lambda h: (h[0] != "contradict", -h[2], -(h[1].created or 0)))
        c, i, _s, why = hits[0]
        if c == "near":
            if _blocked(i, t):                          # a pinned item is never reworded by anything below the user's voice
                return Verdict(Op.NOOP, i.id, "near duplicate of a more trusted or pinned item")
            return Verdict(Op.UPDATE, i.id, "near duplicate, newer wording wins")
        if c == "refine":
            return Verdict(Op.UPDATE, i.id, why)
        return Verdict(Op.SUPERSEDE, i.id, why + ("; higher trust wins" if t > Trust(i.trust) else "; newer wins"))

    # 3. grey zone: optional judge, one call, NOOP or QUARANTINE only, never about T3 items or T3 drafts
    if judge is not None and t < Trust.USER_DEMO and not uses_trigger:
        grey = [(overlap(draft.text, i.text), i) for i in cands if Trust(i.trust) < Trust.USER_DEMO and not i.pinned]
        grey = [g for g in grey if GREY_LOW <= g[0] < GREY_HIGH]
        if grey:
            grey.sort(key=lambda g: -g[0])
            v = _ask_judge(judge, draft, grey[0][1])
            if v:
                return v
    return Verdict(Op.ADD, None, "new")


class _Service:
    """What core calls: resolve(ctx, draft, neighbours). The judge is off until set_judge() is given one."""
    judge: Callable | None = None

    def resolve(self, ctx, draft, neighbours):
        return resolve(ctx, draft, neighbours, judge=self.judge)

    def set_judge(self, fn: Callable | None) -> None:
        self.judge = fn


def register(L) -> None:
    L.register_service("conflict", _Service())
