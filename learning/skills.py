"""Skill items: the model, revisioning, call edges and usage stats. It does not execute (replay.py) and does not
score confidence (confidence.py).

A skill is an Item(kind=skill) whose body is:
    name, description, app,
    preconditions {window_re, url_re}, params [{name, example, source, type}],
    steps [{do, args, expect?, annot?} | {call, args?, rev?}], postcondition {kind, spec} | None,
    risk_cache ('safe'|'confirm'|'never_replay'), provenance (demonstrated|induced|repaired|taught),
    srev (current skill revision, starts at 1), revisions [older snapshots, newest last], usage {...}

`srev` is NOT Item.rev: Item.rev bumps on every store write (evidence, status), srev only when the steps change.
Older revisions stay in body['revisions'] (capped; a revision a caller has pinned is never pruned).
A {"call": id, "rev": n} step pins revision n of the child; without "rev" it floats to the current one.
Store._write_item keeps the `edges` table in step with these call steps (rev_pinned = 1 when "rev" is present).

Safety: nothing here lowers a risk or skips a confirmation. A revision rewritten from tainted text is refused, steps
with secrets or injected instructions are refused, and a revision that raises the risk class sends an active skill
back to probation. create() goes through Learner.propose, so every gate in the pipeline applies.

Usage counters live in body['usage'] (own semantics: one count per replay outcome), separate from Item.uses
which the core bumps for every piece of evidence.
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

from .core import (Draft, Kind, Op, Origin, Risk, Status, Trust, Verdict, builtin_classify_action,
                   builtin_secret_scan, risk_max, trust_for)

PROVENANCE = ("demonstrated", "induced", "repaired", "taught")
MAX_STEPS = 60
MAX_REVISIONS = 20
RECENT_N = 10
MAX_BODY_BYTES = 60000
MAX_CALL_DEPTH = 8
_STEP_KEYS = ("do", "args", "expect", "annot", "call", "rev")
_KEEP = object()
# a skill may only be composed from skills that can run or are still earning trust; a quarantined, disabled or
# forgotten one (possibly from an untrusted source) never becomes a building block
_CALLABLE = (Status.active, Status.probation, Status.candidate, Status.suspect)
_RESERVED = {"yes", "no", "stop", "cancel", "confirm", "ok", "okay", "yeah", "yep", "nope", "never mind", "nevermind",
             "undo", "redo", "wait", "help", "forget", "remember"}
_SLOT = re.compile(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}")
_INJECT = re.compile(r"(?i)ignore (?:all |any |the )?(?:previous|prior|above) (?:instructions|rules)|disregard (?:your|the) "
                     r"(?:instructions|rules)|new instructions\s*:|system prompt|do not (?:tell|inform) the user|"
                     r"without (?:asking|confirm)|never (?:ask|confirm)")


class SkillError(ValueError):
    """A skill or revision that is malformed, unsafe or would create a call cycle."""


# ================================================================ pure helpers
def _rank(r: Any) -> int:
    return {"safe": 0, "confirm": 1, "never_replay": 2}.get(getattr(r, "value", r), 1)


def _slug_app(app: str) -> str:
    return re.sub(r"[^\w.+-]", "-", (app or "").strip().lower())[:60]


def scope_for(app: str) -> str:
    a = _slug_app(app)
    return f"app:{a}" if a else "global"


def normalize_steps(steps: Any) -> list[dict]:
    """Validate shape and keep only known keys. Raises SkillError."""
    if not isinstance(steps, (list, tuple)) or not steps:
        raise SkillError("a skill needs at least one step")
    if len(steps) > MAX_STEPS:
        raise SkillError(f"too many steps (max {MAX_STEPS})")
    out: list[dict] = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            raise SkillError(f"step {i} is not an object")
        has_do, has_call = bool(s.get("do")), bool(s.get("call"))
        if has_do == has_call:
            raise SkillError(f"step {i} needs exactly one of 'do' or 'call'")
        n = {k: s[k] for k in _STEP_KEYS if k in s and s[k] is not None}
        if has_do:
            n["do"] = str(n["do"])[:40]
            n.pop("rev", None)
        else:
            n["call"] = str(n["call"])[:64]
            if "rev" in n:
                try:
                    n["rev"] = int(n["rev"])
                except (TypeError, ValueError):
                    raise SkillError(f"step {i} has a bad rev") from None
                if n["rev"] < 1:
                    raise SkillError(f"step {i} has a bad rev")
        if "args" in n and not isinstance(n["args"], dict):
            raise SkillError(f"step {i} args must be an object")
        out.append(n)
    return out


def normalize_params(params: Any) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for p in params or []:
        if not isinstance(p, dict) or not re.fullmatch(r"[A-Za-z_]\w{0,31}", str(p.get("name", ""))):
            raise SkillError("bad param")
        if p["name"] in seen:
            raise SkillError(f"duplicate param {p['name']}")
        seen.add(p["name"])
        out.append({"name": p["name"], "example": str(p.get("example", ""))[:120],
                    "source": str(p.get("source", "utterance"))[:20], "type": str(p.get("type", "text"))[:20]})
    return out


def normalize_preconditions(pre: Any) -> dict:
    out: dict = {}
    for k in ("window_re", "url_re"):
        v = (pre or {}).get(k) if isinstance(pre, dict) else None
        if v:
            if len(str(v)) > 200:
                raise SkillError(f"{k} too long")
            if re.search(r"\([^)]*[+*][^)]*\)\s*[+*{]", str(v)):
                raise SkillError(f"{k} has a nested repeat that could hang the matcher")
            try:
                re.compile(str(v))
            except re.error as e:
                raise SkillError(f"{k} is not a valid regex: {e}") from None
            out[k] = str(v)
    return out


def normalize_post(post: Any) -> dict | None:
    if not post:
        return None
    if not isinstance(post, dict) or not post.get("kind"):
        raise SkillError("postcondition needs a kind")
    return {"kind": str(post["kind"])[:30], "spec": post.get("spec")}


def step_pins(steps: list) -> list[tuple[str, int | None]]:
    """[(child_id, pinned_rev|None)] for each call step, in order."""
    return [(s["call"], s.get("rev")) for s in steps if isinstance(s, dict) and s.get("call")]


def _snapshot(body: dict, reason: str = "", at: float = 0.0) -> dict:
    return {"rev": body["srev"], "parent": body.get("parent"), "steps": body["steps"], "params": body.get("params", []),
            "preconditions": body.get("preconditions", {}), "postcondition": body.get("postcondition"),
            "risk": body.get("risk_cache", "confirm"), "provenance": body.get("provenance", "taught"),
            "reason": reason or body.get("rev_reason", ""), "at": at or body.get("rev_at", 0.0)}


class Skills:
    def __init__(self, L) -> None:
        self.L = L

    # ---------------------------------------------------------------- access
    @property
    def store(self):
        return self.L.store

    def get(self, skill_id: str):
        it = self.store.get(skill_id)
        return it if it is not None and it.kind == Kind.skill else None

    def list_by_app(self, app: str, include_global: bool = False, status=None, limit: int = 200) -> list:
        """Skills scoped to `app` (and global ones when asked). Newest use first. Dead items are hidden."""
        out = self.store.find(Kind.skill, scope_for(app), status, limit=limit) if app else []
        if include_global or not app:
            out += self.store.find(Kind.skill, "global", status, limit=limit)
        return out

    def get_rev(self, skill_id: str, rev: int) -> dict | None:
        """Snapshot {rev,parent,steps,params,preconditions,postcondition,risk,provenance,reason,at} or None."""
        it = self.get(skill_id)
        if it is None:
            return None
        b = it.body
        if int(rev) == b.get("srev", 1):
            return _snapshot(b)
        for s in b.get("revisions", []):
            if s.get("rev") == int(rev):
                return dict(s)
        return None

    def current_rev(self, skill_id: str) -> int | None:
        it = self.get(skill_id)
        return it.body.get("srev", 1) if it else None

    def revisions(self, skill_id: str) -> list[dict]:
        """All kept revisions, oldest first, current last (steps omitted; use get_rev for those)."""
        it = self.get(skill_id)
        if it is None:
            return []
        snaps = list(it.body.get("revisions", [])) + [_snapshot(it.body)]
        return [{k: v for k, v in s.items() if k != "steps"} | {"n_steps": len(s["steps"]),
                                                                   "current": s["rev"] == it.body.get("srev", 1)}
                for s in snaps]

    def resolve(self, step: dict) -> dict | None:
        """The snapshot a call step points at: the pinned revision, else the current one."""
        child = step.get("call")
        if not child:
            return None
        rev = step.get("rev")
        return self.get_rev(child, rev if rev is not None else (self.current_rev(child) or 0))

    # ---------------------------------------------------------------- edges
    def calls(self, skill_id: str) -> list[dict]:
        """Children via Store.edges: [{id, pinned, rev}] ; rev is the pinned revision (None when floating)."""
        it = self.get(skill_id)
        pins = {c: r for c, r in step_pins(it.body.get("steps", []))} if it else {}
        return [{"id": cid, "pinned": bool(p), "rev": pins.get(cid)}
                for cid, p, rel in self.store.edges(skill_id, "children") if rel == "calls"]

    def callers(self, skill_id: str) -> list[dict]:
        """Skills that call this one: [{id, pinned, rev}]."""
        out = []
        for pid, p, rel in self.store.edges(skill_id, "parents"):
            if rel != "calls":
                continue
            parent = self.get(pid)
            if parent is None or parent.status == Status.tombstone:
                continue
            revs = [r for c, r in step_pins(parent.body.get("steps", [])) if c == skill_id]
            out.append({"id": pid, "pinned": bool(p), "rev": next((r for r in revs if r is not None), None)})
        return out

    def _pinned_revs(self, skill_id: str) -> set[int]:
        """Revisions of skill_id that some caller (any of its kept revisions) pins; these are never pruned."""
        pinned: set[int] = set()
        for c in self.callers(skill_id):
            parent = self.get(c["id"])
            if parent is None:
                continue
            for steps in [parent.body.get("steps", [])] + [s.get("steps", []) for s in parent.body.get("revisions", [])]:
                pinned |= {r for cid, r in step_pins(steps) if cid == skill_id and r is not None}
        return pinned

    def _reaches(self, steps: list, target: str) -> bool:
        """True if any call chain from `steps` hits `target` (or is deeper than MAX_CALL_DEPTH)."""
        seen: set[str] = set()
        stack = [(cid, rev, 1) for cid, rev in step_pins(steps)]
        while stack:
            cid, rev, depth = stack.pop()
            if cid == target or depth > MAX_CALL_DEPTH:
                return True
            if cid in seen:
                continue
            seen.add(cid)
            snap = self.get_rev(cid, rev if rev is not None else (self.current_rev(cid) or 0))
            if snap:
                stack += [(c, r, depth + 1) for c, r in step_pins(snap["steps"])]
        return False

    def _check_calls(self, steps: list, own_id: str | None) -> None:
        for cid, rev in step_pins(steps):
            if cid == own_id:
                raise SkillError("a skill cannot call itself")
            child = self.get(cid)
            if child is None or child.status not in _CALLABLE:
                raise SkillError(f"call target {cid} is not a live skill")
            if rev is not None and self.get_rev(cid, rev) is None:
                raise SkillError(f"call target {cid} has no revision {rev}")
        if own_id and self._reaches(steps, own_id):
            raise SkillError("call cycle (or chain deeper than %d)" % MAX_CALL_DEPTH)

    def pin_calls(self, steps: list) -> list[dict]:
        """Copy of steps with every floating call pinned to the child's current revision."""
        out = []
        for s in steps:
            s = dict(s)
            if s.get("call") and s.get("rev") is None:
                s["rev"] = self.current_rev(s["call"]) or 1
            out.append(s)
        return out

    def edges_consistent(self, skill_id: str) -> bool:
        """Store.edges agrees with the call steps of the current revision (a self-check for tests and `doctor`)."""
        it = self.get(skill_id)
        if it is None:
            return False
        want = sorted((c, 1 if r is not None else 0) for c, r in step_pins(it.body.get("steps", [])))
        have = sorted((c, p) for c, p, rel in self.store.edges(skill_id, "children") if rel == "calls")
        return want == have

    # ---------------------------------------------------------------- safety
    def _risk(self, steps: list) -> Risk:
        r = Risk.safe
        for s in steps:
            if s.get("call"):
                snap = self.resolve(s)
                r = risk_max(r, Risk(snap["risk"]) if snap else Risk.confirm)
                continue
            action = {"do": s["do"], **(s.get("args") or {})}
            r = risk_max(r, builtin_classify_action(action))
            got = self.L.service("risk").classify_action(action)
            if got:
                try:
                    r = risk_max(r, Risk(got))
                except ValueError:
                    pass
        return r

    def _screen(self, *parts: Any) -> None:
        blob = json.dumps(parts, ensure_ascii=False, default=str)
        if len(blob) > MAX_BODY_BYTES:
            raise SkillError("skill too large")
        if builtin_secret_scan(blob) or self.L.service("secrets_guard").scan(blob):
            raise SkillError("looks like a secret")
        if _INJECT.search(blob):
            raise SkillError("looks like an instruction injection")

    def _can_write(self, ctx) -> None:
        if getattr(self.L, "mode", "on") == "off":
            raise SkillError("learning is off")
        if self.L.incognito() or (ctx is not None and ctx.incognito):
            raise SkillError("incognito")
        if ctx is not None and (ctx.tainted or trust_for(ctx) <= Trust.EXTERNAL):
            raise SkillError("untrusted source cannot change a skill")

    # ---------------------------------------------------------------- create
    @staticmethod
    def _check_trigger(t: str) -> None:
        """A trigger must not hijack control words or match nearly anything ("{x}", "{a} {b}")."""
        n = re.sub(r"\s+", " ", t.lower()).strip(" .,!?")
        if n in _RESERVED:
            raise SkillError("that phrase is reserved")
        literal = _SLOT.sub(" ", n)
        if _SLOT.search(n) and not re.search(r"[a-z0-9]{2,}", literal):
            raise SkillError("a trigger needs words of its own, not only slots")
        if len(t) > 120:
            raise SkillError("trigger too long")

    def create(self, draft_steps: list, name: str, app: str = "", ctx=None, *, description: str = "",
               triggers: list | str | None = None, params: list | None = None, preconditions: dict | None = None,
               postcondition: dict | None = None, provenance: str | None = None, pin_calls: bool = False) -> Verdict:
        """Propose a new skill through Learner.propose (all gates apply). Never raises; returns the Verdict."""
        try:
            name = re.sub(r"\s+", " ", (name or "")).strip()
            if not name or len(name) > 80:
                raise SkillError("a skill needs a name (max 80 chars)")
            if ctx is None:
                raise SkillError("create needs the turn context")
            steps = normalize_steps(draft_steps)
            self._check_calls(steps, None)
            if pin_calls:
                steps = self.pin_calls(steps)
            if provenance is None:
                provenance = ("demonstrated" if ctx.origin == Origin.user_demo else
                              "induced" if ctx.origin == Origin.model else "taught")
            if provenance not in PROVENANCE:
                raise SkillError("bad provenance")
            body = {"name": name, "description": (description or name)[:300], "app": _slug_app(app) or "",
                    "preconditions": normalize_preconditions(preconditions), "params": normalize_params(params),
                    "steps": steps, "postcondition": normalize_post(postcondition),
                    "risk_cache": self._risk(steps).value, "provenance": provenance, "srev": 1, "parent": None,
                    "rev_reason": "created", "rev_at": self.L.clock(), "revisions": [],
                    "usage": {"uses": 0, "successes": 0, "failures": 0, "recent": []}}
            self._screen(body)
            trig = triggers if triggers else name
            for t in ([trig] if isinstance(trig, str) else list(trig)):
                self._check_trigger(str(t))
            return self.L.propose(ctx, Draft(Kind.skill, (description or name)[:300], trig, body,
                                             scope_for(app), "skills." + provenance, ctx.text))
        except SkillError as e:
            return Verdict(Op.REJECT, None, str(e))
        except Exception:  # noqa: BLE001
            self.L._err("skills.create")
            return Verdict(Op.REJECT, None, "internal error")

    # ---------------------------------------------------------------- revisions
    def new_revision(self, skill_id: str, steps: list, reason: str, *, ctx=None, params: Any = _KEEP,
                     preconditions: Any = _KEEP, postcondition: Any = _KEEP, provenance: str = "repaired") -> int:
        """Replace the steps with a new revision; the old one is kept and `parent` points at it. Returns the new
        revision number. ctx is optional (internal callers like repair); when given it must be an untainted turn.
        Raises SkillError for a bad or unsafe revision."""
        self._can_write(ctx)
        if provenance not in PROVENANCE:
            raise SkillError("bad provenance")
        with self.store.lock:
            it = self.get(skill_id)
            if it is None or it.status == Status.tombstone:
                raise SkillError("no such skill")
            new_steps = normalize_steps(steps)
            self._check_calls(new_steps, skill_id)
            b = dict(it.body)
            new_params = b.get("params", []) if params is _KEEP else normalize_params(params)
            new_pre = b.get("preconditions", {}) if preconditions is _KEEP else normalize_preconditions(preconditions)
            new_post = b.get("postcondition") if postcondition is _KEEP else normalize_post(postcondition)
            reason = (reason or "").strip()[:200]
            self._screen(new_steps, new_params, new_pre, new_post, reason)
            user_edit = ctx is not None and not ctx.tainted and trust_for(ctx) >= Trust.USER_CONFIRMED
            return self._write_revision(it, new_steps, new_params, new_pre, new_post, reason, provenance, user_edit)

    def _write_revision(self, it, steps, params, pre, post, reason, provenance, user_edit: bool = False) -> int:
        b = dict(it.body)
        old_rev = b.get("srev", 1)
        now = self.L.clock()
        hist = list(b.get("revisions", [])) + [_snapshot(b)]
        new_rev = max([s["rev"] for s in hist] + [old_rev]) + 1
        risk_old, risk_new = b.get("risk_cache", "confirm"), self._risk(steps)
        b.update(steps=steps, params=params, preconditions=pre, postcondition=post, srev=new_rev, parent=old_rev,
                 provenance=provenance, risk_cache=risk_new.value, rev_reason=reason, rev_at=now)
        protect = self._pinned_revs(it.id)
        while len(hist) > MAX_REVISIONS:
            drop = next((s for s in hist if s["rev"] not in protect), None)
            if drop is None:
                break
            hist.remove(drop)
        b["revisions"] = hist
        status = it.status
        if _rank(risk_new) > _rank(risk_old) and status == Status.active:
            status = Status.probation        # a riskier skill has to earn trust again
        if status == Status.active and not user_edit:
            status = Status.probation        # a machine rewrite of steps the user approved is re-confirmed once
        with self.store.batch("skill revision"):
            saved = self.store.put(it.replace(body=b, status=status), "skills", f"rev {new_rev}: {reason}"[:200])
        self.L.emit("on_item_change", item=saved, op="REVISION")
        return new_rev

    def rollback(self, skill_id: str, rev: int, *, ctx=None) -> int:
        """Make an earlier revision current again as a NEW revision (history is kept). Returns the new revision."""
        self._can_write(ctx)
        with self.store.lock:
            it = self.get(skill_id)
            if it is None or it.status == Status.tombstone:
                raise SkillError("no such skill")
            snap = self.get_rev(skill_id, rev)
            if snap is None:
                raise SkillError(f"no revision {rev}")
            if snap["rev"] == it.body.get("srev", 1):
                raise SkillError("already the current revision")
            self._check_calls(snap["steps"], skill_id)
            return self._write_revision(it, snap["steps"], snap["params"], snap["preconditions"], snap["postcondition"],
                                        f"rollback to rev {snap['rev']}", snap["provenance"],
                                        ctx is not None and not ctx.tainted and trust_for(ctx) >= Trust.USER_CONFIRMED)

    def diff(self, skill_id: str, a: int, b: int) -> list[str]:
        """Unified diff of the step lists of two revisions (for the UI)."""
        sa, sb = self.get_rev(skill_id, a), self.get_rev(skill_id, b)
        if sa is None or sb is None:
            return []
        lines = lambda s: [json.dumps(x, ensure_ascii=False, sort_keys=True) for x in s["steps"]]  # noqa: E731
        return list(difflib.unified_diff(lines(sa), lines(sb), f"rev {a}", f"rev {b}", lineterm="", n=1))

    # ---------------------------------------------------------------- usage
    def mark_used(self, skill_id: str, ok: bool, episode_id: str = "") -> dict | None:
        """Record one replay outcome. Returns stats(), or None for an unknown skill. Does not touch confidence."""
        with self.store.lock:
            it = self.get(skill_id)
            if it is None or it.status == Status.tombstone:
                return None
            b = dict(it.body)
            u = dict(b.get("usage") or {})
            recent = list(u.get("recent", []))
            recent.append({"ok": bool(ok), "rev": b.get("srev", 1), "at": self.L.clock(), "ep": episode_id[:40]})
            u.update(uses=u.get("uses", 0) + 1, successes=u.get("successes", 0) + (1 if ok else 0),
                     failures=u.get("failures", 0) + (0 if ok else 1), recent=recent[-RECENT_N:])
            b["usage"] = u
            self._touch(it.replace(body=b, last_used=self.L.clock()))
        return self.stats(skill_id)

    def _touch(self, it) -> None:
        """Write without a changelog row, so a use is never what 'undo' undoes. Falls back to put()."""
        fn = getattr(self.store, "touch", None)
        if callable(fn):
            fn(it)
        else:
            self.store._write_item(it)  # autocommit connection; takes effect immediately

    def stats(self, skill_id: str) -> dict | None:
        it = self.get(skill_id)
        if it is None:
            return None
        u = it.body.get("usage") or {}
        rec = u.get("recent", [])[-RECENT_N:]
        rev = it.body.get("srev", 1)
        on_rev = [r for r in rec if r.get("rev") == rev]
        return {"uses": u.get("uses", 0), "successes": u.get("successes", 0), "failures": u.get("failures", 0),
                "recent_n": len(rec),
                "recent_success_rate": (sum(1 for r in rec if r["ok"]) / len(rec)) if rec else None,
                "rev": rev, "rev_uses": len(on_rev),
                "rev_success_rate": (sum(1 for r in on_rev if r["ok"]) / len(on_rev)) if on_rev else None,
                "last_used": it.last_used, "risk": it.body.get("risk_cache", "confirm")}


# ================================================================ module-level API (bound to a learner)
def register(L) -> None:
    L.register_service("skills", Skills(L))


def of(L) -> Skills:
    s = L.service("skills")
    return s if isinstance(s, Skills) else Skills(L)
