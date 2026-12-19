"""replay: run a planned learned skill/rule without the model.

execute(plan, ctx, host) walks plan.steps one by one through host.run_action (in nimbusd that is Task.act, so
the gate runs again per step). It never plans or repairs; on the first failure it stops and returns the partial
progress so the model can take over with a hint.

Safety:
  - plan risk (and a fresh per-step risk check) of never_replay is refused outright, nothing runs
  - plan risk >= confirm runs only after host.confirm approved the FULL expanded step list
  - ctx.replay is set before any step, so the core gate treats every step as replayed
  - a step that raises, returns a FAILED / "said no" result, times out, or fails verify.step_expect aborts

Services used (all optional; a missing one is a pass):
  verify.step_expect(step, host, context)   -> VerifyResult (ok False = fail; True/None = pass), run after each step
  verify.check(expect, host, context)       -> VerifyResult, run once after the last step for the item's
                                               body["post"] / body["postcondition"] expectation
  verify.postcondition(plan, host, context) -> optional extra hook, same result rules
  skills.mark_used(item_id, ok, episode_id)
Events: on_replay_fail(ctx, match=None, item_ids, step_idx, error, done_steps)
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from .core import Plan, Risk, risk_max

STEP_TIMEOUT = 30.0
MAX_STEP_TIMEOUT = 120.0
_FAIL_MARKERS = ("FAILED", "said no", "blocked", "refused")


@dataclass
class ReplayResult:
    ok: bool
    done_steps: int = 0
    failed_idx: int | None = None
    error: str | None = None
    said: str = ""
    refused: bool = False          # nothing ran: never_replay, or the user declined the confirmation
    results: list = field(default_factory=list)

    @property
    def hint(self) -> str | None:
        """Text for the model fallback prompt, or None when replay succeeded or never started."""
        if self.ok or self.failed_idx is None:
            return None
        ran = f"Steps 1-{self.done_steps} already ran." if self.done_steps else "No steps ran before it."
        return f"A learned shortcut failed at step {self.failed_idx + 1}: {self.error}. {ran}"


def _clip(s: Any, n: int = 200) -> str:
    return str(s)[:n]


def _describe(step: dict) -> str:
    args = step.get("args") or {k: v for k, v in step.items() if k not in ("do", "expect", "annot")}
    bits = ", ".join(f"{k}={_clip(v, 60)}" for k, v in args.items())
    return f"{step.get('do')}({bits})"


def _step_timeout(step: dict, default: float) -> float:
    t = step.get("timeout")
    if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0:
        return min(float(t), MAX_STEP_TIMEOUT)
    return default


class Replay:
    def __init__(self, learner, step_timeout: float = STEP_TIMEOUT) -> None:
        self.L = learner
        self.step_timeout = step_timeout

    # ------------------------------------------------------------ helpers
    def _svc(self, name: str, method: str, *a, **kw):
        try:
            fn = getattr(self.L.service(name), method, None)
            return fn(*a, **kw) if callable(fn) else None
        except Exception as e:  # noqa: BLE001
            self.L._err(f"replay.{name}.{method}") if hasattr(self.L, "_err") else None
            return f"{name}.{method} raised {type(e).__name__}"

    @staticmethod
    def _verdict(v) -> str | None:
        """None = pass (True, None or unknown); a reason string = fail (False, a str, or VerifyResult.ok False)."""
        if v is None or v is True:
            return None
        if isinstance(v, str):
            return v or "failed"
        ok = getattr(v, "ok", v)
        if ok is False:
            return _clip(getattr(v, "evidence", "") or "expectation not met", 160)
        return None

    def _post_checks(self, ctx, plan, ids, host) -> str | None:
        context = {"episode_id": getattr(ctx, "episode_id", "")}
        bad = self._verdict(self._svc("verify", "postcondition", plan, host, context))
        if bad:
            return bad
        for iid in ids:
            try:
                it = self.L.store.get(iid)
            except Exception:  # noqa: BLE001
                it = None
            post = ((it.body or {}).get("post") or (it.body or {}).get("postcondition")) if it else None
            if post:
                bad = self._verdict(self._svc("verify", "check", post, host, context))
                if bad:
                    return bad
        return None

    def _action(self, step: dict) -> dict:
        return self.L.action_of(step) if "do" in step and "args" in step else {k: v for k, v in step.items()
                                                                                if k not in ("expect", "annot", "timeout")}

    def _step_risk(self, action: dict) -> Risk:
        try:
            return self.L._risk_of(action)
        except Exception:  # noqa: BLE001
            return Risk.confirm   # unknown means ask

    @staticmethod
    def _failed(result: Any) -> str | None:
        r = "" if result is None else str(result)
        return r if any(m in r for m in _FAIL_MARKERS) else None

    def _run_step(self, host, action: dict, timeout: float) -> tuple[bool, Any]:
        """(finished, result_or_exception). finished False = timed out (the worker is abandoned)."""
        box: dict = {}

        def work() -> None:
            try:
                box["r"] = host.run_action(action)
            except BaseException as e:  # noqa: BLE001
                box["e"] = e
        t = threading.Thread(target=work, daemon=True, name="nimbus-replay-step")
        t.start()
        t.join(timeout)
        if t.is_alive():
            return False, None
        return True, box.get("e") if "e" in box else box.get("r")

    def _fail(self, ctx, item_ids, idx: int, done: int, error: str, results: list) -> ReplayResult:
        error = _clip(error)
        for iid in item_ids:
            self._svc("skills", "mark_used", iid, False, getattr(ctx, "episode_id", "") or "")
        try:
            self.L.emit("on_replay_fail", ctx=ctx, match=None, item_ids=list(item_ids), step_idx=idx, error=error,
                        done_steps=done)
        except Exception:  # noqa: BLE001
            pass
        return ReplayResult(False, done, idx, error, "", False, results)

    # ------------------------------------------------------------ API
    def execute(self, plan: Plan, ctx, host=None, *, item_ids: list[str] | None = None,
                should_stop: Callable[[], bool] | None = None) -> ReplayResult:
        host = host or self.L.host
        steps = list(plan.steps or [])
        if not steps:
            return ReplayResult(False, 0, None, plan.reason or "nothing to replay", refused=True)
        ids = list(item_ids if item_ids is not None else (getattr(ctx, "used_item_ids", None) or []))
        actions = [self._action(s) for s in steps]
        risk = plan.risk
        for a in actions:
            risk = risk_max(risk, self._step_risk(a))
        if risk == Risk.never_replay:
            return ReplayResult(False, 0, None, "a step is too risky to replay without the model", refused=True)
        if risk != Risk.safe and ctx is not None and getattr(ctx, "tainted", False):
            return ReplayResult(False, 0, None, "turn is tainted: risky replay refused", refused=True)
        if risk != Risk.safe:
            listing = "; ".join(f"{i + 1}. {_describe(s)}" for i, s in enumerate(steps))
            try:
                approved = bool(host.confirm(f"Replay {len(steps)} learned step(s)? {listing}"))
            except Exception:  # noqa: BLE001
                approved = False
            if not approved:
                return ReplayResult(False, 0, None, "not confirmed", refused=True)
        if ctx is not None:
            ctx.replay = True
        results: list = []
        epid = getattr(ctx, "episode_id", "") or ""
        for i, (step, action) in enumerate(zip(steps, actions)):
            if should_stop is not None and should_stop():
                # the user stopped it: not the skill's fault, so no failure evidence and no on_replay_fail
                return ReplayResult(False, i, i, "stopped", "", False, results)
            finished, out = self._run_step(host, action, _step_timeout(step, self.step_timeout))
            if not finished:
                return self._fail(ctx, ids, i, i, f"{action.get('do')} timed out", results)
            if isinstance(out, BaseException):
                return self._fail(ctx, ids, i, i, f"{action.get('do')} raised {type(out).__name__}: {out}", results)
            failed = self._failed(out)
            results.append(_clip(out, 300))
            if failed:
                return self._fail(ctx, ids, i, i, failed, results)
            bad = self._verdict(self._svc("verify", "step_expect", step, host, {"result": out, "episode_id": epid}))
            if bad:
                return self._fail(ctx, ids, i, i, f"step {i + 1}: {bad}", results)
            try:
                host.emit_step(f"learned step {i + 1}/{len(steps)}: {action.get('do')}")
            except Exception:  # noqa: BLE001
                pass
        bad = self._post_checks(ctx, plan, ids, host)
        if bad:
            n = len(steps)
            return self._fail(ctx, ids, n - 1, n, f"postcondition: {bad}", results)
        for iid in ids:
            self._svc("skills", "mark_used", iid, True, epid)
        said = next((r for r in reversed(results) if r and r.strip().lower() != "ok"), "")
        return ReplayResult(True, len(steps), None, None, said, False, results)


def execute(plan: Plan, ctx, host=None, learner=None, **kw) -> ReplayResult:
    """Module-level convenience: uses the registered service of `learner` (or core.get())."""
    from .core import get
    L = learner or get()
    svc = L.service("replay")
    if not isinstance(svc, Replay):
        svc = Replay(L)
    return svc.execute(plan, ctx, host, **kw)


def register(L) -> None:
    L.register_service("replay", Replay(L))
