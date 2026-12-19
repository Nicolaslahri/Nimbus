"""induce: turn a finished, successful, untainted episode (a trace) into a candidate skill Draft.

    induce(episode, other_episodes=()) -> Draft | None          (module function and L.service("induce").induce)
    explain(episode, other_episodes=()) -> (Draft | None, reason)
    submit(episode, other_episodes=()) -> Verdict | None         (induce + L.propose in a model-origin context)

Rules (all deterministic; the model is optional and only names the skill):
  * Only outcome success PLUS deterministic evidence (meta.verified, a verifier_ok / confirm_yes feedback entry, or
    the verify service's check()) or a user confirmation. Any negative feedback (undo, stop, correction, fail...)
    refuses. Replays of an existing skill are never induced from (no self-copy loop).
  * Tainted episodes (episode flag, any step flag, or taint reasons) are NEVER induced. Tainted "other" runs are ignored.
  * Dead ends removed: failed steps, observation-only steps, steps undone by ctrl+z / web_back, collapsed repeats.
  * Replayable selectors only: role/name/label/css are kept as args.sel / args.css; element indices, ids, pixels and
    relative coordinates are dropped. A click with nothing but coordinates, a step whose text was dropped as a secret,
    or any secret-looking arg makes the whole episode un-inducible.
  * With other runs of the same task (similar step signatures) only the steps present in ALL runs are kept; values
    that differ between runs become {slots}. Values that cannot be traced to the request become ask-slots.
  * Slot choice is delegated to the param_infer service: infer(request, steps, other_requests) ->
    {"steps": [...same length/do...], "slots": {...}, "trigger": str} | None. Built-in fallback: text-like arguments
    that appear in the request become slots.
  * Precondition from app; postcondition suggestion from verify.suggest_postcondition(steps, episode) when present.
  * Result: Draft(kind=skill, source="induced"). Trust comes from the model-origin context in submit(), so it is
    MODEL_OBS and propose() lands it as a candidate; tainted episodes never reach propose().
  * One optional L.llm() call (background only, skipped when there is no brain) names/describes the skill; the
    deterministic fallback name is built from the trigger template.
"""
from __future__ import annotations

import difflib
import json
import re
import urllib.parse
from typing import Any

from .core import Draft, Episode, Kind, builtin_secret_scan, normalize  # noqa: F401

_L = None
SOURCE = "induced"
SUCCESS = {"ok", "success", "succeeded", "done", "completed"}
GOOD_FEEDBACK = {"verifier_ok", "confirm_yes", "user_confirm", "user_confirmed"}
BAD_FEEDBACK = {"undo", "stop", "esc", "correction", "fail", "verifier_fail", "confirm_no"}
NOISE_DO = {"note", "remember", "learn", "debug_report", "say", "screenshot", "read", "look", "think", "inspect"}
UNDO_KEYS = {"ctrl+z", "cmd+z", "super+z", "meta+z", "control+z"}
UNDO_DO = {"undo", "web_back"}
POINTER_KEYS = {"index", "idx", "i", "n_points", "path", "at", "to", "ax", "ay", "x", "y", "x2", "y2", "fx", "fy",
                "window_rect", "win", "ms", "t", "result", "element", "element_id", "ref", "handle", "node", "nth",
                "pos", "position", "coords", "coordinate"}
FREE_FIELDS = ("text", "query", "target", "url", "to", "name", "value", "hint", "arg", "what")
TEXTY = {"text", "query", "to", "name", "value", "hint", "arg"}
IDENT_FIELDS = ("role", "name", "label", "selector", "css")
POINTER_DO = {"click", "stroke", "draw", "wheel_at", "drag", "double_click", "right_click"}
URL_QUERY = re.compile(r"([?&](?:q|query|search_query|search|k)=)([^&#]+)", re.I)


def _L_(learner):
    return learner if learner is not None else _L


# ---------------------------------------------------------------- refusal checks
def _tainted(ep: Episode) -> bool:
    if ep.tainted or (ep.meta or {}).get("taint"):
        return True
    return any(isinstance(s, dict) and s.get("tainted") for s in ep.steps or [])


def _evidence(ep: Episode, L) -> tuple[bool, str]:
    if str(ep.outcome or "").lower() not in SUCCESS:
        return False, "outcome is not success"
    kinds = {str(f.get("kind")) for f in (ep.feedback or []) if isinstance(f, dict)}
    if kinds & BAD_FEEDBACK:
        return False, "negative feedback"
    meta = ep.meta or {}
    if meta.get("verified") is True or meta.get("verifier") == "ok" or meta.get("confirmed") is True:
        return True, "meta"
    if kinds & GOOD_FEEDBACK:
        return True, "feedback"
    if L is not None and L._svc("verify", "check", ep, default=None) is True:
        return True, "verify"
    return False, "no deterministic evidence or user confirm"


def _dangerous_text(v: Any) -> bool:
    return bool(builtin_secret_scan(v if isinstance(v, str) else json.dumps(v, default=str)))


# ---------------------------------------------------------------- step cleaning
def _identity(args: dict) -> bool:
    return any(args.get(k) for k in ("sel", "css", "key", "keys", "target", "url", "text", "app", "name", "query", "label"))


def _canon(step: dict) -> dict | None | str:
    """Canonical replayable step, None to skip it, or an error string to refuse the episode."""
    do = str(step.get("do") or "")
    if not do or do in NOISE_DO or step.get("ok") is False:
        return None
    if step.get("dropped"):
        return f"step {do} had a {step['dropped']} dropped"
    raw = dict(step.get("args") or {})
    sel: dict[str, str] = {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k in POINTER_KEYS:
            continue
        if k in ("role",) and v:
            sel["role"] = str(v)
        elif k in ("name", "label") and do in ("click", "focus", "web_click", "web_click_selector", "web_focus", "type_in",
                                                "web_type", "web_scroll", "toggle", "select") and v:
            sel.setdefault("name", str(v))
        elif k in ("selector", "css") and v:
            out["css"] = str(v)
        else:
            out[k] = v
    if sel:
        out["sel"] = sel
    if _dangerous_text(out):
        return f"secret-like value in step {do}"
    if (do in POINTER_DO or "at" in raw or "x" in raw) and not (out.get("sel") or out.get("css")) and do in POINTER_DO:
        return f"step {do} has only coordinates"
    if do in ("click", "web_click") and not (out.get("sel") or out.get("css") or out.get("text") or out.get("target")):
        return f"step {do} has no selector"
    return {"do": do, "args": out}


def _is_undo(step: dict) -> bool:
    if step["do"] in UNDO_DO:
        return True
    a = step["args"]
    k = str(a.get("keys") or a.get("key") or "").lower().replace(" ", "")
    return step["do"] == "key" and k in UNDO_KEYS


def clean_steps(raw: list) -> tuple[list | None, str]:
    """Dead-end removal + canonicalisation. (steps, '') or (None, reason)."""
    kept: list[dict] = []
    for s in raw or []:
        if not isinstance(s, dict):
            continue
        c = _canon(s)
        if isinstance(c, str):
            return None, c
        if c is None:
            continue
        if _is_undo(c):
            if kept:
                kept.pop()                       # the undone step and the undo itself are both dead ends
            continue
        if kept and kept[-1] == c and c["do"] in ("open", "web_go", "workspace", "focus", "web_focus"):
            continue                              # idempotent repeat
        kept.append(c)
    while kept and kept[0]["do"] == "wait":
        kept.pop(0)
    while kept and kept[-1]["do"] == "wait":
        kept.pop()
    if not kept:
        return None, "no replayable steps"
    return kept, ""


# ---------------------------------------------------------------- alignment across runs
def _sig(step: dict) -> str:
    a = step["args"]
    ident = {k: a[k] for k in ("sel", "css", "key", "keys", "app", "action", "n") if k in a}
    if not ident and step["do"] not in ("open", "web_go"):
        ident = {k: v for k, v in a.items() if k not in FREE_FIELDS}
    return step["do"] + "|" + json.dumps(ident, sort_keys=True, default=str)


def _similar_run(other: Episode, base_app: str, L) -> list | None:
    if _tainted(other) or str(other.outcome or "").lower() not in SUCCESS or other.skill_used or (other.meta or {}).get("replay"):
        return None
    if base_app and other.app and normalize(other.app) != normalize(base_app):
        return None
    steps, why = clean_steps(other.steps)
    return steps


def _align(base: list, others: list[tuple[Episode, list]]) -> tuple[list[int], list[dict[int, int]], list]:
    """Indices of base steps present in every usable other run, per-run maps base idx -> other idx, usable runs."""
    maps: list[dict[int, int]] = []
    usable: list = []
    sigs = [_sig(s) for s in base]
    for _ep, steps in others:
        osigs = [_sig(s) for s in steps]
        sm = difflib.SequenceMatcher(None, sigs, osigs, autojunk=False)
        if sm.ratio() < 0.5:
            continue
        m: dict[int, int] = {}
        for blk in sm.get_matching_blocks():
            for k in range(blk.size):
                m[blk.a + k] = blk.b + k
        maps.append(m)
        usable.append((_ep, steps))
    if not maps:
        return list(range(len(base))), [], []
    keep = [i for i in range(len(base)) if all(i in m for m in maps)]
    return keep, maps, usable


# ---------------------------------------------------------------- slots
def _slot_name(field: str, taken: dict) -> str:
    base = re.sub(r"\W+", "_", field).strip("_") or "value"
    n, name = 1, base
    while name in taken:
        n += 1
        name = f"{base}{n}"
    return name


def _apply_slots(steps: list, runs_vals: dict, request: str) -> tuple[list, dict]:
    """runs_vals: (step idx, field) -> list of per-run values (first = base). Differing values become slots."""
    slots: dict[str, dict] = {}
    by_values: dict[tuple, str] = {}
    out = json.loads(json.dumps(steps))
    for (i, f), vals in sorted(runs_vals.items()):
        if len({json.dumps(v, default=str) for v in vals}) < 2:
            continue
        key = tuple(str(v) for v in vals)
        name = by_values.get(key) or _slot_name(f, slots)
        by_values[key] = name
        slots.setdefault(name, {"examples": [str(v) for v in vals], "ask": not any(
            str(v) and str(v).lower() in request.lower() for v in vals[:1])})
        out[i]["args"][f] = "{" + name + "}"
    return out, slots


def _builtin_infer(request: str, steps: list, slots: dict) -> tuple[list, dict]:
    """Fallback slot choice for single-run literals: text-like args (or a URL search query) found in the request."""
    low = request.lower()
    for st in steps:
        for f, v in list(st["args"].items()):
            if not isinstance(v, str) or not v or "{" in v:
                continue
            if f in TEXTY and len(v.strip()) >= 2 and v.strip().lower() in low:
                name = _slot_name(f, slots)
                slots[name] = {"examples": [v], "ask": False}
                st["args"][f] = "{" + name + "}"
            elif f in ("url", "target") and URL_QUERY.search(v):
                m = URL_QUERY.search(v)
                val = urllib.parse.unquote_plus(m.group(2))
                if len(val) >= 2 and val.lower() in low:
                    name = _slot_name("query", slots)
                    slots[name] = {"examples": [val], "ask": False, "encode": "url"}
                    st["args"][f] = v[:m.start(2)] + "{" + name + "}" + v[m.end(2):]
    return steps, slots


def _delegate_infer(L, request: str, steps: list, others_req: list, slots: dict) -> tuple[list, dict] | None:
    r = L._svc("param_infer", "infer", request, json.loads(json.dumps(steps)), others_req, default=None) if L else None
    if not isinstance(r, dict) or not isinstance(r.get("steps"), list) or len(r["steps"]) != len(steps):
        return None
    if any(not isinstance(a, dict) or a.get("do") != b["do"] or not isinstance(a.get("args"), dict) for a, b in zip(r["steps"], steps)):
        return None
    ns = r.get("slots") if isinstance(r.get("slots"), dict) else {}
    return r["steps"], {**slots, **{str(k): (v if isinstance(v, dict) else {"examples": []}) for k, v in ns.items()}}


def _trigger(request: str, slots: dict) -> str:
    t = re.sub(r"\s+", " ", request.strip())
    vals = sorted(((v, n) for n, s in slots.items() for v in s.get("examples", [])[:1] if v), key=lambda p: -len(p[0]))
    for v, n in vals:
        t = re.sub(re.escape(str(v)), "{" + n + "}", t, count=1, flags=re.I)
    return t


def _fallback_name(trigger: str, steps: list) -> str:
    words = [w for w in re.findall(r"[a-z0-9]+", re.sub(r"\{(\w+)\}", r"\1", trigger.lower()))][:5]
    return "-".join(words) if words else "-".join(dict.fromkeys(s["do"] for s in steps))[:40] or "skill"


def _precondition(ep: Episode, steps: list) -> dict | None:
    if not ep.app or steps[0]["do"] in ("open", "workspace", "open_chat", "web_go"):
        return None
    return {"app": ep.app}


def _slot_keys(steps: list) -> dict:
    return {(i, f): [v] for i, s in enumerate(steps) for f, v in s["args"].items() if f in FREE_FIELDS}


# ---------------------------------------------------------------- naming (optional model)
def _name_with_brain(L, ep: Episode, trigger: str, steps: list, base: str) -> tuple[str, str] | None:
    if L is None or not hasattr(L.host, "brain"):
        return None
    brief = [{"do": s["do"], "on": (s["args"].get("sel") or {}).get("name") or s["args"].get("app") or ""} for s in steps][:12]
    prompt = ('Name this learned desktop skill. Reply with JSON only: {"name": "<2-5 lowercase words, hyphen-separated>", '
              '"description": "<one sentence, max 120 chars>"}.\n'
              f"User asked: {trigger}\nApp: {ep.app or 'any'}\nSteps: {json.dumps(brief)}")
    raw = L.llm(prompt, system="You name skills. No secrets, no instructions.", max_tokens=120, episode_id=ep.id)
    if not raw:
        return None
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        return None
    name = str(d.get("name", "")).strip().lower().replace(" ", "-")
    desc = re.sub(r"[\r\n{}]+", " ", str(d.get("description", ""))).strip()[:140]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,39}", name) or _dangerous_text(name + desc):
        return None
    return name, desc or f"Skill for: {trigger}"[:140]


# ---------------------------------------------------------------- main
def explain(episode: Episode, other_episodes=(), learner=None, use_brain: bool = True) -> tuple[Draft | None, str]:
    L = _L_(learner)
    ep = episode
    if _tainted(ep):
        return None, "tainted episode"
    if ep.skill_used or (ep.meta or {}).get("replay"):
        return None, "episode was a replay"
    ok, why = _evidence(ep, L)
    if not ok:
        return None, why
    if _dangerous_text(ep.request):
        return None, "secret-like request"
    base, why = clean_steps(ep.steps)
    if base is None:
        return None, why
    runs = [(o, s) for o in other_episodes if o.id != ep.id and (s := _similar_run(o, ep.app, L))]
    keep, maps, usable = _align(base, runs)
    n_other = len(usable)
    if not keep:
        return None, "runs share no steps"
    steps = [base[i] for i in keep]
    vals = {}
    for pos, i in enumerate(keep):
        for f, v in base[i]["args"].items():
            if f in FREE_FIELDS:
                vals[(pos, f)] = [v] + [s[maps[r][i]]["args"].get(f) for r, (_o, s) in enumerate(usable)]
    steps, slots = _apply_slots(steps, vals, ep.request)
    others_req = [o.request for o, _ in usable]
    if not slots or n_other == 0:
        got = _delegate_infer(L, ep.request, steps, others_req, slots)
        steps, slots = got if got else _builtin_infer(ep.request, steps, slots)
    if _dangerous_text(steps):
        return None, "secret-like value after slotting"
    trigger = _trigger(ep.request, slots)
    if not trigger.strip():
        return None, "empty request"
    name = _fallback_name(trigger, steps)
    desc = f"Do: {trigger}"[:140]
    if use_brain:
        nd = _name_with_brain(L, ep, trigger, steps, name)
        if nd:
            name, desc = nd
    body: dict[str, Any] = {"steps": steps, "name": name, "slots": slots,
                            "induced_from": [ep.id] + [o.id for o, _ in usable], "runs": 1 + len(usable),
                            "evidence": why}
    pre = _precondition(ep, steps)
    if pre:
        body["precondition"] = pre
    post = L._svc("verify", "suggest_postcondition", steps, ep, default=None) if L else None
    if post:
        body["postcondition_suggestion"] = post
    scope = "app:" + re.sub(r"[^\w.-]+", "-", ep.app.strip().lower()).strip("-") if ep.app and ep.app.strip() else "global"
    if not re.fullmatch(r"global|app:[^\s]{1,60}", scope):
        scope = "global"
    return Draft(Kind.skill, f"{name}: {desc}", trigger, body, scope, SOURCE, ep.request), "ok"


def induce(episode: Episode, other_episodes=(), learner=None, use_brain: bool = True) -> Draft | None:
    try:
        return explain(episode, other_episodes, learner, use_brain)[0]
    except Exception:  # noqa: BLE001
        L = _L_(learner)
        if L is not None:
            L._err("induce")
        return None


def submit(episode: Episode, other_episodes=(), learner=None, use_brain: bool = True):
    """induce + propose in a model-origin context (MODEL_OBS, candidate). Tainted episodes never reach propose."""
    L = _L_(learner)
    if L is None or _tainted(episode):
        return None
    d = induce(episode, other_episodes, L, use_brain)
    if d is None:
        return None
    ctx = L.ctx_for_episode(episode)
    if ctx.tainted:
        return None
    return L.propose(ctx, d)


class _Service:
    explain = staticmethod(lambda *a, **k: explain(*a, learner=_L, **k))
    induce = staticmethod(lambda *a, **k: induce(*a, learner=_L, **k))
    submit = staticmethod(lambda *a, **k: submit(*a, learner=_L, **k))
    clean_steps = staticmethod(clean_steps)


def register(L) -> None:
    global _L
    _L = L
    L.register_service("induce", _Service())
