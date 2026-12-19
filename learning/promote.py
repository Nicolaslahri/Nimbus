"""promote: the lifecycle state machine for learned items, and the invariant audit.

    quarantine -> candidate    ONLY by an explicit user accept (user_accept needs a clean user turn ctx)
    candidate  -> probation    a verifier pass, or the user saying "yes, save that" (confirm_save)
    probation  -> active       >= promote_active_uses successes (3), on >= 2 distinct days, 0 corrections and
                               conf >= 0.7 (never below policy promote_min_confidence); a skill with a deterministic
                               postcondition may instead promote after promote's replay_min_successes (2) repeats
                               with no correction and no failure
    active|probation -> suspect  2 consecutive failures, or < 60% success over the last 10 outcomes (>= 5 seen)
    suspect    -> archived     2 failed repairs, or unused for 30 days;  suspect -> probation after a good repair
    archived   -> probation    restore (user only); superseded items are not restorable
    disabled / tombstone / quarantine never move on their own.

evaluate(item) only DECIDES (returns the new Status or None); sweep()/apply() write, through Store.set_status so every
move is in the changelog and undoable. Promotion never touches risk: an active skill still asks before any step that
core classes as confirm, and never_replay steps are blocked at replay time regardless of status.

Evidence it reads (Store.evidence rows, written by Learner.feedback/_evidence and by repair/verify modules):
  success / verifier_ok / confirm_yes (polarity +, weight >= 1)      a success
  any polarity -, weight >= 0.5 (not repair_*)                       a failure (correction, fail, verifier_fail, stop)
  kind 'correction'                                                  a correction (blocks promotion for good)
  repair_ok / repair_fail                                            repair results (repair_ok restarts the window)
Evidence from a tainted episode (prompt-injection risk) never counts as a success.

audit(store) checks the database invariants and quarantines offenders (see AuditReport):
  provenance        a live item without a source
  external_trust    an active/probation item whose trust is EXTERNAL (T0)
  secrets           secret-looking text in items, episodes or changelog (redacted in place, item quarantined)
  cycle             skills that call each other in a loop (the newest member is quarantined)
  risky_autoreplay  an active (auto-replayable) skill holding a never_replay step, or flagged auto_replay with a
                    confirm step
  firing_rate       an item with >= 40 evidence rows in the last hour
Findings never contain secret values, only the kind of secret.

Events: on_episode_judged (when core defines it, else on_task_end) re-evaluates the items used by that episode;
on_idle runs a throttled sweep (10 min) and audit (6 h).
"""
from __future__ import annotations

import contextlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from .core import (Item, Kind, Origin, Risk, Status, Trust, builtin_classify_action, builtin_secret_scan, risk_max,
                   trust_for)

try:                                           # thresholds live in policy; keep working if it failed to import
    from .policy import DEFAULTS as _POLICY_DEFAULTS
except Exception:  # noqa: BLE001
    _POLICY_DEFAULTS = {"promote_active_uses": 3, "promote_min_confidence": 0.6, "replay_min_successes": 2}

DAY = 86400.0
MIN_CONF = 0.7                    # spec floor; policy may raise it, never lower it
SUSPECT_CONSECUTIVE = 2
SUSPECT_RATE = 0.6
RATE_WINDOW = 10
RATE_MIN_SAMPLE = 5
REPAIR_FAILS_TO_ARCHIVE = 2
UNUSED_DAYS_TO_ARCHIVE = 30
FIRE_LIMIT_HOUR = 40
SWEEP_EVERY = 600.0
AUDIT_EVERY = 6 * 3600.0
LIVE = (Status.candidate, Status.probation, Status.active, Status.suspect)
SAVE_KINDS = {"verifier_ok", "confirm_yes", "save_yes", "confirm_save", "user_save"}
SUCCESS_KINDS = {"success", "verifier_ok", "confirm_yes"}
NONDETERMINISTIC_POST = {"llm", "model", "vision", "judge", "subjective", "manual"}

USER_ONLY = {(Status.quarantine, Status.candidate), (Status.archived, Status.probation)}

# the only moves this module ever makes, as (from, to)
ALLOWED = {
    (Status.quarantine, Status.candidate), (Status.candidate, Status.probation), (Status.probation, Status.active),
    (Status.probation, Status.suspect), (Status.active, Status.suspect), (Status.suspect, Status.archived),
    (Status.suspect, Status.probation), (Status.archived, Status.probation),
    # audit
    (Status.candidate, Status.quarantine), (Status.probation, Status.quarantine), (Status.active, Status.quarantine),
    (Status.suspect, Status.quarantine),
}


# ================================================================ audit types
@dataclass
class AuditFinding:
    invariant: str
    target: str                 # item id, or 'episode:<id>' / 'changelog:<id>'
    detail: str
    action: str = "quarantined"  # quarantined | redacted | reported


@dataclass
class AuditReport:
    at: float = 0.0
    scanned: int = 0
    findings: list = field(default_factory=list)
    quarantined: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.findings

    def by_invariant(self, name: str) -> list:
        return [f for f in self.findings if f.invariant == name]

    def to_dict(self) -> dict:
        return {"at": self.at, "scanned": self.scanned, "ok": self.ok, "quarantined": list(self.quarantined),
                "findings": [vars(f).copy() for f in self.findings]}

    def summary(self) -> str:
        if self.ok:
            return f"audit clean ({self.scanned} items)"
        kinds = sorted({f.invariant for f in self.findings})
        return f"audit: {len(self.findings)} problem(s) ({', '.join(kinds)}), {len(self.quarantined)} quarantined"


# ================================================================ helpers
def _day(t: float) -> int:
    return int(t // DAY)


def _walk_redact(o: Any, redact) -> Any:
    if isinstance(o, str):
        return redact(o)
    if isinstance(o, dict):
        return {k: _walk_redact(v, redact) for k, v in o.items()}
    if isinstance(o, list):
        return [_walk_redact(v, redact) for v in o]
    return o


_ULID = re.compile(r"\b[0-9A-HJKMNP-TV-Z]{26}\b")      # item/episode ids look like entropy to the secret scanner


def _blob(it: Item) -> str:
    text = " \n".join([it.text or "", it.trigger_norm or "", json.dumps(it.body, ensure_ascii=False, default=str)])
    return _ULID.sub("<id>", text)


def _item_json_blob(raw: str | None) -> str:
    try:
        d = json.loads(raw) if raw else None
        return _blob(Item.from_dict(d)) if d else ""
    except Exception:  # noqa: BLE001
        return ""


def _is_user(ctx: Any) -> bool:
    """A clean, user-originated turn: never tainted, never the model or system."""
    return (ctx is not None and not getattr(ctx, "tainted", True) and
            getattr(ctx, "origin", None) in (Origin.user_voice, Origin.user_typed, Origin.user_ui, Origin.user_demo) and
            trust_for(ctx) >= Trust.USER_CONFIRMED)


class Promote:
    def __init__(self, L: Any) -> None:
        self.L = L

    # ---------------------------------------------------------------- config
    @property
    def store(self):
        return self.L.store

    def _th(self, key: str, default: float) -> float:
        with contextlib.suppress(Exception):
            svc = self.L._services.get("policy")
            if svc is not None and hasattr(svc, "threshold"):
                return float(svc.threshold(key))
        return float(_POLICY_DEFAULTS.get(key, default))

    def conf_required(self) -> float:
        return max(MIN_CONF, self._th("promote_min_confidence", MIN_CONF))

    def _conf(self, it: Item, now: float) -> float:
        try:
            return float(self.L.item_conf(it, now))
        except Exception:  # noqa: BLE001
            return float(it.conf)

    # ---------------------------------------------------------------- evidence
    def _rows(self, item_id: str) -> list[dict]:
        with self.store.lock:
            rows = self.store.db.execute("SELECT episode_id,polarity,weight,kind,at FROM evidence WHERE item_id=? "
                                         "ORDER BY at ASC, rowid ASC", (item_id,)).fetchall()
        return [dict(zip(("episode_id", "polarity", "weight", "kind", "at"), r)) for r in rows]

    def _tainted_episode(self, eid: str, cache: dict) -> bool:
        if not eid:
            return False
        if eid not in cache:
            try:
                ep = self.store.get_episode(eid)
            except Exception:  # noqa: BLE001
                ep = None
            cache[eid] = bool(ep and ep.tainted)
        return cache[eid]

    def stats(self, item: Item, evidence: list[dict] | None = None) -> dict:
        """The numbers evaluate() decides on (also handy for a 'why is this still on probation' answer)."""
        rows = self._rows(item.id) if evidence is None else list(evidence)
        cache: dict = {}
        days, corr = set(), 0
        saves = 0
        outcomes: list[bool] = []              # one entry per episode since the last repair_ok, oldest first
        slot: dict[str, int] = {}              # episode id -> index in outcomes
        repair_fails = 0

        def note(eid: str, ok: bool) -> None:
            """One verdict per episode: a run that wrote verifier_ok + success + confirm_yes rows is one success, and a
            run with a correction + a fail row is one failure. A failure in an episode always wins."""
            if eid and eid in slot:
                if not ok:
                    outcomes[slot[eid]] = False
                return
            if eid:
                slot[eid] = len(outcomes)
            outcomes.append(ok)

        for r in rows:
            kind, pol, w = r["kind"], r["polarity"], float(r["weight"])
            eid = r.get("episode_id", "") or ""
            if kind == "repair_ok":
                outcomes, repair_fails, slot = [], 0, {}
                continue
            if kind == "repair_applied":            # a new revision starts a fresh record; the old failures were its parent's
                outcomes, slot = [], {}
                continue
            if kind == "repair_fail":
                repair_fails += 1
                continue
            clean = not self._tainted_episode(eid, cache)
            if pol > 0 and w >= 1 and clean and kind in SUCCESS_KINDS | {""}:
                days.add(_day(r["at"]))
                note(eid, True)
            if pol > 0 and clean and kind in SAVE_KINDS:
                saves += 1
            if pol < 0 and w >= 0.5:
                note(eid, False)
            if kind == "correction":
                corr += 1
        # successes = distinct clean episodes that ended well (a failed episode is not a success)
        succ = sum(1 for ok in outcomes if ok)
        consec = 0
        for ok in reversed(outcomes):
            if ok:
                break
            consec += 1
        last = outcomes[-RATE_WINDOW:]
        return {"successes": succ, "days": len(days), "corrections": corr, "saves": saves, "consec_fail": consec,
                "recent_n": len(last), "recent_rate": (sum(last) / len(last)) if last else 1.0,
                "repair_fails": repair_fails, "n": len(rows)}

    # ---------------------------------------------------------------- the decision
    def evaluate(self, item: Item, now: float | None = None, evidence: list[dict] | None = None) -> Status | None:
        """The status this item should move to, or None to stay. Pure decision, writes nothing."""
        if item is None:
            return None
        now = now if now is not None else self.L.clock()
        st = Status(item.status)
        if st in (Status.quarantine, Status.disabled, Status.tombstone, Status.archived) or item.superseded_by:
            return None                                   # only a user action leaves these
        s = self.stats(item, evidence)

        if st == Status.candidate:
            if item.trust <= Trust.EXTERNAL:
                return None
            return Status.probation if s["saves"] >= 1 else None

        if st == Status.probation:
            if not item.pinned and s["consec_fail"] >= SUSPECT_CONSECUTIVE:
                return Status.suspect
            if item.trust <= Trust.EXTERNAL:
                return None                               # T0 content never becomes active by use
            if s["corrections"] or s["consec_fail"]:
                return None
            if (s["successes"] >= int(self._th("promote_active_uses", 3)) and s["days"] >= 2
                    and self._conf(item, now) >= self.conf_required()):
                return Status.active
            if (item.kind == Kind.skill and self._deterministic(item)
                    and s["successes"] >= int(self._th("replay_min_successes", 2))):
                return Status.active
            return None

        if st == Status.active:
            if item.pinned:
                return None
            if s["consec_fail"] >= SUSPECT_CONSECUTIVE:
                return Status.suspect
            if s["recent_n"] >= RATE_MIN_SAMPLE and s["recent_rate"] < SUSPECT_RATE:
                return Status.suspect
            return None

        if st == Status.suspect:
            if item.pinned:
                return None
            if s["repair_fails"] >= REPAIR_FAILS_TO_ARCHIVE:
                return Status.archived
            last = item.last_used or item.created or now
            if now - last >= UNUSED_DAYS_TO_ARCHIVE * DAY:
                return Status.archived
            rows = self._rows(item.id) if evidence is None else evidence
            if rows and rows[-1]["kind"] == "repair_ok":
                return Status.probation                   # repaired: it has to earn active again
            return None
        return None

    @staticmethod
    def _deterministic(item: Item) -> bool:
        post = (item.body or {}).get("postcondition") if isinstance(item.body, dict) else None
        return isinstance(post, dict) and bool(post.get("kind")) and str(post["kind"]).lower() not in NONDETERMINISTIC_POST

    # ---------------------------------------------------------------- applying moves
    def apply(self, item_id: str, new: Status, reason: str = "", actor: str = "promote") -> Item | None:
        """Move one item if (current, new) is an allowed move. Idempotent; returns the saved item or None.
        This public form never leaves quarantine or the archive: only user_accept / restore (which check the turn) do."""
        return self._apply(item_id, new, reason, actor, user=False)

    def _apply(self, item_id: str, new: Status, reason: str, actor: str, user: bool) -> Item | None:
        with self.store.lock:
            it = self.store.get(item_id)
            if it is None or it.status == new or (it.status, new) not in ALLOWED:
                return None
            if (it.status, new) in USER_ONLY and not user:
                return None                                # the user is the only way out of quarantine / the archive
            if user and actor != "user":
                actor = "user"
            saved = self.store.set_status(item_id, new, actor, reason or f"{it.status.value} -> {new.value}")
        if saved is not None:
            with contextlib.suppress(Exception):
                self.L.emit("on_item_change", item=saved, op="STATUS")
        return saved

    def evaluate_apply(self, item_id: str, now: float | None = None) -> Status | None:
        it = self.store.get(item_id)
        new = self.evaluate(it, now) if it else None
        if new is None:
            return None
        return new if self.apply(item_id, new, self._why(it, new)) else None

    def _why(self, it: Item, new: Status) -> str:
        s = self.stats(it)
        return (f"{it.status.value} -> {new.value}: {s['successes']} ok on {s['days']} day(s), "
                f"{s['corrections']} correction(s), {s['consec_fail']} fail in a row")

    def sweep(self, ids: list[str] | None = None, now: float | None = None) -> dict[str, str]:
        """Evaluate and apply for the given ids (default: every live item). Moves that chain (candidate -> probation
        -> active) happen one step per call, so a single event can never fast-track an item."""
        now = now if now is not None else self.L.clock()
        items = [self.store.get(i) for i in ids] if ids is not None else self.store.find(status=list(LIVE), limit=100000)
        moved: dict[str, str] = {}
        with self.store.batch("promote"):
            for it in items:
                if it is None:
                    continue
                try:
                    new = self.evaluate(it, now)
                    if new is not None and self.apply(it.id, new, self._why(it, new)):
                        moved[it.id] = new.value
                except Exception:  # noqa: BLE001  one bad item must not stop the sweep
                    self.L._err("promote.sweep")
        return moved

    # ---------------------------------------------------------------- user-driven moves
    def user_accept(self, item_id: str, ctx: Any) -> Item | None:
        """quarantine -> candidate. Needs a clean user turn: a tainted or model/system ctx is refused."""
        if not _is_user(ctx):
            return None
        return self._apply(item_id, Status.candidate, "accepted by user", "user", user=True)

    def confirm_save(self, item_id: str, ctx: Any) -> Item | None:
        """'yes, save that': candidate -> probation, recorded as evidence. Needs a clean user turn."""
        if not _is_user(ctx):
            return None
        it = self.store.get(item_id)
        if it is None or it.status != Status.candidate or it.trust <= Trust.EXTERNAL:
            return None
        self.store.add_evidence(item_id, getattr(ctx, "episode_id", ""), 1, 2.0, "confirm_save")
        return self._apply(item_id, Status.probation, "user said yes, save that", "user", user=True)

    def restore(self, item_id: str, ctx: Any) -> Item | None:
        """archived -> probation, so it has to earn active again. User only; superseded items stay archived."""
        if not _is_user(ctx):
            return None
        it = self.store.get(item_id)
        if it is None or it.status != Status.archived or it.superseded_by:
            return None
        return self._apply(item_id, Status.probation, "restored by user", "user", user=True)

    # ---------------------------------------------------------------- events
    def on_episode_judged(self, L: Any, **kw: Any) -> None:
        ids = list(kw.get("item_ids") or [])
        ep = kw.get("episode")
        ctx = kw.get("ctx")
        if ctx is not None:
            ids += list(getattr(ctx, "used_item_ids", []) or [])
        if ep is not None:
            if getattr(ep, "skill_used", None):
                ids.append(ep.skill_used)
            ids += list((getattr(ep, "meta", {}) or {}).get("item_ids", []) or [])
        if kw.get("episode_id") and not ids:
            e = self.store.get_episode(kw["episode_id"])
            ids += [e.skill_used] if e and e.skill_used else []
        ids = list(dict.fromkeys(i for i in ids if i))
        if ids:
            self.sweep(ids)

    def on_task_end(self, L: Any, **kw: Any) -> None:
        self.on_episode_judged(L, ctx=kw.get("ctx"))

    def on_idle(self, L: Any, **kw: Any) -> None:
        if self.L.mode == "off":
            return
        now = self.L.clock()
        if now - float(self.store.kv_get("promote.last_sweep", 0) or 0) >= SWEEP_EVERY:
            self.store.kv_set("promote.last_sweep", now)
            self.sweep(now=now)
        if now - float(self.store.kv_get("promote.last_audit", 0) or 0) >= AUDIT_EVERY:
            self.store.kv_set("promote.last_audit", now)
            audit(self.store, L=self.L, now=now)

    # ---------------------------------------------------------------- audit
    def audit(self, now: float | None = None, quarantine: bool = True) -> AuditReport:
        return audit(self.store, L=self.L, now=now, quarantine=quarantine)

    def last_report(self) -> dict | None:
        return self.store.kv_get("promote.last_report")


# ================================================================ audit
def _secret_kinds(text: str, L: Any = None) -> list[str]:
    kinds: set[str] = set()
    with contextlib.suppress(Exception):
        for f in builtin_secret_scan(text) or []:
            kinds.add(str(getattr(f, "kind", None) or (f[0] if isinstance(f, (tuple, list)) else "secret")))
    svc = None
    with contextlib.suppress(Exception):
        svc = L._services.get("secrets_guard") if L is not None else None
    if svc is None:
        with contextlib.suppress(Exception):
            from . import secrets_guard as svc  # type: ignore[no-redef]
    with contextlib.suppress(Exception):
        for f in svc.scan(text) or []:
            kinds.add(str(getattr(f, "kind", "secret")))
    return sorted(kinds)


def _redactor(L: Any = None):
    svc = None
    with contextlib.suppress(Exception):
        svc = L._services.get("secrets_guard") if L is not None else None
    if svc is None:
        with contextlib.suppress(Exception):
            from . import secrets_guard as svc  # type: ignore[no-redef]
    fn = getattr(svc, "redact", None)
    return fn if callable(fn) else (lambda s: "[redacted]" if _secret_kinds(s) else s)


def _risk_of(step: dict, L: Any) -> Risk:
    action = {"do": step.get("do"), **(step.get("args") or {})}
    risk = builtin_classify_action(action)
    with contextlib.suppress(Exception):
        svc = L._services.get("risk") if L is not None else None
        got = svc.classify_action(action) if svc is not None and hasattr(svc, "classify_action") else None
        if got is not None:
            risk = risk_max(risk, Risk(got))
    return risk


def _find_cycles(live: dict[str, Item], edges: list[tuple[str, str]]) -> list[list[str]]:
    """Strongly connected components with a loop (size > 1 or a self-call), by iterative Tarjan."""
    adj: dict[str, list[str]] = {}
    for p, c in edges:
        if p in live and c in live:
            adj.setdefault(p, []).append(c)
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on: set[str] = set()
    stack: list[str] = []
    out: list[list[str]] = []
    counter = 0
    for root in sorted(adj):
        if root in index:
            continue
        work = [(root, 0)]
        while work:
            v, i = work.pop()
            if i == 0:
                index[v] = low[v] = counter
                counter += 1
                stack.append(v)
                on.add(v)
            nbrs = adj.get(v, [])
            for j in range(i, len(nbrs)):
                w = nbrs[j]
                if w not in index:
                    work.append((v, j + 1))
                    work.append((w, 0))
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            else:
                if low[v] == index[v]:
                    comp = []
                    while True:
                        w = stack.pop()
                        on.discard(w)
                        comp.append(w)
                        if w == v:
                            break
                    if len(comp) > 1 or v in adj.get(v, []):
                        out.append(comp)
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[v])
    return out


def audit(store: Any, *, L: Any = None, now: float | None = None, quarantine: bool = True,
          fire_limit: int = FIRE_LIMIT_HOUR) -> AuditReport:
    """Check the learning database invariants; quarantine (and redact, for secrets) offenders. Never raises."""
    if L is None:
        with contextlib.suppress(Exception):
            from .core import get
            L = get()
    now = now if now is not None else (L.clock() if L is not None else time.time())
    rep = AuditReport(at=now)
    flagged: dict[str, tuple[str, str]] = {}               # item id -> (invariant, detail) first reason wins

    def flag(inv: str, target: str, detail: str, action: str = "quarantined") -> None:
        rep.findings.append(AuditFinding(inv, target, detail, action))
        if action == "quarantined":
            flagged.setdefault(target, (inv, detail))

    items: list[Item] = []
    for st in Status:
        with contextlib.suppress(Exception):
            items += store.find(status=st, limit=1000000)
    rep.scanned = len(items)
    live = {i.id: i for i in items if i.status in LIVE}
    redact = _redactor(L)

    # 1. provenance, 2. trust
    for it in live.values():
        if not (it.source or "").strip() and not (isinstance(it.body, dict) and it.body.get("provenance")):
            flag("provenance", it.id, "item has no source/provenance")
        if it.status in (Status.active, Status.probation) and it.trust <= Trust.EXTERNAL:
            flag("external_trust", it.id, f"{it.status.value} item with EXTERNAL (T0) trust")

    # 3. secrets in items (every status, tombstones included)
    for it in items:
        kinds = _secret_kinds(_blob(it), L)
        if not kinds:
            continue
        rep.findings.append(AuditFinding("secrets", it.id, "secret-looking text: " + ", ".join(kinds),
                                         "quarantined" if it.status in LIVE else "redacted"))
        if quarantine:
            clean = it.replace(text=redact(it.text), trigger_norm=redact(it.trigger_norm),
                               body=_walk_redact(it.body, redact),
                               status=Status.quarantine if it.status in LIVE else it.status)
            with store.batch("audit"):
                store.put(clean, "audit", "secret redacted by audit")
            if it.status in LIVE:
                flagged.setdefault(it.id, ("secrets", "secret redacted"))
                live.pop(it.id, None)
                _record_quarantine(store, clean, "secrets", "secret redacted by audit", redact, record_only=True)
                rep.quarantined.append(it.id)

    # 4. cycles among live skills
    for _ in range(50):
        with store.lock:
            edges = [(r[0], r[1]) for r in store.db.execute("SELECT parent_id,child_id FROM edges WHERE relation='calls'")]
        cycles = _find_cycles({k: v for k, v in live.items() if v.kind == Kind.skill}, edges)
        if not cycles:
            break
        comp = cycles[0]
        victim = max((live[i] for i in comp), key=lambda i: (i.created, i.id))
        flag("cycle", victim.id, "skill is part of a call cycle: " + " -> ".join(sorted(comp)))
        live.pop(victim.id)

    # 5. risky steps in auto-replay skills
    for it in list(live.values()):
        if it.kind != Kind.skill or not isinstance(it.body, dict):
            continue
        auto = it.status == Status.active or bool(it.body.get("auto_replay") or it.body.get("autoreplay"))
        if not auto:
            continue
        worst = Risk.never_replay if it.body.get("risk_cache") == "never_replay" else Risk.safe
        for s in it.body.get("steps") or []:
            if isinstance(s, dict) and s.get("do"):
                worst = risk_max(worst, _risk_of(s, L))
        flagged_auto = bool(it.body.get("auto_replay") or it.body.get("autoreplay"))
        if worst == Risk.never_replay or (worst == Risk.confirm and flagged_auto):
            flag("risky_autoreplay", it.id, f"auto-replay skill has {worst.value} steps")
            live.pop(it.id, None)

    # 6. abnormal firing frequency
    with store.lock:
        hot = store.db.execute("SELECT item_id,COUNT(*) FROM evidence WHERE at>=? GROUP BY item_id HAVING COUNT(*)>=?",
                               (now - 3600, fire_limit)).fetchall()
    for iid, n in hot:
        it = live.get(iid)
        if it is not None and not it.pinned:
            flag("firing_rate", iid, f"{n} uses in the last hour")

    # quarantine the flagged items
    if quarantine:
        for iid, (inv, detail) in flagged.items():
            if iid in rep.quarantined:
                continue
            it = store.get(iid)
            if it is None or it.status in (Status.quarantine, Status.tombstone):
                continue
            with store.batch("audit"):
                store.set_status(iid, Status.quarantine, "audit", f"audit: {inv}: {detail}")
            _record_quarantine(store, it, inv, detail, redact)
            rep.quarantined.append(iid)
            if L is not None:
                with contextlib.suppress(Exception):
                    L.emit("on_item_change", item=store.get(iid), op="STATUS")

    # 7. secrets in episodes and in the changelog (rewritten in place, values never reported)
    _scan_history(store, rep, redact, quarantine, L)

    with contextlib.suppress(Exception):
        store.kv_set("promote.last_report", rep.to_dict())
    return rep


def _record_quarantine(store: Any, it: Item, inv: str, detail: str, redact, record_only: bool = False) -> None:
    """One pending quarantine row per item, so it shows in the review queue; text is redacted and clipped."""
    with contextlib.suppress(Exception):
        for q in store.quarantine_list("pending", 2000):
            if (q.get("provenance") or {}).get("item_id") == it.id:
                return
        store.quarantine_add({"kind": it.kind.value, "text": redact(it.text)[:200], "scope": it.scope, "item_id": it.id},
                             {"source": "audit", "invariant": inv, "item_id": it.id, "trust": int(it.trust)},
                             f"{inv}: {detail}")


def _scan_history(store: Any, rep: AuditReport, redact, quarantine: bool, L: Any) -> None:
    with contextlib.suppress(Exception), store.lock:
        for eid, req in store.db.execute("SELECT id,request FROM episodes").fetchall():
            kinds = _secret_kinds(req or "", L)
            if kinds:
                rep.findings.append(AuditFinding("secrets", f"episode:{eid}", "secret in request: " + ", ".join(kinds),
                                                 "redacted"))
                if quarantine:
                    store.db.execute("UPDATE episodes SET request='[redacted]' WHERE id=?", (eid,))
        for eid, idx, data in store.db.execute("SELECT episode_id,idx,data FROM steps").fetchall():
            kinds = _secret_kinds(data or "", L)
            if kinds:
                rep.findings.append(AuditFinding("secrets", f"episode:{eid}", "secret in step: " + ", ".join(kinds),
                                                 "redacted"))
                if quarantine:
                    try:
                        new = json.dumps(_walk_redact(json.loads(data), redact), ensure_ascii=False)
                    except ValueError:
                        new = json.dumps({"redacted": True})
                    store.db.execute("UPDATE steps SET data=? WHERE episode_id=? AND idx=?", (new, eid, idx))
        for cid, before, after in store.db.execute(
                "SELECT id,before,after FROM changelog WHERE before IS NOT NULL OR after IS NOT NULL "
                "ORDER BY id DESC LIMIT 2000").fetchall():
            kinds = _secret_kinds(_item_json_blob(before) + "\n" + _item_json_blob(after), L)
            if kinds:
                rep.findings.append(AuditFinding("secrets", f"changelog:{cid}", "secret in history: " + ", ".join(kinds),
                                                 "redacted"))
                if quarantine:
                    store.db.execute("UPDATE changelog SET before=NULL, after=NULL, undone=2 WHERE id=?", (cid,))


# ================================================================ module API
def _learner() -> Any:
    from .core import get
    return get()


def evaluate(item: Item, now: float | None = None) -> Status | None:
    """The status `item` should move to, or None. Uses the process learner (core.get())."""
    L = _learner()
    svc = L.service("promote")
    svc = svc if isinstance(svc, Promote) else Promote(L)
    return svc.evaluate(item, now)


def register(L: Any) -> None:
    p = Promote(L)
    L.register_service("promote", p)
    try:
        L.on("on_episode_judged", p.on_episode_judged, 60)
    except ValueError:                              # core has no such event yet: judged = the task ended
        L.on("on_task_end", p.on_task_end, 60)
    L.on("on_idle", p.on_idle, 60)
