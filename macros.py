"""Recorded tasks that Nimbus can replay by name without asking the model (~/.config/nimbus/macros.json, 0600).

- Task.run_actions records every action that worked (record_step). When a task ends ok it becomes `last_run`.
- "save that as invoice" stores last_run under a name; "run invoice" gives its steps back as ordinary action dicts.
- Clicks on page elements are stored by role + name (plus which one of equals), never by element number or pixel,
  and found again on the fresh page when replayed (reground). Desktop clicks keep their pixel only as a fallback that
  is used when the window is exactly where it was.
- Nothing secret is ever stored: password fields and key-looking text are not recorded and such a run cannot be saved.
Not scheduling: that lives elsewhere. Macros run only when asked.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time

if sys.platform.startswith("win"):
    PATH = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"),
                        "nimbus", "macros.json")
else:
    PATH = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")),
                        "nimbus", "macros.json")
MAX_MACROS = 50
MAX_STEPS = 60
_lock = threading.Lock()
_last: dict = {}   # {"request": str, "steps": [...], "secret": bool}: the last task that ended ok

# Actions that say or draw something but change nothing: not part of a macro.
SKIP = {"macro_say", "note", "clear_drawing", "draw", "say", "look", "wait_ui"}
KEEP = ("do", "label", "text", "keys", "target", "url", "enter", "new_tab", "button", "count", "dy", "dx", "notches",
        "selector", "send", "app", "name", "action", "value", "what", "arg", "args", "fn", "slots", "op")
SECRET_FIELD = re.compile(r"(?i)pass(?:word|code|phrase)?\b|\bpin\b|\bcvv\b|\bcvc\b|secret|token|api[ _-]?key|"
                          r"card number|security code|one[- ]time|2fa|otp")
SECRET_TEXT = re.compile(r"(?i)\b(?:sk|pk|rk|ghp|gho|xox[bpa]|AKIA|AIza)[-_A-Za-z0-9]{12,}|"
                         r"\b(?:key|secret|token|password|passwd|api[_-]?key)\b\s*[\"':=]\s*\S{6,}|"
                         r"\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{10,}|\b[A-Fa-f0-9]{32,}\b|"
                         r"\b(?:[A-Za-z0-9+/]{40,}={0,2})\b")


# Never stored and never replayed: they change what Nimbus keeps or run commands, and a replayed macro has no model
# and no fresh look at the page, so text a page talked the model into must not become a standing routine.
NO_REPLAY = {"quick", "remember", "forget", "mem_review", "run", "debug_report", "premiere_cmd", "edit_video"}
URL_SECRET = re.compile(r"(?i)[?&#;](?:[\w.-]*(?:token|key|secret|pass(?:word)?|auth|sig(?:nature)?|session|code)[\w.-]*)=[^&#\s]{6,}|"
                        r"://[^/\s:@]+:[^/\s@]+@")


class MacroError(RuntimeError):
    """A replay step could not be done; the message goes to the model as 'macro step N failed: ...'."""


# ---- storage
def _load() -> dict:
    try:
        with open(PATH, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    if not isinstance(d, dict) or not isinstance(d.get("macros"), dict):
        d = {"macros": {}}
    d["macros"] = {k: v for k, v in d["macros"].items() if isinstance(v, dict) and isinstance(v.get("steps"), list)}
    return d


def _save(d: dict) -> None:
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PATH)


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 _-]", " ", name.lower())).strip()[:40]


def names() -> list[str]:
    return sorted(_load()["macros"])


def get(name: str) -> dict | None:
    return _load()["macros"].get(norm(name))


def forget(name: str) -> bool:
    with _lock:
        d = _load()
        if d["macros"].pop(norm(name), None) is None:
            return False
        _save(d)
        return True


def _strings(v, depth: int = 0):
    if isinstance(v, str):
        yield v
    elif depth < 4 and isinstance(v, dict):
        for x in v.values():
            yield from _strings(x, depth + 1)
    elif depth < 4 and isinstance(v, (list, tuple)):
        for x in v:
            yield from _strings(x, depth + 1)


def is_secret_step(a: dict, el: dict | None = None) -> bool:
    if a.get("secret"):
        return True
    if any(SECRET_TEXT.search(t) or URL_SECRET.search(t) for k, v in a.items() if k != "el" for t in _strings(v)):
        return True   # a key or token in a url, keys, value, arg, args ... not only in typed text
    if a.get("do") in ("type", "web_type", "type_in"):
        e = el or a.get("el") or {}
        if SECRET_FIELD.search(f"{e.get('role', '')} {e.get('name', '')} {e.get('label', '')} {a.get('label', '')}"):
            return True
        if SECRET_TEXT.search(str(a.get("text", ""))):
            return True
    return False


def save(name: str, steps: list[dict], request: str = "", param: str = "") -> tuple[bool, str]:
    """Store steps under name. Returns (ok, message for the user)."""
    key = norm(name)
    if not key:
        return False, "Give the macro a name"
    if any(is_secret_step(s) for s in steps) or _last.get("secret"):
        return False, "That task typed something secret, so I will not save it"
    if not steps:
        return False, "There is nothing to save yet"
    if len(steps) > MAX_STEPS:
        return False, f"That was {len(steps)} steps; a macro can have at most {MAX_STEPS}"
    steps = json.loads(json.dumps(steps))
    if param:
        hit = False
        for s in steps:
            if param in str(s.get("text", "")):
                s["text"] = str(s["text"]).replace(param, "{text}")
                hit = True
        if not hit:
            return False, f"I did not type “{param}” in that task"
    with _lock:
        d = _load()
        if key not in d["macros"] and len(d["macros"]) >= MAX_MACROS:
            return False, f"Already {MAX_MACROS} macros; forget one first"
        d["macros"][key] = {"steps": steps, "request": request[:200], "at": time.strftime("%Y-%m-%d"),
                            "param": any("{text}" in str(s.get("text", "")) for s in steps)}
        _save(d)
    return True, f"Saved “{key}” ({len(steps)} step{'s' if len(steps) != 1 else ''})"


# ---- recording
def set_last(request: str, steps: list[dict], secret: bool = False) -> None:
    _last.clear()
    if steps or secret:
        _last.update({"request": request, "steps": list(steps), "secret": secret})


def last() -> dict:
    return _last


def window_of(windows: list[dict] | None) -> dict:
    w = next((w for w in windows or [] if w.get("focused")), None)
    return {"class": w.get("app", ""), "lat": w.get("lat"), "lsize": w.get("lsize")} if w else {}


def snapshot(a: dict, el: dict | None, nth: int, windows: list[dict] | None) -> dict | None:
    """The replayable form of a just-done action, or None to skip it. Marks a secret one: {"secret": True}."""
    do = a.get("do")
    if not do or do in SKIP:
        return None
    if do in NO_REPLAY:
        return None
    if is_secret_step(a, el):
        return {"secret": True}
    s = {k: a[k] for k in KEEP if k in a}
    win = window_of(windows)
    if do in ("web_click", "web_type") and el:
        s["el"] = {"role": el.get("role", ""), "name": el.get("name", ""), "nth": nth}
        if win.get("class"):
            s["win"] = win["class"]
    elif do in ("click", "move", "drag", "scroll", "hover") and "x" in a:
        xy = {k: a[k] for k in ("x", "y", "x2", "y2") if k in a}
        if a.get("label"):   # named: the name is the stable part, the pixel is only a fallback
            s["fallback"] = {**xy, "win": win}
        else:
            s.update(xy)
            if win:
                s["win"] = win
    elif do in ("web_click", "web_type"):
        s["n"] = a.get("n")   # no element list at the time: keep the number, it is all there is
    return s


def element_nth(elements: list[dict], el: dict | None) -> int:
    if not el:
        return 0
    same = [e for e in elements if e.get("role") == el.get("role") and e.get("name") == el.get("name")]
    return next((i for i, e in enumerate(same) if e.get("n") == el.get("n")), 0)


# ---- replay
def reground(el: dict, elements: list[dict]) -> dict | None:
    """The element on the fresh page matching role + name (the nth of equals when several)."""
    role, name = el.get("role", ""), _w(el.get("name", ""))
    cands = [e for e in elements if e.get("role") == role]
    for ok in (lambda e: _w(e.get("name", "")) == name,
               lambda e: bool(name) and bool(_w(e.get("name", ""))) and
               (name in _w(e.get("name", "")) or _w(e.get("name", "")) in name)):
        hit = [e for e in cands if ok(e)]
        if hit:
            return hit[min(int(el.get("nth") or 0), len(hit) - 1)]
    return None


def _w(s: str) -> str:
    return re.sub(r"\s+", " ", str(s)).strip().lower()


def resolve_desktop(a: dict, windows: list[dict] | None) -> dict:
    """Stored pixels, if the window is where it was when recorded. Else MacroError."""
    fb = a.get("fallback")
    if not fb:
        return a
    was = fb.get("win") or {}
    now = window_of(windows)
    if not was or now.get("class") != was.get("class") or now.get("lat") != was.get("lat") or now.get("lsize") != was.get("lsize"):
        raise MacroError(f"the {a.get('label') or 'target'} window moved or changed, so its position is not safe to reuse")
    b = {k: v for k, v in a.items() if k != "fallback"}
    b.update({k: v for k, v in fb.items() if k != "win"})
    return b


def steps_to_actions(m: dict, name: str, value: str = "") -> list[dict]:
    out = []
    bad = next((s.get("do") for s in m["steps"] if not isinstance(s, dict) or s.get("do") in NO_REPLAY), None)
    if bad is not None:   # a stored file that was edited or written by an older build: refuse the whole macro
        raise MacroError(f"step type “{bad}” is not allowed in a macro")
    for i, s in enumerate(m["steps"], 1):
        a = json.loads(json.dumps(s))
        if "text" in a:
            a["text"] = str(a["text"]).replace("{text}", value)
        a["macro"], a["step"], a["of"] = name, i, len(m["steps"])
        out.append(a)
    return out


# ---- commands
_NAME = r"[\w][\w .'-]{0,40}?"
SAVE = re.compile(r"^(?:please\s+)?(?:save|remember|store|record|keep)(?:\s+how\s+to\s+do)?\s+(?:that|this|it|the last (?:task|one))"
                  r"(?:\s+(?:task|macro))?\s+as\s+(?:a\s+)?(?:macro\s+)?(?:called\s+|named\s+)?(" + _NAME + r")"
                  r"(?:\s*,?\s+with\s+(.+?)\s+as\s+the\s+(?:text|parameter|variable|value))?$", re.I)
AGAIN = re.compile(r"^(?:please\s+)?(?:do|run|play|repeat|replay|redo)\s+(?:that|this|it)\s+(?:one\s+)?again$|"
                   r"^(?:please\s+)?(?:again|repeat that|redo that|replay that|do it again)$", re.I)
LIST = re.compile(r"^(?:list|show|what are|what)\s*(?:me\s+)?(?:all\s+)?(?:my|the)?\s*(?:saved\s+)?macros(?:\s+do i have)?$|"
                  r"^what macros do i have$", re.I)
FORGET = re.compile(r"^(?:forget|delete|remove)\s+(?:the\s+)?macro\s+(?:called\s+|named\s+)?(" + _NAME + r")$", re.I)
SHOW = re.compile(r"^(?:show|describe|what does|what's in|explain)\s+(?:the\s+)?macro\s+(?:called\s+|named\s+)?(" + _NAME + r")(?:\s+do)?$", re.I)
RUN = re.compile(r"^(?:please\s+)?(?:run|do|play|start|replay)\s+(?:the\s+)?(macro\s+)?(?:called\s+|named\s+)?(.+?)$", re.I)


def label(s: dict) -> str:
    do = s.get("do", "?")
    if s.get("el"):
        return f"{do.replace('web_', '').capitalize()} {s['el'].get('name') or s['el'].get('role')}"
    if do in ("type", "web_type"):
        return f"Type “{str(s.get('text', ''))[:30]}”"
    if do == "web_go":
        return "Open " + re.sub(r"^https?://(www\.)?", "", str(s.get("url", "")))[:40]
    if do == "key":
        return "Press " + str(s.get("keys", ""))
    return str(s.get("label") or s.get("target") or do)


def handle(text: str) -> tuple[str, list[dict]] | None:
    """Macro commands, before the model sees them. (say, actions) or None when this is not a macro request."""
    t = re.sub(r"^(?:hey\s+)?nimbus[, ]+", "", text.strip(), flags=re.I).rstrip(".!?").strip()
    if not t or len(t) > 120:
        return None
    say = lambda s: (s, [{"do": "macro_say", "text": s}])   # noqa: E731
    m = SAVE.match(t)
    if m:
        l = last()
        if not l.get("steps") and not l.get("secret"):
            return say("There is nothing to save yet; do something first")
        ok, msg = save(m.group(1), l.get("steps", []), l.get("request", ""), (m.group(2) or "").strip())
        return say(msg)
    if LIST.match(t):
        ns = names()
        return say(("Macros: " + ", ".join(ns)) if ns else "No macros yet. Do a task, then say “save that as <name>”")
    m = FORGET.match(t)
    if m:
        return say(f"Forgot “{norm(m.group(1))}”" if forget(m.group(1)) else f"No macro called “{norm(m.group(1))}”")
    m = SHOW.match(t)
    if m:
        mac = get(m.group(1))
        if not mac:
            return say(f"No macro called “{norm(m.group(1))}”")
        steps = mac["steps"]
        return say(f"“{norm(m.group(1))}”: " + "; ".join(f"{i}. {label(s)}" for i, s in enumerate(steps[:12], 1)) +
                   (" ..." if len(steps) > 12 else ""))
    if AGAIN.match(t):
        l = last()
        if not l.get("steps"):
            return None   # nothing recorded: let the model work out what "that" was
        try:
            return f"Doing that again ({len(l['steps'])} steps)", steps_to_actions({"steps": l["steps"]}, "last run")
        except MacroError as e:
            return say(f"I will not repeat that: {e}")
    m = RUN.match(t)
    if m:
        explicit, rest = bool(m.group(1)), m.group(2).strip()
        value = ""
        wm = re.match(r"^(.+?)\s+with\s+(.+)$", rest, re.I)
        mac = get(rest)
        if wm and not mac:
            mac, rest, value = get(wm.group(1)), wm.group(1), wm.group(2).strip().strip("\"“”'")
        if not mac:
            return say(f"No macro called “{norm(rest)}”") if explicit else None
        if mac.get("param") and not value:
            return say(f"“{norm(rest)}” needs a value: say “run {norm(rest)} with ...”")
        if value and SECRET_TEXT.search(value):
            return say("That value looks like a secret, so I will not type it from a macro")
        try:
            return f"Running {norm(rest)} ({len(mac['steps'])} steps)", steps_to_actions(mac, norm(rest), value)
        except MacroError as e:
            return say(f"I will not run “{norm(rest)}”: {e}")
    return None


# ---- hooks used by nimbusd.Task
def prepare(task, a: dict, windows: list[dict]) -> dict:
    """Make a replayed action runnable: find its element on the live page, or its window-checked pixel."""
    if not a.get("macro"):
        return a
    a = resolve_desktop(a, task.windows() if a.get("fallback") else windows)
    el = a.get("el")
    if not el or a.get("do") not in ("web_click", "web_type"):
        return a
    if not task.d.bridge.up:
        raise MacroError("the browser extension is not connected")
    found = None
    for attempt in range(4):   # the page may still be loading after the previous step
        task.page_note(task.windows())
        found = reground(el, (task.page or {}).get("elements", []))
        if found:
            break
        time.sleep(0.6)
    if not found:
        raise MacroError(f"no {el.get('role', 'element')} “{el.get('name', '')}” on the page")
    return {**a, "n": found["n"]}


def record(task, a: dict, windows: list[dict], el: dict | None) -> None:
    """Called after an action worked. el is the page element it used (looked up before it ran)."""
    if len(task.recorded) > MAX_STEPS:
        return
    nth = element_nth((task.page or {}).get("elements", []), el)
    s = snapshot(a, el, nth, windows)
    if s is None:
        return
    if s.get("secret"):
        task.rec_secret = True
        return
    task.recorded.append(s)


# ---- Settings > Learned > Macros: {"cmd":"macro","op":"list|rename|delete","id":name,"name":new}; running goes through the normal
# request path ("run <name>") so params, secrets and confirmations behave as when spoken.
def ui_list() -> list[dict]:
    return [{"id": k, "name": k, "steps": len(m.get("steps") or []), "request": m.get("request", ""), "lastRun": m.get("at", ""),
             "param": bool(m.get("param"))} for k, m in sorted(_load()["macros"].items())]


def rename(old: str, new: str) -> tuple[bool, str]:
    a, b = norm(old), norm(new)
    if not b:
        return False, "Give the macro a name"
    with _lock:
        d = _load()
        if a not in d["macros"]:
            return False, f"No macro called \u201c{a}\u201d"
        if b != a and b in d["macros"]:
            return False, f"There is already a macro called \u201c{b}\u201d"
        d["macros"][b] = d["macros"].pop(a)
        _save(d)
    return True, b


def ui_command(o: dict, emit) -> None:
    op, mid = str(o.get("op", "list")), str(o.get("id", ""))
    if op == "rename":
        ok, msg = rename(mid, str(o.get("name", "")))
        if not ok:
            emit("widget_error", {"id": "", "error": msg})
    elif op == "delete":
        forget(mid)
    emit("macros", {"macros": ui_list()})
