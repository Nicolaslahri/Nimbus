"""Instant control of running loops: stop, pause, resume, faster, slower, reverse, 'a bit more', 'speed 2x',
'what's running'. Matched by regex, no model, so it answers in well under 50 ms. Anything that is not a loop
control returns None so the normal flow (STOP_WORDS, Intent, fast_path) goes on."""
from __future__ import annotations

import re

LEAD = r"^\W*(?:(?:hey|ok|okay|yo|please)\s+)*(?:nimbus\W+)?(?:please\s+)?"
TAIL = r"(?:\s+(?:please|now|nimbus|thanks|ok))*\W*$"

# words people use for a kind of loop ("stop scrolling" -> scroll)
KIND_WORDS = {
    "scroll": "scroll", "scrolling": "scroll", "scroller": "scroll",
    "ads": "skip_ads", "ad": "skip_ads", "skipping": "skip_ads", "skip": "skip_ads",
    "refresh": "refresh", "refreshing": "refresh", "reload": "refresh", "reloading": "refresh",
    "click": "click", "clicking": "click", "clicker": "click",
    "watch": "watch", "watching": "watch", "watcher": "watch",
    "reading": "readalong", "read": "readalong", "readalong": "readalong",
    "awake": "keep_awake", "volume": "hold_volume",
}
GENERIC = {"it", "that", "this", "the loop", "loop", "everything", "all", "that one", "this one", "them", "the scroll"}

_STOP = r"(?:stop|cancel|enough|that'?s enough|that is enough|ruko|bas|end|quit|kill)"
RE_STOP_ALL = re.compile(LEAD + r"(?:stop|cancel|end|kill)\s+(?:all|everything|them all|all of them)(?:\s+loops?)?" + TAIL, re.I)
RE_STOP = re.compile(LEAD + r"(?:ok\s+|okay\s+)?(?:" + _STOP + r")(?:\s+(?:it|that|this|that one|this one))?" + TAIL, re.I)
RE_STOP_X = re.compile(LEAD + r"(?:stop|cancel|end|kill)\s+(?:the\s+|my\s+)?(.+?)" + TAIL, re.I)
RE_PAUSE = re.compile(LEAD + r"(?:pause|hold on|hold it|hold up|freeze|wait a (?:sec|second|moment))(?:\s+(?:the\s+)?(.+?))?" + TAIL, re.I)
RE_RESUME = re.compile(LEAD + r"(?:resume|continue|go on|carry on|keep going|unpause)(?:\s+(?:the\s+)?(.+?))?" + TAIL, re.I)
RE_FASTER = re.compile(LEAD + r"(?:(?:go|scroll)\s+)?(?:(a\s+(?:bit|little|touch)\s+)?(?:faster|quicker)|speed\s+(?:it\s+)?up)(?:\s+(?:a\s+(?:bit|little)))?" + TAIL, re.I)
RE_SLOWER = re.compile(LEAD + r"(?:(?:go|scroll)\s+)?(?:(a\s+(?:bit|little|touch)\s+)?slower|slow(?:\s+it)?\s+down)(?:\s+(?:a\s+(?:bit|little)))?" + TAIL, re.I)
RE_REVERSE = re.compile(LEAD + r"(?:reverse|go back|turn around|other way|opposite direction|change direction)" + TAIL, re.I)
RE_DIR = re.compile(LEAD + r"(?:(?:scroll|go|keep going|keep scrolling)\s+)?(up|down)(?:wards?)?" + TAIL, re.I)
RE_MORE = re.compile(LEAD + r"(?:a\s+)?(?:bit|little|touch|tad)\s+(more|less)" + TAIL, re.I)
RE_SPEED = re.compile(LEAD + r"(?:(?:set\s+)?speed\s+(?:to\s+)?|go\s+)?(\d+(?:\.\d+)?)\s*(?:x|times)(?:\s+speed)?" + TAIL, re.I)
RE_SPEED2 = re.compile(LEAD + r"(?:set\s+)?speed\s+(?:to\s+)?(\d+(?:\.\d+)?)" + TAIL, re.I)
RE_LIST = re.compile(LEAD + r"(?:what(?:'s|s| is| are)?\s+(?:is\s+)?(?:running|going on|active)|what are you (?:doing|running)|list (?:the\s+)?loops?|show (?:the\s+)?loops?)" + TAIL, re.I)

PLAIN_STOP = re.compile(LEAD + r"(?:stop|cancel|enough|that'?s enough|ruko|bas)" + TAIL, re.I)


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("’", "'"))
    return t


def _resolve(reg, word: str):
    """A loop (or list of loops) a spoken word points at: a name, an id, a kind, or a kind's verb. None if no match."""
    w = _norm(word).strip(" .!?,")
    if not w:
        return None
    if w in GENERIC:
        return reg.list()[-1:] if reg.list() else None
    l = reg.find(w)
    if l is not None:
        return reg.find_all(w)
    kind = KIND_WORDS.get(w.split()[-1]) if w else None
    if kind:
        hit = [x for x in reg.list() if x.kind == kind]
        if hit:
            return hit
    for x in reg.list():  # "the read one"
        if w.endswith(" one") and x.name.lower() == w[:-4].strip():
            return [x]
    return None


def _result(op, say, loops=(), **kw) -> dict:
    return {"handled": True, "op": op, "say": say, "loops": [l.id for l in loops], **kw}


def describe(reg) -> str:
    ls = reg.list()
    if not ls:
        return "Nothing is running."
    parts = []
    for l in ls:
        d = l.to_dict()
        s = f"{l.name} ({l.label}"
        if d.get("speed"):
            s += f", {d['speed']:g}x"
        if l.state == "paused":
            s += ", paused"
        parts.append(s + ")")
    return ("Running: " if len(parts) > 1 else "Running: ") + ", ".join(parts) + "."


def handle(text: str, reg, task_running: bool = False) -> dict | None:
    """Apply a spoken/typed control to the running loops. None = not a loop control (carry on as usual)."""
    t = _norm(text)
    if not t:
        return None
    if RE_LIST.match(t):
        say = describe(reg)
        reg.note(say)
        return _result("list", say, reg.list())
    if not reg.active():
        return None
    if RE_STOP_ALL.match(t):
        ls = reg.stop_all("you said stop")
        return _result("stop_all", f"Stopped {len(ls)} loop{'s' if len(ls) != 1 else ''}." if ls else "Nothing to stop.", ls,
                       also_stop_task=True)
    if RE_STOP.match(t):
        ls = reg.stop(None, "you said stop") if len(reg.list()) == 1 else reg.stop_all("you said stop")
        # "stop" with several loops running means everything: the user is reaching for the brake
        say = f"Stopped {ls[0].name}." if len(ls) == 1 else f"Stopped {len(ls)} loops."
        return _result("stop", say, ls, also_stop_task=True)
    m = RE_STOP_X.match(t)
    if m:
        hit = _resolve(reg, m.group(1))
        if hit:
            for l in hit:
                reg.stop(l, "you said stop")
            return _result("stop", "Stopped " + " and ".join(l.name for l in hit) + ".", hit)
        return None
    m = RE_PAUSE.match(t)
    if m:
        hit = _resolve(reg, m.group(1)) if m.group(1) else reg.list()
        if m.group(1) and not hit:
            return None
        ls = [x for l in hit for x in reg.pause(l, "paused by you")]
        return _result("pause", "Paused." if ls else "Already paused.", ls)
    m = RE_RESUME.match(t)
    if m and any(l.state == "paused" for l in reg.list()):
        hit = _resolve(reg, m.group(1)) if m.group(1) else reg.list()
        if m.group(1) and not hit:
            return None
        ls = [x for l in hit for x in reg.resume(l)]
        return _result("resume", "Resuming." if ls else "Nothing was paused.", ls)
    if not reg.recent_adjustable():
        return None
    m = RE_MORE.match(t)
    if m:
        l = reg.adjust(None, m.group(1).lower())
        return _result(m.group(1).lower(), "A bit " + m.group(1).lower() + ".", [l] if l else [])
    for rx, op in ((RE_FASTER, "faster"), (RE_SLOWER, "slower")):
        m = rx.match(t)
        if m:
            half = bool(m.group(1)) or bool(re.search(r"\ba (?:bit|little)\b", t))
            l = reg.adjust(None, op, "half" if half else None)
            return _result(op, ("A bit " if half else "") + op + ".", [l] if l else [])
    if RE_REVERSE.match(t):
        l = reg.adjust(None, "reverse")
        return _result("reverse", "Reversing.", [l] if l else [])
    m = RE_DIR.match(t)
    if m:
        l = reg.adjust(None, "set", {"dir": -1 if m.group(1).lower() == "up" else 1})
        return _result("set", f"Going {m.group(1).lower()}.", [l] if l else [])
    m = RE_SPEED.match(t) or RE_SPEED2.match(t)
    if m:
        l = reg.adjust(None, "set", float(m.group(1)))
        return _result("set", f"Speed {float(m.group(1)):g}x.", [l] if l else [])
    return None


_OPS = {"stop", "pause", "resume", "faster", "slower", "reverse", "more", "less", "stop_all", "list", "set"}


def handle_cmd(o: dict, reg) -> dict:
    """The stdin command {"cmd":"loop","op":..,"id":..} (the stop button, the pill) and the model action
    {"do":"loop","op":..,"id":..}."""
    op = str(o.get("op") or "").strip().lower()
    sel = o.get("id") or o.get("name") or None
    if op not in _OPS:
        return _result("error", f"unknown loop control '{op}'", error=True)
    if op == "list":
        return _result("list", describe(reg), reg.list())
    if op == "stop_all":
        ls = reg.stop_all("you pressed stop")
        return _result(op, f"Stopped {len(ls)}.", ls, also_stop_task=True)
    if op == "stop":
        ls = reg.stop(sel, "you pressed stop") if sel else reg.stop_all("you pressed stop")
        return _result(op, "Stopped." if ls else "Nothing to stop.", ls, also_stop_task=not sel)
    if op == "pause":
        ls = reg.pause(sel) if sel else reg.pause_all("paused by you")
        return _result(op, "Paused.", ls)
    if op == "resume":
        ls = reg.resume(sel) if sel else reg.resume_all()
        return _result(op, "Resuming.", ls)
    l = reg.adjust(sel, op, o.get("amount"))
    return _result(op, "Done." if l else "Nothing to adjust.", [l] if l else [])
