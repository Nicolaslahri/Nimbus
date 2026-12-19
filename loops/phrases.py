"""Model-free spoken starts for continuous loops.

match(text) -> {"say": str, "actions": [{"do": "loop", "kind": ..., "params": {...}, "limits": {...}}], plus the
first action's own keys (do, kind, params, limits[, name]) repeated at the top level} or None.

Pure regex, no side effects, no imports from nimbusd. When anything is unsure the answer is None, so the model
plans it instead. One-shot phrases ("scroll down", "refresh this page") deliberately do NOT match.

Kinds: scroll, skip_ads, refresh, click_every, read_along, watch_page, watch_download, watch_process, keep_awake,
volume_guard, sleep_timer.
Speed words are multipliers: slowly 0.5, normal 1, fast 2 (very slowly 0.25, very fast 4).
Durations land in limits.max_s ("for 2 hours" -> 7200); intervals land in params.every_s ("every 30 s" -> 30).
"""
from __future__ import annotations

import re

MAX_DUR_S = 24 * 3600
MIN_REFRESH_S = 5.0
MIN_CLICK_S = 1.0
DEFAULT_REFRESH_S = 30.0
DEFAULT_CLICK_S = 10.0
DEFAULT_WPM = 160
# "tell me when the build finishes": the page text itself rarely repeats the noun, so look for completion words
DONE_RX = r"\b(?:finished|completed?|succe(?:ss|eded)|build passed)\b"

_NUMW = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "sixty": 60}
_NUM = r"(?:\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|nine|ten|fifteen|twenty|thirty|sixty)"
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h|m|s)"
# a duration fragment: "30 seconds", "an hour", "half an hour", "1 and a half hours", "30s", or a bare unit ("minute")
F = rf"(?:half an hour|{_NUM}\s*(?:and a half\s+)?{_UNIT}\b|(?:second|minute|hour)\b)"

# the speed words, longest first so "very slowly" beats "slowly"
SPEEDS = {"very slowly": 0.25, "very slow": 0.25, "crawl": 0.25, "slowly": 0.5, "slow": 0.5, "gently": 0.5,
          "gentle": 0.5, "smoothly": 1.0, "steadily": 1.0, "normal speed": 1.0, "normal": 1.0, "regular speed": 1.0,
          "very fast": 4.0, "very quickly": 4.0, "fast": 2.0, "quickly": 2.0, "quick": 2.0}
_SPEED_RX = r"\b(" + "|".join(sorted((re.escape(k) for k in SPEEDS), key=len, reverse=True)) + r")\b"
_SLOW_WORDS = {"very slowly", "very slow", "crawl", "slowly", "slow", "gently", "gentle", "smoothly", "steadily"}

_LEAD = re.compile(r"^(?:(?:hey|ok|okay|yo|hi|nimbus|please|can you|could you|would you|will you|i want you to|i'd like you to|"
                   r"just|go ahead and|now)\b[\s,]*)+", re.I)
_TAIL = re.compile(r"(?:[\s,]+(?:please|for me|now|thanks|thank you|nimbus))+$", re.I)
_UNTIL_STOP = re.compile(r"[\s,]*(?:and\s+)?(?:until|till|unless)\s+i\s+(?:say|tell you|tell it|tell nimbus)\s+(?:to\s+)?"
                         r"(?:stop|quit|halt|enough|cancel)\b|[\s,]*\b(?:and\s+)?(?:forever|indefinitely)\b|"
                         r"[\s,]*\b(?:and\s+)?(?:keep (?:it )?(?:going|doing it)|don'?t stop)\b")


def _norm(text) -> str:
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("’", "'").replace("‘", "'"))
    t = t.strip(" \t\n.!?,;:\"")
    prev = None
    while prev != t:  # filler can stack: "hey nimbus, please ..."
        prev = t
        t = _LEAD.sub("", t).strip()
        t = _TAIL.sub("", t).strip(" .!?,")
    return t


def _dur(frag: str) -> float | None:
    """Seconds from one duration fragment, or None."""
    f = frag.strip().lower()
    if f == "half an hour":
        return 1800.0
    m = re.fullmatch(rf"(?:({_NUM})\s*(and a half\s+)?)?({_UNIT}|second|minute|hour)", f)
    if not m:
        return None
    n = m.group(1)
    if n is None:
        v = 1.0
    elif re.fullmatch(r"\d+(?:\.\d+)?", n):
        v = float(n)
    else:
        v = float(_NUMW.get(n, 0))
    if m.group(2):
        v += 0.5
    u = m.group(3)
    mult = 3600 if u.startswith("h") else 60 if u.startswith("m") else 1
    s = v * mult
    return s if s > 0 else None


def _take(t: str, rx: str):
    """Find rx (which must end in a capturing duration group), remove it from t. -> (t2, seconds|None, found)."""
    m = re.search(rx, t)
    if not m:
        return t, None, False
    secs = _dur(m.group(1))
    return (t[:m.start()] + t[m.end():]).strip(" ,"), secs, True


def _for(t: str):
    return _take(t, rf"\s*\b(?:for|over)\s+(?:the\s+next\s+|about\s+|another\s+|up to\s+)?({F})")


def _every(t: str):
    return _take(t, rf"\s*\b(?:every|each)\s+({F})")


def _until_stop(t: str):
    t2 = _UNTIL_STOP.sub("", t).strip(" ,")
    return t2, t2 != t


def _speed(t: str):
    """-> (t without the speed word, multiplier|None, word|None). 'faster'/'slower' are controls, never matched."""
    m = re.search(_SPEED_RX, t)
    if not m:
        return t, None, None
    w = m.group(1)
    return (t[:m.start()] + t[m.end():]).strip(" ,"), SPEEDS[w], w


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", t).strip(" ,")


def _out(kind: str, say: str, params: dict | None = None, max_s: float | None = None, name: str | None = None) -> dict:
    act: dict = {"do": "loop", "kind": kind, "params": params or {}, "limits": {}}
    if max_s is not None:
        act["limits"]["max_s"] = int(min(max(max_s, 1), MAX_DUR_S))
    if name:
        act["name"] = name
    # The action's own keys sit at the top level too: nimbusd's fast_path does `m.pop("say"); [m]` and runs that dict
    # as the action, while newer callers read m["actions"].
    return {"say": say, "actions": [act], **act}


def _human(s: float) -> str:
    s = int(round(s))
    if s % 3600 == 0 and s >= 3600:
        n = s // 3600
        return f"{n} hour" + ("s" if n != 1 else "")
    if s % 60 == 0 and s >= 60:
        n = s // 60
        return f"{n} minute" + ("s" if n != 1 else "")
    return f"{s} second" + ("s" if s != 1 else "")


# ---------------------------------------------------------------- individual starts

_SCROLL_QTY = re.compile(r"\b(?:to|until|till)\s+(?:the\s+)?(?:bottom|top|end|start|beginning|next|footer|comments?|section)|"
                         r"\b(?:a bit|a little|a lot|a page|one page|half|once|twice|\d+\s*(?:times|pixels|px|pages|screens?)|"
                         r"more|less|back|again|faster|slower)\b")


def _scroll(t: str):
    m = re.match(r"(keep(?: on)?|continue|carry on|start|begin|auto[- ]?)?\s*(?:scrolling|scroll)\b\s*(.*)$", t)
    if not m:
        return None
    lead, rest = m.group(1), m.group(2)
    if _SCROLL_QTY.search(rest):
        return None
    rest, mx, has_for = _for(rest)
    rest, until_stop = _until_stop(rest)
    rest, sp, word = _speed(rest)
    direction = 1
    mdir = re.search(r"\b(down|up|upwards?|downwards?)\b", rest)
    if mdir:
        direction = -1 if mdir.group(1).startswith("up") else 1
        rest = rest[:mdir.start()] + rest[mdir.end():]
    rest = re.sub(r"\b(?:the|this|that|my)?\s*(?:page|screen|tab|window|article|feed|thing)\b|\b(?:automatically|on its own|by itself|steadily|smoothly|continuously|non-?stop)\b",
                  "", rest)
    if _clean(rest):
        return None
    continuing = bool(lead) or until_stop or has_for or bool(re.search(r"\b(?:continuously|non-?stop)\b", m.group(2)))
    # "scroll slowly" with no continuity word counts: a slow adverb asks for steady motion, "scroll down" alone does not
    if not continuing and not (word in _SLOW_WORDS):
        return None
    speed = sp if sp is not None else 1.0
    params = {"speed": speed, "dir": direction}
    label = {0.25: "very slowly", 0.5: "slowly", 1.0: "", 2.0: " fast", 4.0: " very fast"}.get(speed, "")
    say = "Scrolling " + ("up" if direction < 0 else "down") + (f" {label.strip()}" if label.strip() else "")
    say += f" for {_human(mx)}" if mx else ", say stop when you want me to stop"
    return _out("scroll", say, params, mx)


def _skip_ads(t: str):
    t, mx, _ = _for(t)
    t, _ = _until_stop(t)
    m = re.fullmatch(r"(?:keep(?: on)?|continue|carry on)\s+(?:skipping|clicking skip on)\s+(?:the\s+|all\s+(?:the\s+|of the\s+)?|every\s+)?(?:youtube\s+)?ads?(?:\s+for me)?(?:\s+(?:automatically|on youtube|on this site))?|"
                     r"(?:auto[- ]?skip|automatically skip|always skip)\s+(?:the\s+|all\s+(?:the\s+)?)?(?:youtube\s+)?ads?|"
                     r"skip\s+(?:the\s+|all\s+(?:the\s+)?)?(?:youtube\s+)?ads\s+(?:automatically|as they come|every time|for me from now on|from now on)|"
                     r"(?:keep|have)\s+(?:the\s+)?ads\s+skipped", _clean(t))
    if not m:
        return None
    return _out("skip_ads", "Skipping ads until you say stop" if not mx else f"Skipping ads for {_human(mx)}", {}, mx)


_UNTIL_X = re.compile(r"\b(?:until|till)\s+(.+)$")
_PRICE = re.compile(r"(?:the\s+)?(?:price|cost)\s+(?:drops?|goes down|falls?|decreases|changes|is lower|gets lower)")
_TAILVERB = re.compile(r"\s+(?:appears?|shows? up|is back|comes back|is available|becomes available|goes live|loads|is visible|is there)$")


def _refresh(t: str):
    t, mx, _ = _for(t)
    t, every, has_every = _every(t)
    if has_every and every is None:
        return None
    t, until_stop = _until_stop(t)
    until = None
    mu = _UNTIL_X.search(t)
    if mu:
        x = _clean(mu.group(1))
        t = t[:mu.start()].strip(" ,")
        if _PRICE.fullmatch(x):
            until = {"change": "price"}
        else:
            x = re.sub(r"^(?:it\s+(?:says|shows|has)\s+|i see\s+|there'?s\s+|there is\s+|you see\s+|the page (?:says|shows)\s+)", "", x)
            x = _TAILVERB.sub("", x).strip(" ,")
            if not x or len(x) > 80 or re.fullmatch(r"(?:it|that|this|then|i say.*|stop)", x):
                return None
            until = {"text": x}
    m = re.fullmatch(r"(?:(keep(?: on)?|continue)\s+)?(?:refreshing|reloading|refresh|reload)(?:\s+(?:this|the|my|that)?\s*(?:page|tab|site|website|window|it))?"
                     r"(?:\s+(?:again and again|over and over|automatically|repeatedly|regularly|periodically))?", _clean(t))
    if not m:
        return None
    if not (m.group(1) or has_every or until):  # "refresh this page" alone is the existing one-shot
        return None
    every_s = max(MIN_REFRESH_S, every if every is not None else DEFAULT_REFRESH_S)
    params: dict = {"every_s": every_s}
    if until:
        params["until"] = until
    say = f"Refreshing every {_human(every_s)}"
    if until:
        say += " until " + ("the price changes" if "change" in until else f"\"{until['text']}\" shows up")
    return _out("refresh", say, params, mx)


_NOT_TARGET = re.compile(r"(?:mouse|left|right|middle|here|there|it|this|that|button|click|clicking|anything|everything|nothing|something)")


def _click(t: str):
    t, mx, _ = _for(t)
    t, every, has_every = _every(t)
    if has_every and every is None:
        return None
    t, _ = _until_stop(t)
    m = re.fullmatch(r"(?:(keep(?: on)?|continue)\s+)?(?:clicking|click)(?:\s+on)?\s+(?:the\s+)?[\"']?([\w][\w -]{0,22}?)[\"']?"
                     r"(?:\s+(?:button|link|arrow|icon))?(?:\s+(?:on|for)\s+(?:each|every)\s+(?:slide|page|card|step|item))?", _clean(t))
    if not m or not (m.group(1) or has_every):
        return None
    target = m.group(2).strip()
    if _NOT_TARGET.fullmatch(target) or len(target.split()) > 3:
        return None
    every_s = max(MIN_CLICK_S, every if every is not None else DEFAULT_CLICK_S)
    return _out("click_every", f"Clicking {target} every {_human(every_s)}", {"text": target, "every_s": every_s}, mx)


def _read_along(t: str):
    t, mx, _ = _for(t)
    t, _ = _until_stop(t)
    t, sp, word = _speed(t)
    ok = (re.search(r"\bread\b.*\b(?:aloud|out loud|to me|out)\b.*\bscroll(?:ing)?\b", t)
          or re.search(r"\bread\b.*\bwhile\s+(?:you\s+)?scroll(?:ing)?\b", t)
          or re.search(r"\bread\b.*\band\s+(?:keep\s+)?scroll\s+(?:along|with)", t)
          or re.search(r"\bscroll\s+along\b.*\bread|\bread\b.*\bscroll along\b", t))
    if not ok or not re.fullmatch(r"(?:read|scroll)\b[\w ,'-]*", t) or re.search(r"\b(?:mail|email|message|file|book)\b", t):
        return None
    params: dict = {"wpm": DEFAULT_WPM, "speak": True}
    if sp is not None:
        params["speed"] = sp
        params["wpm"] = int(DEFAULT_WPM * sp) if 0.5 <= sp <= 2 else DEFAULT_WPM
    return _out("read_along", "Reading aloud and scrolling along", params, mx, name="read")


_TELL = r"(?:tell me|let me know|notify me|alert me|ping me|warn me|message me)"
_SUBJ_PAGE = re.compile(r"^(?:this|the|my|that|current)?\s*(?:page|tab|site|website|window)$")
_APPEAR = re.compile(r"^(.+?)\s+(?:appears?|shows? up|is back|comes back|is available|becomes available|goes live|loads|is visible|pops up|arrives?)$")
_CHANGES = re.compile(r"^(.*?)\s*(?:changes|changed|updates|is updated|gets updated|updated)$")
_DONE = re.compile(r"^(.+?)\s+(?:finishes|finished|completes|completed|is done|is finished|is complete|is ready|ends|has finished)$")


def _watch_page(t: str):
    t, mx, _ = _for(t)
    t, _ = _until_stop(t)
    t = _clean(t)
    x = None
    m = re.fullmatch(rf"(?:watch|monitor|keep (?:an eye on|watching|monitoring))\s+(?:this|the|my|that)\s+(?:page|tab|site|website|window)\s*(?:and|&|,)?\s*{_TELL}\s+(?:when|once|if)\s+(.+)", t)
    if not m:
        m = re.fullmatch(rf"(?:watch|monitor|keep (?:an eye on|watching|monitoring))\s+(?:this|the|my|that)\s+(?:page|tab|site|website|window)\s+(?:for|until)\s+(.+)", t)
    if not m:
        m = re.fullmatch(rf"{_TELL}\s+(?:when|once|if)\s+(.+?)\s+(?:on|in)\s+(?:this|the|my|that)\s+(?:page|tab|site|website|window)", t)
    if not m:
        m = re.fullmatch(rf"{_TELL}\s+(?:when|once)\s+((?:this|the|my|that)\s+(?:page|tab|site|website)\s+(?:changes|updates|is updated|changed))", t)
    if not m:
        return None
    x = _clean(m.group(1))
    if _PRICE.fullmatch(x):
        return _out("watch_page", "Watching the page, I will tell you when the price drops",
                    {"change": "price", "notify": True}, mx)
    mc = _CHANGES.match(x)
    if mc and not _APPEAR.match(x):
        subj = _clean(mc.group(1))
        if _SUBJ_PAGE.match(subj) or not subj:
            return _out("watch_page", "Watching the page, I will tell you when it changes", {"change": True, "notify": True}, mx)
        return _out("watch_page", f"Watching for {subj} to change", {"text": subj, "change": True, "notify": True}, mx)
    ma = _APPEAR.match(x)
    if ma:
        subj = _clean(ma.group(1))
        subj = re.sub(r"^(?:the\s+)?(?:text\s+|word\s+)?", "", subj) if len(subj.split()) > 1 else subj
        return _out("watch_page", f"Watching the page, I will tell you when {subj} appears",
                    {"text": subj, "notify": True}, mx)
    md = _DONE.match(x)
    if md:
        subj = _clean(re.sub(r"^(?:the|this|that|my)\s+", "", md.group(1)))
        if not subj or _SUBJ_PAGE.match(subj):
            return None
        return _out("watch_page", f"Watching the page, I will tell you when the {subj} finishes",
                    {"regex": DONE_RX, "notify": True}, mx)
    return None


def _watch_download(t: str):
    t, mx, _ = _for(t)
    t = _clean(t)
    done = r"(?:finish(?:es)?|finished|complete[sd]?|(?:is|are)\s+(?:done|finished|complete|completed)|ends?)"
    thing = r"(?:the\s+|my\s+|this\s+|that\s+|all\s+(?:the\s+|my\s+)?|every\s+)?(?:\w+\s+)?downloads?(?:ing)?"
    if re.fullmatch(rf"{_TELL}\s+(?:when|once|as soon as)\s+{thing}\s+{done}", t) \
            or re.fullmatch(rf"(?:watch|monitor)\s+(?:the|my|this)\s+downloads?\s*(?:and|&|,)?\s*{_TELL}\s+(?:when|once)\s+(?:it|they)\s+{done}", t):
        return _out("watch_download", "Watching the download, I will tell you when it finishes", {"notify": True}, mx)
    return None


_GENERIC = {"it", "this", "that", "build", "builds", "render", "export", "upload", "download", "downloads", "install", "update",
            "sync", "backup", "transfer", "test", "tests", "compile", "deploy", "job", "task", "process", "video", "file",
            "files", "page", "tab", "site", "thing", "everything", "something", "the", "my", "he", "she", "they", "movie",
            "song", "show", "game", "scan", "copy", "move", "save", "run", "script", "program", "app"}


def _watch_process(t: str):
    t, mx, _ = _for(t)
    t = _clean(t)
    m = re.fullmatch(rf"{_TELL}\s+(?:when|once|as soon as)\s+(?:the\s+)?(?:process\s+)?(?:pid\s+(\d{{2,7}})|([\w.+-]{{2,40}}?))(?:\s+process)?\s+"
                     r"(?:finish(?:es)?|finished|exits?|ends?|stops?|quits?|closes?|terminates|dies|is done|completes?)", t)
    if not m:
        return None
    if m.group(1):
        return _out("watch_process", f"Watching process {m.group(1)}, I will tell you when it exits",
                    {"pid": int(m.group(1)), "notify": True}, mx)
    name = m.group(2)
    if name in _GENERIC or name.isdigit():
        return None
    return _out("watch_process", f"Watching {name}, I will tell you when it exits", {"name": name, "notify": True}, mx)


def _keep_awake(t: str):
    t, mx, _ = _for(t)
    t, _ = _until_stop(t)
    t = _clean(t)
    dev = r"(?:pc|computer|laptop|machine|screen|display|system|monitor)"
    if re.fullmatch(rf"keep\s+(?:my\s+|the\s+|this\s+)?{dev}\s+(?:awake|on|from (?:sleeping|locking|going to sleep|dimming)|unlocked)", t) \
            or re.fullmatch(r"keep\s+(?:the\s+)?(?:system\s+)?awake", t) \
            or re.fullmatch(rf"(?:don'?t|do not)\s+(?:let\s+)?(?:my\s+|the\s+|this\s+)?{dev}\s+(?:go\s+to\s+sleep|sleep|lock|go to sleep|dim|suspend)", t) \
            or re.fullmatch(rf"(?:prevent|stop)\s+(?:my\s+|the\s+|this\s+)?{dev}\s+from\s+(?:sleeping|locking|going to sleep|suspending)", t):
        return _out("keep_awake", "Keeping the PC awake" + (f" for {_human(mx)}" if mx else ", say stop when you are done"), {}, mx)
    return None


_CALL = r"(?:i'?m|i am|we'?re|im)?\s*(?:on|in|during|when i'?m on)?\s*(?:a|the|my)?\s*(?:call|calls|meeting|meetings|zoom|zoom call|teams call|video call|video chat|voice chat|discord call)"


def _volume(t: str):
    t, mx, _ = _for(t)
    t, _ = _until_stop(t)
    t = _clean(t)
    m = re.fullmatch(r"keep\s+(?:the\s+|my\s+)?(?:pc\s+|system\s+|computer\s+)?volume\s+(low|down|lower|quiet|quieter|soft|"
                     r"(?:at|under|below|around|to)\s+(\d{1,3})\s*(?:%|percent)?)(?:\s+(?:while|when|during)\s+(.+))?", t)
    if not m:
        return None
    level = 25
    if m.group(2) is not None:
        level = int(m.group(2))
        if level >= 100:
            return None
    elif m.group(1) in ("quiet", "quieter", "soft"):
        level = 15
    params: dict = {"level": level}
    if m.group(3):
        w = _clean(m.group(3))
        if not re.fullmatch(_CALL, w):
            return None
        params["while"] = "call"
    return _out("volume_guard", f"Keeping the volume at {level} percent" + (" during calls" if "while" in params else ""), params, mx)


def _sleep_timer(t: str):
    m = (re.fullmatch(rf"(?:(?:set|start|put|make)\s+(?:a|an|the|my)\s+)?sleep\s*timer\s*(?:for|of|to|in|at)?\s*({F})", t)
         or re.fullmatch(rf"(?:put|send)\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|machine)\s+to\s+sleep\s+(?:in|after)\s+({F})", t)
         or re.fullmatch(rf"sleep\s+(?:the\s+|my\s+)?(?:pc|computer|laptop|machine)\s+(?:in|after)\s+({F})", t))
    if not m:
        return None
    s = _dur(m.group(1))
    if s is None or s > MAX_DUR_S:
        return None
    return _out("sleep_timer", f"Sleep timer set for {_human(s)}", {"for_s": int(s)}, s + 60)


# order matters only where two shapes could overlap; each parser is strictly anchored
_PARSERS = (_sleep_timer, _keep_awake, _volume, _skip_ads, _read_along, _refresh, _click, _watch_download, _watch_process,
            _watch_page, _scroll)


def match(text) -> dict | None:
    """The loop a sentence starts, or None. {'say': str, 'actions': [{'do':'loop','kind':..., 'params':{}, 'limits':{}}]}"""
    t = _norm(text)
    if not t or len(t) > 220:
        return None
    for fn in _PARSERS:
        try:
            r = fn(t)
        except Exception:  # noqa: BLE001  a parser bug must never break the fast path
            r = None
        if r:
            return r
    return None
