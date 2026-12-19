"""rules: taught "when I say X, do Y" single-action rules, stored as kind=rule items.

A rule is one trigger phrase (optionally with {slots}) bound to ONE target:
    {"quick": {...quick.py args}}   an instant command, replayed without the model ({"do":"quick","args":...})
    {"skill_id": id}                a learned skill, called as a sub-skill ({"call": id})
    {"say": text}                   a fixed spoken reply
    {"routine": name}               a multi-step macro owned by the routines feature (pointer only)
    {"action": {"do": ...}}         a raw Nimbus action
    {"macro": [text, ...]}          input only: handed to the routines adapter, stored as {"routine": name}

Everything goes through L.propose, so trust, taint, secret scanning, injection checks, risk and conflict handling are
the core's job. This module only builds the Draft. A rule never lowers risk: the core re-classifies every replayed step
and always asks for confirm-level actions. The routines feature (feat-routines) owns macro storage and execution; it is
reached through a guarded adapter and, when absent, multi-step macros are refused rather than reimplemented here.

Events: on_teach(ctx, trigger, action|target, params, reply) and on_correction(ctx, signal).
"""
from __future__ import annotations

import difflib
import json
import re
import sys
import threading
from typing import Any

from .core import (Draft, Episode, Kind, Op, Origin, Status, Trust, Verdict, builtin_secret_scan, make_turn_ctx,
                   normalize, trust_for)

_L = None                      # last learner register() saw; every public function also takes L=
# False = look it up on first use, None = absent, else a routines-like module. Absent by default: core's routines.py is the
# user's own saved routines, and a learned multi-step rule must neither land in that file nor need an action that nimbusd
# cannot replay ("run_routine"). A host that wants the link calls set_routines_module(routines).
_routines_mod: Any = None
_RESERVED = {"yes", "no", "stop", "cancel", "confirm", "ok", "okay", "yeah", "yep", "nope", "never mind", "nevermind",
             "undo", "redo", "wait", "help"}
_SLOT = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_CORRECTION_RE = re.compile(
    r"^(?:no|nope|not that|wrong)?[\s,.!-]*(?:i\s+(?:meant|mean|said|wanted)|(?:what\s+)?i\s+meant\s+(?:was|is)|"
    r"(?:it\s+)?should\s+(?:be|have\s+been)|(?:do|try)|(?:i\s+want(?:ed)?))\s+(?:you\s+to\s+)?(?P<act>.+)$", re.I)
MAX_TRIGGER = 80
CORRECTION_WINDOW = 600.0      # a correction binds to what was said in the last 10 minutes, not to old history
_ROUTINES_LOCK = threading.RLock()


# ================================================================ routines adapter
class RoutinesAdapter:
    """Guarded wrapper over the routines module. `mod` follows routines.py: load() -> {name: {phrases, steps}},
    save(dict), clean_name(str), find(text). Absent module -> available() is False and nothing else is called."""

    def __init__(self, mod: Any) -> None:
        self.mod = mod

    def available(self) -> bool:
        m = self.mod
        return bool(m) and all(callable(getattr(m, n, None)) for n in ("load", "save"))

    def exists(self, name: str) -> bool:
        try:
            return self.available() and name in (self.mod.load() or {})
        except Exception:  # noqa: BLE001
            return False

    def find(self, text: str) -> str | None:
        try:
            if self.available() and callable(getattr(self.mod, "find", None)):
                got = self.mod.find(text)
                return got[0] if got else None
        except Exception:  # noqa: BLE001
            pass
        return None

    def store(self, name: str, phrases: list[str], steps: list[str]) -> str | None:
        """Create or replace a routine; returns its name, or None when the feature is absent or refuses."""
        try:
            if not self.available():
                return None
            clean = self.mod.clean_name(name) if callable(getattr(self.mod, "clean_name", None)) else normalize(name)
            if not clean:
                return None
            with _ROUTINES_LOCK:                  # load -> change -> save must not interleave with another writer
                rs = self.mod.load() or {}
                rs[clean] = {"phrases": [p for p in phrases if p], "steps": list(steps), "created": 0}
                self.mod.save(rs)
            return clean
        except Exception:  # noqa: BLE001
            return None

    def remove(self, name: str) -> None:
        try:
            if self.available():
                with _ROUTINES_LOCK:
                    rs = self.mod.load() or {}
                    if rs.pop(name, None) is not None:
                        self.mod.save(rs)
        except Exception:  # noqa: BLE001
            pass


def set_routines_module(mod: Any) -> None:
    """Inject the routines module (tests, or a host that imports it differently); None disables the integration."""
    global _routines_mod
    _routines_mod = mod


def routines() -> RoutinesAdapter:
    global _routines_mod
    if _routines_mod is False:
        try:
            import routines as _r  # type: ignore  # built on the feat-routines branch
            _routines_mod = _r
        except Exception:  # noqa: BLE001
            _routines_mod = None
    return RoutinesAdapter(_routines_mod)


# ================================================================ helpers
def _learner(L=None):
    if L is not None:
        return L
    if _L is not None:
        return _L
    from . import core
    return core.get()


def _quick_match(text: str) -> dict | None:
    """Dry-run quick.match: parse only, never run. {slot}s survive by swapping them for unique tokens."""
    try:
        import quick  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    slots = list(dict.fromkeys(_SLOT.findall(text)))
    probe, tokens = text, {}
    for i, s in enumerate(slots):
        tokens[f"zqx{i}"] = "{" + s + "}"
        probe = probe.replace("{" + s + "}", f"zqx{i}")
    try:
        got = quick.match(probe)
    except Exception:  # noqa: BLE001
        return None
    if not got or not isinstance(got[1], dict):
        return None

    def back(x):
        if isinstance(x, str):
            for t, s in tokens.items():
                x = x.replace(t, s)
            return x
        if isinstance(x, dict):
            return {k: back(v) for k, v in x.items()}
        if isinstance(x, list):
            return [back(v) for v in x]
        return x
    args = back(got[1])
    # a token that landed inside a number or was dropped means the slot is not usable in this command
    blob = json.dumps(args, default=str)
    if any(s not in blob for s in tokens.values()):
        return None
    return args


def _host_resolve(L, text: str) -> list[dict] | None:
    """The host's own instant commands (nimbusd.fast_path) as a dry run: a list of {"do":..} actions or None."""
    try:
        fn = getattr(L.host, "resolve_actions", None)
        got = fn(text) if callable(fn) else None
    except Exception:  # noqa: BLE001
        return None
    if isinstance(got, list) and got and all(isinstance(a, dict) and a.get("do") for a in got):
        return [dict(a) for a in got][:12]
    return None


def _find_skill(L, text: str, with_rules: bool = False) -> str | None:
    q = normalize(text)
    if not q:
        return None
    best = (0.0, None)
    its = L.store.find(kind=Kind.skill, status=[Status.active, Status.probation], limit=2000)
    if with_rules:                                     # a taught phrase can be a part of a bigger one
        its += [i for i in L.store.find(kind=Kind.rule, status=[Status.active, Status.probation], limit=2000)
                if (i.body or {}).get("steps")]
    for it in its:
        for ph in [p for p in it.trigger_norm.split("\n") if p]:
            r = 1.0 if ph == q else difflib.SequenceMatcher(None, q, ph).ratio()
            if r > best[0]:
                best = (r, it.id)
    return best[1] if best[0] >= 0.9 else None


def resolve_target(action_text: str, L=None) -> dict:
    """What an action phrase means: quick command (dry run) > existing skill > routine > raw action JSON > say."""
    text = (action_text or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            return obj if _target_kind(obj) else ({"action": obj} if obj.get("do") else {"say": text})
    q = _quick_match(text)
    if q:
        return {"quick": q}
    L = _learner(L)
    if L is not None:
        sid = _find_skill(L, text)
        if sid:
            return {"skill_id": sid}
    rn = routines().find(text)
    if rn:
        return {"routine": rn}
    if L is not None:
        sid = _find_skill(L, text, with_rules=True)
        if sid:
            return {"skill_id": sid}
        acts = _host_resolve(L, text)
        if acts:
            return {"actions": acts}
    return {"rewrite": text}          # nothing instant matches: hand this phrase to the model as if the user had said it


def _target_kind(t: Any) -> str | None:
    if not isinstance(t, dict):
        return None
    for k in ("quick", "skill_id", "say", "routine", "action", "actions", "rewrite", "macro"):
        if k in t:
            return k
    return None


def _describe(target: dict) -> str:
    k = _target_kind(target)
    if k == "quick":
        q = target["quick"]
        extra = ", ".join(f"{a}={v}" for a, v in q.items() if a != "do" and v not in ("", None))[:80]
        return f"run {q.get('do', 'command')}" + (f" ({extra})" if extra else "")
    if k == "skill_id":
        return f"run skill {target['skill_id']}"
    if k == "say":
        return f'say "{str(target["say"])[:120]}"'
    if k == "routine":
        return f"run routine {target['routine']}"
    if k == "rewrite":
        return f'treat it as "{str(target["rewrite"])[:120]}"'
    if k == "actions":
        def one(a: dict) -> str:
            arg = next((str(a[k]) for k in ("target", "url", "app", "name", "text", "query") if a.get(k)), "")
            return (str(a.get("do")) + (" " + arg[:40] if arg else "")).strip()
        return "do " + ", ".join(one(a) for a in target["actions"][:4])
    if k == "action":
        return f"do {target['action'].get('do', 'action')}"
    return "do something"


def _body_for(target: dict) -> dict:
    k = _target_kind(target)
    if k == "quick":
        return {"steps": [{"do": "quick", "args": dict(target["quick"])}]}
    if k == "skill_id":
        return {"steps": [{"call": str(target["skill_id"])}]}
    if k == "say":
        return {"steps": [], "say": str(target["say"])}
    if k == "routine":
        return {"steps": [{"do": "run_routine", "args": {"name": str(target["routine"])}}]}
    if k == "rewrite":
        return {"steps": [], "rewrite": str(target["rewrite"])[:300]}
    if k == "actions":
        return {"steps": _steps_of(target)}
    a = dict(target["action"])
    do = str(a.pop("do"))
    return {"steps": [{"do": do, "args": a}]}


def _steps_of(target: dict) -> list[dict]:
    """The replayable steps a target stands for (sub-skills stay {"call": id}, so rules compose)."""
    k = _target_kind(target)
    if k == "quick":
        return [{"do": "quick", "args": dict(target["quick"])}]
    if k == "skill_id":
        return [{"call": str(target["skill_id"])}]
    if k == "routine":
        return [{"do": "run_routine", "args": {"name": str(target["routine"])}}]
    if k == "actions":
        out = []
        for a in target["actions"]:
            a = dict(a)
            out.append({"do": str(a.pop("do")), "args": a})
        return out
    if k == "action":
        a = dict(target["action"])
        return [{"do": str(a.pop("do")), "args": a}]
    return []


def _slots_in(x: Any) -> set[str]:
    return set(_SLOT.findall(json.dumps(x, default=str)))


def _reject(reason: str) -> Verdict:
    return Verdict(Op.REJECT, None, reason)


def _scope_for(ctx, params: dict) -> str:
    sc = params.get("scope")
    if isinstance(sc, str) and sc:
        return sc
    if params.get("app_only") and ctx.app:
        return "app:" + re.sub(r"\s+", "-", ctx.app.strip().lower())[:60]
    return "global"


# ================================================================ public API
def _create_steps_rule(trig: str, steps: list, aliases: list, ctx, params: dict, L) -> Verdict:
    body = {"steps": steps, "rule": True, "macro": True, "taught": normalize(trig)}
    text = f'When I say "{trig}": do {len(steps)} steps'
    evidence = " ".join(x for x in (ctx.text, params.get("evidence"), trig) if x)
    draft = Draft(Kind.rule, text, [trig] + aliases, body, _scope_for(ctx, params), params.get("source") or ctx.origin.value,
                  evidence)
    return L.propose(ctx, draft)


def create_rule(trigger: str, target: dict, ctx, params: dict | None = None, L=None) -> Verdict:
    """Teach 'when I say <trigger> do <target>'. Returns the core's Verdict (ADD, SUPERSEDE for a re-taught trigger, ...)."""
    L = _learner(L)
    if L is None:
        return _reject("learning is not running")
    params = dict(params or {})
    trig = re.sub(r"\s+", " ", str(trigger or "")).strip()
    if not trig or len(trig) < 2:
        return _reject("empty trigger")
    if len(trig) > MAX_TRIGGER:
        return _reject("trigger too long")
    if normalize(trig) in _RESERVED:
        return _reject("that phrase is reserved")
    if _SLOT.search(trig) and not re.search(r"[a-z0-9]{2,}", _SLOT.sub(" ", trig.lower())):
        return _reject("a phrase needs words of its own, not only slots")     # "{x}" would match everything you say
    if re.search(r"\}\s*\{", trig):
        return _reject("slots need words between them")
    aliases = [a for a in (params.get("aliases") or []) if isinstance(a, str) and 2 <= len(a) <= MAX_TRIGGER
               and normalize(a) not in _RESERVED]
    kind = _target_kind(target)
    if kind is None:
        return _reject("unknown target")
    created_routine = None
    if kind == "macro":
        steps = [s for s in (target.get("macro") or []) if isinstance(s, str) and s.strip()]
        if not steps:
            return _reject("empty macro")
        if len(steps) == 1:                       # one action is just a rule; no macro engine needed
            return create_rule(trig, resolve_target(steps[0], L), ctx, params, L)
        ad = routines()
        if not ad.available():
            # no routines feature: a macro is a skill made of its parts, each step resolved on its own
            if (trust_for(ctx) < Trust.USER_CONFIRMED or builtin_secret_scan(" ".join(steps + [trig]))):
                return _reject("macro not stored: untrusted source or looks like a secret")
            parts = []
            for st in steps[:12]:
                t = resolve_target(st, L)
                if not _steps_of(t):
                    return _reject(f"I do not know how to do \"{st[:60]}\" by itself yet")
                parts += _steps_of(t)
            return _create_steps_rule(trig, parts, aliases, ctx, params, L)
        # the macro file is outside the learning store: apply the same gates before anything is written there
        if (trust_for(ctx) < Trust.USER_CONFIRMED or L.mode in ("off", "observe") or ctx.incognito or L.incognito()
                or builtin_secret_scan(" ".join(steps + [trig])) or L.service("secrets_guard").scan(" ".join(steps))):
            return _reject("macro not stored: untrusted source, learning off, or looks like a secret")
        name = target.get("name") or trig
        existed = ad.exists(ad.mod.clean_name(name) if callable(getattr(ad.mod, "clean_name", None)) else name)
        if existed and not params.get("replace_routine"):
            # the routines file is outside the undoable learning store: never silently overwrite what is there
            return _reject("a routine with that name already exists")
        got = ad.store(name, [trig] + aliases, steps)
        if not got:
            return _reject("routines feature refused the macro")
        created_routine = None if existed else got
        target, kind = {"routine": got}, "routine"
    if kind == "routine":
        ad = routines()
        if not ad.available() or not ad.exists(str(target["routine"])):
            return _reject("no such routine")
    if kind == "skill_id":
        sk = L.store.get(str(target["skill_id"]))
        if not sk or sk.kind not in (Kind.skill, Kind.rule) or sk.status not in (Status.active, Status.probation):
            return _reject("no such skill")
    if kind == "say" and not str(target["say"]).strip():
        return _reject("nothing to say")
    if kind == "action" and (not isinstance(target["action"], dict) or not target["action"].get("do")):
        return _reject("bad action")
    unbound = _slots_in(target) - set(_SLOT.findall(trig))
    if unbound:
        return _reject("target uses {%s} but the phrase has no such slot" % sorted(unbound)[0])
    body = _body_for(target)
    body.update({"rule": True, "target": target, "taught": normalize(trig)})
    if params.get("corrected"):
        body["corrected"] = True
    scope = _scope_for(ctx, params)
    text = f'When I say "{trig}": {_describe(target)}'[:590]
    evidence = " ".join(x for x in (ctx.text, params.get("evidence"), trig) if x)
    draft = Draft(Kind.rule, text, [trig] + aliases, body, scope, params.get("source") or ctx.origin.value, evidence)
    v = L.propose(ctx, draft)
    if v.op in (Op.NOOP, Op.REJECT, Op.QUARANTINE) and created_routine:
        routines().remove(created_routine)        # nothing points at it, so do not leave an orphan macro
    return v


def update_from_correction(prev_utterance: str, corrected_action: Any, ctx, L=None) -> Verdict:
    """Bind the utterance that failed or was misread to the action the user then asked for. A correction is the user's
    own word (USER_VOICE) and starts at confidence 0.9; tainted turns teach nothing."""
    L = _learner(L)
    prev = (prev_utterance or "").strip()
    if L is None or not prev:
        return _reject("nothing to correct")
    if isinstance(corrected_action, dict):
        target = corrected_action if _target_kind(corrected_action) else (
            {"action": corrected_action} if corrected_action.get("do") else {})
    else:
        target = resolve_target(str(corrected_action or ""), L)
    if not target:
        return _reject("no corrected action")
    if _target_kind(target) in ("say", "rewrite") and not isinstance(corrected_action, dict):
        return _reject("could not tell what to do instead")
    if normalize(prev) == normalize(str(corrected_action)):
        return _reject("same phrase")
    v = create_rule(prev, target, ctx, {"corrected": True, "evidence": str(corrected_action)}, L)
    if v.op in (Op.ADD, Op.SUPERSEDE, Op.UPDATE) and v.item_id and trust_for(ctx) == Trust.USER_VOICE:
        it = L.store.get(v.item_id)
        if it and it.conf < 0.9:
            with L.store.batch("correction confidence"):
                L.store.put(it.replace(conf=0.9, alpha=max(it.alpha, 20.0)), "rules", "user correction")
    return v


def list_rules(app: str | None = None, L=None, include_inactive: bool = False) -> list[dict]:
    """Rules as plain dicts for the UI; with `app`, global rules plus that app's."""
    L = _learner(L)
    if L is None:
        return []
    out = []
    want = normalize(app or "")
    for it in L.store.find(kind=Kind.rule, limit=1000):
        if it.status in (Status.tombstone, Status.archived) or (
                not include_inactive and it.status not in (Status.active, Status.probation, Status.candidate)):
            continue
        if app:
            if it.scope != "global" and not (want and (normalize(it.scope[4:]) in want or want in normalize(it.scope[4:]))):
                continue
        b = it.body or {}
        out.append({"id": it.id, "trigger": it.trigger_norm.split("\n")[0] if it.trigger_norm else "",
                    "triggers": [t for t in it.trigger_norm.split("\n") if t], "target": b.get("target"),
                    "scope": it.scope, "status": it.status.value, "conf": round(L.item_conf(it), 3), "uses": it.uses,
                    "text": it.text})
    return out


# ================================================================ event handlers (module level so on() dedupes)
def _last_utterance(L, ctx) -> Episode | None:
    now = getattr(ctx, "now", 0.0) or L.clock()
    for ep in L.store.recent_episodes(10):
        if ep.id != ctx.episode_id and ep.request and normalize(ep.request) != normalize(ctx.text):
            return ep if 0 <= now - (ep.started or 0.0) <= CORRECTION_WINDOW else None
    return None


def on_teach(L, ctx=None, trigger=None, action=None, target=None, kind=None, params=None, reply=None, **_kw) -> None:
    """Payload from teach_parser: ctx, trigger, and either target (dict) or action (text/dict). Other kinds are ignored."""
    if kind not in (None, "rule") or ctx is None or not trigger:
        return
    if target is None:
        if isinstance(action, dict):
            target = action if _target_kind(action) else {"action": action}
        elif isinstance(action, (list, tuple)):
            target = {"macro": [str(a) for a in action]}
        else:
            target = resolve_target(str(action or ""), L)
    v = create_rule(str(trigger), target, ctx, params, L)
    if callable(reply):
        try:
            reply(v)
        except Exception:  # noqa: BLE001
            pass


def on_correction(L, ctx=None, signal=None, **_kw) -> None:
    """"no, I meant open spotify": bind what was said last to the corrected action when that action is concrete."""
    if ctx is None or ctx.tainted:
        return
    text = (getattr(signal, "text", "") or ctx.text or "").strip()
    if ctx.origin not in (Origin.user_voice, Origin.user_typed, Origin.user_ui):
        # the corrections module hands over the context of the turn that was corrected (model-origin for background
        # work); it only fires for a clean user turn, and says so in the signal. The words are the user's own.
        if not (hasattr(signal, "content") and getattr(signal, "kind", "") == "strong_neg"
                and not getattr(signal, "tainted", True)):
            return
        ctx = make_turn_ctx(text, Origin.user_voice, app=ctx.app, window=ctx.window, now=L.clock())
    m = _CORRECTION_RE.match(text.strip().rstrip(".!"))
    if not m:
        return
    act = m.group("act").strip()
    ep = None
    sid = getattr(signal, "episode_id", "")
    if sid:
        ep = L.store.get_episode(sid)             # the corrections module says exactly which turn was corrected
        if ep is not None and (normalize(ep.request) == normalize(text)
                               or not 0 <= (ctx.now or L.clock()) - (ep.started or 0.0) <= CORRECTION_WINDOW):
            ep = None
    if ep is None:
        ep = _last_utterance(L, ctx)
    if not ep or ep.tainted or normalize(ep.request) == normalize(text):
        return
    t = resolve_target(act, L)
    if _target_kind(t) in (None, "say", "rewrite"):          # only bind to something that really runs
        return
    update_from_correction(ep.request, t, ctx, L)


def register(L) -> None:
    global _L
    _L = L
    L.register_service("rules", sys.modules[__name__])
    L.on("on_teach", on_teach, 50)
    L.on("on_correction", on_correction, 50)
