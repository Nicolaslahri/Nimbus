"""sanitize: structural validation of anything Nimbus is about to learn, and of the parameters it replays.

Two call styles, one function:
  validate(draft)       -> Verdict(REJECT, reason) | None          (stand-alone / tests)
  validate(ctx, draft)  -> cleaned Draft | None (unchanged); raises ValueError(reason) to reject   (core's convention)

Also: validate_steps(steps) -> list[str] errors, validate_param(name, value, type) -> bool,
check_params(steps, params) -> list[str] (run at REPLAY time on the values that fill {slots}),
slot_types(steps) -> {slot: type}, clamp(text, n), strip_control(text).

Caps: text <= 400, trigger <= 120, steps <= 12 after expanding `call` steps, body JSON <= 8 KB.
Steps may only use verbs from ACTION_VOCAB (core.ACTION_VOCAB if core defines one). A {slot} is only allowed where
its value can be checked for that argument (url, number, path, name, text...) and never inside a shell command.
"""
from __future__ import annotations

import dataclasses
import json
import math
import re
import sys
from urllib.parse import urlsplit

from . import core
from .core import Draft, Op, Verdict

MAX_TEXT = 400
MAX_TRIGGER = 120
MAX_TRIGGERS = 12
MAX_STEPS = 12
MAX_BODY_BYTES = 8 * 1024
MAX_ARG_TEXT = 400
MAX_URL = 2048
MAX_NAME = 80
MAX_DEPTH = 6
MAX_CALL_DEPTH = 3
MAX_EVIDENCE = 2000

# Verbs a learned step may use (nimbusd's action vocabulary). learn/remember/note are deliberately absent:
# a replayed skill must not be able to write new memory. core.ACTION_VOCAB overrides this when core defines it.
ACTION_VOCAB = frozenset({
    "web_go", "web_click", "web_click_selector", "web_type", "web_scroll", "web_back", "web_tab", "web_media",
    "video", "click", "move", "type", "key", "scroll", "wheel", "drag", "stroke", "spotify", "open_chat",
    "discord", "whatsapp", "type_in", "workspace", "run", "open", "focus", "close_window", "volume", "media",
    "draw", "clear_drawing", "quiet", "wait", "quick", "edit_video", "premiere_quick", "premiere_cmd",
    "premiere_find", "premiere", "debug_report",
})

STEP_KEYS = {"do", "call", "args", "expect", "annot", "rev", "say"}
# keys the trace recorder adds to observed steps; dropped from the cleaned draft, never an error
OBSERVED_KEYS = {"ok", "ms", "t", "result", "dropped", "label"}

_SLOT = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
_ANY_BRACE = re.compile(r"[{}]")
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# zero-width, bidi override and isolate, BOM, line/paragraph separators: invisible text a rule could hide behind
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿  ­]")
_SHELL_META = re.compile(r"[;&|`$<>(){}\[\]\\'\"!*?~#\n\r]")
_PATH_META = re.compile(r"[;&|`$<>\n\r\x00]")
_KEYS_OK = re.compile(r"^[A-Za-z0-9_+,. -]{1,60}$")
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
_HOSTPORT = re.compile(r"^[A-Za-z0-9.\-]+:\d{1,5}(?:[/?#]|$)")

PARAM_TYPES = ("name", "url", "number", "path", "text", "urlpart", "target", "keys")

# step argument -> type of value a {slot} there must satisfy
_NUMBER_KEYS = {"n", "x", "y", "x2", "y2", "r", "w", "h", "count", "notches", "dy", "dx", "change", "set", "tab",
                "seconds", "size", "width", "points"}
_PATH_KEYS = {"path", "file", "dir", "folder", "filename", "dest", "src", "source_path"}
_NAME_KEYS = {"to", "app", "name", "window", "action", "hint", "mute", "what", "shape", "button", "selector"}
_TEXT_KEYS = {"text", "query", "value", "arg", "label", "say", "color", "font", "align"}
_SHELL_KEYS = {"cmd", "command", "script", "shell", "exec", "sh", "bash", "args_str"}


# ---------------------------------------------------------------- text helpers
def strip_control(text) -> str:
    """Remove control characters and invisible/bidi characters; tabs and newlines become single spaces."""
    s = "" if text is None else str(text)
    s = re.sub(r"[\t\r\n\v\f  ]+", " ", s)
    return _INVISIBLE.sub("", _CTRL.sub("", s))


def clamp(text, n: int) -> str:
    """Control characters out, whitespace collapsed, cut to at most n characters."""
    s = re.sub(r" {2,}", " ", strip_control(text)).strip()
    return s[: max(0, int(n))].rstrip()


def _has_ctrl(s: str) -> bool:
    return bool(_CTRL.search(s) or _INVISIBLE.search(s))


# ---------------------------------------------------------------- parameter values
def _finite(x) -> bool:
    """math.isfinite, but a huge int (10**400) is "not finite" instead of an OverflowError."""
    try:
        return math.isfinite(x)
    except OverflowError:
        return False


def _is_number(value) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return _finite(value)
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d{1,15}(?:\.\d{1,9})?", value.strip()):
        return True
    return False


def _valid_url(v: str) -> bool:
    if not v or len(v) > MAX_URL or _has_ctrl(v) or re.search(r"[\s\\<>\"'`]", v):
        return False
    if re.match(r"(?i)\s*(?:javascript|data|vbscript|file|blob|about)\s*:", v):
        return False
    if "://" in v:
        sch = _SCHEME.match(v)
        if not sch or sch.group(1).lower() not in ("http", "https"):
            return False
        probe = v
    elif _SCHEME.match(v) and not _HOSTPORT.match(v):
        return False  # javascript:, data:, file:, mailto: ...
    else:
        probe = "http://" + v  # bare "youtube.com/results" is how Nimbus writes them
    try:
        parts = urlsplit(probe)
        host = parts.hostname
        parts.port  # noqa: B018  (raises ValueError when malformed)
    except ValueError:
        return False
    if not host or "@" in parts.netloc:
        return False  # userinfo is the classic phishing trick
    return bool(re.fullmatch(r"[A-Za-z0-9.\-]+|\[[0-9A-Fa-f:.]+\]", host))


def _valid_path(v: str) -> bool:
    if not v or len(v) > 1024 or _has_ctrl(v) or _PATH_META.search(v):
        return False
    low = v.lower()
    if "%2e" in low or "%2f" in low or "%5c" in low:
        return False
    if any(seg == ".." for seg in re.split(r"[/\\]", v)):
        return False
    if v.startswith("-") or re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*://", v):
        return False
    return True


def _valid_name(v: str) -> bool:
    if not v or len(v) > MAX_NAME or _has_ctrl(v) or _SHELL_META.search(v):
        return False
    return not v.startswith("-") and bool(v.strip())


def _valid_text(v: str) -> bool:
    return 0 < len(v) <= MAX_ARG_TEXT and not _has_ctrl(v)


def _valid_urlpart(v: str) -> bool:
    # a value placed inside a literal URL: must not add parameters, a fragment, another origin or markup
    return 0 < len(v) <= 200 and not _has_ctrl(v) and not re.search(r"[&#\\<>\"'`@]|://|%0[dDaA]|%00", v)


def _valid_target(v: str) -> bool:
    if v.startswith(("/", "~", ".")):
        return _valid_path(v)
    if "://" in v or "/" in v or (_SCHEME.match(v) and not _HOSTPORT.match(v)):
        return _valid_url(v)
    return _valid_name(v) or _valid_url(v)


def validate_param(name: str, value, type: str) -> bool:  # noqa: A002
    """Is `value` acceptable for a parameter called `name` of this type? False for anything unknown.

    name: a short label, no shell metacharacters or quotes, not an option ('-x')   url: http/https only (a bare
    host is fine), no userinfo, no whitespace   number: finite, not bool   path: no '..' segment (also encoded),
    no shell metacharacters, not an option   text: no control or invisible characters, <= 400 chars.
    Extra types: urlpart (inside a URL), target (app name, folder or URL), keys (a key chord)."""
    if not isinstance(name, str) or not _SLOT.fullmatch("{" + name + "}"):
        return False
    t = (type or "").lower()
    if t == "number":
        return _is_number(value)
    if not isinstance(value, str):
        return False
    if t == "name":
        return _valid_name(value)
    if t == "url":
        return _valid_url(value)
    if t == "path":
        return _valid_path(value)
    if t == "text":
        return _valid_text(value)
    if t == "urlpart":
        return _valid_urlpart(value)
    if t == "target":
        return _valid_target(value)
    if t == "keys":
        return bool(_KEYS_OK.match(value))
    return False


# ---------------------------------------------------------------- steps
def _vocab(vocab=None) -> frozenset:
    if vocab is not None:
        return frozenset(vocab)
    return frozenset(getattr(core, "ACTION_VOCAB", None) or ACTION_VOCAB)


def _slot_type(do: str, key: str, whole: bool, first: bool, in_url: bool) -> str | None:
    """The type a {slot} must satisfy at args[key] of a `do` step; None = a slot may not go there."""
    if key in _SHELL_KEYS or do == "run":
        return None
    if key == "url" or (do == "web_go" and key == "target") or in_url:
        if whole:
            return "url"
        return None if first else "urlpart"
    if key == "keys":
        return "keys"
    if key == "target":
        return "target" if whole else None
    if key in _NUMBER_KEYS:
        return "number" if whole else None
    if key in _PATH_KEYS:
        return "path" if whole else None
    if key in _NAME_KEYS:
        return "name" if whole else None
    return "text"


def _looks_like_url_literal(s: str) -> bool:
    return bool(re.match(r"^(?:[A-Za-z][A-Za-z0-9+.\-]*://|www\.)", s))


def _walk(do: str, key: str, val, errs: list, slots: dict, where: str, depth: int) -> None:
    if depth > MAX_DEPTH:
        errs.append(f"{where}: nested too deep")
        return
    if isinstance(val, str):
        _check_str(do, key, val, errs, slots, where)
    elif isinstance(val, bool) or val is None:
        return
    elif isinstance(val, (int, float)):
        if not _finite(val):
            errs.append(f"{where}: number is not finite")
    elif isinstance(val, list):
        if len(val) > 200:
            errs.append(f"{where}: list too long")
            return
        for i, v in enumerate(val):
            _walk(do, key, v, errs, slots, f"{where}[{i}]", depth + 1)
    elif isinstance(val, dict):
        for k, v in val.items():
            if not isinstance(k, str) or _has_ctrl(k) or _ANY_BRACE.search(k) or len(k) > 60:
                errs.append(f"{where}: bad key")
                continue
            _walk(do, k, v, errs, slots, f"{where}.{k}", depth + 1)
    else:
        errs.append(f"{where}: unsupported value type {type(val).__name__}")


def _check_str(do: str, key: str, s: str, errs: list, slots: dict, where: str) -> None:
    if len(s) > MAX_ARG_TEXT * 5:
        errs.append(f"{where}: text too long")
        return
    if _has_ctrl(s):
        errs.append(f"{where}: control characters")
        return
    found = list(_SLOT.finditer(s))
    if not found and (s.count("{") != s.count("}") or re.search(r"\{[A-Za-z_][A-Za-z0-9_]*\}", s)):
        errs.append(f"{where}: malformed slot")
        return
    stray = _SLOT.sub("", s)
    if _ANY_BRACE.search(stray) and found:
        errs.append(f"{where}: malformed slot")
        return
    if not found:
        if len(s) > MAX_ARG_TEXT and key not in ("cmd", "text"):
            errs.append(f"{where}: text too long")
        if key == "url" or (do == "web_go" and key == "target"):
            if not _valid_url(s):
                errs.append(f"{where}: url must be http or https")
        elif key in _PATH_KEYS and not _valid_path(s):
            errs.append(f"{where}: bad path")
        elif key == "target" and not _valid_target(s):
            errs.append(f"{where}: bad target")
        elif key == "keys" and not _KEYS_OK.match(s):
            errs.append(f"{where}: bad key chord")
        return
    in_url = key != "url" and bool(re.match(r"^(?:https?://|www\.)", s, re.I))
    for m in found:
        first = m.start() == 0
        whole = m.start() == 0 and m.end() == len(s)
        t = _slot_type(do, key, whole, first, in_url)
        if t is None:
            errs.append(f"{where}: slot {{{m.group(1)}}} not allowed here")
            continue
        old = slots.get(m.group(1))
        if old and old != t:
            # same slot used in two places: keep the stricter reading
            t = _STRICT.get(frozenset((old, t)), "name")
        slots[m.group(1)] = t
    if len(_SLOT.sub("x", s)) > MAX_ARG_TEXT * 2:
        errs.append(f"{where}: text too long")


_STRICT = {frozenset(("name", "text")): "name", frozenset(("url", "urlpart")): "urlpart",
           frozenset(("number", "text")): "number", frozenset(("number", "name")): "number"}


def _check_step(step, errs: list, slots: dict, vocab: frozenset, where: str, allow_rev: bool = True) -> None:
    if not isinstance(step, dict):
        errs.append(f"{where}: step is not an object")
        return
    bad_key = [k for k in step if not isinstance(k, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,29}", k)]
    if bad_key:
        errs.append(f"{where}: bad key {str(bad_key[0])[:20]!r}")
    do, call = step.get("do"), step.get("call")
    if (do is None) == (call is None):
        errs.append(f"{where}: needs exactly one of do / call")
        return
    if do is not None:
        if not isinstance(do, str) or do not in vocab:
            errs.append(f"{where}: unknown action {str(do)[:30]!r}")
            return
    elif not isinstance(call, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{1,40}", call):
        errs.append(f"{where}: bad call target")
    args = step.get("args", {})
    if args is None:
        args = {}
    if not isinstance(args, dict):
        errs.append(f"{where}: args is not an object")
        return
    verb = do or "call"
    _walk(verb, "", args, errs, slots, f"{where}.args", 0)
    # flat steps ({"do":"click","x":1}) carry args beside "do": check those too
    flat = {k: v for k, v in step.items() if k not in STEP_KEYS | OBSERVED_KEYS}
    for k, v in step.items():
        if k in OBSERVED_KEYS and k != "label" and isinstance(v, str) and _SLOT.search(v):
            errs.append(f"{where}: slot in {k}")
    for k, v in flat.items():
        _walk(verb, k, v, errs, slots, f"{where}.{k}", 0)
    for k in ("expect", "annot", "say"):
        v = step.get(k)
        if v is None:
            continue
        if isinstance(v, str):
            if _has_ctrl(v) or len(v) > 200:
                errs.append(f"{where}.{k}: bad text")
        elif isinstance(v, dict):
            _walk("", k, v, errs, {}, f"{where}.{k}", 1)
        else:
            errs.append(f"{where}.{k}: bad value")
    if step.get("rev") is not None:
        if allow_rev:
            _check_step(step["rev"], errs, slots, vocab, f"{where}.rev", allow_rev=False)
        else:
            errs.append(f"{where}: rev inside rev")


def _count(steps: list, vocab: frozenset, resolver, depth: int, stack: tuple, errs: list) -> int:
    n = 0
    for s in steps:
        if isinstance(s, dict) and s.get("call") is not None and isinstance(s.get("call"), str):
            cid = s["call"]
            if cid in stack:
                errs.append(f"skill {cid} calls itself")
                continue
            if depth >= MAX_CALL_DEPTH:
                errs.append("skills nested too deep")
                continue
            if resolver is None:
                n += 1
                continue
            try:
                sub = resolver(cid)
            except Exception:  # noqa: BLE001
                sub = None
            if isinstance(sub, dict):
                sub = (sub.get("body") or {}).get("steps") if "body" in sub else sub.get("steps")
            elif hasattr(sub, "body"):
                sub = (getattr(sub, "body", None) or {}).get("steps")
            if not isinstance(sub, list):
                errs.append(f"unknown skill {cid}")
                continue
            n += _count(sub, vocab, resolver, depth + 1, stack + (cid,), errs)
        else:
            n += 1
    return n


def validate_steps(steps, vocab=None, resolver=None) -> list[str]:
    """Errors (empty = fine) for a list of steps. Unknown verbs, bad args, unsafe slots, too many steps.

    `resolver(skill_id) -> steps list | Item | None` lets `call` steps count toward the 12-step cap after expansion."""
    errs: list[str] = []
    v = _vocab(vocab)
    if not isinstance(steps, list):
        return ["steps is not a list"]
    if not steps:
        return ["no steps"]
    for i, s in enumerate(steps):
        _check_step(s, errs, {}, v, f"step {i + 1}")
    n = _count(steps, v, resolver, 0, (), errs)
    if n > MAX_STEPS:
        errs.append(f"too many steps ({n} > {MAX_STEPS})")
    return errs


def slot_types(steps) -> dict:
    """{slot: type} the replay must enforce for these steps (stricter type wins when a slot is used twice)."""
    slots: dict = {}
    for s in steps if isinstance(steps, list) else []:
        _check_step(s, [], slots, _vocab(None) | {str(s.get("do"))} if isinstance(s, dict) else _vocab(None), "s")
    return slots


def check_params(steps, params: dict) -> list[str]:
    """Replay-time guard: the values about to fill {slots}. Blocks '; rm -rf', 'javascript:', '../..' and the like."""
    errs: list[str] = []
    types = slot_types(steps)
    for k, v in (params or {}).items():
        t = types.get(k)
        if t is None:
            if not validate_param(k, v, "text"):
                errs.append(f"parameter {k}: unsafe value")
        elif not validate_param(k, v, t):
            errs.append(f"parameter {k}: not a valid {t}")
    return errs


# ---------------------------------------------------------------- drafts
def _depth(x, d=0) -> int:
    if isinstance(x, dict):
        return max([d] + [_depth(v, d + 1) for v in x.values()])
    if isinstance(x, list):
        return max([d] + [_depth(v, d + 1) for v in x])
    return d


def _clean_step(step):
    if not isinstance(step, dict):
        return step
    out = {k: v for k, v in step.items() if k not in OBSERVED_KEYS or k == "label"}
    if "rev" in out:
        out["rev"] = _clean_step(out["rev"])
    return out


def _declared(draft: Draft) -> set:
    names: set = set()
    for t in draft.triggers():
        names.update(m.group(1) for m in _SLOT.finditer(t))
    body = draft.body if isinstance(draft.body, dict) else {}
    for key in ("params", "slots"):
        p = body.get(key)
        if isinstance(p, dict):
            names.update(str(k) for k in p)
        elif isinstance(p, (list, tuple)):
            names.update(str(x if isinstance(x, str) else (x or {}).get("name", "")) for x in p)
    return names


_GENERIC = frozenset("a an the and or of to is it in on at this that these those what how why who when where which i you we he she they "
                     "me my your our not yes no ok okay do does did be am are was were can could "
                     "will would should just now then so if as for with from by up out".split())


def _is_command(phrase: str) -> bool:
    """A phrase Nimbus already answers itself: the save/yes/no/done words of an offer, and the teach and control commands."""
    try:
        from . import wiring
        if any(rx.match(phrase.strip()) for rx in (wiring._SAVE, wiring._YES, wiring._NO, wiring._DONE, wiring._CANCEL)):
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import teach_parser
        it = teach_parser.parse(phrase)
        return bool(it and it.kind in ("forget", "undo", "show_learned", "stop_learning", "resume_learning", "demo_start", "demo_stop"))
    except Exception:  # noqa: BLE001
        return False


def _bad_trigger(triggers: list) -> str:
    """A trigger that would catch ordinary speech or hijack the answering vocabulary (yes, stop, cancel ...)."""
    try:
        from .teach_parser import _is_reserved
    except Exception:  # noqa: BLE001
        _is_reserved = lambda t: False  # noqa: E731
    for t in triggers:
        lit = [w for w in re.findall(r"\w+", _SLOT.sub(" ", t.lower())) if w]
        if not lit:
            return "trigger would match everything"
        if _is_reserved(t) or _is_command(t):
            return "trigger is reserved (yes, no, stop, cancel, save that, undo ...)"
        if all(w in _GENERIC for w in lit):
            return "trigger is too generic"
    return ""


def check(draft) -> tuple[Draft | None, list[str]]:
    """(cleaned draft, errors). Cleaned draft is None when the input is not a Draft at all."""
    if not isinstance(draft, Draft):
        return None, ["not a draft"]
    errs: list[str] = []
    text = clamp(draft.text, 10 ** 6)
    if not text:
        errs.append("empty text")
    if len(text) > MAX_TEXT:
        errs.append(f"text too long ({len(text)} > {MAX_TEXT})")
    trig = draft.trigger
    if isinstance(trig, str):
        tlist = [trig]
    elif isinstance(trig, (list, tuple)):
        tlist = list(trig)
    elif not trig:
        tlist = []
    else:
        tlist = []
        errs.append("trigger must be text or a list of text")
    if any(not isinstance(t, str) for t in tlist):
        errs.append("trigger must be text")
        tlist = [t for t in tlist if isinstance(t, str)]
    ctl = [clamp(t, 10 ** 6) for t in tlist]
    if len(ctl) > MAX_TRIGGERS:
        errs.append(f"too many triggers ({len(ctl)} > {MAX_TRIGGERS})")
    for t in ctl:
        if len(t) > MAX_TRIGGER:
            errs.append(f"trigger too long ({len(t)} > {MAX_TRIGGER})")
            break
    for t in ctl:
        stray = _SLOT.sub("", t)
        if _ANY_BRACE.search(stray):
            errs.append("trigger has a malformed {slot}")
            break
    if draft.kind in (core.Kind.rule, core.Kind.skill) and not errs:
        bad = _bad_trigger(ctl)
        if bad:
            errs.append(bad)
    new_trigger = ctl if isinstance(trig, (list, tuple)) else (ctl[0] if ctl else "")
    scope = draft.scope if isinstance(draft.scope, str) else ""
    if not scope or _has_ctrl(scope) or len(scope) > 120:
        errs.append("bad scope")
    body = draft.body
    if not isinstance(body, dict):
        errs.append("body is not an object")
        body = {}
    else:
        try:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False)
            if len(raw.encode("utf-8")) > MAX_BODY_BYTES:
                errs.append(f"body too big ({len(raw.encode('utf-8'))} > {MAX_BODY_BYTES} bytes)")
            elif _depth(body) > MAX_DEPTH + 2:
                errs.append("body nested too deep")
        except (TypeError, ValueError):
            errs.append("body is not plain JSON")
    new_body = body
    talk_only = (isinstance(body, dict) and body.get("steps") == [] and draft.kind == core.Kind.rule
                 and any(isinstance(body.get(k), str) and body.get(k).strip() for k in ("say", "rewrite")))
    if talk_only:                       # "when I say X, say Y" / "treat X as Y": text only, nothing to replay
        for k in ("say", "rewrite"):
            v = body.get(k)
            if v is not None and (not isinstance(v, str) or len(v) > 300 or _has_ctrl(v)):
                errs.append(f"bad {k} text")
    if isinstance(body, dict) and "steps" in body and not errs and not talk_only:
        steps = body.get("steps")
        serrs = validate_steps(steps)
        errs.extend(serrs)
        if not serrs:
            slots: dict = {}
            for i, s in enumerate(steps):
                _check_step(s, [], slots, _vocab(None), f"step {i + 1}")
            undeclared = sorted(set(slots) - _declared(draft))
            if undeclared:
                errs.append(f"slot {{{undeclared[0]}}} is not in the trigger or params")
            new_body = {**body, "steps": [_clean_step(s) for s in steps]}
    new_src = clamp(draft.source, 200) if isinstance(draft.source, str) else ""
    new_ev = clamp(draft.evidence_text, MAX_EVIDENCE) if isinstance(draft.evidence_text, str) else ""
    cleaned = dataclasses.replace(draft, text=text, trigger=new_trigger, body=new_body, scope=scope,
                                  source=new_src, evidence_text=new_ev)
    return cleaned, errs


def validate(*args):
    """validate(draft) -> Verdict(REJECT) | None.   validate(ctx, draft) -> cleaned Draft | None, ValueError on reject."""
    draft = args[-1] if args else None
    try:
        cleaned, errs = check(draft)
    except Exception:  # noqa: BLE001  fail closed: core swallows non-ValueError errors and would skip validation
        cleaned, errs = None, ["could not be validated"]
    if len(args) <= 1:
        if errs:
            return Verdict(Op.REJECT, None, "; ".join(errs[:3]))
        return None
    if errs:
        raise ValueError("; ".join(errs[:3]))
    return cleaned if cleaned != draft else None


def register(L) -> None:
    L.register_service("sanitize", sys.modules[__name__])
