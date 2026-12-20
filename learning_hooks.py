"""The only bridge between nimbusd and the learning package. Every function is guarded: a learning bug logs and returns
the neutral value, it never raises into the daemon, and with learning absent or off nimbusd behaves exactly as before.

nimbusd calls: start() once; begin()/intercept()/instant()/note()/taint()/gate()/observe()/learn()/feedback()/end() per task;
command() for the UI; idle_loop() on a thread. This module imports nothing from nimbusd (callables are injected)."""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from typing import Any, Callable

_L = None
_emit: Callable[[str, Any], None] = lambda ev, data: None
_confirm: Callable[[str], bool] | None = None
_brain: Callable[..., str] | None = None
_window: Callable[[], tuple[str, str]] | None = None
_url: Callable[[], str | None] | None = None
_resolve: Callable[[str], list | None] | None = None
_cfg_dir = ""


def _err(where: str) -> None:
    try:
        sys.stderr.write(f"learning hook {where} failed: {traceback.format_exc(limit=2)}\n")
    except Exception:  # noqa: BLE001
        pass


def _card(c: dict) -> dict:
    """Learning cards reuse the bar's info card: give them a title, text and icon it can show."""
    c = dict(c)
    c.setdefault("icon", "neurology")
    if not c.get("title"):
        c["title"] = str(c.get("say") or c.get("question") or c.get("type") or "Learned")[:90]
    if not c.get("text"):
        lines = []
        for g in c.get("groups") or []:
            for it in (g.get("items") or [])[:3] if isinstance(g, dict) else []:
                t = it.get("text") if isinstance(it, dict) else str(it)
                if t:
                    lines.append("• " + str(t)[:90])
        c["text"] = "\n".join(lines[:6]) or str(c.get("hint") or "")
    return c


class _Host:
    def focused_window(self): return _window() if _window else ("", "")
    def web_url(self): return _url() if _url else None
    def run_action(self, action: dict) -> str: raise NotImplementedError("modules run actions through Task.act")
    def confirm(self, text: str) -> bool: return bool(_confirm and _confirm(text))
    def emit_card(self, card: dict) -> None: _emit("card", _card(card))
    def emit_step(self, text: str) -> None: _emit("status", text)

    def brain(self, prompt: str, *, system: str = "", max_tokens: int = 800) -> str:
        if _brain is None:
            raise RuntimeError("no background model wired")
        return _brain(prompt, system=system, max_tokens=max_tokens)

    def resolve_actions(self, text: str):
        """Dry run of the daemon's instant commands for a taught phrase: [{"do":..}] or None. Never runs anything."""
        return _resolve(text) if _resolve else None

    def config_dir(self) -> str: return _cfg_dir
    def now(self) -> float: return time.time()


def start(config_dir: str, emit: Callable, window: Callable | None = None, url: Callable | None = None,
          brain: Callable | None = None, resolve: Callable | None = None):
    global _L, _emit, _window, _url, _brain, _cfg_dir, _resolve
    try:
        if os.environ.get("NIMBUS_LEARNING") == "0":
            return None
        from learning import core
        _emit, _window, _url, _brain, _cfg_dir, _resolve = emit, window, url, brain, config_dir, resolve
        _L = core.open(config_dir, _Host())
        m = _L._services.get("matcher")
        if m is not None and hasattr(m, "warm"):          # build the instant-match index off the first turn
            threading.Thread(target=m.warm, daemon=True, name="learn-warm").start()
        return _L
    except Exception:  # noqa: BLE001
        _err("start")
        _L = None
        return None


def set_confirm(fn: Callable[[str], bool] | None) -> None:
    global _confirm
    _confirm = fn


def warm() -> None:
    """Build the trigger index and touch the concept expander now (boot), not inside the first command."""
    if _L is None:
        return
    try:
        if _L.has_service("matcher"):
            _L.service("matcher").warm()
        _L.service("concepts").expand("pause", "")
        from learning.core import make_turn_ctx   # a turn context that is never begun: nothing is recorded
        _L.host.focused_window()
        for t in ("pause", "play"):
            _L.match(make_turn_ctx(t))
    except Exception:  # noqa: BLE001
        pass


def begin(text: str, source: str = "", app: str = "", window: str = "", url: str | None = None):
    if _L is None:
        return None
    try:
        origin = {"voice": "user_voice", "ui": "user_ui"}.get(source, "user_typed")
        return _L.begin_turn(text, origin, app, window, url)
    except Exception:  # noqa: BLE001
        _err("begin")
        return None


def intercept(ctx) -> bool:
    """Teach/control utterances: handled without the model. True when the turn is done (it already spoke)."""
    if _L is None or ctx is None:
        return False
    try:
        h = _L.intercept(ctx)
        if not h:
            return False
        if h.card:
            _emit("card", _card(h.card))
        if h.say:
            _emit("say", h.say)
        return True
    except Exception:  # noqa: BLE001
        _err("intercept")
        return False


def instant(ctx, ask: Callable[[str], bool]) -> tuple[str, list[dict], Any] | None:
    """A learned skill/rule that matches: (say, actions, match). Asks first when it is unproven, fuzzy or risky."""
    if _L is None or ctx is None:
        return None
    try:
        m = _L.match(ctx)
        if not m:
            return None
        it = _L.get(m.item_id)
        label = (it.text if it else "learned skill")[:80]
        rw = ((it.body or {}).get("rewrite") if it else None)
        if rw:  # "when I say X, treat it as Y": the daemon carries on with Y (instant commands first, then the model)
            ctx.rewrite = str(rw)
            ctx.replay = False
            ctx.used_item_ids.append(m.item_id) if m.item_id not in ctx.used_item_ids else None
            return None
        plan = _L.plan(m, ctx)
        if not plan.steps and not m.say:
            return None
        if (m.needs_confirm or plan.risk.value != "safe" or plan.reason) and not ask(f"Run what you taught me: {label}?"):
            _L.feedback(ctx, "confirm_no", item_ids=[m.item_id])
            return None
        ctx.replay = True
        ctx.used_item_ids.append(m.item_id) if m.item_id not in ctx.used_item_ids else None
        return (m.say or label, [_L.action_of(s) for s in plan.steps], m)
    except Exception:  # noqa: BLE001
        _err("instant")
        return None


def rewritten(ctx) -> str | None:
    """The taught phrase a rule turned this request into (None when it did not)."""
    return getattr(ctx, "rewrite", None) if ctx is not None else None


def expand(ctx, text: str) -> str:
    """Taught meanings ("my work folder") spelled out for the model. Unchanged when nothing applies."""
    if _L is None or ctx is None or not text:
        return text
    try:
        got = _L.service("concepts").expand(text, ctx.app)
        return got if isinstance(got, str) and got else text
    except Exception:  # noqa: BLE001
        _err("expand")
        return text


def replay_done(ctx, m, results: list[str], stopped: bool) -> None:
    if _L is None or ctx is None or m is None:
        return
    try:
        bad = next((r for r in results if "FAILED" in r or "said no" in r), None)
        if bad:
            _L.emit("on_replay_fail", ctx=ctx, match=m, item_ids=[m.item_id], step_idx=results.index(bad), error=bad)
            _L.feedback(ctx, "fail", item_ids=[m.item_id])
        elif not stopped:
            _L.feedback(ctx, "success", item_ids=[m.item_id])
    except Exception:  # noqa: BLE001
        _err("replay_done")


def note(ctx, budget: int = 1500) -> str:
    if _L is None or ctx is None:
        return ""
    try:
        return _L.context_for_model(ctx, budget).text
    except Exception:  # noqa: BLE001
        _err("note")
        return ""


def taint(ctx, reason: str) -> None:
    if _L is None or ctx is None:
        return
    try:
        _L.taint(ctx, reason)
    except Exception:  # noqa: BLE001
        _err("taint")


def gate(ctx, action: dict) -> str:
    """'allow' | 'confirm' | 'block'. Fails closed to 'confirm' for replayed turns, open (allow) otherwise."""
    if _L is None or ctx is None:
        return "allow"
    try:
        return _L.gate(ctx, action, bool(ctx.replay))
    except Exception:  # noqa: BLE001
        _err("gate")
        return "confirm" if getattr(ctx, "replay", False) else "allow"


def observe(ctx, action: dict, result: str, ok: bool, ms: float = 0) -> None:
    if _L is None or ctx is None:
        return
    try:
        _L.observe_action(ctx, action, str(result), ok, ms)
    except Exception:  # noqa: BLE001
        _err("observe")


def learn(ctx, a: dict) -> str:
    """The model's {"do":"learn",...}: always through propose(), with the turn's taint applied."""
    if _L is None or ctx is None:
        return "learning is off"
    try:
        from learning import core
        steps = a.get("steps") if isinstance(a.get("steps"), list) else None
        kind = str(a.get("kind") or ("skill" if steps else "lesson"))
        app = str(a.get("app") or "")
        scope = str(a.get("scope") or (f"app:{app.lower()}" if app else "global"))
        body = {"steps": steps} if steps else {}
        if a.get("say"):
            body["say"] = str(a["say"])[:300]
        mctx = core.make_turn_ctx(ctx.text, core.Origin.model, app=ctx.app, window=ctx.window, url=ctx.url,
                                  incognito=ctx.incognito, now=ctx.now, tainted=ctx.tainted, taint_reasons=ctx.taint_reasons)
        mctx.episode_id = ctx.episode_id
        v = _L.propose(mctx, core.Draft(core.Kind(kind), str(a.get("text", ""))[:600], a.get("trigger") or "", body,
                                        scope, "model", ctx.text))
        return f"{v.op.value.lower()}: {v.reason}"
    except Exception as e:  # noqa: BLE001
        _err("learn")
        return f"could not learn: {e}"


def feedback(ctx, kind: str, **kw) -> None:
    if _L is None or ctx is None:
        return
    try:
        if kind in ("confirm_yes", "confirm_no") and not ctx.replay:
            return
        _L.feedback(ctx, kind, **kw)
    except Exception:  # noqa: BLE001
        _err("feedback")


def end(ctx, outcome: str, said: str = "") -> None:
    if _L is None or ctx is None:
        return
    try:
        _L.end_turn(ctx, outcome, said)
    except Exception:  # noqa: BLE001
        _err("end")


def command(o: dict) -> Any:
    """{"cmd":"learn","op":"list"|"get"|"edit"|"forget"|"undo"|...}: what the UI can do with what was learned."""
    if _L is None:
        return {"error": "learning is off"}
    try:
        kw = {k: v for k, v in o.items() if k not in ("cmd", "op")}
        return {"op": o.get("op"), "data": _L.command(str(o.get("op", "")), **kw)}
    except Exception as e:  # noqa: BLE001
        _err("command")
        return {"op": o.get("op"), "error": str(e)}


def idle_loop(busy: Callable[[], bool], every: float = 15.0) -> None:
    while True:
        time.sleep(every)
        if _L is None:
            return
        try:
            if not busy():
                _L.idle_tick()
        except Exception:  # noqa: BLE001
            _err("idle")


def card_action(what: str, arg: Any) -> bool:
    """A button on the "Save this as a skill?" card (type suggest_skill, id = the suggestion). True when it was ours."""
    if what not in ("skill_suggest_accept", "skill_suggest_dismiss"):
        return False
    try:
        if _L is None or not _L.has_service("reflect"):
            return True
        ref = _L.service("reflect")
        if what == "skill_suggest_dismiss":
            ref.dismiss_suggestion(str(arg or ""))
            return True
        v = ref.accept_suggestion(str(arg or ""))
        _emit("say", "Saved. It waits for your OK in Settings, Learned, Review." if v is not None else "That suggestion is gone.")
    except Exception:  # noqa: BLE001
        _err("card_action")
    return True


def status() -> dict:
    return {"on": _L is not None, "modules": list(_L.modules) if _L else []}
