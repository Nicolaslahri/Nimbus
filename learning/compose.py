"""compose: recursive skill composition. Skills call skills; repeated step runs become sub-skill candidates.

Pure functions (no learner needed; the resolver is any callable):
  expand(steps, resolver, max_depth=4, root_id=None)   flatten {"call": id, "rev"?, "args"?} steps into plain steps
  detect_cycle(graph)                                   graph {id: [child ids]} -> a cycle as a list of ids, or None
  find_repeated_subsequences(sources, min_len, min_count) -> [Candidate]   (episodes, skill Items or dicts)
  extract_subskill(candidate)                           -> (Draft, {source_id: rewritten steps})

The resolver is `resolver(skill_id, rev_or_None) -> steps list | {"steps": [...]} | None`. A pinned rev resolves to
that revision, no rev floats to the current one. `skills_resolver(L)` builds one from the skills module (it falls
back to the live Item body when the skills module is absent).

Safety:
  - expand raises CycleError (a skill reachable from itself, by id, whatever the revisions), DepthError (> max_depth
    nested calls), FanOutError (> 12 call steps in one list, or > MAX_EXPANDED steps in total) or MissingError
    (unresolvable child). Nothing is half-expanded: callers get the full list or an exception.
  - a call never narrows risk: effective_risk() takes the max over the whole expanded list, via the risk module's
    classify_steps when present, plus the built-in classifier. never_replay anywhere means never_replay overall.
  - extraction only PROPOSES a candidate through Learner.propose, with status forced to candidate semantics: nothing
    is rewritten in a parent until a human accepts the candidate (the rewrite plan rides in body['compose']).
    Tainted episodes and failed episodes never feed extraction, so web or screen text cannot teach a sub-skill.
  - stale_propagate(child_id) flags callers (and their callers) in body['compose']['stale'] so they re-verify on
    next use. It never changes a parent's status, risk or steps.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .core import (Draft, Kind, Op, Risk, Status, Verdict, _SLOT, builtin_classify_action, builtin_secret_scan, risk_max)

MAX_DEPTH = 4
MAX_FANOUT = 12
MAX_EXPANDED = 200
MAX_CANDIDATE_LEN = 12
MAX_CANDIDATES = 10
PLACEHOLDER = "@new"                    # call id used in a rewrite until the sub-skill really exists
_NOISE = ("expect", "annot", "ok", "result", "error", "t", "ts", "at")


class ComposeError(ValueError):
    """Base class: a composition that cannot be expanded or saved."""


class CycleError(ComposeError):
    def __init__(self, path: list[str]) -> None:
        self.path = list(path)
        super().__init__("call cycle: " + " -> ".join(path))


class DepthError(ComposeError):
    pass


class FanOutError(ComposeError):
    pass


class MissingError(ComposeError):
    pass


# ================================================================ expansion
def _steps_of(got: Any) -> list | None:
    if isinstance(got, dict):
        got = got.get("steps")
    return got if isinstance(got, list) else None


def _bind(x: Any, params: dict) -> Any:
    """Substitute {slot} in strings. A string that is exactly one slot keeps the raw value (any type)."""
    if isinstance(x, str):
        m = _SLOT.fullmatch(x)
        if m and m.group(1) in params:
            return copy.deepcopy(params[m.group(1)])
        return _SLOT.sub(lambda mm: str(params.get(mm.group(1), mm.group(0))), x)
    if isinstance(x, dict):
        return {k: _bind(v, params) for k, v in x.items()}
    if isinstance(x, list):
        return [_bind(v, params) for v in x]
    return x


def expand(steps: list, resolver: Callable[[str, int | None], Any], max_depth: int = MAX_DEPTH,
           root_id: str | None = None, params: dict | None = None) -> list[dict]:
    """Flatten call steps into plain steps. `root_id` is the skill that owns `steps` (needed to catch a skill
    that would call itself when it is being saved). `params` binds {slots} in the top-level steps."""
    out: list[dict] = []
    path: list[str] = [root_id] if root_id else []

    def walk(raw: list, depth: int, binds: dict) -> None:
        if not isinstance(raw, list):
            raise ComposeError("steps must be a list")
        calls = sum(1 for s in raw if isinstance(s, dict) and s.get("call"))
        if calls > MAX_FANOUT:
            raise FanOutError(f"{calls} sub-skill calls in one skill (max {MAX_FANOUT})")
        for s in raw:
            if not isinstance(s, dict):
                raise ComposeError("malformed step")
            cid = s.get("call")
            if not cid:
                if len(out) >= MAX_EXPANDED:
                    raise FanOutError(f"expansion over {MAX_EXPANDED} steps")
                out.append(_bind(copy.deepcopy(s), binds) if binds else copy.deepcopy(s))
                continue
            cid = str(cid)
            if cid in path:
                raise CycleError(path[path.index(cid):] + [cid])
            if depth + 1 > max_depth:
                raise DepthError(f"calls nested deeper than {max_depth}")
            child = _steps_of(resolver(cid, s.get("rev")))
            if child is None:
                raise MissingError(f"sub-skill {cid} (rev {s.get('rev')}) cannot be resolved")
            sub = dict(binds)
            for k, v in (s.get("args") or {}).items():
                sub[k] = _bind(v, binds) if binds else v
            path.append(cid)
            walk(child, depth + 1, sub)
            path.pop()

    walk(steps, 0, dict(params or {}))
    return out


def detect_cycle(graph: dict[str, Iterable[str]]) -> list[str] | None:
    """First cycle in {parent: children} as [a, b, ..., a], or None. Iterative, so a deep graph cannot blow the stack."""
    WHITE, GREY, BLACK = 0, 1, 2
    colour: dict[str, int] = {}
    for start in list(graph):
        if colour.get(start, WHITE) != WHITE:
            continue
        stack = [(start, iter(graph.get(start) or ()))]
        colour[start] = GREY
        trail = [start]
        while stack:
            node, it = stack[-1]
            for nxt in it:
                c = colour.get(nxt, WHITE)
                if c == GREY:
                    return trail[trail.index(nxt):] + [nxt]
                if c == WHITE:
                    colour[nxt] = GREY
                    trail.append(nxt)
                    stack.append((nxt, iter(graph.get(nxt) or ())))
                    break
            else:
                colour[node] = BLACK
                trail.pop()
                stack.pop()
    return None


def check_steps(steps: list, resolver: Callable, own_id: str | None = None, max_depth: int = MAX_DEPTH) -> None:
    """Save-time check: raise ComposeError if these steps (owned by own_id) cannot be expanded safely."""
    expand(steps, resolver, max_depth, root_id=own_id)


def skills_resolver(L) -> Callable[[str, int | None], Any]:
    """Resolver over the learner: pinned revision from the skills module, else the live item body."""
    def res(cid: str, rev: int | None):
        # whatever revision is asked for, the skill itself must be live: a forgotten, disabled, quarantined or
        # suspect skill can never run just because a parent still pins an old revision of it (same rule as core.plan)
        it = L.store.get(cid)
        if it is None or it.kind != Kind.skill or it.status not in (Status.active, Status.probation):
            return None
        sk = L.service("skills")
        if rev is not None and hasattr(sk, "get_rev"):
            try:
                return sk.get_rev(cid, int(rev))
            except (KeyError, TypeError, ValueError):
                return None          # a malformed stored body is "cannot resolve", not a crash
        return (it.body or {}).get("steps")
    return res


def effective_risk(L, steps: list, resolver: Callable | None = None, max_depth: int = MAX_DEPTH) -> Risk:
    """Risk of the fully expanded list: never lower than any step. Unexpandable steps count as never_replay."""
    try:
        flat = expand(steps, resolver or skills_resolver(L), max_depth)
    except ComposeError:
        return Risk.never_replay
    r = Risk.safe
    for s in flat:
        action = {"do": s.get("do"), **(s.get("args") or {})}
        r = risk_max(r, builtin_classify_action(action))
        try:
            r = risk_max(r, L._risk_of(action))          # the same classifier replay and the gate use
        except Exception:  # noqa: BLE001
            r = risk_max(r, Risk.confirm)
    got = L._svc("risk", "classify_steps", flat)
    if got:
        try:
            r = risk_max(r, Risk(got))
        except ValueError:
            pass
    return r


# ================================================================ repeated subsequences
@dataclass
class Candidate:
    steps: list                                            # the repeated run, from its first occurrence
    count: int                                             # non-overlapping occurrences over all sources
    sources: dict = field(default_factory=dict)            # source id -> [start index, ...]
    source_steps: dict = field(default_factory=dict)       # source id -> that source's full step list
    apps: list = field(default_factory=list)
    risk: Risk = Risk.safe

    @property
    def length(self) -> int:
        return len(self.steps)

    @property
    def score(self) -> int:
        return self.count * self.length


def _core_of(step: dict) -> dict:
    if "call" in step:
        return {"call": step["call"], "rev": step.get("rev"), "args": step.get("args") or {}}
    args = step.get("args")
    if args is None:
        args = {k: v for k, v in step.items() if k not in ("do", *_NOISE)}
    return {"do": step.get("do"), "args": args}


def _sig(step: dict) -> str:
    return json.dumps(_core_of(step), sort_keys=True, default=str)


def _source_of(src: Any) -> tuple[str, list, str] | None:
    """(id, steps, app) of an Episode / skill Item / dict, or None when it must not feed extraction."""
    if isinstance(src, dict):
        steps, sid, app = src.get("steps"), src.get("id") or src.get("name"), src.get("app", "")
        if src.get("tainted") or src.get("outcome") not in (None, "", "ok", "success"):
            return None
    elif hasattr(src, "body") and hasattr(src, "kind"):                      # a skill Item
        if src.kind != Kind.skill or src.status in (Status.quarantine, Status.tombstone, Status.archived,
                                                    Status.disabled, Status.suspect):
            return None
        steps, sid, app = (src.body or {}).get("steps"), src.id, (src.body or {}).get("app", "")
    else:                                                                    # an Episode
        if getattr(src, "tainted", False) or getattr(src, "outcome", "") not in ("ok", "success", "done"):
            return None
        steps, sid, app = getattr(src, "steps", None), getattr(src, "id", None), getattr(src, "app", "")
    if not isinstance(steps, list) or not sid:
        return None
    steps = [s for s in steps if isinstance(s, dict)]
    if any(s.get("ok") is False for s in steps):
        return None
    return str(sid), steps, str(app or "")


def _occurrences(sigs: list[str], pattern: tuple) -> list[int]:
    n, i, out = len(pattern), 0, []
    while i + n <= len(sigs):
        if tuple(sigs[i:i + n]) == pattern:
            out.append(i)
            i += n                                     # non-overlapping
        else:
            i += 1
    return out


def find_repeated_subsequences(sources: Iterable[Any], min_len: int = 2, min_count: int = 3) -> list[Candidate]:
    """Runs of >= min_len consecutive identical steps (do + args) seen >= min_count times in total. Maximal runs
    only (a run that is a strict part of a longer run with the same count is dropped). Runs equal to a whole source
    in every occurrence are skipped: that is a skill of its own, not a sub-skill. Ranked by count * length."""
    min_len, min_count = max(1, int(min_len)), max(2, int(min_count))
    data: dict[str, tuple[list, list[str], str]] = {}
    for src in sources:
        got = _source_of(src)
        if got and got[0] not in data:
            sid, steps, app = got
            data[sid] = (steps, [_sig(s) for s in steps], app)
    counts: dict[tuple, int] = {}
    for sid, (_steps, sigs, _app) in data.items():
        seen: set[tuple] = set()
        for n in range(min_len, min(MAX_CANDIDATE_LEN, len(sigs)) + 1):
            for i in range(len(sigs) - n + 1):
                pat = tuple(sigs[i:i + n])
                if pat not in seen:
                    seen.add(pat)
                    counts[pat] = counts.get(pat, 0) + len(_occurrences(sigs, pat))
    found: list[tuple[tuple, int]] = [(p, c) for p, c in counts.items() if c >= min_count]
    kept: list[tuple[tuple, int]] = []
    for p, c in found:
        sub = any(len(q) > len(p) and cq == c and any(q[j:j + len(p)] == p for j in range(len(q) - len(p) + 1))
                  for q, cq in found)
        if not sub:
            kept.append((p, c))
    out: list[Candidate] = []
    for p, _c in kept:
        occ = {sid: _occurrences(sigs, p) for sid, (_s, sigs, _a) in data.items()}
        occ = {sid: o for sid, o in occ.items() if o}
        if all(len(data[sid][1]) == len(p) for sid in occ):
            continue                                                         # every source IS the run
        first_sid = next(iter(occ))
        first = data[first_sid][0][occ[first_sid][0]:occ[first_sid][0] + len(p)]
        steps = [copy.deepcopy(s) for s in first]
        risk = Risk.safe
        for s in steps:
            if not s.get("call"):
                risk = risk_max(risk, builtin_classify_action({"do": s.get("do"), **(s.get("args") or {})}))
        if risk == Risk.never_replay or builtin_secret_scan(json.dumps(steps, default=str)):
            continue
        out.append(Candidate(steps, sum(len(o) for o in occ.values()), occ,
                             {sid: data[sid][0] for sid in occ},
                             sorted({data[sid][2] for sid in occ if data[sid][2]}), risk))
    out.sort(key=lambda c: (-c.score, -c.length))
    return out[:MAX_CANDIDATES]


def _rewrite(steps: list, starts: list[int], n: int, call: dict) -> list:
    out, i, starts_set = [], 0, set(starts)
    while i < len(steps):
        if i in starts_set:
            out.append(dict(call))
            i += n
        else:
            out.append(copy.deepcopy(steps[i]))
            i += 1
    return out


def extract_subskill(candidate: Candidate, child_id: str = PLACEHOLDER, name: str = "") -> tuple[Draft, dict]:
    """(sub-skill Draft, {source_id: parent steps with the run replaced by one call}). The draft is only a
    candidate: bind_child() the rewrites to the real id once it exists and a human accepts it."""
    if candidate.length < 2:
        raise ComposeError("a sub-skill needs at least 2 steps")
    steps = [{k: v for k, v in s.items() if k != "ok"} for s in candidate.steps]
    first = next((s for s in steps if s.get("do")), {})
    name = (name or f"{first.get('do', 'steps')} sequence x{candidate.length}")[:80]
    call = {"call": child_id}
    rewrites = {sid: _rewrite(candidate.source_steps[sid], starts, candidate.length, call)
                for sid, starts in candidate.sources.items()}
    # the plan persisted in the draft body must not carry secrets that sit elsewhere in a source episode
    stored = {sid: st for sid, st in rewrites.items() if not builtin_secret_scan(json.dumps(st, default=str))}
    app = candidate.apps[0] if len(candidate.apps) == 1 else ""
    body = {"name": name, "description": f"{name} (seen {candidate.count} times)", "app": app,
            "preconditions": {}, "params": [], "steps": steps, "postcondition": None,
            "risk_cache": candidate.risk.value, "provenance": "induced", "srev": 1, "parent": None,
            "rev_reason": "extracted", "revisions": [], "usage": {"uses": 0, "successes": 0, "failures": 0, "recent": []},
            "compose": {"extracted_from": sorted(candidate.sources), "count": candidate.count,
                        "rewrites": stored, "bound": False}}
    scope = f"app:{app}" if app else "global"
    return Draft(Kind.skill, body["description"], name, body, scope, "compose.extract"), rewrites


def bind_child(rewrites: dict, child_id: str, rev: int | None = 1) -> dict:
    """Replace the placeholder call id by the real sub-skill (pinned to rev unless rev is None)."""
    out = {}
    for sid, steps in rewrites.items():
        new = []
        for s in steps:
            if s.get("call") == PLACEHOLDER:
                s = {"call": child_id, **({"rev": rev} if rev is not None else {})}
            new.append(s)
        out[sid] = new
    return out


# ================================================================ staleness
def _compose_meta(it) -> dict:
    return dict((it.body or {}).get("compose") or {})


def is_stale(item) -> bool:
    return bool(_compose_meta(item).get("stale"))


class Composer:
    def __init__(self, L) -> None:
        self.L = L
        self._seen: dict[str, tuple] = {}

    # ---- graph
    def graph(self) -> dict[str, list[str]]:
        g: dict[str, list[str]] = {}
        for it in self.L.store.find(Kind.skill, limit=5000):
            g[it.id] = [c for c, _p, rel in self.L.store.edges(it.id, "children") if rel == "calls"]
        return g

    def callers(self, child_id: str) -> list[str]:
        return [p for p, _pin, rel in self.L.store.edges(child_id, "parents") if rel == "calls"]

    def resolver(self):
        return skills_resolver(self.L)

    # ---- save / replay checks
    def validate(self, steps: list, own_id: str | None = None) -> None:
        """Raise ComposeError (CycleError, DepthError, ...) if these steps cannot be saved or replayed."""
        check_steps(steps, self.resolver(), own_id)

    def expand_item(self, skill_id: str, params: dict | None = None) -> list[dict]:
        it = self.L.store.get(skill_id)
        if it is None or it.kind != Kind.skill:
            raise MissingError(f"no skill {skill_id}")
        return expand((it.body or {}).get("steps") or [], self.resolver(), MAX_DEPTH, skill_id, params)

    def effective_risk(self, steps: list) -> Risk:
        return effective_risk(self.L, steps, self.resolver())

    # ---- extraction (candidates only)
    def propose_extractions(self, ctx, sources: Iterable[Any] | None = None, min_len: int = 2,
                            min_count: int = 3) -> list[Verdict]:
        if sources is None:
            sources = list(self.L.store.recent_episodes(100)) + self.L.store.find(Kind.skill, limit=500)
        verdicts = []
        for cand in find_repeated_subsequences(sources, min_len, min_count):
            draft, _rw = extract_subskill(cand)
            v = self.L.propose(ctx, draft)
            it = self.L.store.get(v.item_id) if v.item_id and v.op in (Op.ADD, Op.UPDATE, Op.SUPERSEDE) else None
            if it is not None and it.status not in (Status.candidate, Status.quarantine):
                self.L.store.set_status(it.id, Status.candidate, "compose", "extraction stays a candidate")
            verdicts.append(v)
        return verdicts

    # ---- staleness
    def stale_propagate(self, child_id: str, reason: str = "sub-skill changed") -> list[str]:
        """Flag every direct and indirect caller of child_id. Returns the flagged ids (closest first)."""
        flagged: list[str] = []
        seen = {child_id}
        frontier = [(child_id, child_id)]
        with self.L.store.batch("compose stale"):
            self._propagate(child_id, reason, flagged, seen, frontier)
        return flagged

    def _propagate(self, child_id: str, reason: str, flagged: list, seen: set, frontier: list) -> None:
        while frontier:
            cur, origin = frontier.pop(0)
            for pid in self.callers(cur):
                if pid in seen:
                    continue
                seen.add(pid)
                parent = self.L.store.get(pid)
                if parent is None or parent.kind != Kind.skill or parent.status == Status.tombstone:
                    continue
                meta = _compose_meta(parent)
                meta["stale"] = {"child": child_id, "reason": reason[:120], "at": self.L.clock(),
                                 "direct": cur == child_id}
                body = dict(parent.body)
                body["compose"] = meta
                self.L.store.put(parent.replace(body=body), "compose", f"stale: {reason[:60]}")
                flagged.append(pid)
                frontier.append((pid, origin))

    def clear_stale(self, skill_id: str, reason: str = "re-verified") -> bool:
        it = self.L.store.get(skill_id)
        if it is None or not is_stale(it):
            return False
        meta = _compose_meta(it)
        meta.pop("stale", None)
        body = dict(it.body)
        body["compose"] = meta
        self.L.store.put(it.replace(body=body), "compose", reason)
        return True

    def stale_ids(self) -> list[str]:
        return [i.id for i in self.L.store.find(Kind.skill, limit=5000) if is_stale(i)]


# ================================================================ wiring
def _on_item_change(L, item=None, op: str = "", **_kw) -> None:
    """A skill got a new revision or lost its live status: its callers must re-verify."""
    if item is None or item.kind != Kind.skill:
        return
    comp = L.service("compose")
    if not isinstance(comp, Composer):
        return
    srev = (item.body or {}).get("srev", 1)
    key = (item.id, srev, item.status.value)
    last = comp._seen.get(item.id)
    comp._seen[item.id] = key
    if last is None or last == key:
        return
    if last[1] != srev:
        comp.stale_propagate(item.id, "sub-skill revised")
    elif item.status in (Status.disabled, Status.archived, Status.tombstone, Status.suspect):
        comp.stale_propagate(item.id, f"sub-skill {item.status.value}")


def register(L) -> None:
    comp = Composer(L)
    for it in L.store.find(Kind.skill, limit=5000):
        comp._seen[it.id] = (it.id, (it.body or {}).get("srev", 1), it.status.value)
    L.register_service("compose", comp)
    L.on("on_item_change", _on_item_change, 60)


def of(L) -> Composer:
    c = L.service("compose")
    return c if isinstance(c, Composer) else Composer(L)
