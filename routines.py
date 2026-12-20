"""Routines: user-defined phrases that run several steps ("start work": open apps, set a layout, play a playlist, DND).

A routine is a name, optional extra trigger phrases, and a list of steps. Each step is plain text, the same words the
user would say on their own ("open spotify", "turn on do not disturb"). Stored in <config>/routines.json.

  - run: saying the name (or "run start work", "start my start work routine") runs the steps in order. When every step
    is an instant command the whole routine runs without the model; otherwise the daemon hands the model the numbered
    steps as one request.
  - create: "when I say start work, open spotify and turn on do not disturb", "create a routine called wind down that
    pauses the music and locks the screen", or from history: "save what you just did as morning", "save the last 3
    things as standup".
  - manage: "list my routines", "what does start work do", "add open slack to start work routine",
    "remove step 2 from start work routine", "rename start work routine to workday", "delete start work routine".
  - sensitive steps (sending a message, power off, restart) always ask first, in the confirm flow, every time the
    routine runs. Deleting a routine asks too.

This module is pure text and files: it never touches the desktop. The daemon passes in a resolver (its fast_path) and
runs the actions.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time

import quick

PATH = os.path.join(quick.CONFIG_DIR, "routines.json")
MAX_ROUTINES = 40
MAX_STEPS = 20
MAX_NAME = 40
_lock = threading.Lock()
_local = threading.local()  # set while a routine's steps are being resolved: routines do not nest

NUMWORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "a": 1, "an": 1, "that": 1, "it": 1}


# ---------------------------------------------------------------- storage
_cache: dict = {"key": None, "data": {}}


def load() -> dict:
    """{name: {"phrases": [...], "steps": [...], "created": ts}} (names are lower case). Cached by file mtime, because
    every instant-command check asks."""
    try:
        st = os.stat(PATH)
        key = (PATH, st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _cache["key"] == key:
        return json.loads(json.dumps(_cache["data"]))  # a copy: callers edit it
    try:
        with open(PATH, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for k, v in (d.get("routines", d) if isinstance(d, dict) else {}).items():
        if isinstance(v, dict) and isinstance(v.get("steps"), list):
            out[str(k)] = {"phrases": [str(p) for p in v.get("phrases", []) if isinstance(p, str)],
                           "steps": [str(s) for s in v["steps"] if isinstance(s, str) and s.strip()],
                           "created": v.get("created", 0)}
            for extra in ("schedule", "job"):  # kept for the Settings editor (routines_ui.py): the schedule words and the scheduler job id
                if isinstance(v.get(extra), str) and v[extra]:
                    out[str(k)][extra] = v[extra]
    _cache["key"], _cache["data"] = key, out
    return json.loads(json.dumps(out))


def save(routines: dict) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"routines": routines}, f, indent=1, ensure_ascii=False)
    os.replace(tmp, PATH)


def norm(text: str) -> str:
    t = re.sub(r"^(?:(?:hey|hi|ok|okay|yo)\s+)?nimbus\s*[,.!]?\s+", "", text.strip(), flags=re.I)
    t = re.sub(r"[\"“”‘’`]", "", t)
    t = re.sub(r"[.!?,;:]+$", "", t.strip())
    return re.sub(r"\s+", " ", t).strip().lower()


def clean_name(s: str) -> str:
    s = norm(s)
    s = re.sub(r"^(?:the|my|a|an)\s+", "", s)
    s = re.sub(r"\s+(?:routine|macro)$", "", s)
    return s.strip()[:MAX_NAME]


def _drop_schedule(rt: dict) -> None:
    """Remove the scheduler job a routine was scheduled with (Settings > Routines), if any."""
    if not rt.get("job"):
        return
    try:
        import scheduler
        eng = scheduler.SCHED.engine
        if eng is not None:
            eng.delete(rt["job"])
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- finding a routine to run
def find(text: str, routines: dict | None = None) -> tuple[str, dict] | None:
    """The routine a request names: its name or an extra phrase, optionally as "run/start/do (my) X (routine)"."""
    if getattr(_local, "resolving", False):
        return None
    rs = load() if routines is None else routines
    if not rs:
        return None
    t = norm(text)
    if not t:
        return None
    bare = re.sub(r"^(?:please\s+)?(?:(?:can|could) you\s+)?(?:run|start|do|execute|launch|activate|trigger|play)\s+(?:the\s+|my\s+)?", "", t)
    bare = re.sub(r"\s+(?:routine|macro)(?:\s+please)?$", "", bare)
    for cand in (t, bare):
        for name, rt in rs.items():
            if cand == name or cand in (norm(p) for p in rt.get("phrases", [])):
                return name, rt
    return None


# ---------------------------------------------------------------- sensitive steps
def sensitive(actions: list[dict]) -> str | None:
    """Why a step needs a yes every time, or None. Sending messages and power off/restart."""
    for a in actions:
        do = a.get("do")
        if do in ("whatsapp", "discord"):
            return f"send a message to {a.get('to', 'someone')}"
        if do == "type_in" and a.get("send"):
            return f"send a message in {a.get('app', 'an app')}"
        if do == "quick" and (a.get("args") or {}).get("do") == "power":
            return f"{(a['args'].get('what') or 'power off')} the computer"
        if do == "quick" and (a.get("args") or {}).get("do") == "forget":
            return "forget what I know about you"
    return None


# ---------------------------------------------------------------- expanding a routine
def expand(name: str, rt: dict, resolver) -> tuple[str, list[dict], list[str]]:
    """(say, actions, steps the instant path cannot do). resolver(step) -> (say, actions) | None.
    Sensitive steps get a confirm_step action in front of them."""
    actions: list[dict] = []
    slow: list[str] = []
    _local.resolving = True
    try:
        for step in rt["steps"]:
            try:
                r = resolver(step)
            except Exception:  # noqa: BLE001
                r = None
            if not r:
                slow.append(step)
                continue
            why = sensitive(r[1])
            if why:
                actions.append({"do": "confirm_step", "routine": name, "step": step, "why": why})
            actions.extend(r[1])
    finally:
        _local.resolving = False
    n = len(rt["steps"])
    return f"Running {name} ({n} step{'s' if n != 1 else ''})", actions, slow


def model_request(name: str, rt: dict) -> str:
    """The routine as one request for the model, used when some step is not an instant command."""
    steps = " ".join(f"{i}) {s}." for i, s in enumerate(rt["steps"], 1))
    return (f"Do the user's “{name}” routine, these steps in order: {steps} "
            "Ask the user before sending any message or powering anything off.")


def label(a: dict) -> str:
    if a.get("do") == "confirm_step":
        return f"Ask first: {a.get('why', a.get('step', ''))}"
    return "Routine: " + str(a.get("op", ""))


# ---------------------------------------------------------------- the words
VERBS = (r"open|turn|put|play|pause|resume|set|mute|unmute|start|launch|close|switch|go|dnd|do not|volume|lock|show|enable|"
         r"disable|raise|lower|minimi[sz]e|maxi[sz]e|move|search|find|type|take|tell|read|remind|skip|next|stop|toggle|"
         r"connect|disconnect|clear|focus|text|message|send|call|what|how|check|make")
STEP_SPLIT = re.compile(r"\s*;\s*|\s*,\s*(?:and\s+|then\s+)?|\s+and then\s+|\s+then\s+|\s+and\s+(?=(?:" + VERBS + r")(?:s|es)?\b)|\s+after that\s+|\s+next\s+(?=" + VERBS + r"\b)", re.I)


def split_steps(text: str) -> list[str]:
    out = []
    for p in STEP_SPLIT.split(text or ""):
        p = re.sub(r"^(?:and\s+|then\s+|also\s+|please\s+|to\s+|you\s+)+", "", (p or "").strip(), flags=re.I)
        p = p.strip(" .!?\"“”")
        if p:
            out.append(p)
    return out[:MAX_STEPS]


def _word_n(s: str | None) -> int:
    if not s:
        return 1
    s = s.lower()
    return NUMWORDS.get(s) or (int(s) if s.isdigit() else 1)


PATTERNS: list[tuple[str, re.Pattern]] = [
    ("save_history", re.compile(
        r"^(?:save|remember|keep|store|turn|make)\s+(?:(?:what|everything)\s+(?:you|i)\s+(?:just\s+)?(?:did|said|asked|ran)|"
        r"(?:that|this|it)|the\s+last\s+(\w+)\s+(?:things?|commands?|steps?|requests?|actions?)|"
        r"the\s+last\s+(?:thing|command|step|request|action))\s+(?:as|into)\s+(?:a\s+|an\s+)?(?:(?:new\s+)?(?:routine|macro)\s+"
        r"(?:called|named)?\s*)?(.+)$", re.I)),
    ("save_history2", re.compile(
        r"^(?:make|turn)\s+(?:that|this|it|what you (?:just )?did)\s+(?:into\s+)?a\s+(?:routine|macro)\s+(?:called|named)\s+(.+)$", re.I)),
    ("create", re.compile(
        r"^when(?:ever)?\s+i\s+(?:say|type|ask)\s+([^,]+?)\s*,?\s*(?:then\s+)?(?:you\s+)?(?:should\s+|can\s+|will\s+|please\s+)*"
        r"(?:do|run)\s+(?!not\b)(.+)$", re.I)),
    ("create", re.compile(
        r"^when(?:ever)?\s+i\s+(?:say|type|ask)\s+(.+?)\s*,\s*(?:then\s+)?(?:you\s+)?(?:should\s+|can\s+|will\s+|please\s+)*(.+)$", re.I)),
    ("create", re.compile(
        r"^(?:create|make|add|save|set up|build|define|new)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:new\s+)?(?:routine|macro)\s+(?:called|named|for)\s+(.+?)"
        r"\s*(?::|,|\s+that\s+|\s+which\s+|\s+to\s+|\s+with\s+(?:the\s+steps?\s+)?)\s*(?:does\s+|will\s+|should\s+)?(.+)$", re.I)),
    ("list", re.compile(
        r"^(?:list|show|what are|read out|tell me)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+|the\s+)?(?:routines|macros)$|"
        r"^what\s+(?:routines|macros)\s+do\s+i\s+have$|^(?:my\s+)?(?:routines|macros)$", re.I)),
    ("remove_step", re.compile(
        r"^(?:remove|delete|drop)\s+(?:step\s+)?(.+?)\s+from\s+(?:the\s+|my\s+)?(.+?)\s+(?:routine|macro)$", re.I)),
    ("add_step", re.compile(
        r"^add\s+(.+?)\s+to\s+(?:the\s+|my\s+)?(.+?)\s+(?:routine|macro)$", re.I)),
    ("rename", re.compile(
        r"^rename\s+(?:the\s+|my\s+)?(?:routine\s+|macro\s+)?(.+?)(?:\s+routine|\s+macro)?\s+to\s+(.+)$", re.I)),
    ("delete", re.compile(
        r"^(?:delete|remove|forget|drop|get rid of)\s+(?:the\s+|my\s+)?(?:routine|macro)\s+(.+)$", re.I)),
    ("delete", re.compile(
        r"^(?:delete|remove|forget|drop|get rid of)\s+(?:the\s+|my\s+)?(.+?)\s+(?:routine|macro)$", re.I)),
    ("describe", re.compile(
        r"^what(?:'s| is| does)\s+(?:in\s+)?(?:the\s+|my\s+)?(.+?)(?:\s+routine|\s+macro)?(?:\s+do|\s+does)?$|"
        r"^(?:show|tell me|read)\s+(?:me\s+)?(?:the\s+|my\s+)?(.+?)\s+(?:routine|macro)$", re.I)),
]


def parse_manage(text: str, routines: dict | None = None) -> dict | None:
    """{"do": "routine", "op": ..., ...} for a request that creates, lists, edits or deletes routines, or None.
    Pure: nothing is written until the daemon runs the action."""
    if getattr(_local, "resolving", False):
        return None
    t = norm(text)
    if not t or len(t) > 400:
        return None
    rs = load() if routines is None else routines
    for op, rx in PATTERNS:
        m = rx.match(t)
        if not m:
            continue
        g = m.groups()
        if op == "save_history":
            n = _word_n(g[0]) if g[0] else 1
            return {"do": "routine", "op": "save_history", "name": clean_name(g[-1]), "count": n}
        if op == "save_history2":
            return {"do": "routine", "op": "save_history", "name": clean_name(g[0]), "count": 1}
        if op == "create":
            return {"do": "routine", "op": "create", "name": clean_name(g[0]), "steps": split_steps(g[1])}
        if op == "list":
            return {"do": "routine", "op": "list"}
        if op == "remove_step":
            return {"do": "routine", "op": "remove_step", "name": clean_name(g[1]), "which": g[0].strip()}
        if op == "add_step":
            return {"do": "routine", "op": "add_step", "name": clean_name(g[1]), "steps": split_steps(g[0])}
        if op == "rename":
            old = clean_name(g[0])
            if old in rs:
                return {"do": "routine", "op": "rename", "name": old, "new": clean_name(g[1])}
            continue
        if op == "delete":
            name = clean_name(g[0])
            if name in rs or re.search(r"\b(?:routine|macro)\b", t):
                return {"do": "routine", "op": "delete", "name": name}
            continue
        if op == "describe":
            name = clean_name(next(x for x in g if x))
            if name in rs:
                return {"do": "routine", "op": "describe", "name": name}
            continue
    return None


# ---------------------------------------------------------------- doing it
def history_steps(history: list[dict], n: int, now: float | None = None, window: float = 1800.0) -> list[str]:
    """The last n requests that worked (oldest first), from the daemon's recent history. Routine commands and
    requests that failed or were stopped are left out."""
    now = time.time() if now is None else now
    good = []
    for h in history:
        req = str(h.get("request", "")).strip()
        if not req or now - float(h.get("at", 0)) > window:
            continue
        if str(h.get("result", "done")) not in ("done",):
            continue
        if parse_manage(req) is not None or find(req) is not None:
            continue
        good.append(req)
    return good[-max(1, min(n, MAX_STEPS)):]


def check_steps(steps: list[str], resolver) -> tuple[list[str], list[str]]:
    """(steps that run instantly, steps that need the model)."""
    fast, slow = [], []
    _local.resolving = True
    try:
        for s in steps:
            try:
                ok = bool(resolver(s))
            except Exception:  # noqa: BLE001
                ok = False
            (fast if ok else slow).append(s)
    finally:
        _local.resolving = False
    return fast, slow


def _steps_text(steps: list[str]) -> str:
    return "; ".join(f"{i}. {s}" for i, s in enumerate(steps, 1))


def apply(a: dict, history: list[dict], resolver, confirm) -> str:
    """Do a management action. Returns the sentence to say. confirm(summary) -> bool is the daemon's confirm flow."""
    op = a.get("op")
    with _lock:
        rs = load()
        name = a.get("name", "")
        if op == "list":
            if not rs:
                return "You have no routines yet. Say: when I say start work, open Spotify and turn on do not disturb."
            return "Your routines: " + "; ".join(f"{k} ({len(v['steps'])} step{'s' if len(v['steps']) != 1 else ''})"
                                                for k, v in sorted(rs.items()))
        if op in ("create", "save_history"):
            steps = a.get("steps") or []
            if op == "save_history":
                steps = history_steps(history, int(a.get("count") or 1))
                if not steps:
                    return "I have nothing recent to save. Do something first, then say save that as a routine."
            if not name:
                return "What should the routine be called?"
            if parse_manage(name, {}) is not None or len(name.split()) > 6:
                return f"“{name}” is not a good routine name."
            if not steps:
                return f"What should {name} do? Say: when I say {name}, open Spotify and turn on do not disturb."
            bad = [s for s in steps if parse_manage(s, {}) is not None]
            if bad:
                return f"A routine cannot contain routine commands: {bad[0]}."
            # "when I say begin, run the start work routine" makes another phrase for an existing routine
            if len(steps) == 1:
                m = re.match(r"^(?:run\s+|start\s+|do\s+)?(?:the\s+|my\s+)?(.+?)\s+(?:routine|macro)$", norm(steps[0]))
                if m and clean_name(m.group(1)) in rs and clean_name(m.group(1)) != name:
                    rt = rs[clean_name(m.group(1))]
                    if name not in rt["phrases"]:
                        rt["phrases"].append(name)
                    save(rs)
                    return f"Done: “{name}” now also runs {clean_name(m.group(1))}."
            if name not in rs and len(rs) >= MAX_ROUTINES:
                return f"You already have {MAX_ROUTINES} routines. Delete one first."
            fast, slow = check_steps(steps, resolver)
            existed = name in rs
            rs[name] = {**rs.get(name, {}), "phrases": rs.get(name, {}).get("phrases", []), "steps": steps, "created": time.time()}
            save(rs)
            tail = ("all instant, no model needed" if not slow else
                    f"{len(slow)} will use the model: {slow[0]}" + ("…" if len(slow) > 1 else ""))
            return f"{'Updated' if existed else 'Saved'} routine {name}: {_steps_text(steps)}. {tail}."
        if name not in rs:
            near = [k for k in rs if name and (name in k or k in name)]
            return f"No routine called {name}." + (f" Did you mean {near[0]}?" if near else "")
        rt = rs[name]
        if op == "describe":
            return f"{name}: {_steps_text(rt['steps'])}"
        if op == "delete":
            if not confirm(f"Delete routine {name} ({len(rt['steps'])} steps)"):
                return "Okay, kept it."
            _drop_schedule(rs[name])
            del rs[name]
            save(rs)
            return f"Deleted routine {name}."
        if op == "rename":
            new = a.get("new", "")
            if not new or new in rs or parse_manage(new, {}) is not None:
                return f"Cannot rename to “{new}”." if new else "Rename it to what?"
            rs[new] = rs.pop(name)
            if rs[new].get("job"):  # its scheduler job asks for the old name: drop it (re-add the schedule in Settings > Routines)
                _drop_schedule(rs[new])
                rs[new].pop("schedule", None), rs[new].pop("job", None)
            save(rs)
            return f"Renamed {name} to {new}."
        if op == "add_step":
            steps = [s for s in (a.get("steps") or []) if parse_manage(s, {}) is None]
            if not steps:
                return "Add what?"
            if len(rt["steps"]) + len(steps) > MAX_STEPS:
                return f"A routine can have {MAX_STEPS} steps at most."
            rt["steps"].extend(steps)
            save(rs)
            return f"Added to {name}: {_steps_text(rt['steps'])}"
        if op == "remove_step":
            which = str(a.get("which", "")).strip().lower()
            w = re.sub(r"^step\s+", "", which)
            idx = None
            if w.isdigit() or w in NUMWORDS:
                idx = (int(w) if w.isdigit() else NUMWORDS[w]) - 1
            elif w in ("last", "the last", "last one"):
                idx = len(rt["steps"]) - 1
            else:
                hits = [i for i, s in enumerate(rt["steps"]) if w and w in s.lower()]
                idx = hits[0] if len(hits) == 1 else None
            if idx is None or not 0 <= idx < len(rt["steps"]):
                return f"I could not tell which step is “{which}”. {name}: {_steps_text(rt['steps'])}"
            gone = rt["steps"].pop(idx)
            if not rt["steps"]:
                del rs[name]
                save(rs)
                return f"Removed {gone}. {name} had no steps left, so it is gone."
            save(rs)
            return f"Removed {gone}. {name}: {_steps_text(rt['steps'])}"
    return "I did not understand that routine command."
