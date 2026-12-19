"""Spoken starts for loops, matched by regex so no model is involved: 'keep scrolling slowly', 'keep skipping ads',
'keep refreshing this page every 30 seconds', 'keep clicking next every 10 seconds', 'watch this page and tell me when
the build finishes', 'keep my pc awake'. match(text) -> {"do":"loop",...} or None."""
from __future__ import annotations

import re

from .runtime import SPEED_WORDS

LEAD = r"^\W*(?:(?:hey|ok|okay|yo|please)\s+)*(?:nimbus\W+)?(?:please\s+)?(?:can you\s+|could you\s+)?"
UNTIL = r"(?:\s*,?\s*(?:until|till|unless|and)\s+i\s+(?:say|tell you)\s+(?:to\s+)?stop)?"
FOR = r"(?:\s+for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|h|m|s))?"

SPEED_RX = r"(very slowly|very slow|very fast|very quickly|slowly|slow|gently|gentle|fast|quickly|quick|normal speed|crawl|steady|rapid)"


def _secs(n: str, unit: str) -> float:
    v = float(n)
    u = unit.lower()
    return v * (3600 if u.startswith("h") else 60 if u.startswith("m") else 1)


def _limits(m_for: tuple, base: dict | None = None) -> dict:
    lim = dict(base or {})
    if m_for and m_for[0]:
        lim["max_s"] = int(_secs(m_for[0], m_for[1]))
    return lim


def _speed(text: str) -> float | None:
    m = re.search(SPEED_RX, text, re.I)
    if not m:
        return None
    w = m.group(1).lower().replace(" speed", "")
    return SPEED_WORDS.get(w, SPEED_WORDS.get("normal") if w == "normal" else None)


def _every(text: str) -> float | None:
    m = re.search(r"every\s+(?:(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)|(second|minute|hour))", text, re.I)
    if not m:
        return None
    if m.group(3):
        return _secs("1", m.group(3))
    return _secs(m.group(1), m.group(2))


def _act(kind: str, params: dict | None = None, limits: dict | None = None, name: str | None = None,
         say: str = "") -> dict:
    a: dict = {"do": "loop", "kind": kind, "params": params or {}, "limits": limits or {}}
    if name:
        a["name"] = name
    if say:
        a["say"] = say
    return a


def match(text: str) -> dict | None:
    t = re.sub(r"\s+", " ", str(text or "").strip().lower().replace("’", "'")).rstrip(".!? ")
    if not t:
        return None
    t = re.sub(LEAD, "", t, flags=re.I)
    # --- keep my pc awake
    if re.match(r"(?:keep|stop)\s+(?:my\s+|the\s+)?(?:pc|computer|laptop|machine|screen|display)\s+(?:from\s+(?:sleeping|locking)|awake|on|alive)", t) \
            or re.match(r"(?:don'?t|do not)\s+(?:let\s+)?(?:my\s+|the\s+)?(?:pc|computer|laptop|screen)\s+(?:go to\s+)?(?:sleep|lock)", t) \
            or re.match(r"keep\s+(?:it|me|everything)\s+awake", t):
        mf = re.search(r"for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
        return _act("keep_awake", {}, _limits(mf.groups() if mf else (), {"max_s": 8 * 3600}), say="Keeping the PC awake")
    # --- keep the volume low
    m = re.match(r"keep\s+(?:the\s+)?volume\s+(low|down|quiet|at\s+(\d{1,3})\s*%?)(?:\s+(?:while|until).*)?$", t)
    if m:
        lvl = int(m.group(2)) if m.group(2) else 25
        return _act("hold_volume", {"level": lvl}, {"max_s": 4 * 3600}, say=f"Holding the volume at {lvl} percent")
    # --- skip ads
    if re.match(r"(?:keep\s+|keep on\s+)?(?:skipping|skip)\s+(?:the\s+|all\s+(?:the\s+)?|every\s+)?(?:youtube\s+)?ads?\b", t) \
            or re.match(r"(?:auto[- ]?skip|skip)\s+(?:youtube\s+)?ads?\b", t) or re.match(r"keep\s+(?:the\s+)?ads?\s+skipped", t):
        mf = re.search(r"for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
        return _act("skip_ads", {}, _limits(mf.groups() if mf else (), {"max_s": 4 * 3600}), say="Skipping ads until you say stop")
    # --- read aloud and scroll along
    if re.search(r"\bread\b.*\b(?:aloud|out loud|to me)\b.*\bscroll", t) or re.match(r"read (?:this|the) (?:page|article|post)\b.*\bscroll", t):
        return _act("scroll", {"wpm": 160, "speak": True, "speed": 1.0}, {"max_s": 3600}, name="read", say="Reading aloud and scrolling along")
    # --- refresh
    m = re.match(r"(?:keep\s+|keep on\s+)?(?:refreshing|reloading|refresh|reload)\s+(?:this\s+|the\s+)?(?:page|tab|site|it)?\s*(.*)$", t)
    if m:
        ev = _every(t) or 60.0
        until = re.search(r"until\s+(?:the\s+)?(?:it\s+(?:says|shows)\s+|i see\s+|there'?s\s+|(?:the\s+)?price\s+(?:drops|changes))?(.*?)(?:\s+(?:appears|shows up|changes|drops))?$", t)
        params: dict = {"every_s": max(5.0, ev)}
        if re.search(r"until\s+(?:the\s+)?price\s+(?:drops|changes|goes down)", t):
            params["until"] = {"change": "price"}
        elif until and until.group(1) and not re.match(r"i\s+(?:say|tell)", until.group(1)) and "stop" not in until.group(1):
            params["until"] = {"text": until.group(1).strip()}
        mf = re.search(r"for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
        return _act("refresh", params, _limits(mf.groups() if mf else (), {"max_s": 8 * 3600}),
                    say=f"Refreshing every {int(params['every_s'])} seconds")
    # --- click next every N seconds
    m = re.match(r"(?:keep\s+|keep on\s+)?clicking\s+(?:on\s+)?(?:the\s+)?[\"']?(next|continue|more|load more|skip|play|forward|[\w ]{2,24}?)[\"']?"
                 r"(?:\s+(?:button|link|arrow))?(?:\s+on\s+(?:each|every)\s+(?:slide|page|card|step))?(?:\s+every.*|\s+until.*|\s+for.*)?$", t)
    if m:
        ev = _every(t) or 10.0
        mf = re.search(r"for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
        return _act("click", {"text": m.group(1).strip(), "every_s": max(1.0, ev)}, _limits(mf.groups() if mf else (), {"max_s": 3600}),
                    say=f"Clicking {m.group(1).strip()} every {int(ev)} seconds")
    # --- watch and tell me
    m = re.match(r"(?:watch|monitor|keep (?:an eye on|watching))\s+(?:this\s+|the\s+)?(?:page|tab|site|build|screen)?\s*(?:and\s+)?(?:(?:tell|let|notify|ping|alert)\s+me\s+)?(?:when|if|until)\s+(.+)$", t)
    if m:
        return _act("watch", {"text": m.group(1).strip(), "notify": True}, {"max_s": 8 * 3600},
                    say="Watching the page and I will tell you")
    # --- scroll
    m = re.match(r"(?:keep\s+|keep on\s+|continue\s+|carry on\s+)?(?:(?:auto[- ]?)?scrolling|scroll)\b(.*)$", t)
    if m and (t.startswith(("keep", "continue", "carry on", "auto")) or re.search(r"until i|slowly|forever|continuous|non[- ]?stop|keep|for \d", t)):
        rest = m.group(1)
        params = {"speed": _speed(rest) if _speed(rest) is not None else 1.0}
        if re.search(r"\bup(?:wards?)?\b", rest):
            params["dir"] = -1
        mf = re.search(r"for\s+(?:the\s+next\s+)?(\d+(?:\.\d+)?)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)", t)
        return _act("scroll", params, _limits(mf.groups() if mf else ()), say="Scrolling until you say stop")
    m = re.match(r"(?:scroll\s+(?:down\s+|up\s+)?|auto[- ]?scroll\s*)(?:very slowly|very slow|slowly|slow|gently|steadily|continuously)\b(.*)$", t)
    if m:
        params = {"speed": _speed(t) or 0.5}
        if re.match(r"scroll\s+up", t):
            params["dir"] = -1
        return _act("scroll", params, {}, say="Scrolling until you say stop")
    return None
