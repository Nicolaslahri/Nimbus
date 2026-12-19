"""Contextual tips and feature discovery (onboarding plan, sections 7 to 9).

COMMANDS
  tips_next {context}   -> `tip` event, or nothing. `context` is a string key ("browser_words") or
                           {key, busy, listening}. The key "idle" asks for the one-line day-2/7/21 strip.
  tips_dismiss {id}     -> one "Not now". Two of them (or {never: true}) mean never again.
                           {accepted: true} records that the user took the action (also never again).
  tips_off {id, off}    -> the per-feature "Off" switch in Settings > Discover.
  tips_list             -> `tips {items[]}`: every catalog entry that exists in this build.
  tips_discover         -> `open_discover` event (voice: "what can you do?").

Rules enforced here, not in the UI:
  - nothing until setup is done, and nothing in the first 10 minutes after it finished
  - nothing while a task runs or while listening
  - at most one offer per daemon session (the strip counts separately, once per session)
  - two dismissals of one tip mean never again
  - an entry whose `requires` is not a command or check of this build is never returned
State lives in onboarding.json (part 1's state API) under `tips`: {seen[], dismissed{id: n}, lastOfferAt, sessionOffered}
plus the additive keys acted[], off[], offeredAt{}, stripDays[], sessionStrip.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid

from nimbus_onboarding import state as _state

HERE = os.path.dirname(os.path.abspath(__file__))
CATALOG_PATH = os.path.join(HERE, "tips_catalog.json")

QUIET_AFTER_FINISH_S = 10 * 60
NEVER_AFTER = 2
STRIP_DAYS = (2, 7, 21)
REOFFER_GAP_S = 24 * 3600
SESSION_ID = uuid.uuid4().hex  # one per daemon process: "sessionOffered" is compared against it
IDLE = "idle"

_lock = threading.Lock()
_known_cache: set[str] | None = None


def _now() -> float:
    return time.time()


# ---------------------------------------------------------------- catalog

REQUIRED = {"id": str, "title": str, "body": str, "trigger": str, "requires": str, "action": dict, "minDay": int}


def validate_catalog(doc) -> list[str]:
    """Problems with a catalog document, empty when it is valid."""
    errs: list[str] = []
    if not isinstance(doc, dict) or not isinstance(doc.get("tips"), list):
        return ["catalog must be an object with a `tips` list"]
    seen: set[str] = set()
    for i, e in enumerate(doc["tips"]):
        where = f"tips[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{where}: not an object")
            continue
        for k, t in REQUIRED.items():
            if k not in e:
                errs.append(f"{where}: missing `{k}`")
            elif not isinstance(e[k], t) or isinstance(e[k], bool):
                errs.append(f"{where}: `{k}` must be {t.__name__}")
        for k in ("id", "title", "body", "trigger", "requires"):
            if isinstance(e.get(k), str) and not e[k].strip():
                errs.append(f"{where}: `{k}` is empty")
        if isinstance(e.get("id"), str):
            if not re.fullmatch(r"[a-z][a-z0-9_]*", e["id"]):
                errs.append(f"{where}: `id` must be snake_case")
            if e["id"] in seen:
                errs.append(f"{where}: duplicate id {e['id']}")
            seen.add(e["id"])
        a = e.get("action")
        if isinstance(a, dict):
            if not isinstance(a.get("label"), str) or not a.get("label"):
                errs.append(f"{where}: action.label required")
            if not isinstance(a.get("cmd"), str) or not a.get("cmd"):
                errs.append(f"{where}: action.cmd required")
            if "payload" in a and not isinstance(a["payload"], dict):
                errs.append(f"{where}: action.payload must be an object")
        if isinstance(e.get("minDay"), int) and e["minDay"] < 1:
            errs.append(f"{where}: minDay must be >= 1")
        if "strip" in e and not isinstance(e["strip"], bool):
            errs.append(f"{where}: strip must be boolean")
        if "icon" in e and not isinstance(e["icon"], str):
            errs.append(f"{where}: icon must be a string")
        for k in ("title",):
            if isinstance(e.get(k), str) and len(e[k]) > 48:
                errs.append(f"{where}: `{k}` longer than 48 characters (one line)")
        if isinstance(e.get("body"), str) and (e["body"].count(".") > 2 or "!" in e["body"]):
            errs.append(f"{where}: body must be one short sentence, no exclamation marks")
    return errs


def load_catalog(path: str | None = None) -> list[dict]:
    try:
        with open(path or CATALOG_PATH, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return []
    if validate_catalog(doc):
        return []
    return doc["tips"]


# ---------------------------------------------------------------- what exists in this build

def _scan_daemon_commands() -> set[str]:
    out: set[str] = set()
    for base in (os.path.dirname(HERE),):
        try:
            with open(os.path.join(base, "nimbusd.py"), encoding="utf-8") as f:
                src = f.read()
        except OSError:
            continue
        out.update(re.findall(r'\bcmd\s*==\s*"([a-z_0-9]+)"', src))
        for grp in re.findall(r'\bcmd\s+in\s*[\(\[\{]([^)\]\}]*)[\)\]\}]', src):
            out.update(re.findall(r'"([a-z_0-9]+)"', grp))
    return out


def _package_names() -> set[str]:
    out: set[str] = set()
    pkg = __package__ or "nimbus_onboarding"
    try:
        files = [f[:-3] for f in os.listdir(HERE) if f.startswith("cmd_") and f.endswith(".py")]
    except OSError:
        files = []
    import importlib
    for name in files:
        full = f"{pkg}.{name}"
        mod = sys.modules.get(full)
        if mod is None:
            try:
                mod = importlib.import_module(full)
            except Exception:  # noqa: BLE001 - a broken sibling must not hide the others
                continue
        for attr in ("COMMANDS", "CHECKS"):
            d = getattr(mod, attr, None)
            if isinstance(d, dict):
                out.update(str(k) for k in d)
    return out


def known_names(daemon=None, refresh: bool = False) -> set[str]:
    """Command and check names that exist in this build."""
    global _known_cache
    if _known_cache is None or refresh:
        _known_cache = _scan_daemon_commands() | _package_names()
    names = set(_known_cache)
    extra = getattr(daemon, "known_commands", None)
    if extra:
        try:
            names |= set(extra)
        except TypeError:
            pass
    return names


def available(entry: dict, names: set[str]) -> bool:
    """`requires` is a name, or `a|b` for any of several."""
    req = str(entry.get("requires", "")).strip()
    return bool(req) and any(p.strip() in names for p in req.split("|"))


# ---------------------------------------------------------------- state

CFG_DIR: str | None = None  # tests point this at a temp folder; None means the real config folder


def _file() -> str:
    return _state.path(CFG_DIR)


def _read() -> tuple[dict, bool]:
    """(document, writable). No file gives ({}, False): tips never create the onboarding state. A file that exists but
    cannot be parsed is left alone."""
    if not os.path.isfile(_file()):
        return {}, False
    doc = _state.load(CFG_DIR)
    return (doc, True) if doc is not None else ({}, False)


def _write(doc: dict) -> None:
    _state.save(doc, CFG_DIR)  # atomic, scrubbed, part 1's single writer


def _tips(doc: dict) -> dict:
    t = doc.get("tips")
    if not isinstance(t, dict):
        t = {}
    t.setdefault("seen", [])
    t.setdefault("dismissed", {})
    t.setdefault("lastOfferAt", None)
    t.setdefault("sessionOffered", None)
    for k in ("acted", "off", "stripDays"):
        t.setdefault(k, [])
    t.setdefault("offeredAt", {})
    t.setdefault("sessionStrip", None)
    return t


def _ts(v) -> float | None:
    """Seconds since the epoch from a number (s or ms) or an ISO string."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    if isinstance(v, str) and v.strip():
        s = v.strip()
        try:
            return _ts(float(s))
        except ValueError:
            pass
        import datetime
        try:
            d = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return d.timestamp()
    return None


def finished_at(doc: dict) -> float | None:
    f = _ts(doc.get("finishedAt"))
    if f is not None:
        return f
    stamps = []
    for s in (doc.get("steps") or {}).values():
        if isinstance(s, dict):
            for k in ("doneAt", "skippedAt"):
                v = _ts(s.get(k))
                if v is not None:
                    stamps.append(v)
    return max(stamps) if stamps else None


def day_number(doc: dict, now: float) -> int:
    start = _ts(doc.get("welcomeShownAt"))
    if start is None:
        cands = [x for x in (_ts(s.get("doneAt")) for s in (doc.get("steps") or {}).values() if isinstance(s, dict)) if x is not None]
        start = min(cands) if cands else _ts(doc.get("firstWinAt"))
    if start is None:
        return 1
    return max(1, int((now - start) // 86400) + 1)


# ---------------------------------------------------------------- rules

def _busy(daemon, ctx: dict) -> bool:
    if ctx.get("busy") or ctx.get("listening") or getattr(daemon, "listening", False):
        return True
    t = getattr(daemon, "task", None)
    return bool(t and not getattr(t, "stopped", False) and getattr(t, "_running", False))


def _parse_ctx(payload) -> dict:
    p = payload.get("context") if isinstance(payload, dict) else payload
    if isinstance(p, str):
        return {"key": p}
    if isinstance(p, dict):
        out = dict(p)
        out["key"] = str(out.get("key", ""))
        return out
    if isinstance(payload, dict) and ("busy" in payload or "listening" in payload):
        return {"key": "", **{k: payload[k] for k in ("busy", "listening") if k in payload}}
    return {"key": ""}


def _never(tips: dict, tid: str) -> bool:
    return (tips["dismissed"].get(tid, 0) >= NEVER_AFTER) or tid in tips["acted"] or tid in tips["off"]


def _public(e: dict, kind: str) -> dict:
    a = e.get("action") or {}
    return {
        "id": e["id"], "title": e["title"], "body": e["body"], "icon": e.get("icon", "lightbulb"),
        "kind": kind, "trigger": e["trigger"],
        "action": {"label": a.get("label", ""), "cmd": a.get("cmd", ""), "payload": a.get("payload", {})},
    }


def next_tip(doc: dict, catalog: list[dict], names: set[str], ctx: dict, daemon=None, now: float | None = None):
    """Pure decision: (tip dict | None, mutated tips state). Does not write."""
    now = _now() if now is None else now
    tips = _tips(doc)
    if doc.get("phase") != "done" or _busy(daemon, ctx):
        return None, tips
    fin = finished_at(doc)
    if fin is not None and now - fin < QUIET_AFTER_FINISH_S:
        return None, tips
    day = day_number(doc, now)
    live = [e for e in catalog if available(e, names) and not _never(tips, e["id"]) and e["minDay"] <= day]

    if ctx.get("key") == IDLE:
        if day not in STRIP_DAYS or day in tips["stripDays"] or tips["sessionStrip"] == SESSION_ID:
            return None, tips
        for e in live:
            if e.get("strip"):
                tips["stripDays"].append(day)
                tips["sessionStrip"] = SESSION_ID
                if e["id"] not in tips["seen"]:
                    tips["seen"].append(e["id"])
                tips["offeredAt"][e["id"]] = now
                return _public(e, "strip"), tips
        return None, tips

    if tips["sessionOffered"] == SESSION_ID:
        return None, tips
    for e in live:
        if e["trigger"] != ctx.get("key"):
            continue
        last = _ts(tips["offeredAt"].get(e["id"]))
        if last is not None and now - last < REOFFER_GAP_S:
            continue
        if e["id"] not in tips["seen"]:
            tips["seen"].append(e["id"])
        tips["offeredAt"][e["id"]] = now
        tips["lastOfferAt"] = now
        tips["sessionOffered"] = SESSION_ID
        return _public(e, "offer"), tips
    return None, tips


def _emit(daemon, ev: str, data) -> None:
    fn = getattr(daemon, "emit", None)
    if callable(fn):
        fn(ev, data)


def _mutate(fn) -> dict | None:
    """Read, change `tips`, write back atomically, keeping every other field."""
    with _lock:
        doc, ok = _read()
        if not ok:
            return None
        tips = _tips(doc)
        fn(doc, tips)
        doc["tips"] = tips
        _write(doc)
        return tips


# ---------------------------------------------------------------- commands

def tips_next(daemon, payload) -> None:
    ctx = _parse_ctx(payload)
    with _lock:
        doc, ok = _read()
        if not ok:
            return
        tip, tips = next_tip(doc, load_catalog(), known_names(daemon), ctx, daemon)
        if tip is None:
            return
        doc["tips"] = tips
        _write(doc)
    _emit(daemon, "tip", tip)


def tips_dismiss(daemon, payload) -> None:
    payload = payload or {}
    tid = str(payload.get("id", ""))
    if tid not in {e["id"] for e in load_catalog()}:
        return

    def go(doc, tips):
        if payload.get("accepted"):
            if tid not in tips["acted"]:
                tips["acted"].append(tid)
        elif payload.get("never"):
            tips["dismissed"][tid] = max(NEVER_AFTER, tips["dismissed"].get(tid, 0))
        else:
            tips["dismissed"][tid] = tips["dismissed"].get(tid, 0) + 1
    _mutate(go)


def tips_off(daemon, payload) -> None:
    payload = payload or {}
    tid = str(payload.get("id", ""))
    if tid not in {e["id"] for e in load_catalog()}:
        return
    want = bool(payload.get("off", True))

    def go(doc, tips):
        if want and tid not in tips["off"]:
            tips["off"].append(tid)
        if not want:
            tips["off"] = [x for x in tips["off"] if x != tid]
            tips["dismissed"].pop(tid, None)
    if _mutate(go) is not None:
        tips_list(daemon, {})


def tips_list(daemon, payload=None) -> None:
    names = known_names(daemon)
    with _lock:
        doc, _ = _read()
    tips = _tips(doc)
    items = []
    for e in load_catalog():
        if not available(e, names):
            continue
        it = _public(e, "feature")
        it["off"] = e["id"] in tips["off"]
        it["dismissed"] = tips["dismissed"].get(e["id"], 0)
        it["tried"] = e["id"] in tips["acted"]
        items.append(it)
    _emit(daemon, "tips", {"items": items})


def tips_discover(daemon, payload=None) -> None:
    _emit(daemon, "open_discover", {})
    tips_list(daemon, {})


DISCOVER_PHRASE = re.compile(
    r"^\s*(hey nimbus[, ]*)?(what (can|could) (you|nimbus) do|what are (your|the) (features|abilities)|what do you do|show me what you can do)\s*[?.!]*\s*$",
    re.I,
)


def is_discover_phrase(text: str) -> bool:
    """True for "what can you do?" so the voice path can open Settings > Discover."""
    return bool(DISCOVER_PHRASE.match(text or ""))


COMMANDS = {
    "tips_next": tips_next,
    "tips_dismiss": tips_dismiss,
    "tips_off": tips_off,
    "tips_list": tips_list,
    "tips_discover": tips_discover,
}
CHECKS: dict = {}
