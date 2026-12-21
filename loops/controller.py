"""Instant control of running loops: stop, pause, resume, faster, slower, reverse, 'a bit more', 'speed 2x',
'stop <name>', 'stop all', 'what's running'. Matched by regex, never calls a model, never blocks (pure string work
plus registry calls, well under 5 ms), so a control lands within a frame or two.

    parse(text)                      -> Command | None      (grammar only, no registry)
    handle(text, registry, speak)    -> Handled | False     (truthy = consumed; False = not ours, carry on)
    handle_cmd(cmd_dict, registry)   -> dict                (stdin {"cmd":"loop",...} and the model action)

Anything that is not a control (or targets nothing that runs) returns False so STOP_WORDS, Intent and fast_path go
on as usual. A bare "stop" with no loop running is NOT ours: the normal Task stop flow takes it."""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_LEN = 120   # a control is a few words; anything longer is a sentence for the model

LEAD = r"^\W*(?:(?:hey|ok|okay|yo|please|nimbus)\W+)*"
TAIL = r"(?:\W+(?:please|now|nimbus|thanks|thank you|ok|okay|yaar|na))*\W*$"
IT = r"(?:\s+(?:it|that|this|that one|this one|them))?"
THE = r"(?:the\s+|my\s+|this\s+|that\s+)?"
TARGET = r"(\w[\w'-]*(?:\s+[\w'-]+){0,2}?)"   # a name is at most three words

# words people use for a kind of loop ("stop scrolling" -> scroll)
KIND_WORDS = {
    "scroll": ("scroll", "scroll_native"), "scrolling": ("scroll", "scroll_native"), "scroller": ("scroll", "scroll_native"),
    "ads": ("skip_ads",), "ad": ("skip_ads",), "skipping": ("skip_ads",), "skip": ("skip_ads",), "adskip": ("skip_ads",),
    "refresh": ("refresh", "refresh_native"), "refreshing": ("refresh", "refresh_native"),
    "reload": ("refresh", "refresh_native"), "reloading": ("refresh", "refresh_native"),
    "click": ("click", "click_every"), "clicking": ("click", "click_every"), "clicker": ("click", "click_every"),
    "watch": ("watch", "watch_page", "watch_download", "watch_process", "watch_battery", "watch_net"),
    "watching": ("watch", "watch_page", "watch_download", "watch_process", "watch_battery", "watch_net"),
    "watcher": ("watch", "watch_page", "watch_download", "watch_process", "watch_battery", "watch_net"),
    "download": ("watch_download",), "downloads": ("watch_download",),
    "reading": ("read_along", "readalong"), "read": ("read_along", "readalong"), "readalong": ("read_along", "readalong"),
    "awake": ("keep_awake",), "volume": ("hold_volume", "volume_guard"),
    "timer": ("sleep_timer",), "sleep": ("sleep_timer",),
}
GENERIC = {"it", "that", "this", "that one", "this one", "loop", "the loop", "them", "one", "the scroll"}

_STOP = (r"(?:stop|cancel|enough|that'?s enough|that is enough|halt|ruko|ruk\s+jao|rukja|bas(?:\s+karo|\s+ho\s+gaya)?|"
         r"band\s+karo|rok\s+do)")
_BAD = {"it", "that", "this"}   # words the stop-target pattern must not swallow as a name on their own

RE_LIST = re.compile(LEAD + r"(?:what(?:'s|s| is| are)?\s+(?:is\s+|are\s+)?(?:\w+\s+)?(?:running|active)|"
                     r"(?:list|show)\s+(?:the\s+|my\s+)?(?:running\s+)?loops?|what loops?(?:\s+are)?\s+(?:running|active))" + TAIL, re.I)
RE_STOP_ALL = re.compile(LEAD + r"(?:stop|cancel|end|kill|halt)\s+(?:all|everything|them all|all of them)(?:\s+(?:loops?|of them))?" + TAIL, re.I)
RE_STOP = re.compile(LEAD + _STOP + IT + TAIL, re.I)
RE_STOP_X = re.compile(LEAD + r"(?:stop|cancel|end|kill|halt)\s+" + THE + r"" + TARGET + r"" + TAIL, re.I)
RE_PAUSE = re.compile(LEAD + r"(?:pause|hold on|hold it|hold up|freeze|wait a (?:sec|second|moment))(?:\s+" + THE + r"" + TARGET + r")?" + TAIL, re.I)
RE_RESUME = re.compile(LEAD + r"(?:resume|continue|go on|carry on|keep going|unpause|chalu\s+karo)(?:\s+" + THE + r"" + TARGET + r")?" + TAIL, re.I)
_BIT = r"(?:a\s+(?:bit|little|touch|tad|lil)\s+)"
_BIT_AFTER = r"(?:\s+(?:a\s+(?:bit|little|touch|tad)))?"
_MUCH = r"(?:(?:much|way|a lot)\s+)?"
_VERB = r"(?:(?:go|scroll|move|read|run|make\s+it|do\s+it|be)\s+)?"
RE_FASTER = re.compile(LEAD + _VERB + r"(?:(" + _BIT + r")?" + _MUCH + r"(?:faster|quicker|more quickly)|speed(?:\s+it)?\s+up|(?:tez|jaldi)(?:\s+karo)?)" + _BIT_AFTER + TAIL, re.I)
RE_SLOWER = re.compile(LEAD + _VERB + r"(?:(" + _BIT + r")?" + _MUCH + r"(?:slower|more slowly)|slow(?:\s+it)?\s+down|dheere(?:\s+karo)?)" + _BIT_AFTER + TAIL, re.I)
RE_REVERSE = re.compile(LEAD + r"(?:reverse|go back|turn around|other way|the other way|opposite direction|change direction|flip direction|ulta)" + TAIL, re.I)
RE_DIR = re.compile(LEAD + r"(?:(?:scroll|go|keep going|keep scrolling|move)\s+)?(up|down)(?:wards?)?" + TAIL, re.I)
RE_MORE = re.compile(LEAD + r"(?:a\s+)?(?:bit|little|touch|tad)\s+(more|less)" + TAIL, re.I)
RE_SPEED = re.compile(LEAD + r"(?:(?:set\s+)?speed\s+(?:to\s+)?|go\s+|at\s+)?(\d+(?:\.\d+)?)\s*x(?:\s+speed)?" + TAIL, re.I)
RE_SPEED2 = re.compile(LEAD + r"(?:set\s+)?speed\s+(?:to\s+)?(\d+(?:\.\d+)?)" + TAIL, re.I)


@dataclass
class Command:
    op: str                 # stop pause resume faster slower reverse more less set dir list
    target: str | None = None   # a spoken name, id or kind word; None = the most recent loop
    amount: object = None       # "half" for 'a bit faster', a float for 'speed 2x', +-1 for up/down
    all: bool = False           # stop all / everything


class Handled(dict):
    """What handle() returns when it consumed the text. Truthy, so `if handle(...)` works; the dict carries
    op/say/loops/also_stop_task for callers that want to speak or stop the running Task."""


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower().replace("’", "'"))


def parse(text) -> Command | None:
    """The control grammar. No registry, so 'stop the music' parses as stop(target='music'); handle() decides whether
    something by that name is actually running."""
    t = _norm(text)
    if not t or len(t) > MAX_LEN:
        return None
    # what Whisper made of "faster" live (2026-12-21), and "10x faster" / "ten times faster" = as fast as it goes
    t = re.sub(r"^(?:buster|fastest|foster)\W*$", "faster", t)
    t = re.sub(r"\b(?:\d+\s*x|\d+\s+times|ten\s+times|twice\s+as)\s+(?=faster|quicker|slower)", "much ", t)
    if RE_LIST.match(t):
        return Command("list")
    if RE_STOP_ALL.match(t):
        return Command("stop", all=True)
    if RE_STOP.match(t):
        return Command("stop")
    m = RE_STOP_X.match(t)
    if m and m.group(1) not in _BAD:
        return Command("stop", target=_clean(m.group(1)))
    m = RE_PAUSE.match(t)
    if m:
        return Command("pause", target=_clean(m.group(1)))
    m = RE_RESUME.match(t)
    if m:
        return Command("resume", target=_clean(m.group(1)))
    m = RE_MORE.match(t)
    if m:
        return Command(m.group(1))
    for rx, op in ((RE_FASTER, "faster"), (RE_SLOWER, "slower")):
        m = rx.match(t)
        if m:
            return Command(op, amount="half" if m.group(1) or re.search(r"\ba (?:bit|little|touch|tad)\b", t)
                           else "max" if re.search(r"\b(?:much|way|a lot)\b", t) else None)
    if RE_REVERSE.match(t):
        return Command("reverse")
    m = RE_DIR.match(t)
    if m:
        return Command("dir", amount=-1 if m.group(1) == "up" else 1)
    m = RE_SPEED.match(t) or RE_SPEED2.match(t)
    if m:
        return Command("set", amount=float(m.group(1)))
    return None


def _clean(word) -> str | None:
    w = _norm(word).strip(" .!?,")
    return w or None


def _resolve(reg, word: str | None) -> list:
    """Loops a spoken word points at. Kind words first ('scrolling' -> every scroll loop), then a name or id.
    None/'it'/'that' = the most recent loop. [] = nothing by that name is running."""
    loops = reg.list()
    if not loops:
        return []
    w = _clean(word)
    if not w or w in GENERIC:
        return loops[-1:]
    w = re.sub(r"^(?:the|my|this|that)\s+", "", w)
    last = w.split()[-1]
    kind = KIND_WORDS.get(last) or KIND_WORDS.get(w)
    if kind:
        hit = [x for x in loops if x.kind in kind]
        if hit:
            return hit
    name = w[:-4].strip() if w.endswith(" one") else w
    for x in reversed(loops):
        if x.id.lower() == name or x.name.lower() == name:
            return [x]
    for x in reversed(loops):   # "stop read loop", "stop reading" -> a loop named read
        n = x.name.lower()
        if n and (name == n + " loop" or name == n + "ing" or name == n + "er"):
            return [x]
    hit = [x for x in loops if x.kind.lower() == name]
    return hit


def _pausable(l) -> bool:
    """Scrolls, clickers and readers are worth pausing by voice; watchers, keep-awake and volume holds are not."""
    drv = getattr(l, "driver", None)
    return bool(getattr(l, "adjustable", True) or getattr(drv, "injects_input", False)
                or getattr(l, "state", "") == "paused")


def _result(op, say, loops=(), **kw) -> Handled:
    return Handled(handled=True, op=op, say=say, loops=[l.id for l in loops], **kw)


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
    return "Running: " + ", ".join(parts) + "."


def handle(text, reg, speak=None) -> Handled | bool:
    """Apply a spoken/typed control to the running loops. Truthy = consumed; False = not a loop control, carry on.
    speak(text) is called for 'what's running'; every other change is announced through reg.note() by the registry."""
    cmd = parse(text)
    if cmd is None or reg is None:
        return False
    op = cmd.op
    if op == "list":
        say = describe(reg)
        reg.note(say)
        if speak:
            speak(say)
        return _result("list", say, reg.list())
    if not reg.active():
        return False   # nothing runs: a bare 'stop' is the Task's, 'faster' is for the model
    if op == "stop":
        if cmd.all or (cmd.target is None and len(reg.list()) > 1):
            ls = reg.stop_all("you said stop")   # several loops + bare stop = the user is reaching for the brake
            return _result("stop_all", f"Stopped {len(ls)} loops." if len(ls) != 1 else f"Stopped {ls[0].name}.", ls,
                           also_stop_task=True)
        hit = _resolve(reg, cmd.target)
        if not hit:
            return False   # 'stop the music' with no loop called music
        ls = [x for l in hit for x in reg.stop(l.id, "you said stop")]
        say = "Stopped " + " and ".join(l.name for l in ls) + "." if ls else "Already stopped."
        return _result("stop", say, ls, also_stop_task=cmd.target is None)
    if op in ("pause", "resume"):
        if op == "resume" and not any(l.state == "paused" for l in reg.list()):
            return False   # 'continue' with nothing paused is not ours
        if cmd.target:
            hit = _resolve(reg, cmd.target)
        else:   # a bare 'pause' is also what people say to a video: only take it when a loop is something to pause
            hit = [l for l in reg.list() if _pausable(l)]
        if not hit:
            return False
        fn = reg.pause if op == "pause" else reg.resume
        ls = [x for l in hit for x in fn(l.id)]
        if op == "pause":
            return _result(op, "Paused." if ls else "Already paused.", ls)
        return _result(op, "Resuming." if ls else "Nothing was paused.", ls)
    if not reg.recent_adjustable():
        return False
    if op in ("more", "less"):
        l = reg.adjust(None, op)   # the registry repeats the last relative adjust at half size
        return _result(op, "A bit " + op + ".", [l] if l else [])
    if op in ("faster", "slower"):
        if cmd.amount == "max":   # "much faster" / "10x faster": straight to the top (or bottom) speed
            from .runtime import SPEED_LADDER   # noqa: PLC0415
            l = reg.adjust(None, "set", {"speed": SPEED_LADDER[-1] if op == "faster" else SPEED_LADDER[0]})
            return _result(op, "Much " + op + ".", [l] if l else [])
        l = reg.adjust(None, op, cmd.amount)
        if l and not cmd.amount:   # a plain "faster" doubles (two ~1.4x rungs): one rung was too small to notice
            l = reg.adjust(None, op, None) or l
        return _result(op, ("A bit " if cmd.amount else "") + op.capitalize() + ".", [l] if l else [])
    if op == "reverse":
        l = reg.adjust(None, "reverse")
        return _result(op, "Reversing.", [l] if l else [])
    if op == "dir":
        l = reg.adjust(None, "set", {"dir": int(cmd.amount)})
        return _result("set", "Going " + ("up" if cmd.amount < 0 else "down") + ".", [l] if l else [])
    if op == "set":
        l = reg.adjust(None, "set", cmd.amount)
        return _result("set", f"Speed {cmd.amount:g}x.", [l] if l else [])
    return False


_OPS = {"stop", "pause", "resume", "faster", "slower", "reverse", "more", "less", "stop_all", "list", "set"}


def handle_cmd(o: dict, reg) -> dict:
    """The stdin command {"cmd":"loop","op":..,"id":..} (the stop button, the pill) and the model action
    {"do":"loop","op":..,"id":..}. Always returns a dict with 'say'."""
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
        ls = reg.pause(sel, "paused by you") if sel else reg.pause_all("paused by you")
        return _result(op, "Paused." if ls else "Nothing to pause.", ls)
    if op == "resume":
        ls = reg.resume(sel) if sel else reg.resume_all()
        return _result(op, "Resuming." if ls else "Nothing was paused.", ls)
    l = reg.adjust(sel, op, o.get("amount"))
    return _result(op, "Done." if l else "Nothing to adjust.", [l] if l else [])
