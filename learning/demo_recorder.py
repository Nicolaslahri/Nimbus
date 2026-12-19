"""demo_recorder: teach by demonstration. A small state machine that records what the user does, lets them tidy it,
and turns it into ONE candidate skill that only becomes active after a single confirm card.

States: idle -> recording -> review -> saved   (cancel() from recording/review returns to idle and keeps nothing).

    rec = L.service("demo_recorder")
    s = rec.start(ctx, "post my standup")      # ctx = the user's turn; model/tainted/system turns are refused
    ... on_action events append steps while recording (only user-driven, untainted, successful, non-replayed ones)
    s.annotate(2, "pick the team channel"); s.delete_step(0); s.set_example("channel", "general")
    card = s.review()                          # dict for the UI; also moves recording -> review
    draft = s.finish(ctx)                      # Draft(kind=skill), proposed through the normal pipeline, then held
                                               # at Status.candidate until s.confirm(ctx) (the one confirm card)

Safety:
  - Secrets never sit in the session: typing into a password-like field, a `password` flag or anything the secret
    scanners flag is stored only as a placeholder ({"sensitive": True}, no text) and drop_sensitive() removes it.
    finish() always drops them first. The user must type those parts at replay time.
  - Risk is computed per step (core's classifier plus the `risk` service); the draft's risk is the maximum, and the
    gate in core still confirms or blocks risky steps on replay. Nothing here can lower it.
  - Demos are USER_DEMO trust. The recorder refuses to start or finish on a tainted or non-user turn, and ignores
    actions that came from the model, from tainted turns or from replays, so page text cannot teach a skill.
  - Replay is not owned here; param slots use core's `{name}` syntax.

Optional service: param_infer.infer(steps, name) -> [{"name":..., "example":...}] is shown as suggestions in the card
(never applied automatically). Missing or failing it is fine.
"""
from __future__ import annotations

import copy
import functools
import re
import threading
from typing import Any

from .core import (Draft, Kind, Op, Origin, Risk, Status, Trust, builtin_classify_action, builtin_secret_scan,
                   make_turn_ctx, risk_max, trust_for)

MAX_STEPS = 100
MAX_NAME = 80
MAX_NOTE = 200
STATES = ("idle", "recording", "review", "saved")
_META_DO = {"learn", "say", "done", "think", "confirm", "ask"}          # not user work; never recorded
_TYPING_DO = {"type", "type_in", "web_type", "write", "paste"}
_KEY_DO = {"key", "press", "keys"}
_USER_ORIGINS = (Origin.user_voice, Origin.user_typed, Origin.user_ui, Origin.user_demo)
_PARAM_RE = re.compile(r"[a-z][a-z0-9_]{0,23}")
_SENSITIVE_FIELD = re.compile(r"(?i)pass(?:word|code|phrase)?\b|\bpin\b|\botp\b|\bcvv\b|\bcvc\b|\bsecret\b|api[ _-]?key|"
                              r"\btoken\b|2fa|one[- ]time|security code|card number|\bssn\b")
_FIELD_KEYS = ("label", "field", "role", "input_type", "type_hint", "name", "selector", "placeholder", "target")
_RISK_RANK = {Risk.safe: 0, Risk.confirm: 1, Risk.never_replay: 2}


class DemoError(ValueError):
    """Wrong state, bad input or a rejected draft. The session is left unchanged."""


def _clip(s: Any, n: int) -> str:
    return str(s)[:n]


def _strings(v: Any, depth: int = 0):
    if depth > 6:
        return
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x, depth + 1)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x, depth + 1)


def _map_strings(v: Any, fn, depth: int = 0) -> Any:
    if depth > 6:
        return v
    if isinstance(v, str):
        return fn(v)
    if isinstance(v, dict):
        return {k: _map_strings(x, fn, depth + 1) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_map_strings(x, fn, depth + 1) for x in v]
    return v


def _locked(fn):
    @functools.wraps(fn)
    def w(self, *a, **k):
        with self._lock:
            return fn(self, *a, **k)
    return w


class DemoSession:
    def __init__(self, learner, recorder: "DemoRecorder | None" = None) -> None:
        self.L = learner
        self._rec = recorder
        self.state = "idle"
        self.name = ""
        self.app = ""
        self.steps: list[dict] = []
        self.examples: dict[str, str] = {}
        self.skipped = 0
        self.item_id: str | None = None
        self.verdict = None
        self._focus_sensitive = False
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ guards
    def _need(self, *states: str) -> None:
        if self.state not in states:
            raise DemoError(f"not allowed while {self.state} (needs {' or '.join(states)})")

    def _user_ok(self, ctx) -> None:
        if ctx is None or ctx.origin not in _USER_ORIGINS or ctx.tainted or trust_for(ctx) < Trust.USER_DEMO:
            raise DemoError("only an untainted user turn can teach by demonstration")

    def _secret(self, text: str) -> bool:
        return bool(text) and bool(builtin_secret_scan(text) or self.L._svc("secrets_guard", "scan", text, default=None))

    # ------------------------------------------------------------------ lifecycle
    @_locked
    def start(self, ctx, name: str) -> "DemoSession":
        self._need("idle")
        self._user_ok(ctx)
        if self.L.mode == "off" or ctx.incognito or self.L.incognito():
            raise DemoError("learning is off or incognito: nothing will be recorded")
        name = re.sub(r"\s+", " ", str(name or "")).strip()
        if not name or len(name) > MAX_NAME:
            raise DemoError("give the skill a short name")
        if self._secret(name):
            raise DemoError("the name looks like a secret")
        self.name, self.app = name, ctx.app or ""
        self.steps, self.examples, self.skipped, self.item_id, self.verdict = [], {}, 0, None, None
        self._focus_sensitive = False
        self.state = "recording"
        return self

    @_locked
    def cancel(self) -> bool:
        """Forget everything recorded. Nothing was written to the store, so there is nothing to undo."""
        if self.state not in ("recording", "review"):
            return False
        self._reset()
        return True

    def _reset(self) -> None:
        self.state, self.name, self.app, self.steps, self.examples = "idle", "", "", [], {}
        self.skipped, self._focus_sensitive = 0, False

    @_locked
    def resume(self) -> "DemoSession":
        self._need("review")
        self.state = "recording"
        return self

    # ------------------------------------------------------------------ recording
    def _sensitive_action(self, action: dict) -> bool:
        if action.get("password"):
            return True
        if any(self._secret(s) for s in _strings(action)):
            return True
        fields = " ".join(str(action.get(k) or "") for k in _FIELD_KEYS)
        if _SENSITIVE_FIELD.search(fields):
            return True
        if action.get("do") in _TYPING_DO and self._focus_sensitive:
            return True
        k = str(action.get("key") or action.get("keys") or "")
        return action.get("do") in _KEY_DO and len(k) == 1 and self._focus_sensitive

    @_locked
    def add_step(self, action: dict, ctx=None) -> int | None:
        """Append one demonstrated action ({"do":..., **args}). Returns its index, or None when it was ignored
        (non-user/tainted/replayed turn, failed, or a meta action)."""
        self._need("recording")
        if not isinstance(action, dict) or not isinstance(action.get("do"), str) or not action["do"]:
            raise DemoError("a step needs a 'do'")
        if ctx is not None and (ctx.origin not in _USER_ORIGINS or ctx.tainted or ctx.replay):
            self.skipped += 1
            return None
        if action["do"] in _META_DO:
            return None
        if len(self.steps) >= MAX_STEPS:
            raise DemoError(f"demo too long (max {MAX_STEPS} steps)")
        do = action["do"]
        args = copy.deepcopy({k: v for k, v in action.items() if k != "do"})
        fields = " ".join(str(args.get(k) or "") for k in _FIELD_KEYS)
        if _SENSITIVE_FIELD.search(fields) and do not in _TYPING_DO:
            self._focus_sensitive = True                       # clicked/focused a password-like field
        elif do not in _TYPING_DO and not (do in _KEY_DO and len(str(args.get("key") or args.get("keys") or "")) == 1):
            self._focus_sensitive = False
        if self._sensitive_action(action):
            self.steps.append({"do": do, "args": {}, "sensitive": True})
        else:
            self.steps.append({"do": do, "args": args})
        return len(self.steps) - 1

    @_locked
    def on_action(self, ctx, action: dict, ok: bool = True) -> int | None:
        """Event path: a missing ctx is unknown provenance, so it is never recorded (add_step is the direct UI path)."""
        if self.state != "recording" or not ok or ctx is None:
            return None
        if ctx is not None and getattr(ctx, "incognito", False):
            return None
        return self.add_step(action, ctx)

    def _idx(self, idx: int) -> int:
        if not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(self.steps):
            raise DemoError(f"no step {idx}")
        return idx

    @_locked
    def annotate(self, idx: int, text: str) -> None:
        self._need("recording", "review")
        i = self._idx(idx)
        text = re.sub(r"\s+", " ", str(text or "")).strip()
        if self._secret(text):
            raise DemoError("that note looks like a secret")
        if text:
            self.steps[i]["annot"] = _clip(text, MAX_NOTE)
        else:
            self.steps[i].pop("annot", None)

    @_locked
    def delete_step(self, idx: int) -> dict:
        self._need("recording", "review")
        return self.steps.pop(self._idx(idx))

    @_locked
    def drop_sensitive(self) -> int:
        """Remove every step that held (or would have held) a password or secret. Returns how many."""
        self._need("recording", "review")
        keep = [s for s in self.steps if not s.get("sensitive")]
        n = len(self.steps) - len(keep)
        self.steps = keep
        if n:
            self._focus_sensitive = False
        return n

    @_locked
    def set_example(self, param_name: str, value: str) -> int:
        """Turn the literal `value` in the demo into the slot {param_name}. Returns how many places it appears."""
        self._need("recording", "review")
        if not isinstance(param_name, str) or not _PARAM_RE.fullmatch(param_name):
            raise DemoError("parameter names are lowercase letters, digits and underscores")
        value = str(value if value is not None else "")
        if len(value) < 2 or len(value) > 200:
            raise DemoError("the example value must be 2 to 200 characters")
        if self._secret(value) or (_SENSITIVE_FIELD.search(value) and len(value.split()) <= 2):
            raise DemoError("that value looks like a secret")
        seen = sum(s.count(value) for st in self.steps if not st.get("sensitive") for s in _strings(st["args"]))
        if not seen:
            raise DemoError("that value does not appear in any recorded step")
        for other, v in self.examples.items():
            if other != param_name and (value in v or v in value):
                raise DemoError(f"overlaps the example for {other}")
        self.examples[param_name] = value
        return seen

    # ------------------------------------------------------------------ building
    def _bound_steps(self) -> tuple[list[dict], list[dict], list[str]]:
        warnings: list[str] = []
        order = sorted(self.examples.items(), key=lambda kv: -len(kv[1]))
        used: set[str] = set()

        def bind(s: str) -> str:
            for name, val in order:
                if val in s:
                    used.add(name)
                    s = s.replace(val, "{" + name + "}")
            return s

        out = []
        for st in self.steps:
            if st.get("sensitive"):
                out.append({"do": st["do"], "args": {}, "sensitive": True})
                continue
            args = _map_strings(copy.deepcopy(st["args"]), bind)
            step = {"do": st["do"], "args": args}
            if st.get("annot"):
                step["annot"] = st["annot"]
            out.append(step)
        params = []
        for name, val in self.examples.items():
            if name in used:
                params.append({"name": name, "example": val})
            else:
                warnings.append(f"parameter {name} no longer appears in any step and was left out")
        return out, params, warnings

    def _risk_of(self, step: dict) -> Risk:
        action = {"do": step["do"], **step["args"]}
        r = builtin_classify_action(action)
        got = self.L._svc("risk", "classify_action", action)
        if got:
            try:
                r = risk_max(r, Risk(got))
            except ValueError:
                pass
        return r

    def _summary(self, step: dict) -> str:
        if step.get("sensitive"):
            return f"{step['do']}: (hidden, you will type this yourself)"
        bits = [f"{k}={_clip(v, 40)}" for k, v in list(step["args"].items())[:3] if not isinstance(v, (dict, list))]
        return _clip(f"{step['do']} " + " ".join(bits), 100).strip()

    def _suggestions(self, steps: list[dict]) -> list[dict]:
        got = self.L._svc("param_infer", "infer", [s for s in steps if not s.get("sensitive")], self.name, default=None)
        out = []
        if isinstance(got, list):
            for g in got[:8]:
                if isinstance(g, dict) and _PARAM_RE.fullmatch(str(g.get("name", ""))) and g.get("example") and \
                        not self._secret(str(g["example"])):
                    out.append({"name": g["name"], "example": _clip(g["example"], 200)})
        return out

    @_locked
    def review(self) -> dict:
        """The review card for the UI. Calling it while recording stops the recording and moves to review."""
        self._need("recording", "review", "saved")
        if self.state == "recording":
            self.state = "review"
        steps, params, warnings = self._bound_steps()
        risk = Risk.safe
        rows = []
        for i, st in enumerate(steps):
            r = Risk.safe if st.get("sensitive") else self._risk_of(st)
            risk = risk_max(risk, r)
            rows.append({"idx": i, "do": st["do"], "summary": self._summary(st), "annot": st.get("annot", ""),
                         "risk": r.value, "sensitive": bool(st.get("sensitive"))})
        if any(r["sensitive"] for r in rows):
            warnings.append("steps that held a password or secret are hidden; drop them or type them yourself at replay time")
        if risk != Risk.safe:
            warnings.append("risky steps will always ask before they run" if risk == Risk.confirm
                            else "some steps are never replayed automatically")
        if self.skipped:
            warnings.append(f"{self.skipped} action(s) not from you were ignored")
        if not any(not r["sensitive"] for r in rows):
            warnings.append("nothing to save yet")
        card = {"type": "demo_review", "state": self.state, "name": self.name, "steps": rows, "params": params,
                "suggestions": self._suggestions(steps) if self.state != "saved" else [], "risk": risk.value,
                "warnings": warnings}
        if self.state == "saved":
            card["item_id"] = self.item_id
            card["actions"] = ["confirm", "forget"]
            card["confirm"] = {"label": f"Use '{self.name}' from now on?", "item_id": self.item_id}
        else:
            card["actions"] = ["save", "cancel", "annotate", "delete_step", "set_example", "drop_sensitive"] + \
                (["resume"] if self.state == "review" else [])
        return card

    def to_draft(self, scope: str = "global") -> Draft:
        """Build the skill draft from what is recorded now (sensitive steps dropped). Does not save."""
        steps, params, _ = self._bound_steps()
        steps = [s for s in steps if not s.get("sensitive")]
        if not steps:
            raise DemoError("nothing to save: no steps recorded")
        risk = Risk.safe
        for s in steps:
            risk = risk_max(risk, self._risk_of(s))
        triggers = [self.name]
        if params:
            triggers.append(f"{self.name} " + " ".join("{" + p["name"] + "}" for p in params))
        body: dict = {"steps": steps, "demo": True, "risk": risk.value}
        if params:
            body["params"] = params
        notes = " ".join(s["annot"] for s in steps if s.get("annot"))
        return Draft(Kind.skill, f"Skill: {self.name}", triggers, body, scope or "global", "demo",
                     evidence_text=f"{self.name} {notes}".strip())

    @_locked
    def finish(self, ctx, commit: bool = True, scope: str = "global") -> Draft:
        """Drop sensitive steps, validate, and return the Draft(kind=skill). With commit=True (default) the draft is
        also proposed as a USER_DEMO item and held at Status.candidate until confirm(); raises DemoError if the
        pipeline rejects it (the session then stays in review so the user can fix it)."""
        self._need("recording", "review")
        self._user_ok(ctx)
        self.state = "review"
        self.drop_sensitive()
        draft = self.to_draft(scope)
        try:
            cleaned = self.L._svc("sanitize", "validate", ctx, draft)
        except ValueError as e:
            raise DemoError(f"invalid: {e}") from e
        if isinstance(cleaned, Draft):
            draft = cleaned
        if not commit:
            return draft
        dctx = make_turn_ctx(self.name, Origin.user_demo, app=ctx.app, window=ctx.window, url=ctx.url,
                             incognito=ctx.incognito, now=ctx.now)
        v = self.L.propose(dctx, draft)
        if v.op in (Op.REJECT,):
            raise DemoError(v.reason or "rejected")
        self.verdict, self.item_id = v, v.item_id
        if v.op in (Op.ADD, Op.UPDATE, Op.SUPERSEDE) and v.item_id:
            it = self.L.store.get(v.item_id)
            if it and it.status in (Status.probation, Status.active):
                self.L.store.set_status(it.id, Status.candidate, "demo_recorder", "waits for one confirm card")
        self.state = "saved"
        return draft

    @_locked
    def confirm(self, ctx):
        """The one confirm card: only a real user turn can activate the demonstrated skill."""
        self._need("saved")
        self._user_ok(ctx)
        if not self.item_id or not self.L.store.get(self.item_id):
            raise DemoError("nothing to confirm (it may be waiting in the review queue)")
        return self.L.confirm_item(self.item_id)


class DemoRecorder:
    """Service object: owns at most one live session and feeds it from on_action."""

    def __init__(self, learner) -> None:
        self.L = learner
        self.current: DemoSession | None = None

    def start(self, ctx, name: str) -> DemoSession:
        if self.current and self.current.state in ("recording", "review"):
            raise DemoError("a demo is already in progress; finish or cancel it first")
        s = DemoSession(self.L, self)
        s.start(ctx, name)
        self.current = s
        return s

    def cancel(self) -> bool:
        return bool(self.current and self.current.cancel())

    def recording(self) -> bool:
        return bool(self.current and self.current.state == "recording")

    def on_action(self, ctx, action: dict, ok: bool = True) -> int | None:
        return self.current.on_action(ctx, action, ok) if self.recording() else None


def _on_action(L, ctx=None, action=None, ok=True, **_kw) -> None:
    rec = L._services.get("demo_recorder")
    if rec is not None and isinstance(action, dict):
        rec.on_action(ctx, action, ok)


def register(L) -> None:
    L.register_service("demo_recorder", DemoRecorder(L))
    L.on("on_action", _on_action, 5)
