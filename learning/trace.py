"""trace: the episode recorder. Pure recording, no induction and no judging.

Subscribes to on_turn_start / on_action / on_task_end and keeps one Episode per turn. Everything is
redacted at write time:
  - strings that look like secrets (secrets_guard.scan service plus core's built-in scan) become "[redacted]"
  - text typed into a password-like field is dropped (only its length is kept)
  - click/drag/stroke coordinates are replaced by window-relative fractions plus the label
  - the tainted bit is copied from the turn context, per step and per episode
The finished episode is written to the Store ring buffer (core caps it at 300). Incognito turns and mode
"off" persist nothing.

API (also reachable as L.service("trace")):  start(ctx), record(ctx, action, result, ok, ms), end(ctx, outcome, said),
get_recent(app=None, n=20).
"""
from __future__ import annotations

import re
import threading
from typing import Any

from .core import EPISODE_CAP, Episode, builtin_secret_scan

MAX_STEPS = 200
MAX_POINTS = 40
REDACTED = "[redacted]"
_SENSITIVE_FIELD = re.compile(r"(?i)pass(?:word|code|phrase)?\b|\bpin\b|\botp\b|\bcvv\b|\bcvc\b|\bsecret\b|api[ _-]?key|"
                              r"\btoken\b|2fa|one[- ]time|security code|card number|\bssn\b")
_FIELD_KEYS = ("label", "field", "role", "input_type", "type_hint", "name", "selector", "placeholder", "target", "css", "xpath",
               "sel", "query", "id", "aria_label")
_COORD_PAIRS = (("x", "y"), ("x2", "y2"))


def _clip(s: Any, n: int) -> str:
    return str(s)[:n]


class Trace:
    def __init__(self, learner) -> None:
        self.L = learner
        self._open: dict[str, Episode] = {}
        self._lock = threading.RLock()
        self._sensitive_focus: dict[str, bool] = {}   # episode id -> last click/focus hit a password-like field
        self._taboo: dict[str, list[str]] = {}        # episode id -> secret strings the user SAID: they are redacted wherever they reappear

    # ------------------------------------------------------------------ redaction
    def _secret(self, text: str) -> bool:
        if not text:
            return False
        if builtin_secret_scan(text):
            return True
        return bool(self.L._svc("secrets_guard", "scan", text, default=None))

    def scrub(self, v: Any, depth: int = 0) -> Any:
        """Deep copy of v with secret-looking strings replaced and long strings clipped."""
        if depth > 6:
            return REDACTED
        if isinstance(v, str):
            return REDACTED if self._secret(v) else _clip(v, 400)
        if isinstance(v, dict):
            return {str(k): (REDACTED if re.search(r"(?i)pass(word)?$|secret|token|api_?key", str(k)) and not isinstance(val, bool)
                             and val else self.scrub(val, depth + 1)) for k, val in list(v.items())[:40]}
        if isinstance(v, (list, tuple)):
            return [self.scrub(x, depth + 1) for x in list(v)[:MAX_POINTS * 2]]
        return v

    @staticmethod
    def _sensitive_action(action: dict) -> bool:
        if action.get("password") or action.get("secret") or action.get("sensitive"):
            return True
        if str(action.get("input_type", "")).lower() in ("password", "otp", "secret"):
            return True
        return any(_SENSITIVE_FIELD.search(str(action.get(k, ""))) for k in _FIELD_KEYS)

    # ------------------------------------------------------------------ coordinates
    def _geometry(self, action: dict) -> tuple[float, float, float, float] | None:
        w = action.get("window_rect") or action.get("win")
        if isinstance(w, dict):
            w = [w.get("x"), w.get("y"), w.get("w", w.get("width")), w.get("h", w.get("height"))]
        if not w:
            fn = getattr(self.L.host, "window_rect", None)
            if callable(fn):
                try:
                    w = fn()
                except Exception:  # noqa: BLE001
                    w = None
        try:
            x, y, ww, hh = (float(n) for n in w)  # type: ignore[misc]
            return (x, y, ww, hh) if ww > 0 and hh > 0 else None
        except Exception:  # noqa: BLE001
            return None

    def _rel(self, x: Any, y: Any, geo) -> dict | None:
        try:
            x, y = float(x), float(y)
        except (TypeError, ValueError):
            return None
        if geo:
            gx, gy, gw, gh = geo
            return {"fx": round((x - gx) / gw, 4), "fy": round((y - gy) / gh, 4), "of": "window"}
        return {"ax": round(x), "ay": round(y), "of": "screen"}

    def _coords(self, action: dict, args: dict) -> None:
        geo = self._geometry(action)
        for kx, ky in _COORD_PAIRS:
            if kx in args and ky in args:
                rel = self._rel(args.pop(kx), args.pop(ky), geo)
                if rel:
                    args["at" if kx == "x" else "to"] = rel
        pts = args.pop("points", None)
        if isinstance(pts, (list, tuple)):
            step = max(1, len(pts) // MAX_POINTS)
            out = [r for p in list(pts)[::step][:MAX_POINTS]
                   if isinstance(p, (list, tuple)) and len(p) >= 2 and (r := self._rel(p[0], p[1], geo))]
            args["path"] = out
            args["n_points"] = len(pts)
        for k in ("window_rect", "win"):
            args.pop(k, None)

    # ------------------------------------------------------------------ public API
    def start(self, ctx) -> Episode:
        with self._lock:
            return self._start(ctx)

    def _start(self, ctx) -> Episode:
        ep = self._open.get(ctx.episode_id)
        if ep is None:
            while len(self._open) >= 50:           # abandoned turns never ended: drop the oldest
                old = next(iter(self._open))
                self._open.pop(old, None)
                self._sensitive_focus.pop(old, None)
                self._taboo.pop(old, None)
            req = ctx.text or ""
            try:
                from . import secrets_guard
                self._taboo[ctx.episode_id] = sorted({req[a:b] for a, b in (f.span for f in secrets_guard.scan(req)) if b - a >= 4},
                                                     key=len, reverse=True)[:20]
            except Exception:  # noqa: BLE001
                pass
            ep = Episode(ctx.episode_id, REDACTED if self._secret(req) else _clip(req, 500), ctx.app,
                         ctx.now or self.L.clock(), [], "", bool(ctx.tainted))
            ep.meta.update({"origin": str(getattr(ctx.origin, "value", ctx.origin)), "window": REDACTED if self._secret(ctx.window or "") else _clip(ctx.window, 120)})
            self._open[ctx.episode_id] = ep
        return ep

    def record(self, ctx, action: dict, result: str = "", ok: bool = True, ms: float = 0) -> dict | None:
        with self._lock:
            return self._record(ctx, action, result, ok, ms)

    def _record(self, ctx, action, result, ok, ms):
        action = action if isinstance(action, dict) else {"do": str(action)}
        ep = self.start(ctx)
        do = str(action.get("do") or action.get("call") or "?")
        key = ctx.episode_id
        if len(ep.steps) >= MAX_STEPS:
            ep.meta["truncated"] = True
            return None
        sensitive = self._sensitive_action(action)
        typing = do in ("type", "type_in", "web_type", "paste") or (
            do in ("key", "press", "keys") and len(str(action.get("key") or action.get("keys") or "")) == 1)
        if do in ("click", "web_click_selector", "focus", "web_focus", "type_in"):
            self._sensitive_focus[key] = sensitive
        step: dict[str, Any]
        if typing and (sensitive or self._sensitive_focus.get(key)):
            n = len(str(action.get("text") or action.get("key") or action.get("keys") or ""))
            step = {"do": do, "args": {"len": n}, "dropped": "password_field", "ok": bool(ok)}
        elif typing and (action.get("password") or self._secret(str(action.get("text", "")))):
            step = {"do": do, "args": {}, "dropped": "secret", "ok": bool(ok)}
        else:
            args = {k: v for k, v in action.items() if k not in ("do", "call")}
            self._coords(action, args)
            step = {"do": do, "args": self.scrub(args), "result": self.scrub(_clip(result, 300)), "ok": bool(ok)}
        if step.get("dropped") is None and self._secret(str(result)):
            step["result"] = REDACTED
        taboo = self._taboo.get(key)
        if taboo and step.get("dropped") is None:             # the user spoke a secret: it must not reappear in a typed value
            import json
            blob = json.dumps(step, ensure_ascii=False, default=str)
            for t in taboo:
                blob = blob.replace(json.dumps(t, ensure_ascii=False)[1:-1], REDACTED)
            step = json.loads(blob)
        step["ms"] = round(ms or 0)
        step["t"] = round((self.L.clock() - (ep.started or 0)), 2)
        if ctx.tainted:
            step["tainted"] = True
            ep.tainted = True
        if not typing and do not in ("click", "web_click_selector", "focus", "web_focus"):
            self._sensitive_focus[key] = False
        ep.steps.append(step)
        return step

    def end(self, ctx, outcome: str, said: str = "") -> Episode:
        with self._lock:
            return self._end(ctx, outcome, said)

    def _end(self, ctx, outcome, said):
        ep = self._open.pop(ctx.episode_id, None) or self.start(ctx)
        self._open.pop(ctx.episode_id, None)
        self._sensitive_focus.pop(ctx.episode_id, None)
        self._taboo.pop(ctx.episode_id, None)
        ep.outcome = str(outcome)
        ep.tainted = ep.tainted or bool(ctx.tainted)
        ep.meta.update({"said": REDACTED if self._secret(said) else _clip(said, 300),
                        "taint": list(ctx.taint_reasons), "replay": bool(ctx.replay), "recorded_by": "trace"})
        if ctx.used_item_ids:
            ep.meta["used"] = list(ctx.used_item_ids)
        if self.L.mode != "off" and not ctx.incognito:
            self.L.store.add_episode(ep)
        return ep

    def get_recent(self, app: str | None = None, n: int = 20) -> list[Episode]:
        eps = self.L.store.recent_episodes(EPISODE_CAP if app else max(1, n))
        if app:
            eps = [e for e in eps if e.app == app]
        return eps[:n]


# ---------------------------------------------------------------------- event handlers
def _tr(L) -> Trace:
    return L.service("trace")


def _turn_start(L, ctx=None, **_):
    if ctx is not None and L.mode != "off" and not ctx.incognito:
        _tr(L).start(ctx)


def _action(L, ctx=None, action=None, result="", ok=True, ms=0, **_):
    if ctx is not None and L.mode != "off" and not ctx.incognito:
        _tr(L).record(ctx, action or {}, result, ok, ms)


def _task_end(L, ctx=None, outcome="", said="", **_):
    if ctx is not None:
        _tr(L).end(ctx, outcome, said)


def register(L) -> None:
    L.register_service("trace", Trace(L))
    L.on("on_turn_start", _turn_start, 10)
    L.on("on_action", _action, 10)
    L.on("on_task_end", _task_end, 90)    # after core persisted its own copy, so the richer trace wins
