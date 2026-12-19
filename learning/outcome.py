"""outcome: episode verdicts. Decides whether a finished turn worked, then writes evidence on the items it used.

The model never judges itself. Only deterministic things count: verifier results, the user's own signals, and the
daemon's own step/exit flags.

    judge(episode, signals, verify_results) -> Outcome(label, evidence, confidence, reason)
    label: success | fail | stopped | corrected | unknown

PRECEDENCE (first rule that applies wins the label)
  1. stop            The user interrupted. A half-run task cannot be judged by its postcondition.      -> stopped
  2. verify fail     A definite deterministic failure beats every positive signal.                       -> fail
  3. verify pass     Deterministic success. Only a strong user negative can veto it: a machine check
                     is Nimbus's own guess at "done", the user is the ground truth.                      -> success / corrected
  4. feedback ladder (verifier unknown): strong_neg "no I meant" / undo / confirm_no -> corrected;
                     fail -> fail; strong_pos -> success; weak_pos -> success (low confidence).
                     Any negative beats any positive ("failure is the safer error").
  5. daemon flags    Outcome string and per-step ok flags. Weak and capped at 0.25 weight unless a skill was
                     replayed (a replay's step flags are deterministic).
  6. nothing known                                                                                    -> unknown
Ambiguous signals (ask=True: bare "no", rephrase, not yet confirmed by the user) never decide anything.

EVIDENCE (weights are the confidence table: confirm +2, verifier +1, weak +0.25, correction -3, verifier fail -1,
undo/stop -0.5). Every item in ctx.used_item_ids gets a row per signal, EXCEPT stop and undo, which blame only the
item behind the last action. Rows already written by core.feedback / corrections for the same (item, episode,
kind) are never written twice. A 'yes' to a confirm is evidence only (+2 on the items used) and is never turned
into a rule: this module never calls propose(), never writes an item, never changes risk or the gate.
Episodes that read untrusted content (tainted) never earn positive evidence; negative evidence still applies.

Lifecycle: on_task_end judges and closes the episode (meta["outcome"], meta["closed"]) and emits
on_episode_judged(ctx, episode, outcome, revised). A correction/stop/undo that arrives after the episode ended
(<= the corrections window) re-judges it and emits again with revised=True.

Service (L.service("outcome")): judge, record_verify, record_signal, outcome_of, last_item_ids, WEIGHTS.
Steps may name the item that produced them ("item" / "item_id" / "via") to sharpen last-action attribution.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Iterable

from .core import Episode, Kind, Signal, builtin_secret_scan

LABELS = ("success", "fail", "stopped", "corrected", "unknown")
# the confidence table: kind -> (polarity, weight). Same kind names as core.feedback so rows dedupe.
WEIGHTS: dict[str, tuple[int, float]] = {
    "confirm_yes": (1, 2.0), "verifier_ok": (1, 1.0), "success": (1, 1.0), "weak_ok": (1, 0.25),
    "correction": (-1, 3.0), "verifier_fail": (-1, 1.0), "confirm_no": (-1, 1.0), "undo": (-1, 0.5),
    "stop": (-1, 0.5), "esc": (-1, 0.5), "fail": (-1, 1.0)}
WEAK_CAP = 0.25            # evidence weight when only the daemon's own flags speak
FAIL_OUTCOMES = {"fail", "failed", "error", "errored", "exception", "timeout", "timed_out", "refused", "blocked"}
OK_OUTCOMES = {"ok", "success", "done", "completed", "complete"}
LATE_WINDOW_S = 60.0       # a signal on an already-closed episode can still revise it this long
STATE_CAP = 60
NOTE_MAX = 120


@dataclass(frozen=True)
class Outcome:
    label: str
    evidence: list = field(default_factory=list)   # dicts: kind, polarity, weight, scope(all|last), source, note
    confidence: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict:
        return {"label": self.label, "confidence": round(self.confidence, 3), "reason": self.reason,
                "evidence": [dict(e) for e in self.evidence]}


# ---------------------------------------------------------------- normalising inputs
def _note(s: Any) -> str:
    s = " ".join(str(s or "").split())[:NOTE_MAX]
    return "[redacted]" if s and builtin_secret_scan(s) else s


def _get(o: Any, name: str, default: Any = None) -> Any:
    return o.get(name, default) if isinstance(o, dict) else getattr(o, name, default)


def norm_verify(v: Any) -> dict | None:
    """-> {"ok": True|False|None, "note": str}; None when v is not a result at all."""
    if v is None:
        return None
    ok = v if isinstance(v, bool) else _get(v, "ok", None)
    if ok is not None and not isinstance(ok, bool):
        ok = None
    return {"ok": ok, "note": _note(_get(v, "evidence", "") or _get(v, "kind", "")) if not isinstance(v, bool) else ""}


# signal kind -> class. Classes: stop undo strong_neg weak_neg strong_pos weak_pos confirm_yes confirm_no fail ok
_CLASS = {"stop": "stop", "esc": "stop", "undo": "undo",
          "strong_neg": "strong_neg", "correction": "strong_neg", "confirmed_neg": "strong_neg", "complaint": "strong_neg",
          "weak_neg": "weak_neg", "rephrase": "weak_neg", "retry": "weak_neg",
          "strong_pos": "strong_pos", "save": "strong_pos", "success": "strong_pos", "accept": "strong_pos",
          "confirm": "strong_pos", "reuse": "weak_pos",
          "weak_pos": "weak_pos", "weak_ok": "weak_pos", "thanks": "weak_pos",
          "confirm_yes": "confirm_yes", "confirm_no": "confirm_no", "fail": "fail",
          "verifier_ok": "verifier_ok", "verifier_fail": "verifier_fail"}
# class -> (evidence kind, scope). Weights come from WEIGHTS by kind (except where noted in _spec).
_EVID = {"stop": ("stop", "last"), "undo": ("undo", "last"), "strong_neg": ("correction", "all"),
         "weak_neg": ("correction", "all"), "strong_pos": ("success", "all"), "weak_pos": ("weak_ok", "all"),
         "confirm_yes": ("confirm_yes", "all"), "confirm_no": ("confirm_no", "all"), "fail": ("fail", "all"),
         "verifier_ok": ("verifier_ok", "all"), "verifier_fail": ("verifier_fail", "all")}


def classify(sig: Any) -> tuple[str, bool] | None:
    """-> (class, ambiguous). Unknown kinds give None. ask=True signals are ambiguous: they decide nothing."""
    kind = str(_get(sig, "kind", sig if isinstance(sig, str) else "") or "").lower()
    cls = _CLASS.get(kind)
    if cls is None:
        return None
    return cls, bool(_get(sig, "ask", False)) and not _get(sig, "applied", False) and cls in ("weak_neg", "strong_neg")


def _spec(cls: str, source: str, note: str = "") -> dict:
    kind, scope = _EVID[cls]
    pol, w = WEIGHTS[kind]
    if cls == "weak_neg":
        w = 1.0
    return {"kind": kind, "polarity": pol, "weight": w, "scope": scope, "source": source, "note": _note(note)}


def _is_tainted(episode: Any) -> bool:
    return bool(_get(episode, "tainted", False))


# ---------------------------------------------------------------- judge (pure)
def judge(episode: Any, signals: Iterable[Any] | None = None, verify_results: Iterable[Any] | None = None) -> Outcome:
    """Deterministic verdict. Never calls a model, never touches the store. See the module docstring for the order."""
    sigs = []
    for s in signals or []:
        c = classify(s)
        if c is not None:
            sigs.append((c[0], c[1], s))
    hard = [r for r in (norm_verify(v) for v in (verify_results or [])) if r is not None]
    for c, _amb, s in sigs:                                  # verifier verdicts that arrived as feedback kinds
        if c in ("verifier_ok", "verifier_fail"):
            hard.append({"ok": c == "verifier_ok", "note": ""})
    sigs = [x for x in sigs if x[0] not in ("verifier_ok", "verifier_fail")]
    v_fail = [r for r in hard if r["ok"] is False]
    v_pass = [r for r in hard if r["ok"] is True]
    live = [(c, s) for c, amb, s in sigs if not amb]
    by = {}
    for c, s in live:
        by.setdefault(c, []).append(s)
    tainted = _is_tainted(episode)
    ev: list[dict] = []

    def add(cls: str, source: str, note: str = "") -> None:
        spec = _spec(cls, source, note)
        if tainted and spec["polarity"] > 0:
            return                                         # untrusted content never earns positive evidence
        if not any(e["kind"] == spec["kind"] and e["scope"] == spec["scope"] for e in ev):
            ev.append(spec)

    def user_signals() -> None:
        for cls in ("stop", "undo", "strong_neg", "weak_neg", "confirm_no", "fail", "strong_pos", "weak_pos"):
            if cls in by:
                add(cls, "user", _get(by[cls][0], "text", ""))

    def extras() -> None:
        # a 'yes' to a confirm is evidence on the items used; it never decides the label and never becomes a rule
        if "confirm_yes" in by:
            add("confirm_yes", "user", "approved a confirmation")

    # 1. stop
    if "stop" in by:
        user_signals(); extras()
        if v_fail:
            add("verifier_fail", "verify", v_fail[0]["note"])
        return Outcome("stopped", ev, 0.9, "user stopped the task")
    # 2. verify fail
    if v_fail:
        add("verifier_fail", "verify", v_fail[0]["note"])
        user_signals(); extras()
        return Outcome("fail", ev, 0.9, "verifier failed")
    # 3. verify pass (a strong user negative can veto)
    if v_pass:
        negs = [c for c in ("strong_neg", "undo", "confirm_no", "weak_neg") if c in by]
        add("verifier_ok", "verify", v_pass[0]["note"])
        user_signals(); extras()
        if negs:
            return Outcome("corrected", ev, 0.8, "verifier passed but the user disagreed")
        return Outcome("success", ev, 0.97 if ("strong_pos" in by or "weak_pos" in by) else 0.9, "verifier passed")
    # 4. feedback ladder
    user_signals(); extras()
    if "strong_neg" in by:
        return Outcome("corrected", ev, 0.95, "user corrected it")
    if "undo" in by:
        return Outcome("corrected", ev, 0.7, "user undid it")
    if "confirm_no" in by:
        return Outcome("corrected", ev, 0.6, "user declined the confirmation")
    if "fail" in by:
        return Outcome("fail", ev, 0.85, "reported failure")
    if "weak_neg" in by:
        return Outcome("corrected", ev, 0.5, "user pushed back")
    if "strong_pos" in by:
        return Outcome("success", ev, 0.85, "user approved")
    if "weak_pos" in by:
        return Outcome("success", ev, 0.5, "user thanked")
    # 5. the daemon's own flags (deterministic, weak)
    out = str(_get(episode, "outcome", "") or "").lower()
    steps = list(_get(episode, "steps", None) or [])
    replayed = bool(_get(episode, "skill_used", None))
    cap = (lambda w: w) if replayed else (lambda w: min(w, WEAK_CAP))
    failed_steps = [s for s in steps if isinstance(s, dict) and s.get("ok") is False]
    if out in FAIL_OUTCOMES:
        spec = _spec("fail", "daemon", out)
        spec["weight"] = cap(spec["weight"])
        return Outcome("fail", ev + [spec], 0.6 if replayed else 0.4, f"task ended {out}")
    if out in OK_OUTCOMES and steps and not failed_steps:
        if not tainted:
            spec = _spec("weak_pos", "daemon", "all steps ran without error")
            spec["weight"] = cap(spec["weight"])
            ev.append(spec)
        return Outcome("success", ev, 0.45 if replayed else 0.35, "steps ran without error")
    if failed_steps and out in OK_OUTCOMES | {""}:
        return Outcome("unknown", ev, 0.0, "a step failed but the task still ended")
    return Outcome("unknown", ev, 0.0, "nothing deterministic to judge by")


# ---------------------------------------------------------------- the service
class OutcomeService:
    WEIGHTS = WEIGHTS

    def __init__(self, L: Any) -> None:
        self.L = L
        self._state: dict[str, dict] = {}
        self._lock = threading.RLock()          # events arrive from the voice, UI and idle threads

    # -- state per live episode
    def _st(self, episode_id: str) -> dict:
        with self._lock:
            st = self._state.get(episode_id)
            if st is None:
                st = self._state[episode_id] = {"signals": [], "verify": [], "last": None, "ctx": None}
                while len(self._state) > STATE_CAP:
                    self._state.pop(next(iter(self._state)))
            return st

    def judge(self, episode: Any, signals: Iterable[Any] | None = None, verify_results: Iterable[Any] | None = None) -> Outcome:
        return judge(episode, signals, verify_results)

    def record_verify(self, ctx_or_id: Any, result: Any) -> None:
        """Other modules push deterministic results here during a turn (VerifyResult, dict or bool)."""
        eid = ctx_or_id if isinstance(ctx_or_id, str) else getattr(ctx_or_id, "episode_id", "")
        if eid and norm_verify(result) is not None:
            st = self._st(eid)
            with self._lock:
                st["verify"].append(result)

    def record_signal(self, ctx: Any, sig: Any) -> bool:
        eid = getattr(ctx, "episode_id", "") if ctx is not None else _get(sig, "episode_id", "")
        if not eid or classify(sig) is None:
            return False
        st = self._st(eid)
        with self._lock:
            st["signals"].append(sig)
        if ctx is not None:
            st["ctx"] = ctx
        return True

    # -- attribution
    def last_item_ids(self, ctx: Any, episode: Episode | None = None) -> list[str]:
        """The item(s) behind the last action only. No action yet and nothing replaying: nobody to blame."""
        used = list(getattr(ctx, "used_item_ids", None) or [])
        ep = episode or self.L._eps.get(getattr(ctx, "episode_id", "")) or \
            self.L.store.get_episode(getattr(ctx, "episode_id", ""))
        steps = list(getattr(ep, "steps", None) or [])
        for s in reversed(steps[-1:]):
            tag = s.get("item") or s.get("item_id") or s.get("via") if isinstance(s, dict) else None
            if isinstance(tag, str) and tag in used:
                return [tag]
        skills = [i for i in used if (it := self.L.store.get(i)) and it.kind == Kind.skill]
        if skills and (steps or getattr(ctx, "replay", False)):
            return [skills[-1]]
        if steps and used:
            return [used[-1]]
        return []

    def outcome_of(self, episode_id: str) -> dict | None:
        ep = self.L.store.get_episode(episode_id)
        return (ep.meta or {}).get("outcome") if ep else None

    # -- evidence
    def _has(self, item_id: str, episode_id: str, kind: str) -> bool:
        return any(r["episode_id"] == episode_id and r["kind"] == kind for r in self.L.store.evidence(item_id, 200))

    def _write(self, ctx: Any, ep: Episode, outcome: Outcome, last_ids: list[str]) -> int:
        L = self.L
        if L.mode in ("off", "observe") or getattr(ctx, "incognito", False):
            return 0
        used = list(getattr(ctx, "used_item_ids", None) or (ep.meta or {}).get("used") or [])
        n = 0
        for e in outcome.evidence:
            if e["scope"] == "last":
                ids = [i for i in last_ids if i in used or not used]
            else:
                ids = used
            for iid in ids:
                if self._has(iid, ep.id, e["kind"]):
                    continue
                L._evidence(iid, ep.id, e["polarity"], e["weight"], e["kind"])
                n += 1
        return n

    # -- verification run at the end of a task
    def _verify_results(self, ctx: Any, ep: Episode, st: dict) -> list:
        res = list(st["verify"]) + list((ep.meta or {}).get("verify") or [])
        if res or ep.tainted:
            return res
        vs = self.L.service("verify")
        if not vs:
            return res
        for iid in getattr(ctx, "used_item_ids", None) or []:
            it = self.L.store.get(iid)
            post = ((it.body or {}).get("post") or (it.body or {}).get("postcondition")) if it else None
            if post and it.kind == Kind.skill:
                try:
                    r = vs.check(post, self.L.host, {"episode_id": ep.id})
                except Exception:  # noqa: BLE001
                    continue
                if norm_verify(r) is not None:
                    res.append(r)
        return res

    # -- judging and closing
    def close(self, ctx: Any, ep: Episode, *, revised: bool = False) -> Outcome:
        L = self.L
        st = self._state.get(ep.id) or self._st(ep.id)
        stored = [s for s in ((ep.meta or {}).get("signals") or [])]
        signals = stored + st["signals"]
        verify = list((ep.meta or {}).get("verify_oks", [])) if revised else self._verify_results(ctx, ep, st)
        outcome = judge(ep, signals, verify)
        last = st["last"] or self.last_item_ids(ctx, ep)
        wrote = self._write(ctx, ep, outcome, last)
        meta = dict(ep.meta or {})
        meta["outcome"] = {**outcome.to_dict(), "at": L.clock(), "wrote": wrote, "revisions": int(
            (meta.get("outcome") or {}).get("revisions", -1)) + 1}
        meta["closed"] = True
        meta["signals"] = [{"kind": str(_get(s, "kind", s)), "ask": bool(_get(s, "ask", False)),
                            "applied": bool(_get(s, "applied", False))} for s in signals][-12:]
        meta["verify_oks"] = [r["ok"] for r in (norm_verify(v) for v in verify) if r and r["ok"] is not None][-12:]
        ep.meta = meta
        if L.mode != "off" and not getattr(ctx, "incognito", False):
            try:
                L.store.add_episode(ep)
            except Exception:  # noqa: BLE001
                L._err("outcome.add_episode")
        with self._lock:
            self._state.pop(ep.id, None)
        L.emit("on_episode_judged", ctx=ctx, episode=ep, outcome=outcome, revised=revised)
        return outcome

    # -- handlers
    def on_task_end(self, ctx: Any = None, outcome: str = "", said: str = "") -> None:
        if ctx is None or getattr(ctx, "incognito", False) or self.L.mode == "off":
            return
        ep = self.L.store.get_episode(ctx.episode_id) or Episode(ctx.episode_id, ctx.text, ctx.app, ctx.now, [], outcome,
                                                                  bool(ctx.tainted))
        ep.tainted = ep.tainted or bool(ctx.tainted)
        ep.outcome = ep.outcome or str(outcome)
        # core's feedback log carries signals that arrived mid-turn through L.feedback()
        st = self._st(ctx.episode_id)
        have = {str(_get(s, "kind", "")) for s in st["signals"]}
        for fb in ep.feedback or []:
            if isinstance(fb, dict) and fb.get("kind") not in have and classify(fb) is not None:
                # keep ask/applied: an ambiguous "no" must stay ambiguous and never become a decisive correction
                st["signals"].append({k: fb[k] for k in ("kind", "ask", "applied") if k in fb})
                have.add(fb["kind"])
        self.close(ctx, ep)

    def _late_or_buffer(self, ctx: Any, sig: Any) -> None:
        if ctx is None or not self.record_signal(ctx, sig):
            return
        ep = self.L.store.get_episode(ctx.episode_id)
        if ep is None or not (ep.meta or {}).get("closed"):
            return                                          # still running: on_task_end will judge it
        at = float((ep.meta.get("outcome") or {}).get("at", 0))
        if self.L.clock() - at > LATE_WINDOW_S:
            with self._lock:
                self._state.pop(ctx.episode_id, None)
            return
        st = self._st(ctx.episode_id)
        if classify(sig) and classify(sig)[0] in ("stop", "undo"):
            st["last"] = self.last_item_ids(ctx, ep)
        self.close(ctx, ep, revised=True)

    def on_stop(self, ctx: Any = None, **_: Any) -> None:
        if ctx is None:
            return
        st = self._st(ctx.episode_id)
        st["last"] = self.last_item_ids(ctx)                # who was acting when the user hit stop
        self._late_or_buffer(ctx, Signal("stop", 0.5, ctx.episode_id))

    def on_correction(self, ctx: Any = None, signal: Any = None, **_: Any) -> None:
        if ctx is None or signal is None:
            return
        if _get(signal, "kind", "") in ("undo",):
            self._st(ctx.episode_id)["last"] = self.last_item_ids(ctx)
        self._late_or_buffer(ctx, signal)

    def on_confirm(self, ctx: Any = None, action: Any = None, yes: bool = False, **_: Any) -> None:
        if ctx is None:
            return
        self._late_or_buffer(ctx, Signal("confirm_yes" if yes else "confirm_no", 2.0 if yes else 1.0, ctx.episode_id,
                                         _note((action or {}).get("do", "") if isinstance(action, dict) else "")))


# ---------------------------------------------------------------- event handlers (module level, one per event)
def _svc(L: Any) -> OutcomeService:
    return L.service("outcome")


def _on_task_end(L, ctx=None, outcome="", said="", **_):
    _svc(L).on_task_end(ctx, outcome, said)


def _on_stop(L, ctx=None, **_):
    _svc(L).on_stop(ctx)


def _on_correction(L, ctx=None, signal=None, **_):
    _svc(L).on_correction(ctx, signal)


def _on_confirm(L, ctx=None, action=None, yes=False, **_):
    _svc(L).on_confirm(ctx, action, yes)


def register(L: Any) -> None:
    if not isinstance(L.service("outcome"), OutcomeService):
        L.register_service("outcome", OutcomeService(L))
    L._handlers.setdefault("on_episode_judged", [])        # core request: add it to EVENTS
    L.on("on_task_end", _on_task_end, 92)                   # after trace (90) saved the richer episode, before reflect (95)
    L.on("on_stop", _on_stop, 50)
    L.on("on_correction", _on_correction, 60)
    L.on("on_confirm", _on_confirm, 50)
