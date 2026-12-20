"""Natural language -> scheduler Spec (Part 1).

    parse(text, now=None, tz=None, lang="auto") -> ParseResult | None
    parse_when(text, now=None, tz=None)          -> ParseResult | None    # "to 10", "tomorrow 6pm": a bare time phrase
    split_request(text)                          -> (when_phrase, request, form)
    describe(spec, now=None)                     -> str                   # plain-words echo for confirmation
    validate_spec_json(d, now=None, tz=None)     -> Spec                  # the model's JSON, checked like typed text
    next_fire(trigger, tz, after)                -> float | None          # wraps engine.compute_next
    cron_to_rrule(expr)                          -> str                   # 5-field cron or @macro -> RRULE body
    strip_schedule(text) / is_schedulable(text)  -> str / bool            # recursion guard for the runner
    parse_clock_ref(text)                        -> (hour, minute|None, "am"|"pm"|None) | None   # "the 9 am one"
    set_location(lat, lon)                       # only for "at sunset"/"at sunrise"

One deterministic, bilingual grammar (English plus Hinglish in Roman script); it never touches the network. The scan
is span based: every recognised piece of the "when" is cut out of the sentence and what is left is the request, so the
stored request can never schedule itself again. Anything the grammar cannot decide is not guessed silently: the
result carries `ambiguous` codes and a `question` to ask back, with `alternatives` to pick from (`ParseResult.pick`).

Conventions
  - Unit: all epochs are UTC epoch seconds; all wall-clock work happens in the given IANA zone (DST via the engine).
  - Defaults: "morning" 08:00, "afternoon" 14:00, "evening" 18:00, "night"/"tonight" 21:00 (Hinglish subah 07:00,
    dopahar 13:00, shaam 18:00, raat 21:00); a date or weekday with no time means 09:00 and is listed in
    `assumptions`; "every Monday" with no time also means 09:00.
  - Bare hours: with a date or a repeat, 7-11 mean am, 12 noon, 1-6 pm. With neither ("at 9"), both am and pm are
    candidates; the nearer wins, and when it is 8 h or more away the answer is flagged `am_or_pm`.
  - "next Friday" means Friday of next calendar week (Mon-Sun); if this week's Friday is still ahead the phrase is
    flagged `next_weekday` because people use it both ways.
  - Numeric dates are day/month; flagged `date_order` only when both orders are valid.
  - Bare date phrases ("tomorrow open my layout") only count as a schedule with a scheduling word (remind, schedule,
    alarm, ...) so "what's the weather tomorrow" is left to the normal command path.
"""
from __future__ import annotations

import math
import re
import sys
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Any, Optional

from . import model
from .engine import compute_next, epoch_to_local, get_tz, local_to_epoch, system_tz_name
from .model import Kind, Trigger, ValidationError

__all__ = ["Spec", "ParseResult", "Alt", "parse", "parse_when", "split_request", "describe", "validate_spec_json",
           "next_fire", "cron_to_rrule", "strip_schedule", "is_schedulable", "parse_clock_ref", "set_location"]

LOCATION: Optional[tuple] = None  # (lat, lon) for sunrise/sunset; falls back to a per-zone city
_TZ_CITY = {  # approximate city per zone, only used when no explicit location was set
    "Asia/Kolkata": (28.61, 77.21), "Asia/Calcutta": (28.61, 77.21), "Europe/London": (51.51, -0.13),
    "America/New_York": (40.71, -74.01), "America/Chicago": (41.88, -87.63), "America/Denver": (39.74, -104.99),
    "America/Los_Angeles": (34.05, -118.24), "Europe/Paris": (48.86, 2.35), "Europe/Berlin": (52.52, 13.40),
    "Asia/Tokyo": (35.68, 139.69), "Asia/Dubai": (25.20, 55.27), "Australia/Sydney": (-33.87, 151.21),
    "UTC": (51.48, 0.0), "Asia/Singapore": (1.35, 103.82),
}


def set_location(lat: Optional[float], lon: Optional[float] = None) -> None:
    global LOCATION
    LOCATION = None if lat is None else (float(lat), float(lon or 0.0))


# ================================================================================================ result types
@dataclass
class Spec:
    trigger: Trigger
    tz: str
    request: str
    name: str
    kind: Kind = Kind.TASK
    grace_s: Optional[int] = None
    confidence: float = 1.0
    human: str = ""


@dataclass
class Alt:
    label: str
    spec: Spec
    keywords: tuple = ()


@dataclass
class ParseResult:
    spec: Optional[Spec]
    consumed: tuple = (0, 0)
    ambiguous: list = field(default_factory=list)  # codes the user has to settle: what, am_or_pm, next_weekday, ...
    questions: list = field(default_factory=list)
    alternatives: list = field(default_factory=list)  # [Alt] answering the first time question
    assumptions: list = field(default_factory=list)  # silent defaults, already shown in describe()
    lang: str = "en"

    @property
    def question(self) -> Optional[str]:
        return self.questions[0] if self.questions else None

    @property
    def needs_answer(self) -> bool:
        return bool(self.ambiguous)

    def with_request(self, request: str) -> "ParseResult":
        """Answer a `what` question: fill in the request."""
        if not self.spec:
            return self
        req = (request or "").strip()
        name = _name_for(req, self.spec.kind)
        sp = replace(self.spec, request=req, name=name)
        keep = [i for i, c in enumerate(self.ambiguous) if c not in ("what", "deictic")]
        return replace(self, spec=sp, ambiguous=[self.ambiguous[i] for i in keep],
                       questions=[self.questions[i] for i in keep if i < len(self.questions)])

    def pick(self, answer: str) -> Optional["ParseResult"]:
        """Answer a time question ("the morning one", "second", "next week's"). None when the answer is unclear."""
        if not self.alternatives:
            return None
        a = f" {re.sub(r'[^a-z0-9: ]+', ' ', (answer or '').lower())} "
        words = set(a.split())
        idx = None
        if words & {"first", "1", "former", "pehla", "pehle"}:
            idx = 0
        elif words & {"second", "2", "latter", "doosra", "dusra"}:
            idx = 1
        else:
            hits = [i for i, alt in enumerate(self.alternatives) if any(k in words or f" {k} " in a for k in alt.keywords)]
            if len(hits) == 1:
                idx = hits[0]
        if idx is None or idx >= len(self.alternatives):
            return None
        sp = self.alternatives[idx].spec
        if self.spec is not None:
            sp = replace(sp, request=self.spec.request, name=self.spec.name, kind=self.spec.kind)
        sp = replace(sp, human=describe(sp))
        rest = [i for i, c in enumerate(self.ambiguous) if c not in ("am_or_pm", "next_weekday", "date_order", "biweekly")]
        return replace(self, spec=sp, alternatives=[], ambiguous=[self.ambiguous[i] for i in rest],
                       questions=[self.questions[i] for i in rest if i < len(self.questions)])


# ================================================================================================ vocabulary
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_WD = {}
for _i, _n in enumerate(_DAYS):
    _WD[_n] = _i
    _WD[_n[:3]] = _i
_WD.update({"tues": 1, "weds": 2, "thur": 3, "thurs": 3,
            "somvar": 0, "somwar": 0, "mangalvar": 1, "mangalwar": 1, "budhvar": 2, "budhwar": 2, "guruvar": 3,
            "guruwar": 3, "brihaspativar": 3, "veervar": 3, "shukravar": 4, "shukrawar": 4, "shanivar": 5,
            "shaniwar": 5, "ravivar": 6, "raviwar": 6, "itwar": 6, "itwaar": 6, "itvar": 6})
_WD_RX = "(?:" + "|".join(sorted(_WD, key=len, reverse=True)) + ")"
_BYDAY = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
           "december"]
_MON = {}
for _i, _n in enumerate(_MONTHS):
    _MON[_n] = _i + 1
    _MON[_n[:3]] = _i + 1
_MON["sept"] = 9
_MON_RX = "(?:" + "|".join(sorted(_MON, key=len, reverse=True)) + ")"
_MON_NAMES = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_NUMW = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
         "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
         "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
         "sixty": 60, "ninety": 90,
         # Hinglish (Roman Hindi)
         "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "chhah": 6, "cheh": 6,
         "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12, "pandrah": 15, "bees": 20, "pachees": 25,
         "tees": 30, "chalis": 40, "paintalis": 45, "pachas": 50, "saath": 60}
_HNUM = ["ek", "do", "teen", "chaar", "char", "paanch", "panch", "chhe", "chhah", "cheh", "saat", "aath", "nau", "das",
         "gyarah", "barah", "pandrah", "bees", "pachees", "tees", "chalis", "paintalis", "pachas", "saath"]
_ENUM_TENS = "(?:twenty|thirty|forty|fifty|sixty)(?:[- ](?:one|two|three|four|five|six|seven|eight|nine))?"
_ENUM_SMALL = "(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen)"
_NUM = rf"(?:\d+(?:\.\d+)?|{_ENUM_TENS}|{_ENUM_SMALL}|{'|'.join(sorted(_HNUM, key=len, reverse=True))})"
_NUMA = rf"(?:{_NUM}|a couple of|couple of|a few|an|a)"
_HK = r"(?:aadha|adha|aadhe|adhe|dedh|dhai|dhaai|sava|sawa|paune|pone)"
_HK_MULT = {"aadha": .5, "adha": .5, "aadhe": .5, "adhe": .5, "dedh": 1.5, "dhai": 2.5, "dhaai": 2.5, "sava": 1.25,
            "sawa": 1.25, "paune": .75, "pone": .75}

_UNIT_RX = (r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|months?|years?|"
            r"ghanta|ghante|ghantey|ghanto|ghnta|ghantay|din|dino|hafta|hafte|haftey|haftay|mahina|mahine|mahinay|"
            r"minat|minute|sekand|saal|baras)")
_UNIT_KEY = {"second": "s", "sec": "s", "sekand": "s", "minute": "m", "min": "m", "minat": "m", "hour": "h", "hr": "h",
             "ghanta": "h", "ghante": "h", "ghantey": "h", "ghanto": "h", "ghnta": "h", "ghantay": "h", "day": "d",
             "din": "d", "dino": "d", "week": "w", "hafta": "w", "hafte": "w", "haftey": "w", "haftay": "w",
             "month": "M", "mahina": "M", "mahine": "M", "mahinay": "M", "year": "y", "saal": "y", "baras": "y"}


def _unit_key(u: str) -> str:
    u = u.lower()
    if u in _UNIT_KEY:
        return _UNIT_KEY[u]
    for suf in ("s",):
        if u.endswith(suf) and u[:-1] in _UNIT_KEY:
            return _UNIT_KEY[u[:-1]]
    return {"s": "s", "m": "m", "h": "h", "d": "d"}.get(u, "m")


def _num(s: str) -> float:
    s = s.strip().lower().replace("-", " ")
    if s in ("a", "an"):
        return 1.0
    if s in ("a couple of", "couple of"):
        return 2.0
    if s == "a few":
        return 3.0
    try:
        return float(s)
    except ValueError:
        pass
    tot = 0
    for w in s.split():
        tot += _NUMW.get(w, 0)
    return float(tot)


_PART_EN = {"morning": (8, 0), "afternoon": (14, 0), "evening": (18, 0), "night": (21, 0)}
_PART_HI = {"subah": (7, 0), "savere": (6, 0), "savera": (6, 0), "dopahar": (13, 0), "dophar": (13, 0),
            "shaam": (18, 0), "sham": (18, 0), "raat": (21, 0), "raatko": (21, 0)}
_PART_KEY = {"subah": "morning", "savere": "morning", "savera": "morning", "dopahar": "afternoon", "dophar": "afternoon",
             "shaam": "evening", "sham": "evening", "raat": "night", "morning": "morning", "afternoon": "afternoon",
             "evening": "evening", "night": "night", "tonight": "night"}
_PART_DEFAULT = {"morning": (8, 0), "afternoon": (14, 0), "evening": (18, 0), "night": (21, 0)}
_PART_HI_DEFAULT = {"subah": (7, 0), "savere": (6, 0), "savera": (6, 0), "dopahar": (13, 0), "dophar": (13, 0),
                    "shaam": (18, 0), "sham": (18, 0), "raat": (21, 0)}
_PART_WORD = r"(?:morning|afternoon|evening|night|subah|savere|savera|dopahar|dophar|shaam|sham|raat)"

DEFAULT_TIME = (9, 0)
SECS_AMBIG_GAP = 8 * 3600


# ================================================================================================ scan state
@dataclass
class _Scan:
    text: str
    m: str  # masked, lower-cased copy; consumed spans become \x00
    spans: list = field(default_factory=list)
    ev: Optional[dict] = None
    rec: Optional[dict] = None
    endc: dict = field(default_factory=dict)
    start: Optional[dict] = None
    rel: Optional[dict] = None
    date: Optional[dict] = None
    part: Optional[str] = None
    part_hi: Optional[str] = None
    times: list = field(default_factory=list)
    solar: Optional[str] = None
    timer: bool = False
    stray_event_time: bool = False
    part_hint: Optional[str] = None
    error: Optional[Exception] = None  # a date that is understood but impossible; parse() raises it, split_request ignores it

    def eat(self, s: int, e: int, kind: str) -> None:
        self.spans.append((s, e, kind))
        self.m = self.m[:s] + "\x00" * (e - s) + self.m[e:]

    def when_phrase(self) -> str:
        parts = [self.text[s:e].strip() for s, e, _ in sorted(self.spans)]
        return " ".join(p for p in parts if p)


def _lower(text: str) -> str:
    out = []
    for c in text:
        lc = c.lower()
        if len(lc) != 1:
            lc = c
        if lc in ",;!?":
            lc = " "
        elif lc in "’‘":
            lc = "'"
        elif lc in "–—":
            lc = "-"
        out.append(lc)
    return "".join(out)


# ================================================================================================ regexes
_AP = r"(?:a\.?m\.?|p\.?m\.?)"
_ORD = r"(?:first|second|third|fourth|fifth|last|1st|2nd|3rd|4th|5th)"
_ORDV = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4, "fifth": 5,
         "5th": 5, "last": -1}
_DAYITEM = rf"(?:{_WD_RX}(?:\s*(?:to|-|through|thru|se)\s*{_WD_RX})?s?)"
_DAYLIST = rf"{_DAYITEM}(?:(?:\s*(?:and|&|/|aur)\s*|\s+){_DAYITEM})*"

# ---- events
_EV_VERB = (r"(?:finishes|finished|finish|is\s+finished|are\s+finished|is\s+done|are\s+done|completes|complete|"
            r"completed|is\s+complete|ends|ended|exits|exited|quits|closes|is\s+closed|stops|is\s+over|"
            r"khatam\s+ho\s+jaye|khatam\s+ho\s+jaaye|khatam\s+hota\s+hai|khatam\s+ho\s+jata\s+hai|khatam\s+ho|"
            r"ho\s+jaye|ho\s+jaaye|ho\s+jata\s+hai|complete\s+ho(?:\s+jaye)?|finish\s+ho(?:\s+jaye)?|"
            r"poora\s+ho\s+jaye|pura\s+ho\s+jaye)")
_EV_LEAD = r"(?:whenever|every\s+time|each\s+time|as\s+soon\s+as|the\s+moment|once|when|after|jab|jaise\s+hi|jaise\s+hee)"
_RE_EV_APP = re.compile(
                        rf"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once|jab|jaise\s+hi)\s+i\s+"
                        rf"(?P<v>open|launch|start|run|switch\s+to)\s+(?:the\s+|my\s+)?(?P<app>[\w.+#-]+(?:\s+[\w.+#-]+){{0,1}}?)"
                        rf"(?=\s+(?:then|please|and|pause|play|open|mute|set|turn|lock|start|show|send|run|enable|disable|"
                        rf"switch|close|stop|dim|launch|remind|notify|tell|log|take|export|save|back|do)\b|\s*[.:]|\s*$)")
_RE_EV_APP2 = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|when|once|as\s+soon\s+as)\s+"
                         r"(?:my\s+|the\s+)?(?P<app>[\w.+#-]+)\s+(?:opens|launches|starts|starts\s+up)\b")
_RE_EV_USB = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once)\s+i\s+"
                        r"(?:plug(?:ged)?(?:\s+in)?|connect|insert|attach)\s+(?:a\s+|an\s+|the\s+|my\s+)?"
                        r"(?:usb(?:\s+(?:drive|stick|device|disk))?|flash\s+drive|pen\s*drive|thumb\s+drive|"
                        r"external\s+(?:drive|disk|ssd|hdd)|hard\s+drive|ssd)\b")
_RE_EV_USB2 = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|when|once)\s+(?:a\s+|an\s+|my\s+)?usb"
                         r"(?:\s+(?:drive|stick|device))?\s+(?:is\s+)?(?:plugged\s+in|connected|inserted)\b")
_RE_EV_WIFI = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once)\s+i\s+"
                         r"(?:connect\s+to|join|get\s+on|get\s+onto|am\s+on)\s+(?:the\s+)?(?:wi-?fi|wifi|network)?\s*"
                         r"(?P<ssid>[\w.-]+)?(?=\s|$)")
_RE_EV_DISPLAY = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once)\s+i\s+"
                            r"(?P<v>plug(?:\s+in)?|connect|unplug|disconnect)\s+(?:a\s+|an\s+|the\s+|my\s+)?"
                            r"(?:external\s+)?(?:monitor|display|screen|hdmi|tv|projector)\b")
_RE_EV_BATT = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once)\s+(?:my\s+|the\s+)?battery"
                         r"(?:\s+(?:drops?|falls?|goes|gets|is|reaches?|hits?))?\s*(?:below|under|to|at|down\s+to)\s+"
                         r"(?P<lvl>\d{1,3})\s*(?:%|percent)?")
_RE_EV_DL = re.compile(r"\b(?P<lead>whenever|every\s+time|each\s+time|as\s+soon\s+as|when|once|after)\s+(?:the\s+|my\s+|a\s+)?"
                       r"downloads?(?:\s+\w+)?\s+(?:finishes|finished|completes|is\s+done|are\s+done|is\s+complete|ends)\b")
_RE_EV_FIN = re.compile(rf"\b(?P<lead>{_EV_LEAD})\s+(?P<body>(?:[\w'.+-]+\s+){{0,5}}?[\w'.+-]+?)\s+(?P<verb>{_EV_VERB})\b")
_JOB_NOUNS = ("render", "rendering", "export", "exporting", "encode", "encoding", "transcode", "transcoding", "proxy",
              "proxies", "conversion", "grade", "grading", "batch", "job", "jobs", "stabilize", "stabilization")
_EV_STOP = {"my", "the", "a", "an", "this", "that", "our", "your", "mera", "meri", "mere", "woh", "yeh", "is", "wo",
            "ka", "ki", "ke", "sab", "all", "current"}

# ---- end conditions / start
_RE_UNTIL = re.compile(r"\b(?:until|till|til|through|up\s+to|upto|tak)\s+")
_RE_FORN = re.compile(rf"\b(?:for|for\s+the\s+next|for\s+next|over\s+the\s+next|next)\s+(?P<n>{_NUM}|an?)\s*(?P<u>days?|weeks?|months?|years?|din|hafte|mahine)\b")
_RE_TIMES = re.compile(rf"\b(?:(?P<n>{_NUM}|a)\s+times?|(?P<tw>twice|thrice|once\s+only|only\s+once)|only\s+(?P<n2>{_NUM})\s+times?)\b(?!\s+(?:a|per|every|each)\s+(?:day|week|month|hour|year))")
_RE_START = re.compile(r"\b(?:starting|beginning|start|begin)(?:\s+from)?\s+|\bfrom\s+(?=tomorrow|today|next|this|on|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d|"
                       + _MON_RX + r")")

# ---- relative durations
_DUR_ITEM = (rf"(?:(?:{_HK})\s+(?:(?:{_NUM})\s+)?(?:{_UNIT_RX})|(?:half(?:\s+an?)?|a\s+half)\s+(?:{_UNIT_RX})|"
             rf"(?:{_NUMA})\s*(?:-\s*)?(?:{_UNIT_RX})|\d+(?:\.\d+)?[smhd](?![a-z]))")
_DUR = rf"{_DUR_ITEM}(?:\s*(?:,|and|&|aur)?\s*(?:{_DUR_ITEM}|(?:and\s+)?(?:a\s+)?half(?![\w])))*"
_RE_REL = re.compile(rf"\b(?P<lead>in|after|within|inside)\s+(?P<dur>{_DUR})(?:\s+(?:from\s+now|later|baad|ke\s+baad|mein|me|bad)\b)?"
                     rf"|(?P<dur2>{_DUR})\s+(?P<tail>from\s+now|later|baad|ke\s+baad|baad\s+mein|ke\s+baad\s+mein|mein|me|bad)\b")
_RE_REL_TIMER = re.compile(rf"\b(?:(?:set|start|put)\s+(?:a|an)\s+)?(?:timer|alarm)\s+(?:for|of|laga(?:o|do)?(?:\s+de)?)?\s*(?P<dur>{_DUR})(?:\s+(?:ka|ke\s+liye))?\b"
                           rf"|\b(?:(?:set|start|put)\s+(?:a|an)\s+)?(?P<dur2>{_DUR})(?:\s+(?:ka|ke\s+liye))?\s+(?:timer|alarm)\b|\bfor\s+(?P<dur3>{_DUR})")

# ---- dates
_DATE_REL = r"(?P<rel>(?:the\s+)?day\s+after\s+tomorrow|tomorrow|tmrw|tmr|today|tonight|yesterday|parso|parson|kal|aaj|aj)"
_DATE_PARTSUF = rf"(?:\s+(?:in\s+the\s+|ko\s+)?(?P<dpart>{_PART_WORD}))?"
_RE_DATE = re.compile(
    rf"\b(?:{_DATE_REL}{_DATE_PARTSUF}\b"
    rf"|(?P<thispart>this)\s+(?P<tp>morning|afternoon|evening)\b"
    rf"|(?P<wk>next\s+week|this\s+weekend|next\s+weekend|next\s+month|end\s+of\s+(?:the\s+)?(?:week|month))\b"
    rf"|(?:(?P<mod>next|this|coming|upcoming|on|by|before)\s+)?(?P<wd>{_WD_RX})\b(?!\s*(?:to|-|through|thru)\s*{_WD_RX})(?:\s+(?:in\s+the\s+)?(?P<dpart2>morning|afternoon|evening|night))?"
    rf"|(?:on\s+)?(?:the\s+)?(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mo1>{_MON_RX})\b(?:,?\s+(?P<y1>20\d\d))?"
    rf"|(?:on\s+)?(?P<mo2>{_MON_RX})\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(?P<y2>20\d\d))?"
    rf"|(?:on\s+)?(?P<iso>20\d\d-\d{{2}}-\d{{2}})"
    rf"|(?:on\s+)?(?P<n1>\d{{1,2}})(?:/(?P<n2>\d{{1,2}})(?:/(?P<n3>\d{{2,4}}))?|[.-](?P<n2b>\d{{1,2}})[.-](?P<n3b>\d{{2,4}}))(?![\d:])"
    rf"|on\s+the\s+(?P<dom>\d{{1,2}})(?:st|nd|rd|th)\b)")

# ---- times
_RE_TIME_PATTERNS = [
    ("kw", re.compile(r"(?:(?:at|@|around|by|about)\s+)?\b(?P<kw>noon|midday|midnight)\b")),
    ("rel", re.compile(rf"(?:(?:at|@|around|by)\s+)?\b(?P<k>half\s+past|quarter\s+past|quarter\s+after|quarter\s+to)\s+(?P<h>\d{{1,2}}|{_ENUM_SMALL})\b(?:\s*(?P<ap>{_AP}))?")),
    ("ap", re.compile(rf"(?:(?:at|@|around|by|about)\s+)?(?<![\w:.])(?P<h>\d{{1,2}})(?:[:.](?P<m>\d{{2}}))?\s*(?P<ap>{_AP})(?![a-z])")),
    ("hm", re.compile(r"(?:(?:at|@|around|by|about)\s+)?(?<![\w:.])(?P<h>[01]?\d|2[0-3]):(?P<m>[0-5]\d)(?!\d|:\d)")),
    ("oclock", re.compile(r"(?:(?:at|@|around|by)\s+)?(?<![\w:.])(?P<h>\d{1,2})\s*o'?\s*clock\b")),
    ("hours", re.compile(r"(?:(?:at|@)\s+)?(?<![\w:.])(?P<h>[01]\d|2[0-3])(?P<m>[0-5]\d)\s*(?:hours|hrs)\b")),
    ("at4", re.compile(r"(?:at|@)\s+(?P<h>[01]\d|2[0-3])(?P<m>[0-5]\d)\b(?!\s*(?:%|percent|minutes?|mins?))")),
    ("at", re.compile(r"(?:at|@|around)\s+(?P<h>\d{1,2})(?:[.](?P<m>\d{2}))?(?![\d:.]*\d)(?!\s*(?:%|percent|minutes?|mins?|hours?|days?|times|x\b|fps|k\b|gb|mb|px))")),
    ("baje", re.compile(rf"\b(?:(?P<k>saade|sade|sava|sawa|paune|pone)\s+)?(?P<h>\d{{1,2}}|{'|'.join(sorted(_HNUM, key=len, reverse=True))})\s*baj[ea]\b")),
    ("dbaje", re.compile(r"\b(?P<dk>dedh|dhai|dhaai)\s+baj[ea]\b")),
]
_RE_AFTER_TIME = re.compile(r"\s*(?:and|&|aur|or|,)?\s*")

# ---- recurrence
_RE_REC_YEARDATE = re.compile(rf"\b(?:every|each|har)\s+(?:year\s+(?:on\s+)?)?(?:(?:the\s+)?(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?(?P<mo1>{_MON_RX})|(?P<mo2>{_MON_RX})\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?)\b")
_RE_REC_YEAR = re.compile(r"\b(?:every|each|har)\s+year\b|\b(?:yearly|annually|har\s+saal|saalana)\b")
_RE_REC_MONTH_ORD = re.compile(rf"\b(?:on\s+)?(?:(?:every|each)\s+)?(?:the\s+)?(?P<ord>{_ORD})\s+(?P<wd>{_WD_RX})\b(?:\s+of\s+(?P<ev>every|each|the)\s+month)?")
_RE_REC_MONTH_LASTDAY = re.compile(r"\b(?:on\s+)?(?:the\s+)?last\s+day\s+of\s+(?:every|each|the)\s+month\b|\b(?:every|each)\s+month(?:\s+(?:on|at)\s+the)?\s+last\s+day\b|\bend\s+of\s+(?:every|each)\s+month\b|\bevery\s+last\s+day\s+of\s+the\s+month\b|\bmonth\s*end\b")
_RE_REC_MONTH_DOM = re.compile(r"\b(?:on\s+)?(?:the\s+)?(?P<dom>\d{1,2})(?:st|nd|rd|th)?\s+(?:day\s+)?of\s+(?:every|each|the)\s+month\b"
                               r"|\b(?:every|each)\s+month\s+(?:on\s+)?(?:the\s+)?(?P<dom2>\d{1,2})(?:st|nd|rd|th)?\b"
                               r"|\bmonthly\s+(?:on\s+)?(?:the\s+)?(?P<dom3>\d{1,2})(?:st|nd|rd|th)?\b"
                               r"|\bhar\s+mahine\s+(?:ki\s+)?(?P<dom4>\d{1,2})(?:\s*(?:tarikh|tareekh))?(?:\s+ko)?\b")
_RE_REC_UNIT = re.compile(rf"\b(?:every|each|har)\s+(?:(?P<other>other|alternate|alternating)|(?P<ord>second|third|fourth|2nd|3rd|4th)|(?P<n>{_NUM}))?\s*(?P<unit>{_UNIT_RX})\b(?:\s+(?:mein|me|baad|ke\s+baad))?(?:\s+(?:on|par)\s+(?P<days>{_DAYLIST}))?")
_RE_REC_WD = re.compile(rf"\b(?:(?P<every>every|each|har)\s+)?(?:(?P<other>other|alternate|alternating)\s+|(?P<ord>second|third|fourth|2nd|3rd|4th)\s+)?(?:on\s+)?(?P<days>{_DAYLIST})\b")
_RE_REC_GROUP = re.compile(r"(?<!this\s)(?<!next\s)\b(?:(?:(?:every|each|on|har)\s+)(?P<g>week\s*days?|work\s*days?|week\s*ends?|weekdays|weekends)|(?P<g3>weekdays|weekends|workdays))\b")
_RE_REC_MONTHDAY_NAME = re.compile(r"\bevery\s+month\b|\bmonthly\b|\bhar\s+mahine\b|\bmahine\s+mein\s+ek\s+baar\b")
_RE_REC_WORD = re.compile(
    rf"\b(?P<w>daily|everyday|every\s*day|each\s+day|nightly|hourly|weekly|monthly|fortnightly|biweekly|bi-weekly|"
    rf"rozana|roz|har\s*din|har\s*roz|hardin|har\s+hafte|har\s+hafta|har\s+ghante|har\s+ghanta|"
    rf"(?:every|each)\s+(?P<pt>morning|afternoon|evening|night)|(?:har)\s+(?P<pt2>subah|shaam|raat|dopahar)|"
    rf"(?:every|each)\s+week|(?:every|each)\s+hour)\b")

_RE_ADJ_NOUN = re.compile(r"\s+(?:report|reports|update|updates|summary|summaries|digest|backup|backups|standup|stand-up|meeting|meetings|"
                          r"sync|email|emails|newsletter|review|reviews|planning|plan|check-in|checkin|log|logs|journal|invoice|invoices|"
                          r"call|calls|briefing|status|schedule|routine|task|tasks|job|jobs|rate|fee|payment|salary|wage)\b")
_RE_TIMER_WORD = re.compile(r"\btimer\b")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f]")



# ================================================================================================ scanners
def _scan_event(sc: _Scan) -> None:
    m = sc.m
    cands = []
    for rx, kind in ((_RE_EV_USB, "usb"), (_RE_EV_USB2, "usb"), (_RE_EV_DISPLAY, "display"), (_RE_EV_BATT, "battery"),
                     (_RE_EV_DL, "download"), (_RE_EV_APP, "app"), (_RE_EV_APP2, "app"), (_RE_EV_WIFI, "wifi")):
        mm = rx.search(m)
        if mm:
            cands.append((mm.start(), kind, mm))
    mm = _RE_EV_FIN.search(m)
    while mm:
        body = mm.group("body")
        words = body.split()
        if words and re.match(r"^\d", words[0]):
            mm = _RE_EV_FIN.search(m, mm.start() + 1)
            continue
        if re.search(rf"\b(?:{_UNIT_RX})\b", body) and re.search(r"\d", body):
            mm = _RE_EV_FIN.search(m, mm.start() + 1)
            continue
        if words and words[0] in ("i", "we", "it", "you"):
            mm = _RE_EV_FIN.search(m, mm.start() + 1)
            continue
        cands.append((mm.start(), "fin", mm))
        break
    if not cands:
        return
    cands.sort(key=lambda c: c[0])
    start, kind, mm = cands[0]
    lead = mm.group("lead")
    recurring = bool(re.search(r"whenever|every|each|har", lead))
    ev: dict = {"match": {}, "once": not recurring}
    if kind == "usb":
        ev["type"] = "usb_plugged"
    elif kind == "display":
        ev["type"] = "display_disconnected" if re.search(r"unplug|disconnect", mm.group("v")) else "display_connected"
    elif kind == "battery":
        ev["type"], ev["match"] = "battery_below", {"level": mm.group("lvl")}
    elif kind == "download":
        ev["type"] = "download_finished"
    elif kind == "app":
        ev["type"], ev["match"] = "app_opened", {"name": sc.text[mm.start("app"):mm.end("app")].strip()}
    elif kind == "wifi":
        ev["type"] = "wifi_joined"
        ssid = mm.group("ssid")
        if ssid and ssid not in ("the", "my", "wifi", "wi-fi", "network"):
            ev["match"] = {"ssid": sc.text[mm.start("ssid"):mm.end("ssid")]}
    else:
        words_o = [w for w in sc.text[mm.start("body"):mm.end("body")].split() if w.lower() not in _EV_STOP]
        words = [w.lower() for w in words_o]
        subject = " ".join(words_o)
        noun = next((w for w in words if w in _JOB_NOUNS), None)
        if noun:
            ev["type"], ev["match"] = "job_finished", {"name": noun}
        elif subject.startswith("download") or "download" in words:
            ev["type"] = "download_finished"
        else:
            ev["type"], ev["match"] = "process_exit", {"name": subject}
        if not subject:
            return
    sc.ev = ev
    sc.eat(mm.start(), mm.end(), "event")


def _parse_dur(s: str) -> dict:
    """-> {"secs": float, "days": float, "months": float}"""
    out = {"secs": 0.0, "days": 0.0, "months": 0.0}
    last_unit = None
    rx = re.compile(rf"(?P<hk>{_HK})\s+(?:(?P<hn>{_NUM})\s+)?(?P<u0>{_UNIT_RX})|(?P<half>half(?:\s+an?)?|a\s+half)\s+(?P<u1>{_UNIT_RX})|"
                    rf"(?P<n>{_NUMA})\s*(?:-\s*)?(?P<u2>{_UNIT_RX})|(?P<dn>\d+(?:\.\d+)?)(?P<du>[smhd])(?![a-z])|"
                    rf"(?:and\s+)?(?:a\s+)?(?P<tailhalf>half)(?![\w])")
    for mm in rx.finditer(s):
        if mm.group("hk"):
            hk, u = mm.group("hk"), mm.group("u0")
            n = _HK_MULT[hk]
            if mm.group("hn"):  # "sava do ghante" = 2.25 h, "paune do ghante" = 1.75 h
                base = _num(mm.group("hn"))
                n = base + 0.25 if hk in ("sava", "sawa") else base - 0.25 if hk in ("paune", "pone") else base
        elif mm.group("half"):
            n, u = 0.5, mm.group("u1")
        elif mm.group("n"):
            n, u = _num(mm.group("n")), mm.group("u2")
        elif mm.group("dn"):
            n, u = float(mm.group("dn")), mm.group("du")
        else:  # "... and a half": half of the previous unit
            if last_unit is None:
                continue
            n, u = 0.5, last_unit
        k = _unit_key(u)
        last_unit = u
        _add_unit(out, n, k)
    return out


def _add_unit(out: dict, n: float, k: str) -> None:
    if k == "s":
        out["secs"] += n
    elif k == "m":
        out["secs"] += n * 60
    elif k == "h":
        out["secs"] += n * 3600
    elif k in ("d", "w"):
        d = n * (7 if k == "w" else 1)
        whole = math.floor(d)
        out["days"] += whole
        out["secs"] += (d - whole) * 86400
    elif k in ("M", "y"):
        mo = n * (12 if k == "y" else 1)
        whole = math.floor(mo)
        out["months"] += whole
        out["secs"] += (mo - whole) * 30 * 86400


def _scan_relative(sc: _Scan) -> None:
    timer = bool(_RE_TIMER_WORD.search(sc.m)) or bool(re.search(r"\balarm\b", sc.m))
    best = None
    for mm in _RE_REL.finditer(sc.m):
        dur = mm.group("dur") or mm.group("dur2")
        if not dur:
            continue
        # an event like "after my render finishes" never gets here (events are consumed first); skip "in a minute" noise
        d = _parse_dur(dur)
        if d["secs"] <= 0 and d["days"] <= 0 and d["months"] <= 0:
            continue
        best = (mm, d)
        break
    if best is None and timer:
        mm = _RE_REL_TIMER.search(sc.m)
        if mm:
            dur = mm.group("dur") or mm.group("dur2") or mm.group("dur3")
            best = (mm, _parse_dur(dur))
    if best is None:
        return
    mm, d = best
    sc.rel = d
    sc.eat(mm.start(), mm.end(), "relative")


def _date_from(mm: "re.Match", now: datetime, ctx: dict) -> Optional[dict]:
    """Interpret a _RE_DATE match -> {"date", "roll", "part", "label", "alts"...}"""
    today = now.date()
    g = mm.groupdict()
    info: dict = {"roll": None, "part": None, "explicit": True, "kind": "date"}
    if g.get("rel"):
        r = g["rel"]
        r = re.sub(r"^the\s+", "", r)
        if r in ("tomorrow", "tmrw", "tmr", "kal"):
            info.update(date=today + timedelta(days=1), kind="tomorrow")
        elif r in ("day after tomorrow", "parso", "parson"):
            info.update(date=today + timedelta(days=2), kind="tomorrow2")
        elif r in ("today", "aaj", "aj"):
            info.update(date=today, kind="today")
        elif r == "tonight":
            info.update(date=today, kind="today", part="night", tonight=True)
        elif r == "yesterday":
            raise ValidationError("That is in the past. Say a time that is still ahead.")
        part = g.get("dpart")
        if part:
            info["part"] = _PART_KEY.get(part, part)
            info["part_word"] = part
        return info
    if g.get("thispart"):
        info.update(date=today, kind="today", part=g["tp"], part_word=g["tp"])
        return info
    if g.get("wk"):
        w = re.sub(r"\s+", " ", g["wk"])
        mon0 = today - timedelta(days=today.weekday())
        if w == "next week":
            info.update(date=mon0 + timedelta(days=7), kind="week")
        elif w == "this weekend":
            sat = mon0 + timedelta(days=5)
            info.update(date=today if today > sat else sat, kind="week")
        elif w == "next weekend":
            info.update(date=mon0 + timedelta(days=12), kind="week")
        elif w == "next month":
            y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
            info.update(date=date(y, mo, 1), kind="month")
        elif w.startswith("end of") and w.endswith("week"):
            info.update(date=mon0 + timedelta(days=4), kind="week", roll="week")
        else:  # end of month
            y, mo = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
            info.update(date=date(y, mo, 1) - timedelta(days=1), kind="month")
        return info
    if g.get("wd"):
        idx = _WD[g["wd"]]
        mod = g.get("mod")
        up = today + timedelta(days=(idx - today.weekday()) % 7)
        if mod in ("by", "before"):
            mod = None
        if mod == "next":
            mon_next = today - timedelta(days=today.weekday()) + timedelta(days=7)
            d = mon_next + timedelta(days=idx)
            info.update(date=d, kind="weekday")
            if today < up < mon_next:
                info["alt_date"] = up
        else:
            info.update(date=up, kind="weekday", roll="week")
        p = g.get("dpart2")
        if p:
            info["part"] = _PART_KEY.get(p, p)
            info["part_word"] = p
        return info
    if g.get("mo1") or g.get("mo2"):
        d = int(g.get("d1") or g.get("d2"))
        mo = _MON[g.get("mo1") or g.get("mo2")]
        y = g.get("y1") or g.get("y2")
        return _md(info, today, now, y, mo, d)
    if g.get("iso"):
        y, mo, d = (int(x) for x in g["iso"].split("-"))
        return _md(info, today, now, y, mo, d)
    if g.get("n1"):
        a, b = int(g["n1"]), int(g["n2"] or g["n2b"])
        y = g.get("n3") or g.get("n3b")
        if y and len(y) == 2:
            y = "20" + y
        if a > 12 and b > 12:
            return None
        if a > 12:
            d, mo = a, b
        elif b > 12:
            d, mo = b, a
        else:
            d, mo = a, b  # day/month, India style
            if a != b:
                info["order_alt"] = (b, a)
        return _md(info, today, now, y, mo, d)
    if g.get("dom"):
        d = int(g["dom"])
        y, mo = today.year, today.month
        for _ in range(14):
            try:
                cand = date(y, mo, d)
            except ValueError:
                cand = None
            if cand and cand >= today:
                info.update(date=cand, kind="dom", roll="month")
                return info
            mo += 1
            if mo > 12:
                y, mo = y + 1, 1
        raise ValidationError(f"There is no day {d} to schedule.")
    return None


def _md(info: dict, today: date, now: datetime, y: Optional[str], mo: int, d: int) -> dict:
    try:
        if y:
            info.update(date=date(int(y), mo, d), kind="exact")
        else:
            cand = None
            for yy in range(today.year, today.year + 9):
                try:
                    c = date(yy, mo, d)
                except ValueError:
                    continue
                if c >= today or yy > today.year:
                    cand = c
                    if c < today or yy > today.year:
                        info["rolled_year"] = True
                    break
            if cand is None:
                raise ValidationError(f"{d} {_MON_NAMES[mo]} is not a real date.")
            info.update(date=cand, kind="md", roll="year")
    except ValueError as e:
        raise ValidationError(f"{d} {_MON_NAMES[mo]}{' ' + y if y else ''} is not a real date.") from e
    return info


def _date_safe(sc: _Scan, mm: "re.Match", now: datetime) -> Optional[dict]:
    try:
        return _date_from(mm, now, {})
    except ValidationError as e:
        sc.error = sc.error or e
        return {"date": None, "kind": "invalid", "roll": None, "part": None, "explicit": True}


def _scan_date(sc: _Scan, now: datetime) -> None:
    for mm in _RE_DATE.finditer(sc.m):
        info = _date_safe(sc, mm, now)
        if info is None:
            continue
        sc.date = info
        sc.eat(mm.start(), mm.end(), "date")
        return


def _scan_part(sc: _Scan) -> None:
    rx = re.compile(rf"(?:(?:in\s+the|in|this|every|each|during\s+the|at|by|tomorrow|today|next|har|aaj|kal|roz)\s+)(?P<p>morning|afternoon|evening|night)\b"
                    rf"|\b(?P<h>subah|savere|savera|dopahar|dophar|shaam|sham|raat)\b(?:\s+(?:ko|mein|me|ka))?"
                    rf"|\b(?P<e>eod|end\s+of\s+(?:the\s+)?day)\b|\b(?P<n>tonight)\b")
    mm = rx.search(sc.m)
    if not mm and (sc.rec or sc.date) and not sc.part:
        mm = re.search(r"(?:(?<=\x00\s)|(?<=\x00))(?P<p>morning|afternoon|evening|night)\b", sc.m)
    if not mm:
        return
    if mm.group("p"):
        sc.part = mm.group("p")
    elif mm.group("h"):
        sc.part_hi = mm.group("h")
        sc.part = _PART_KEY[mm.group("h")]
    elif mm.group("e"):
        sc.part = "eod"
    else:
        sc.part = "night"
        sc.date = sc.date or {"date": None, "tonight": True, "kind": "today", "roll": None, "part": "night", "explicit": True,
                              "lazy_today": True}
    sc.eat(mm.start(), mm.end(), "part")


def _time_items(sc: _Scan, until_one: bool = False) -> list:
    """Find the first time expression and any directly chained ones ("at 9 and 5pm")."""
    items = []
    pos = 0
    first = True
    while True:
        best = None
        for name, rx in _RE_TIME_PATTERNS:
            mm = rx.match(sc.m, pos) if not first else rx.search(sc.m, pos)
            if mm and (best is None or mm.start() < best[1].start() or
                       (mm.start() == best[1].start() and mm.end() > best[1].end())):
                best = (name, mm)
        if best is None:
            break
        name, mm = best
        it = _time_item(name, mm)
        if it is None:
            if first:  # try again after this match
                pos = mm.end()
                continue
            break
        it["span"] = (mm.start(), mm.end())
        items.append(it)
        first = False
        pos = mm.end()
        if until_one:
            break
        sep = _RE_AFTER_TIME.match(sc.m, pos)
        nxt = pos + (sep.end() - sep.start() if sep else 0)
        # chain only when the separator is a real connector
        if not sep or not re.search(r"and|&|aur|or|,", sc.m[pos:nxt]):
            break
        pos = nxt
    return items


def _time_item(name: str, mm: "re.Match") -> Optional[dict]:
    g = mm.groupdict()
    it = {"h": 0, "m": 0, "ap": None, "h24": False, "kw": None}
    if name == "kw":
        kw = g["kw"]
        it.update(h=0 if kw == "midnight" else 12, kw=kw, h24=True)
        return it
    if name == "rel":
        h = int(g["h"]) if g["h"].isdigit() else int(_num(g["h"]))
        k = g["k"].replace("  ", " ")
        k = re.sub(r"\s+", " ", k)
        if k == "half past":
            it.update(h=h, m=30)
        elif k in ("quarter past", "quarter after"):
            it.update(h=h, m=15)
        else:
            it.update(h=(h - 1) % 12 or 12, m=45)
        it["ap"] = (g.get("ap") or "").replace(".", "") or None
        return it
    if name in ("ap",):
        h, m = int(g["h"]), int(g["m"] or 0)
        if h < 1 or h > 12 or m > 59:
            return None
        it.update(h=h, m=m, ap=g["ap"].replace(".", "")[0] + "m")
        return it
    if name == "hm":
        h, m = int(g["h"]), int(g["m"])
        lead_zero = mm.group("h").startswith("0") and len(mm.group("h")) == 2
        it.update(h=h, m=m, h24=h >= 13 or h == 0 or lead_zero)
        return it
    if name == "oclock":
        h = int(g["h"])
        if h > 23:
            return None
        it.update(h=h, m=0, h24=h >= 13 or h == 0)
        return it
    if name in ("hours", "at4"):
        it.update(h=int(g["h"]), m=int(g["m"]), h24=True)
        return it
    if name == "at":
        h = int(g["h"])
        m = int(g["m"] or 0)
        if h > 23 or m > 59:
            return None
        it.update(h=h, m=m, h24=h >= 13 or h == 0)
        return it
    if name == "baje":
        h = g["h"]
        h = int(h) if h.isdigit() else int(_num(h))
        if h < 1 or h > 24:
            return None
        k = g.get("k")
        if k in ("saade", "sade"):
            it.update(h=h, m=30)
        elif k in ("sava", "sawa"):
            it.update(h=h, m=15)
        elif k in ("paune", "pone"):
            it.update(h=(h - 1) % 12 or 12, m=45)
        else:
            it.update(h=h, m=0)
        it["h24"] = it["h"] >= 13
        return it
    if name == "dbaje":
        it.update(h=1 if g["dk"] == "dedh" else 2, m=30)
        return it
    return None


def _scan_times(sc: _Scan, many: bool) -> None:
    items = _time_items(sc, until_one=False)
    if not items:
        return
    sc.times = items
    s = items[0]["span"][0]
    e = items[-1]["span"][1]
    sc.eat(s, e, "time")


_SOLAR_RX = re.compile(r"(?:(?:at|around|by|before|after)\s+)?\b(?P<s>sunset|sunrise|sundown|dusk|dawn)\b")


def _scan_solar(sc: _Scan) -> None:
    mm = _SOLAR_RX.search(sc.m)
    if mm:
        w = mm.group("s")
        sc.solar = "sunrise" if w in ("sunrise", "dawn") else "sunset"
        sc.eat(mm.start(), mm.end(), "solar")


# ---- recurrence
def _days_from_list(s: str) -> list:
    s = s.strip()
    out: list = []
    for tok in re.finditer(rf"({_WD_RX})(?:\s*(?:to|-|through|thru|se)\s*({_WD_RX}))?s?", s):
        a = _WD.get(tok.group(1))
        if a is None:
            continue
        if tok.group(2):
            b = _WD[tok.group(2)]
            i = a
            while True:
                out.append(i)
                if i == b:
                    break
                i = (i + 1) % 7
        else:
            out.append(a)
    seen = []
    for d in out:
        if d not in seen:
            seen.append(d)
    return sorted(seen)


def _scan_recurrence(sc: _Scan) -> None:
    m = sc.m
    mm = _RE_REC_MONTH_LASTDAY.search(m)
    if mm:
        sc.rec = {"freq": "MONTHLY", "interval": 1, "bymonthday": [-1]}
        return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_MONTH_DOM.search(m)
    if mm:
        dom = int(next(mm.group(k) for k in ("dom", "dom2", "dom3", "dom4") if mm.group(k)))
        if 1 <= dom <= 31:
            sc.rec = {"freq": "MONTHLY", "interval": 1, "bymonthday": [dom]}
            return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_MONTH_ORD.search(m)
    if mm and (re.search(r"\b(?:every|each)\b", m[max(0, mm.start() - 0):mm.end()]) or mm.group("ev")):
        o = _ORDV[mm.group("ord")]
        if mm.group("ord") in ("second", "2nd", "third", "3rd", "fourth", "4th") and not mm.group("ev") and \
                re.search(r"\b(?:every|each)\s+(?:the\s+)?" + mm.group("ord"), m[mm.start():mm.end()]):
            pass  # "every second tuesday" is "every other tuesday" (handled by the weekday rule below)
        else:
            sc.rec = {"freq": "MONTHLY", "interval": 1, "byday": [(o, _WD[mm.group("wd")])]}
            return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_YEARDATE.search(m)
    if mm:
        d = int(mm.group("d1") or mm.group("d2"))
        mo = _MON[mm.group("mo1") or mm.group("mo2")]
        sc.rec = {"freq": "YEARLY", "interval": 1, "bymonth": [mo], "bymonthday": [d]}
        return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_YEAR.search(m)
    if mm:
        sc.rec = {"freq": "YEARLY", "interval": 1, "pending_date": True}
        return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_UNIT.search(m)
    if mm and mm.group("unit") and mm.group("unit").startswith("sec") and not (mm.group("n") or mm.group("other") or mm.group("ord")) \
            and re.match(rf"\s+(?:{_WD_RX}|{_UNIT_RX})\b", m[mm.end():]):
        mm = None
    if mm and mm.group("unit"):
        if _unit_key(mm.group("unit")) not in () and not re.match(rf"^{_WD_RX}$", mm.group("unit")):
            n = 1.0
            if mm.group("other"):
                n = 2
            elif mm.group("ord"):
                n = {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}[mm.group("ord")]
            elif mm.group("n"):
                n = _num(mm.group("n"))
            k = _unit_key(mm.group("unit"))
            if n >= 1 and float(n).is_integer():
                rec: dict = {"unit": k, "n": int(n)}
                if k in ("s", "m", "h"):
                    rec.update(freq="INTERVAL", secs=int(n) * {"s": 1, "m": 60, "h": 3600}[k])
                elif k == "d":
                    rec.update(freq="DAILY", interval=int(n))
                elif k == "w":
                    rec.update(freq="WEEKLY", interval=int(n))
                    if mm.group("days"):
                        rec["byday"] = [(0, d) for d in _days_from_list(mm.group("days"))]
                    elif n == 1:
                        rec["needs_day"] = True
                elif k == "M":
                    rec.update(freq="MONTHLY", interval=int(n))
                    if n == 1:
                        rec["needs_dom"] = True
                else:
                    rec.update(freq="YEARLY", interval=int(n))
                    if n == 1:
                        rec["pending_date"] = True
                rec["explicit_unit"] = n >= 2
                sc.rec = rec
                return sc.eat(mm.start(), mm.end(), "recur")
            # fractional e.g. "every 1.5 hours"
            if k in ("s", "m", "h"):
                sc.rec = {"freq": "INTERVAL", "secs": int(round(n * {"s": 1, "m": 60, "h": 3600}[k])), "unit": k, "n": n}
                return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_GROUP.search(m)
    if mm:
        g = re.sub(r"\s+", "", mm.group("g") or mm.group("g3"))
        if g.startswith("week") and g.rstrip("s").endswith("day") or g.startswith("work"):
            days = [0, 1, 2, 3, 4]
        else:
            days = [5, 6]
        sc.rec = {"freq": "WEEKLY", "interval": 1, "byday": [(0, d) for d in days], "group": True}
        return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_WD.search(m)
    while mm:
        days_s = mm.group("days")
        plural = bool(re.search(rf"(?:{_WD_RX})s\b", days_s)) and not re.search(r"\b(?:tues|thurs|weds)\b", days_s) \
            or bool(re.search(r"\b(?:tues|thurs|weds)s\b", days_s))
        hindi_every = mm.group("every") == "har"
        if mm.group("every") or plural:
            days = _days_from_list(days_s)
            if days:
                n = 2 if mm.group("other") else {"second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4}.get(mm.group("ord"), 1)
                sc.rec = {"freq": "WEEKLY", "interval": n, "byday": [(0, d) for d in days]}
                if hindi_every:
                    sc.rec["hindi"] = True
                return sc.eat(mm.start(), mm.end(), "recur")
        mm = _RE_REC_WD.search(m, mm.end())
    mm = _RE_REC_WORD.search(m)
    adj = ("daily", "weekly", "monthly", "hourly", "nightly", "fortnightly", "biweekly", "bi-weekly")
    while mm and mm.group("w") in adj and (
            re.search(r"\b(?:the|a|an|my|your|our|this|that|his|her|their|its)\s+$", m[max(0, mm.start() - 12):mm.start()] + " ")
            or _RE_ADJ_NOUN.match(m, mm.end())):
        mm = _RE_REC_WORD.search(m, mm.end())
    if mm:
        w = re.sub(r"\s+", " ", mm.group("w"))
        part = mm.group("pt") or mm.group("pt2")
        if part:
            sc.rec = {"freq": "DAILY", "interval": 1, "part": _PART_KEY[part], "part_hi": part if part in _PART_HI else None}
        elif w in ("daily", "everyday", "every day", "each day", "rozana", "roz", "har din", "har roz", "hardin", "nightly", "everyday", "every  day") or re.sub(r"\s", "", w) in ("everyday", "hardin", "harroz"):
            sc.rec = {"freq": "DAILY", "interval": 1}
            if w == "nightly":
                sc.rec["part"] = "night"
        elif w in ("hourly", "har ghante", "har ghanta", "every hour", "each hour"):
            sc.rec = {"freq": "INTERVAL", "secs": 3600, "unit": "h", "n": 1}
        elif w in ("weekly", "har hafte", "har hafta", "every week", "each week"):
            sc.rec = {"freq": "WEEKLY", "interval": 1, "needs_day": True}
        elif w == "monthly":
            sc.rec = {"freq": "MONTHLY", "interval": 1, "needs_dom": True}
        elif w == "fortnightly":
            sc.rec = {"freq": "WEEKLY", "interval": 2, "needs_day": True}
        elif w in ("biweekly", "bi-weekly"):
            sc.rec = {"freq": "WEEKLY", "interval": 2, "needs_day": True, "biweekly": True}
        else:
            sc.rec = {"freq": "DAILY", "interval": 1}
        return sc.eat(mm.start(), mm.end(), "recur")
    mm = _RE_REC_MONTHDAY_NAME.search(m)
    if mm:
        sc.rec = {"freq": "MONTHLY", "interval": 1, "needs_dom": True}
        return sc.eat(mm.start(), mm.end(), "recur")


def _scan_endconds(sc: _Scan, now: datetime) -> None:
    """until/for/N times/starting; only called when a recurrence exists. Order matters (consumes spans)."""
    m = sc.m
    mm = _RE_TIMES.search(m)
    if mm:
        if mm.group("tw"):
            tw = mm.group("tw")
            n = 2 if tw == "twice" else 3 if tw == "thrice" else 1
        else:
            n = int(_num(mm.group("n") or mm.group("n2")))
        sc.endc["count"] = max(1, n)
        sc.eat(mm.start(), mm.end(), "count")
    mm = _RE_FORN.search(sc.m)
    if mm and "count" not in sc.endc:
        n = _num(mm.group("n"))
        u = _unit_key(mm.group("u"))
        sc.endc["for"] = (n, u)
        sc.eat(mm.start(), mm.end(), "until")
    mu = _RE_UNTIL.search(sc.m)
    if mu and "count" not in sc.endc and "for" not in sc.endc:
        dm = _RE_DATE.match(sc.m, mu.end())
        if dm:
            info = _date_safe(sc, dm, now)
            if info and info.get("date"):
                sc.endc["until_date"] = info
                end = dm.end()
                tm = None
                for name, rx in _RE_TIME_PATTERNS:
                    t = rx.match(sc.m, end + 1) if sc.m[end:end + 1] == " " else None
                    if t:
                        tm = _time_item(name, t)
                        if tm:
                            tm["span"] = (t.start(), t.end())
                            end = t.end()
                            break
                sc.endc["until_time"] = tm
                sc.eat(mu.start(), end, "until")
        else:
            tm = None
            for name, rx in _RE_TIME_PATTERNS:
                t = rx.match(sc.m, mu.end())
                if t:
                    tm = _time_item(name, t)
                    if tm:
                        sc.endc["until_time_only"] = tm
                        sc.eat(mu.start(), t.end(), "until")
                        break
    ms = _RE_START.search(sc.m)
    if ms:
        dm = _RE_DATE.match(sc.m, ms.end())
        if dm:
            info = _date_safe(sc, dm, now)
            if info and info.get("date"):
                sc.start = {"date": info}
                sc.eat(ms.start(), dm.end(), "start")
        else:
            for name, rx in _RE_TIME_PATTERNS:
                t = rx.match(sc.m, ms.end())
                if t:
                    tm = _time_item(name, t)
                    if tm:
                        sc.start = {"time": tm}
                        sc.eat(ms.start(), t.end(), "start")
                    break


# ================================================================================================ request cleanup
_LEAD_STRIP = re.compile(
    r"^\s*(?:(?:hey|hi|ok|okay|yo)\s+)?(?:nimbus\s*[,:]?\s*)?(?:(?:please|pls|kindly)\s+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?|i\s+(?:want|need|would\s+like)\s+(?:you\s+)?to\s+|i'd\s+like\s+you\s+to\s+|"
    r"you\s+should\s+|go\s+ahead\s+and\s+)?(?:(?:please|pls)\s+)?", re.I)
_SCHED_STRIP = re.compile(
    r"^\s*(?:(?:schedule|queue)\s+(?:this|it|that|the\s+following|a\s+task|a\s+job|something|the\s+task|the\s+job)?\s*(?:for\s+)?[:,-]?\s*(?:to\s+)?|"
    r"(?:set\s+up|setup|set|create|add|make)\s+(?:a|an)\s+(?:scheduled\s+)?(?:job|task|schedule)\s*(?:to|that|for|:)?\s*)", re.I)
_CONN_LEAD = re.compile(r"^\s*(?:and\s+then|and|then|to|that|so|also|plus|aur|phir|fir|uske\s+baad|ki)\b[\s,:-]*", re.I)
_CONN_TAIL = re.compile(r"[\s,:;-]+(?:and\s+then|and|then|please|pls|baad|ok|okay|nimbus)\s*$", re.I)
_CONN_TAIL_MARK = re.compile(r"[\s,:;-]+(?:and\s+then|and|then|to|at|on|in|for|by|after|from|till|until|of)\s*\x01[\s\x01]*$", re.I)
_REMIND_AND = re.compile(r"^(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:remind|notify|alert|ping)\s+me\s*(?:,\s*)?(?:and\s+then|and|then|&|,)\s+\S", re.I)
_REMIND = re.compile(r"^(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?(?:remind|notify|alert|ping|tell)\s+me(?:\s+(?:again|later|once))?\s*(?:,|to|about|that|of|:)?\s*(?P<rest>.*)$", re.I | re.S)
_SETREM = re.compile(r"^(?:please\s+)?(?:(?:set|create|add|make)\s+(?:me\s+)?(?:a|an)\s+)?(?P<w>reminder|alarm)\s*(?:for|to|about|that|:|,)?\s*(?P<rest>.*)$", re.I | re.S)
_SETREM2 = re.compile(r"^(?:please\s+)?(?:set|create|add|make)\s+(?:me\s+)?(?:a|an)\s+(?P<w>reminder|alarm)\b\s*(?:for|to|about|that|:|,)?\s*(?P<rest>.*)$", re.I | re.S)
_WAKE = re.compile(r"^(?:please\s+)?(?:wake\s+me\s+up|wake\s+me)\b[\s,]*(?P<rest>.*)$", re.I | re.S)
_YAAD = re.compile(r"\b(?:mujhe\s+)?yaad\s+dil(?:a|ao|ana|aana|ado|a\s+do|a\s+dena|a\s+dijiye|ana\s+ki)\b\s*(?:ki)?\s*", re.I)
_TIMER_SCAFF = re.compile(r"\b(?:set\s+(?:a\s+|an\s+)?|start\s+(?:a\s+|an\s+)?|put\s+(?:on\s+)?(?:a\s+|an\s+)?)?(?:timer|alarm)\b(?:\s+(?:for|of|laga(?:o|do)?))?|\btimer\s+laga(?:o|do)\b", re.I)
_DEICTIC = re.compile(r"^(?:do|run|execute|repeat|redo|trigger|perform)\s+(?:this|that|it|the\s+same(?:\s+thing)?|same(?:\s+thing)?)(?:\s+(?:or|and)\s+(?:this|that|it))*(?:\s+thing)?$|^(?:this|that|it|same|the\s+same|the\s+same\s+thing|same\s+thing)$", re.I)
_INTENT = re.compile(r"\b(?:remind|reminder|schedule|scheduled|alarm|wake\s+me|notify|alert|ping|later|yaad|timer|queue|set\s+up|automate)\b", re.I)


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s.strip(" \t,.;:!?-")


def _strip_scaffolding(s: str) -> str:
    prev = None
    while True:  # prepositions are only dropped when they border a removed time phrase
        s2 = _CONN_TAIL_MARK.sub("\x01", s)
        if s2 == s:
            break
        s = s2
    s = _tidy(s.replace("\x01", " "))
    while s != prev:
        prev = s
        s = _LEAD_STRIP.sub("", s, count=1)
        s = _SCHED_STRIP.sub("", s, count=1)
        s = _CONN_LEAD.sub("", s, count=1)
        s = _CONN_TAIL.sub("", s, count=1)
        s = _tidy(s)
    return s


def _name_for(request: str, kind: Kind) -> str:
    r = _tidy(request)
    if not r:
        return "Scheduled job"
    r = r[:1].upper() + r[1:]
    if len(r) > 48:
        r = r[:47].rsplit(" ", 1)[0] + "..."
    return r


def _residual(text: str, spans: list) -> str:
    keep = []
    last = 0
    for s, e, _ in sorted(spans):
        if s > last:
            keep.append(text[last:s])
        keep.append("\x01")
        last = max(last, e)
    keep.append(text[last:])
    return " ".join(keep)


_TIMER_JUNK_WORDS = set("start starter starts set up put begin a an the my us uh ah um er one on of hey ok".split())


def _timer_junk_request(text: str, request: str) -> bool:
    """True when the text names a timer and the request left over is only the verb plus article-like noise
    (speech-to-text: "start us timer", "starter timer", "set one timer")."""
    if not re.search(r"\btimer\b", text, re.I):
        return False
    toks = re.findall(r"[a-z']+", (request or "").lower())
    return bool(toks) and all(t in _TIMER_JUNK_WORDS for t in toks)


def _strip_timer_junk(text: str, request: str) -> str:
    """"start us timer for two minutes and open spotify" -> request "open spotify", not "start us and open spotify"."""
    if not request or not re.search(r"\btimer\b", text, re.I):
        return request
    toks = request.split()
    i = 0
    while i < len(toks) and re.sub(r"[^a-z']", "", toks[i].lower()) in _TIMER_JUNK_WORDS | {"and", "then", "also"}:
        i += 1
    if i == 0 or i >= len(toks) or not re.sub(r"[^a-z']", "", toks[0].lower()) in _TIMER_JUNK_WORDS:
        return request
    return " ".join(toks[i:])


def _split_kind(residual: str, sc: _Scan) -> tuple:
    """-> (request, Kind, flags(list))"""
    flags: list = []
    r0 = _strip_scaffolding(residual)
    r = _tidy(residual.replace("\x01", " "))
    # "set a timer for ..." scaffolding (the duration was consumed already)
    r0 = _tidy(_TIMER_SCAFF.sub(" ", r0)) if (sc.timer or sc.rel) and re.search(r"\b(?:timer|alarm)\b", r0, re.I) and not re.search(r"\balarm\s+clock\b", r0, re.I) and not _SETREM.match(r0) else r0
    for cand in (r, r0):
        if _REMIND_AND.match(cand):
            return _tidy(_strip_leading_polite(cand)), Kind.TASK, ["remind_and"]
    if re.search(r"\balarm\b", r0, re.I) and re.search(r"\blaga(?:o|do|na|ana)?\b", r0, re.I):
        rest = _tidy(re.sub(r"\b(?:ek\s+)?alarm\b|\blaga(?:o|do|na|ana)?\b(?:\s+do)?|\bset\s+(?:an?\s+)?", " ", r0, flags=re.I))
        return (rest or "Alarm"), Kind.NOTIFY, flags
    mm = re.match(r"^(?P<what>.+?)\s+(?:ka|ki|ke)\s+(?:reminder|yaad)\b\s*(?:laga\s*do|lagao|set\s+karo)?$", r0, re.I)
    if mm:
        return _strip_scaffolding(mm.group("what")), Kind.NOTIFY, flags
    mm = _YAAD.search(r0)
    if mm:
        rest = _tidy((r0[:mm.start()] + " " + r0[mm.end():]))
        rest = re.sub(r"^(?:mujhe|ki)\s+", "", rest, flags=re.I)
        return _strip_scaffolding(rest), Kind.NOTIFY, flags
    for cand in (r0, r):
        mm = _SETREM2.match(cand) or _REMIND.match(cand) or _SETREM.match(cand)
        if mm:
            rest = _strip_scaffolding(mm.groupdict().get("rest") or "")
            w = (mm.groupdict().get("w") or "").lower()
            if not rest and w == "alarm":
                rest = "Alarm"
            return rest, Kind.NOTIFY, flags
    mm = _WAKE.match(r0)
    if mm:
        rest = _strip_scaffolding(mm.group("rest"))
        return ("Wake up" + (": " + rest if rest else "")), Kind.NOTIFY, flags
    if re.fullmatch(r"(?i)alarm", r0 or ""):
        return "Alarm", Kind.NOTIFY, flags
    return r0, Kind.TASK, flags


def _strip_leading_polite(s: str) -> str:
    return re.sub(r"^(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?", "", s, flags=re.I)


# ================================================================================================ scanning entry
def _scan(text: str, now: datetime, bare_ok: bool = False) -> _Scan:
    sc = _Scan(text=text, m=_lower(text))
    sc.timer = bool(_RE_TIMER_WORD.search(sc.m))
    _scan_event(sc)
    if sc.ev is None:
        _scan_recurrence(sc)
        if sc.rec is not None:
            _scan_endconds(sc, now)
        _scan_relative(sc)
        _scan_solar(sc)
        _scan_date(sc, now)
        _scan_part(sc)
        if sc.part is None and re.search(r"\b(?:wake\s+me|alarm|uthana|utha\s+do|jagana)\b", sc.m):
            sc.part_hint = "morning"  # a wake-up time given as a bare hour means am
        if bare_ok:
            _scan_times_bare(sc)
        _scan_times(sc, many=True)
        if sc.rec is not None and sc.rec.get("pending_date") and sc.date:
            pass
    else:
        # anything else time-like next to an event is an unsupported mix; just record it
        probe = _Scan(text=text, m=sc.m)
        _scan_relative(probe)
        _scan_date(probe, now)
        _scan_times(probe, many=False)
        sc.stray_event_time = bool(probe.rel or probe.date or probe.times)
    return sc


def _scan_times_bare(sc: _Scan) -> None:
    """parse_when("10"), parse_when("to 10 pm"): the whole phrase is the time."""
    mm = re.fullmatch(r"\s*(?:to|at|for|till|by)?\s*(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*", sc.m)
    if mm and not _time_items(sc):
        h, m = int(mm.group("h")), int(mm.group("m") or 0)
        if 0 <= h <= 23 and m <= 59:
            sc.times = [{"h": h, "m": m, "ap": None, "h24": h >= 13 or h == 0, "kw": None, "span": (mm.start("h"), mm.end())}]
            sc.eat(mm.start("h"), mm.end(), "time")


def _has_when(sc: _Scan) -> bool:
    return bool(sc.ev or sc.rec or sc.rel or sc.date or sc.times or sc.part or sc.solar)


def split_request(text: str) -> tuple:
    """-> (when_phrase, request, form); form is prefix | suffix | split | none. The when phrase is what was cut out."""
    now = datetime.now(get_tz("UTC"))
    text = _CTRL.sub(" ", text or "")
    sc = _scan(text, now)
    if not sc.spans:
        return "", _tidy(text or ""), "none"
    resid = _residual(text, sc.spans)
    request, _, _ = _split_kind(resid, sc)
    spans = sorted(sc.spans)
    first, last = spans[0][0], spans[-1][1]
    before = _tidy(text[:first])
    after = _tidy(text[last:])
    mid = _tidy(_residual(text[first:last], [(s - first, e - first, k) for s, e, k in spans]).replace("\x01", " "))
    if mid:
        form = "split"
    elif before and not after:
        form = "suffix"
    elif after and not before:
        form = "prefix"
    elif before and after:
        form = "split"
    else:
        form = "prefix"
    return sc.when_phrase(), request, form


# ================================================================================================ time maths
def _aware_now(now: Any, tz) -> datetime:
    if now is None:
        import time as _t
        return datetime.fromtimestamp(_t.time(), tz)
    if isinstance(now, datetime):
        return now.astimezone(tz) if now.tzinfo else now.replace(tzinfo=tz)
    return datetime.fromtimestamp(float(now), tz)


def _resolve_tz(tz: Any) -> tuple:
    if tz is None:
        name = system_tz_name()
    elif isinstance(tz, str):
        name = tz
    else:
        name = getattr(tz, "key", None) or str(tz)
    return name, get_tz(name)


def _epoch(d: date, h: int, m: int, tzo) -> float:
    return local_to_epoch(datetime(d.year, d.month, d.day, h, m), tzo)


def _add_months(d: date, n: int) -> date:
    y, mo = divmod(d.month - 1 + n, 12)
    y += d.year
    mo += 1
    import calendar
    day = min(d.day, calendar.monthrange(y, mo)[1])
    return date(y, mo, day)


def _part_time(part: Optional[str], hi: Optional[str] = None) -> Optional[tuple]:
    if part is None:
        return None
    if part == "eod":
        return (17, 0)
    if hi and hi in _PART_HI_DEFAULT:
        return _PART_HI_DEFAULT[hi]
    return _PART_DEFAULT.get(part)


def _hm_options(it: dict, part: Optional[str], dated: bool) -> tuple:
    """-> ([(h24, m)], flexible). flexible: unresolved am/pm, [am, pm]."""
    h, m = it["h"], it["m"]
    if it["ap"]:
        if it["ap"] == "pm" and h < 12:
            h += 12
        elif it["ap"] == "am" and h == 12:
            h = 0
        return [(h, m)], False
    if it["kw"] or it["h24"]:
        return [(h, m)], False
    if h > 12:
        return [(h, m)], False
    if part and part != "eod":
        if part == "morning":
            h24 = 0 if h == 12 else h
        elif part == "afternoon":
            h24 = 12 if h == 12 else h + 12 if h < 12 else h
        elif part == "evening":
            h24 = h + 12 if h < 12 else h
        else:  # night
            h24 = 0 if h == 12 else (h + 12 if h >= 6 else h)
        return [(h24, m)], False
    if dated:
        if h == 12:
            return [(12, m)], False
        return [(h + 12 if h <= 6 else h, m)], False
    return [(h % 12, m), (h % 12 + 12, m)], True


def _fmt_t(h: int, m: int) -> str:
    return f"{(h % 12) or 12}:{m:02d} {'pm' if h >= 12 else 'am'}"



def _day_label(ts: float, now: datetime, tzo) -> str:
    d = datetime.fromtimestamp(ts, tzo)
    today = now.date()
    core = f"{d.strftime('%a')} {d.day} {_MON_NAMES[d.month]}"
    if d.year != today.year:
        core += f" {d.year}"
    if d.date() == today:
        return f"Today, {core}"
    if d.date() == today + timedelta(days=1):
        return f"Tomorrow, {core}"
    return core


def _solar(day: date, lat: float, lon: float, tzo, sunrise: bool) -> Optional[float]:
    """Sunrise/sunset (Almanac algorithm); UTC epoch or None at polar extremes."""
    zenith = 90.833
    n = day.timetuple().tm_yday
    lng_hour = lon / 15.0
    t = n + (((6 if sunrise else 18) - lng_hour) / 24.0)
    mean = (0.9856 * t) - 3.289
    rad = math.radians
    L = (mean + 1.916 * math.sin(rad(mean)) + 0.020 * math.sin(rad(2 * mean)) + 282.634) % 360
    ra = math.degrees(math.atan(0.91764 * math.tan(rad(L)))) % 360
    ra = (ra + (math.floor(L / 90) * 90 - math.floor(ra / 90) * 90)) / 15.0
    sin_dec = 0.39782 * math.sin(rad(L))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = (math.cos(rad(zenith)) - sin_dec * math.sin(rad(lat))) / (cos_dec * math.cos(rad(lat)))
    if cos_h > 1 or cos_h < -1:
        return None
    h = (360 - math.degrees(math.acos(cos_h))) if sunrise else math.degrees(math.acos(cos_h))
    h /= 15.0
    local_t = h + ra - (0.06571 * t) - 6.622
    ut = (local_t - lng_hour) % 24
    base = datetime(day.year, day.month, day.day, tzinfo=get_tz("UTC")).timestamp()
    return base + ut * 3600


# ================================================================================================ build
@dataclass
class _Ctx:
    now: datetime
    tzname: str
    tzo: Any
    amb: list = field(default_factory=list)  # (code, question)
    alts: list = field(default_factory=list)
    assume: list = field(default_factory=list)
    confidence: float = 1.0



def _nearest_occurrence(h: int, m: int, ctx: _Ctx, day: Optional[date] = None) -> float:
    now_ep = ctx.now.timestamp()
    d0 = day or ctx.now.date()
    for i in range(0, 4):
        ep = _epoch(d0 + timedelta(days=i), h, m, ctx.tzo)
        if ep > now_ep:
            return ep
        if day is not None:
            break
    raise ValidationError("That time has already passed today.")


def _one_shot(sc: _Scan, ctx: _Ctx) -> Trigger:
    now, tzo = ctx.now, ctx.tzo
    now_ep = now.timestamp()
    # --- relative
    if sc.rel:
        d = sc.rel
        base = datetime(now.year, now.month, now.day, now.hour, now.minute, now.second)
        base_ep = now_ep
        if d["days"] or d["months"]:
            nd = _add_months(base.date(), int(d["months"])) + timedelta(days=int(d["days"]))
            if sc.times and d["secs"] == 0:
                it = sc.times[0]
                opts, flex = _hm_options(it, sc.part or sc.part_hint, True)
                h, m = opts[0]
                return Trigger(at=_epoch(nd, h, m, tzo))
            base_ep = local_to_epoch(datetime(nd.year, nd.month, nd.day, base.hour, base.minute, base.second), tzo)
        if sc.times and (d["secs"] or sc.part):
            ctx.amb.append(("time_clash", "You gave me both a delay and a clock time. Which do you want: the delay or the time?"))
        at = base_ep + d["secs"]
        if at <= now_ep:
            raise ValidationError("That delay is zero. Give me a time that is still ahead.")
        return Trigger(at=round(at, 3))
    # --- sunrise/sunset
    if sc.solar:
        loc = LOCATION or _TZ_CITY.get(ctx.tzname)
        if not loc:
            ctx.amb.append(("location", "Where are you? I need a location to know when the sun sets there."))
            raise _NeedAnswer("location")
        if not LOCATION:
            ctx.assume.append(f"{sc.solar} estimated for the main city of {ctx.tzname}")
        di = sc.date
        day0 = di["date"] if di and di.get("date") else ctx.now.date()
        for i in range(0, 3):
            ep = _solar(day0 + timedelta(days=i), loc[0], loc[1], tzo, sc.solar == "sunrise")
            if ep and ep > now_ep:
                return Trigger(at=round(ep / 60) * 60.0)
            if di and di.get("date"):
                break
        raise ValidationError(f"{sc.solar.capitalize()} has already passed for that day.")
    di = sc.date
    part = (di or {}).get("part") if (di and di.get("part")) else sc.part
    part_word_hi = sc.part_hi
    pt = _part_time(part, part_word_hi)
    # --- date (+ maybe time)
    if di and di.get("date") is not None:
        d = di["date"]
        if sc.times:
            it = sc.times[0]
            opts, flex = _hm_options(it, part or sc.part_hint, True)
            h, m = opts[0]
        elif pt:
            h, m = pt
        elif di.get("kind") == "today":
            ctx.amb.append(("time_missing", "What time today?"))
            raise _NeedAnswer("time_missing")
        else:
            h, m = DEFAULT_TIME
            ctx.assume.append("time not given, using 9:00 am")
            ctx.confidence = min(ctx.confidence, 0.85)
        ep = _epoch(d, h, m, tzo)
        # today + bare hour: pick the first of am/pm still ahead
        if di.get("kind") == "today" and sc.times and not sc.times[0]["ap"] and not part and not sc.part_hint and not sc.times[0]["kw"] \
                and not sc.times[0]["h24"] and sc.times[0]["h"] <= 12:
            cands = _hm_options(sc.times[0], None, False)[0]
            future = [(_epoch(d, a, b, tzo), a, b) for a, b in cands if _epoch(d, a, b, tzo) > now_ep]
            if not future:
                raise ValidationError("That time has already passed today.")
            ep = min(future)[0]
        if ep <= now_ep:
            roll = di.get("roll")
            if roll == "week":
                d2 = d + timedelta(days=7)
                ep = _epoch(d2, h, m, tzo)
                ctx.assume.append("that day already passed this week, using next week")
            elif roll == "year":
                d2 = _try_year(d, 1)
                ep = _epoch(d2, h, m, tzo)
                ctx.assume.append("that date already passed this year, using next year")
            elif roll == "month":
                d2 = _add_months(d, 1)
                ep = _epoch(d2, h, m, tzo)
            else:
                raise ValidationError("That time has already passed. Say a time that is still ahead.")
        if di.get("rolled_year") and "next year" not in " ".join(ctx.assume):
            ctx.assume.append("that date already passed this year, using next year")
        # "next friday" when this week's friday is also ahead
        if di.get("alt_date") is not None:
            ad = di["alt_date"]
            aep = _epoch(ad, h, m, tzo)
            if aep > now_ep:
                lab_b = _fmt_alt(ep, ctx)
                lab_a = _fmt_alt(aep, ctx)
                ctx.amb.append(("next_weekday", f"Did you mean {lab_a} or {lab_b}?"))
                ctx.alts = [(lab_a, aep, ("this", "coming", str(ad.day))),
                            (lab_b, ep, ("next", "following", str(datetime.fromtimestamp(ep, tzo).day)))]
        if di.get("order_alt"):
            dd, mm_ = di["order_alt"]
            try:
                d2 = date(d.year, mm_, dd)
                aep = _epoch(d2, h, m, tzo)
                if aep > now_ep:
                    lab_a, lab_b = _fmt_alt(ep, ctx), _fmt_alt(aep, ctx)
                    ctx.amb.append(("date_order", f"Did you mean {lab_a} or {lab_b}?"))
                    ctx.alts = [(lab_a, ep, (str(d.day),)), (lab_b, aep, (str(d2.day),))]
            except ValueError:
                pass
        return Trigger(at=ep)
    # --- time only / part only
    if len(sc.times) > 1:
        ctx.amb.append(("several_times", "You gave me more than one time. Which one do you want, or should I repeat this every day at each of them?"))
    if sc.times:
        it = sc.times[0]
        opts, flex = _hm_options(it, part or sc.part_hint, False)
        if part == "night" and di and di.get("lazy_today"):
            pass
        eps = []
        for h, m in opts:
            eps.append((_nearest_occurrence(h, m, ctx), h, m))
        eps.sort()
        ep, h, m = eps[0]
        if flex and len(eps) > 1 and ep - now_ep >= SECS_AMBIG_GAP:
            a, b = eps[0], eps[1]
            lab_a, lab_b = _fmt_alt(a[0], ctx), _fmt_alt(b[0], ctx)
            ctx.amb.append(("am_or_pm", f"Did you mean {lab_a} or {lab_b}?"))
            ctx.alts = [(lab_a, a[0], ("pm" if a[1] >= 12 else "am", "evening" if a[1] >= 12 else "morning", "night" if a[1] >= 18 else "day")),
                        (lab_b, b[0], ("pm" if b[1] >= 12 else "am", "evening" if b[1] >= 12 else "morning", "night" if b[1] >= 18 else "day"))]
        return Trigger(at=ep)
    if pt:
        h, m = pt
        return Trigger(at=_nearest_occurrence(h, m, ctx))
    raise ValidationError("I could not work out when.")


def _try_year(d: date, n: int) -> date:
    try:
        return date(d.year + n, d.month, d.day)
    except ValueError:  # 29 Feb: next leap year
        y = d.year + n
        while True:
            try:
                return date(y, d.month, d.day)
            except ValueError:
                y += 1


def _fmt_alt(ep: float, ctx: _Ctx) -> str:
    d = datetime.fromtimestamp(ep, ctx.tzo)
    return f"{_day_label(ep, ctx.now, ctx.tzo).split(', ')[-1] if False else _day_label(ep, ctx.now, ctx.tzo)} at {_fmt_t(d.hour, d.minute)}"


class _NeedAnswer(Exception):
    """No sensible default exists; the result carries only the question."""

    def __init__(self, code: str):
        self.code = code


# ---- recurrence build
def _rrule_str(rec: dict, hours: list, minute: int) -> str:
    f = rec["freq"]
    parts = [f"FREQ={f}"]
    if rec.get("interval", 1) > 1:
        parts.append(f"INTERVAL={rec['interval']}")
    if rec.get("byday"):
        parts.append("BYDAY=" + ",".join((f"{o}" if o else "") + _BYDAY[d] for o, d in rec["byday"]))
    if rec.get("bymonth"):
        parts.append("BYMONTH=" + ",".join(str(x) for x in rec["bymonth"]))
    if rec.get("bymonthday"):
        parts.append("BYMONTHDAY=" + ",".join(str(x) for x in rec["bymonthday"]))
    parts.append("BYHOUR=" + ",".join(str(h) for h in hours))
    parts.append(f"BYMINUTE={minute}")
    parts.append("BYSECOND=0")
    return ";".join(parts)


def _recurring(sc: _Scan, ctx: _Ctx) -> Trigger:
    rec = dict(sc.rec)
    now, tzo = ctx.now, ctx.tzo
    now_ep = now.timestamp()
    f = rec["freq"]
    # --- interval below a day: interval_s
    if f == "INTERVAL":
        secs = int(rec["secs"])
        if secs < model.MIN_INTERVAL_S:
            raise ValidationError(f"Repeats have to be at least {model.MIN_INTERVAL_S // 60 or 1} minute apart.")
        first = now_ep + secs
        if sc.start and sc.start.get("time"):
            it = sc.start["time"]
            opts, _ = _hm_options(it, None, True)
            first = _nearest_occurrence(opts[0][0], opts[0][1], ctx)
        elif sc.start and sc.start.get("date"):
            d = sc.start["date"]["date"]
            first = max(first, _epoch(d, now.hour, now.minute, tzo))
        trig = Trigger(interval_s=secs, dtstart=round(first, 3))
        _apply_end(sc, trig, ctx, first, "INTERVAL", 1, secs)
        return trig
    # --- times of day
    hours: list = []
    minute = 0
    explicit_time = bool(sc.times)
    by_period = bool(rec.get("explicit_unit")) and not explicit_time and f in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY") \
        and not rec.get("byday") and not rec.get("bymonthday") and not sc.start and not sc.part and not rec.get("part")
    if not sc.times and sc.endc.get("until_time") and "until_date" in sc.endc:
        sc.times = [sc.endc["until_time"]]  # "every friday until next month at 5pm": the time belongs to the repeat
        sc.endc["until_time"] = None
    if sc.times:
        mins = set()
        part = sc.part or rec.get("part") or sc.part_hint
        for it in sc.times:
            opts, _ = _hm_options(it, part, True)
            h, m = opts[0]
            hours.append(h)
            mins.add(m)
        if len(mins) > 1:
            ctx.amb.append(("minutes_differ", "I can repeat at several hours on the same minute (like 9:00 and 17:00). Which single minute do you want?"))
            raise _NeedAnswer("minutes_differ")
        minute = mins.pop()
        hours = sorted(set(hours))
    else:
        pt = _part_time(rec.get("part") or sc.part, rec.get("part_hi") or sc.part_hi)
        if pt:
            hours, minute = [pt[0]], pt[1]
        elif by_period:
            hours, minute = [now.hour], now.minute  # "every 2 weeks": same time of day as now
            ctx.assume.append(f"time not given, using now ({_fmt_t(now.hour, now.minute)})")
        else:
            hours, minute = [DEFAULT_TIME[0]], DEFAULT_TIME[1]
            ctx.assume.append("time not given, using 9:00 am")
            ctx.confidence = min(ctx.confidence, 0.85)
    # --- needs a day
    if rec.get("needs_day"):
        wd = now.weekday()
        if sc.date and sc.date.get("kind") == "weekday":
            wd = sc.date["date"].weekday()
        rec["byday"] = [(0, wd)]
        if rec.get("biweekly"):
            ctx.amb.append(("biweekly", "Do you mean every two weeks, or twice a week?"))
        ctx.assume.append(f"on {_DAYS[wd].capitalize()}")
    if rec.get("needs_dom"):
        dom = now.day
        if sc.date and sc.date.get("date"):
            dom = sc.date["date"].day
        rec["bymonthday"] = [dom]
        ctx.assume.append(f"on day {dom} of the month")
    if f == "YEARLY" and rec.get("pending_date"):
        if sc.date and sc.date.get("date"):
            dd = sc.date["date"]
            rec["bymonth"], rec["bymonthday"] = [dd.month], [dd.day]
        else:
            rec["bymonth"], rec["bymonthday"] = [now.month], [now.day]
            ctx.assume.append("on today's date each year")
    if f == "WEEKLY" and not rec.get("byday"):
        rec["byday"] = [(0, now.weekday())]
    if f == "MONTHLY" and not (rec.get("bymonthday") or rec.get("byday")):
        rec["bymonthday"] = [now.day]
    if f == "YEARLY" and not rec.get("bymonth"):
        rec["bymonth"], rec["bymonthday"] = [now.month], [now.day]
    if f == "MONTHLY" and rec.get("bymonthday"):
        if any(d > 28 for d in rec["bymonthday"] if d > 0):
            ctx.assume.append("months that do not have that day are skipped")
    if f == "YEARLY" and rec.get("bymonth") == [2] and rec.get("bymonthday") == [29]:
        ctx.assume.append("only fires in leap years")
    rule = _rrule_str(rec, hours, minute)
    # --- anchor: first occurrence honouring "starting ..." and the interval phase
    start_ep = now_ep
    if sc.start and sc.start.get("date"):
        sd = sc.start["date"]["date"]
        start_ep = max(now_ep, _epoch(sd, 0, 0, tzo) - 1)
    tmp = Trigger(rrule=_rrule_str(dict(rec, interval=1), hours, minute), dtstart=start_ep)
    if by_period:
        # "every 2 days / weeks / months": first run one period from now, same time of day
        n = rec.get("interval", 1)
        today = now.date()
        if f == "DAILY":
            d1 = today + timedelta(days=n)
        elif f == "MONTHLY":
            d1 = _add_months(today, n)
        elif f == "YEARLY":
            d1 = _try_year(today, n)
        else:
            d1 = today + timedelta(days=7 * n)
        first = _epoch(d1, hours[0], minute, tzo)
        if f == "WEEKLY":
            rec["byday"] = [(0, d1.weekday())]
        if f == "MONTHLY":
            rec["bymonthday"] = [d1.day]
        if f == "YEARLY":
            rec["bymonth"], rec["bymonthday"] = [d1.month], [d1.day]
        rule = _rrule_str(rec, hours, minute)
    else:
        first = compute_next(tmp, ctx.tzname, start_ep)
        if first is None:
            raise ValidationError("That repeat never happens. Check the dates.")
    fl = epoch_to_local(first, tzo)
    if fl.hour not in hours or fl.minute != minute:
        first_anchor = first - 7200  # first run was moved out of a DST gap; anchor before the nominal wall time
    else:
        first_anchor = first
    trig = Trigger(rrule=rule, dtstart=first_anchor)
    _apply_end(sc, trig, ctx, first, f, rec.get("interval", 1), None, rec)
    return trig


def _apply_end(sc: _Scan, trig: Trigger, ctx: _Ctx, first: float, f: str, interval: int, secs: Optional[int],
               rec: Optional[dict] = None) -> None:
    e = sc.endc
    tzo = ctx.tzo
    if "count" in e:
        trig.count = e["count"]
    elif "for" in e:
        n, u = e["for"]
        n = int(n) if float(n).is_integer() else n
        if f == "DAILY" and u == "d":
            trig.count = max(1, int(math.ceil(n / interval)))
        elif f == "DAILY" and u == "w":
            trig.count = max(1, int(math.ceil(n * 7 / interval)))
        elif f == "INTERVAL" and secs:
            span = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}.get(u)
            if span:
                trig.count = max(1, int((n * span) // secs))
            else:
                trig.until = first + _span_s(n, u, first, tzo)
        else:
            trig.until = first + _span_s(n, u, first, tzo)
    elif "until_date" in e:
        d = e["until_date"]["date"]
        tm = e.get("until_time")
        if tm:
            opts, _ = _hm_options(tm, None, True)
            h, m = opts[0]
            trig.until = _epoch(d, h, m, tzo)
        else:
            trig.until = _epoch(d, 23, 59, tzo) + 59
        if e["until_date"].get("roll") == "week" and trig.until < first:
            trig.until += 7 * 86400
    elif "until_time_only" in e:
        opts, _ = _hm_options(e["until_time_only"], None, True)
        trig.until = _nearest_occurrence(opts[0][0], opts[0][1], ctx)
    if trig.until is not None and trig.until < first:
        raise ValidationError("That end date is before the first run.")


def _span_s(n: float, u: str, first: float, tzo) -> float:
    if u == "d":
        return n * 86400
    if u == "w":
        return n * 7 * 86400
    d0 = datetime.fromtimestamp(first, tzo).date()
    d1 = _add_months(d0, int(n) * (12 if u == "y" else 1))
    return _epoch(d1, 23, 59, tzo) - first


def _check(trig: Trigger, ctx: _Ctx, one_shot_slack: float = 0.0) -> None:
    now_ep = ctx.now.timestamp()
    try:
        trig.validate()
    except ValidationError as e:
        raise ValidationError(_speak(str(e))) from e
    if trig.at is not None:
        if trig.at < now_ep - 60:
            raise ValidationError("That time has already passed. Say a time that is still ahead.")
        if trig.at - now_ep > model.MAX_AHEAD_S:
            raise ValidationError("That is more than five years away. Pick something sooner.")
        return
    if trig.event is not None:
        return
    nxt = compute_next(trig, ctx.tzname, now_ep)
    if nxt is None:
        raise ValidationError("That repeat never happens in the future. Check the dates.")
    if nxt - now_ep > model.MAX_AHEAD_S:
        raise ValidationError("That is more than five years away. Pick something sooner.")
    # repeats must be at least MIN_INTERVAL_S apart
    if trig.rrule or trig.interval_s:
        a = nxt
        for _ in range(3):
            b = compute_next(trig, ctx.tzname, a)
            if b is None:
                break
            if b - a < model.MIN_INTERVAL_S - 1e-6:
                raise ValidationError(f"Repeats have to be at least {max(1, model.MIN_INTERVAL_S // 60)} minute apart.")
            a = b


def _speak(msg: str) -> str:
    return msg[:1].upper() + msg[1:] + ("" if msg.endswith(".") else ".")


# ================================================================================================ parse
_QUESTION = {
    "what": {"remind": "What should I remind you about?", "task": "What should I do then?"},
    "deictic": "Do what? \"This\" and \"that\" need an action. Tell me what to run.",
}


def _lang_of(text: str) -> str:
    return "hi" if re.search(r"\b(?:baad|baje|kal|parso|roz|har|ghante|ghanta|subah|shaam|raat|dopahar|yaad|mein|karo|kar|do)\b", text.lower()) \
        and re.search(r"\b(?:baad|baje|parso|roz|har|ghante|ghanta|subah|shaam|raat|dopahar|yaad|kal|aaj|mahine|hafte)\b", text.lower()) else "en"


def parse(text: str, now: Any = None, tz: Any = None, lang: str = "auto", _bare: bool = False,
          _need_request: bool = True) -> Optional[ParseResult]:
    """Natural language -> ParseResult, or None when the text is not a scheduling request.

    Raises ValidationError (message is speakable) for a request that is understood but impossible: in the past,
    more than five years away, shorter than the minimum interval, no such date.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    text = _CTRL.sub(" ", text)
    tzname, tzo = _resolve_tz(tz)
    nowd = _aware_now(now, tzo)
    sc = _scan(text, nowd, bare_ok=_bare)
    if sc.error is not None:
        if _bare or sc.times or sc.rel or sc.rec or _INTENT.search(text):
            raise sc.error
        return None
    if not _has_when(sc):
        return _fallback(text, nowd, tzname, tzo, lang)
    resid = _residual(text, sc.spans)
    request, kind, flags = _split_kind(resid, sc)
    request = _strip_timer_junk(text, request)
    # timer without anything to do -> the island timer owns it
    if (sc.timer or re.search(r"\btimer\b", text, re.I)) and not request and sc.rel and not sc.rec:
        if re.search(r"\btimer\b", text, re.I):
            return None
    if _timer_junk_request(text, request) and not sc.rec:
        return None  # "start us timer for two minutes": the leftover is the mangled verb, not a task: the island timer owns it
    # bare date phrases need a scheduling word
    only_date = bool(sc.date) and not (sc.part or sc.date.get("part")) and not (sc.rel or sc.rec or sc.ev or sc.times or sc.solar)
    if only_date and not _bare and not _INTENT.search(text) and kind == Kind.TASK:
        return None
    ctx = _Ctx(now=nowd, tzname=tzname, tzo=tzo)
    spans = sorted(sc.spans)
    consumed = (spans[0][0], spans[-1][1]) if spans else (0, 0)
    # --- trigger
    try:
        if sc.ev is not None:
            trig = Trigger(event=sc.ev)
            if sc.stray_event_time:
                ctx.amb.append(("event_plus_time", "I can run this when that happens, or at a time, not both. Which one do you want?"))
        elif sc.rec is not None:
            if sc.solar:
                raise ValidationError("I can schedule sunrise or sunset once, not as a repeat yet.")
            trig = _recurring(sc, ctx)
        else:
            trig = _one_shot(sc, ctx)
        _check(trig, ctx)
    except _NeedAnswer as na:
        return ParseResult(spec=None, consumed=consumed, ambiguous=[c for c, _ in ctx.amb],
                           questions=[q for _, q in ctx.amb], lang=_lang_of(text))
    except ValidationError:
        raise
    except (OverflowError, ValueError, ArithmeticError):  # "in 99999 years": date maths past year 9999
        raise ValidationError("That is too far away. I can schedule up to five years ahead.") from None
    # --- request / kind questions
    if _need_request and not request:
        ctx.amb.insert(0, ("what", _QUESTION["what"]["remind" if kind == Kind.NOTIFY else "task"]))
    elif _need_request and _DEICTIC.match(request):
        ctx.amb.insert(0, ("deictic", _QUESTION["deictic"]))
    name = _name_for(request, kind)
    conf = ctx.confidence * (0.9 if ctx.amb else 1.0)
    spec = Spec(trigger=trig, tz=tzname, request=request, name=name, kind=kind, grace_s=None, confidence=round(conf, 2))
    spec.human = describe(spec, nowd)
    alts = []
    for lab, ep, kws in ctx.alts:
        t2 = replace(trig, at=ep)
        s2 = replace(spec, trigger=t2)
        s2.human = describe(s2, nowd)
        alts.append(Alt(label=lab, spec=s2, keywords=tuple(kws)))
    if "biweekly" in [c for c, _ in ctx.amb] and sc.rec:
        pass
    return ParseResult(spec=spec, consumed=consumed, ambiguous=[c for c, _ in ctx.amb],
                       questions=[q for _, q in ctx.amb], alternatives=alts, assumptions=list(ctx.assume),
                       lang=_lang_of(text))


def parse_when(text: str, now: Any = None, tz: Any = None) -> Optional[ParseResult]:
    """Parse just a time phrase ("10", "to 10 pm", "tomorrow 6pm", "in an hour"); the request may be empty."""
    return parse(text, now=now, tz=tz, _bare=True, _need_request=False)


def is_schedulable(text: str, now: Any = None, tz: Any = None) -> bool:
    try:
        return parse(text, now=now, tz=tz) is not None
    except ValidationError:
        return True


def strip_schedule(text: str) -> str:
    """The request with every scheduling phrase removed, so it can be stored without re-scheduling itself."""
    if not text:
        return ""
    text = _CTRL.sub(" ", text)
    now = datetime.now(get_tz("UTC"))
    sc = _scan(text, now)
    if not sc.spans:
        return _strip_scaffolding(text)
    request, _, _ = _split_kind(_residual(text, sc.spans), sc)
    return request


def parse_clock_ref(text: str) -> Optional[tuple]:
    """"the 9 am one" -> (9, 0, "am"); "the 18:30 job" -> (18, 30, None); None when no clock is mentioned."""
    low = _lower(text)
    for name, rx in _RE_TIME_PATTERNS:
        mm = rx.search(low)
        if mm:
            it = _time_item(name, mm)
            if it:
                ap = it["ap"]
                return (it["h"], it["m"], ap)
    mm = re.search(r"\b(\d{1,2})\b", low)
    if mm and 0 <= int(mm.group(1)) <= 23:
        return (int(mm.group(1)), 0, None)
    return None


def _fallback(text: str, nowd: datetime, tzname: str, tzo, lang: str) -> Optional[ParseResult]:
    """Optional dateparser pass for phrases the grammar missed. Confidence 0.6, always echoed for confirmation."""
    if not re.search(r"\b(?:tomorrow|today|tonight|week|month|year|morning|evening|night|noon|"
                     r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|" + _MON_RX + r")\b", text, re.I):
        return None
    try:
        from dateparser.search import search_dates  # type: ignore
    except Exception:
        return None
    try:
        found = search_dates(text, languages=["en", "hi"],
                             settings={"PREFER_DATES_FROM": "future", "RELATIVE_BASE": nowd.replace(tzinfo=None),
                                       "TIMEZONE": tzname, "RETURN_AS_TIMEZONE_AWARE": True})
    except Exception:
        return None
    if not found:
        return None
    sub, dt = found[0]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tzo)
    ep = dt.timestamp()
    if ep <= nowd.timestamp():
        return None
    idx = text.lower().find(sub.lower())
    if idx < 0:
        return None
    ctx = _Ctx(now=nowd, tzname=tzname, tzo=tzo)
    trig = Trigger(at=round(ep, 0))
    _check(trig, ctx)
    sc = _Scan(text=text, m=_lower(text))
    sc.eat(idx, idx + len(sub), "fallback")
    request, kind, _ = _split_kind(_residual(text, sc.spans), sc)
    spec = Spec(trigger=trig, tz=tzname, request=request, name=_name_for(request, kind), kind=kind, confidence=0.6)
    spec.human = describe(spec, nowd)
    amb = [] if request else ["what"]
    return ParseResult(spec=spec, consumed=(idx, idx + len(sub)), ambiguous=amb,
                       questions=[_QUESTION["what"]["task"]] if amb else [], assumptions=["approximate parse, please confirm"])


# ================================================================================================ describe
def _parse_rrule(body: str) -> dict:
    out = {}
    body = body.strip()
    if body.upper().startswith("RRULE:"):
        body = body[6:]
    for part in body.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.upper()] = v
    return out


def _ord_word(n: int) -> str:
    return {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth", -1: "last"}.get(n, str(n))


def _ord_num(n: int) -> str:
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def _describe_rule(trig: Trigger) -> str:
    p = _parse_rrule(trig.rrule or "")
    freq = p.get("FREQ", "")
    iv = int(p.get("INTERVAL", "1"))
    hours = [int(x) for x in p.get("BYHOUR", "").split(",") if x]
    mins = [int(x) for x in p.get("BYMINUTE", "").split(",") if x]
    times = ""
    if hours:
        mm = mins[0] if mins else 0
        times = " at " + " and ".join(_fmt_t(h, mm) for h in hours)
    elif mins and freq == "HOURLY":
        times = " at minute " + ",".join(str(m) for m in mins)
    days = []
    for tok in [t for t in p.get("BYDAY", "").split(",") if t]:
        mm = re.match(r"^(-?\d)?([A-Z]{2})$", tok)
        if mm:
            days.append((int(mm.group(1)) if mm.group(1) else 0, _BYDAY.index(mm.group(2))))
    names = [d for _, d in days]
    if freq == "DAILY":
        base = "every day" if iv == 1 else f"every {iv} days"
    elif freq == "WEEKLY":
        if sorted(set(names)) == [0, 1, 2, 3, 4] and iv == 1:
            base = "every weekday"
        elif sorted(set(names)) == [5, 6] and iv == 1:
            base = "every weekend"
        else:
            nm = _join([_DAYS[d].capitalize() for d in sorted(set(names))])
            if iv == 1:
                base = f"every {nm}" if names else "every week"
            elif iv == 2:
                base = f"every other {nm}" if names else "every other week"
            else:
                base = f"every {iv} weeks on {nm}" if names else f"every {iv} weeks"
    elif freq == "MONTHLY":
        if p.get("BYMONTHDAY"):
            doms = [int(x) for x in p["BYMONTHDAY"].split(",")]
            if doms == [-1]:
                dd = "the last day"
            else:
                dd = "the " + _join([_ord_num(x) for x in doms])
            base = f"on {dd} of every month" if iv == 1 else f"on {dd} of every {iv} months"
        elif days:
            o, d = days[0]
            base = f"on the {_ord_word(o)} {_DAYS[d].capitalize()} of every month"
        else:
            base = "every month"
    elif freq == "YEARLY":
        mo = int(p.get("BYMONTH", "1").split(",")[0])
        dm = p.get("BYMONTHDAY", "1").split(",")[0]
        base = f"every year on {dm} {_MON_NAMES[mo]}"
    elif freq == "HOURLY":
        base = "every hour" if iv == 1 else f"every {iv} hours"
    elif freq == "MINUTELY":
        base = "every minute" if iv == 1 else f"every {iv} minutes"
    else:
        base = "on a repeat"
    return base + times


def _join(xs: list) -> str:
    xs = list(xs)
    if len(xs) <= 1:
        return "".join(xs)
    return ", ".join(xs[:-1]) + " and " + xs[-1]


def _human_secs(s: int) -> str:
    if s % 86400 == 0:
        n = s // 86400
        return "day" if n == 1 else f"{n} days"
    if s % 3600 == 0:
        n = s // 3600
        return "hour" if n == 1 else f"{n} hours"
    if s % 60 == 0:
        n = s // 60
        return "minute" if n == 1 else f"{n} minutes"
    return f"{s} seconds"


_EVENT_WORDS = {"job_finished": "your {name} finishes", "process_exit": "{name} closes",
                "download_finished": "a download finishes", "usb_plugged": "you plug in a USB device",
                "app_opened": "you open {name}", "wifi_joined": "you join Wi-Fi {ssid}",
                "display_connected": "a display is connected", "display_disconnected": "a display is disconnected",
                "battery_below": "the battery drops below {level}%", "file_saved": "a file is saved",
                "window_opened": "a window opens"}


def describe(spec: Any, now: Any = None) -> str:
    """Plain-words echo: "Tomorrow, Thu 17 Dec, 6:00 pm IST, once. Say 'move it' to change." """
    trig: Trigger = spec.trigger if hasattr(spec, "trigger") else spec
    tzname = getattr(spec, "tz", None) or system_tz_name()
    tzo = get_tz(tzname)
    nowd = _aware_now(now, tzo)
    now_ep = nowd.timestamp()
    tail = " Say 'move it' to change."
    if trig.event is not None:
        ev = trig.event
        m = ev.get("match") or {}
        tpl = _EVENT_WORDS.get(ev.get("type"), "that happens")
        try:
            w = tpl.format(name=m.get("name", "it"), ssid=m.get("ssid", ""), level=m.get("level", ""))
        except Exception:
            w = tpl
        w = w.replace("Wi-Fi ", "Wi-Fi") if not m.get("ssid") else w
        return f"When {w}, " + ("once" if ev.get("once", True) else "every time") + ". Say 'cancel it' to remove."
    if trig.at is not None:
        lab = _day_label(trig.at, nowd, tzo)
        d = datetime.fromtimestamp(trig.at, tzo)
        if trig.at - now_ep < 3 * 3600 and d.date() == nowd.date():
            lab_rel = f"In {_rel_words(trig.at - now_ep)}"
            return f"{lab_rel}: {lab}, {_fmt_t(d.hour, d.minute)} {d.tzname()}, once.{tail}"
        return f"{lab}, {_fmt_t(d.hour, d.minute)} {d.tzname()}, once.{tail}"
    # recurring
    nxt = compute_next(trig, tzname, now_ep) if (trig.rrule or trig.interval_s) else None
    if trig.rrule:
        base = _describe_rule(trig)
    else:
        base = "every " + _human_secs(int(trig.interval_s or 0))
    bits = [base[:1].upper() + base[1:]]
    ab = ""
    if nxt is not None:
        d = datetime.fromtimestamp(nxt, tzo)
        ab = d.tzname() or ""
        bits.append(f"{ab}" if trig.rrule else "")
    out = bits[0] + (f" {ab}" if ab and trig.rrule else "")
    if trig.count:
        out += f", {trig.count} time{'s' if trig.count != 1 else ''}"
    elif trig.until:
        du = datetime.fromtimestamp(trig.until, tzo)
        out += ", until " + _day_label(trig.until, nowd, tzo).replace("Today, ", "").replace("Tomorrow, ", "")
        if (du.hour, du.minute) != (23, 59):
            out += f", {_fmt_t(du.hour, du.minute)}"
    if nxt is not None:
        d = datetime.fromtimestamp(nxt, tzo)
        out += f". Next: {_day_label(nxt, nowd, tzo)}, {_fmt_t(d.hour, d.minute)} {d.tzname()}."
    else:
        out += "."
    return out + tail


def _rel_words(secs: float) -> str:
    secs = int(round(secs))
    if secs < 90:
        return f"{secs} seconds"
    mins = round(secs / 60)
    if mins < 90:
        return f"{mins} minutes"
    h, m = divmod(mins, 60)
    return f"{h} h {m} min" if m else f"{h} hours"


def next_fire(trigger: Trigger, tz: Any, after: float) -> Optional[float]:
    tzname = tz if isinstance(tz, str) else getattr(tz, "key", None) or system_tz_name()
    return compute_next(trigger, tzname, after)


# ================================================================================================ model JSON
def _when_to_epoch(val: Any, ctx: _Ctx) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    if not isinstance(val, str) or not val.strip():
        raise ValidationError("The time in that job is missing or not a time.")
    s = val.strip()
    iso = s.replace("Z", "+00:00") if s.endswith("Z") else s
    try:
        dtv = datetime.fromisoformat(iso)
        if dtv.tzinfo is None:
            dtv = _local_dt(dtv, ctx.tzo)
        return dtv.timestamp()
    except ValueError:
        pass
    r = parse_when(s, now=ctx.now, tz=ctx.tzname)
    if r is None or r.spec is None or r.spec.trigger.at is None:
        raise ValidationError(f"I could not understand the time {s!r}.")
    return r.spec.trigger.at


def _local_dt(naive: datetime, tzo) -> datetime:
    ep = local_to_epoch(naive, tzo)
    return datetime.fromtimestamp(ep, tzo)


_DAYS_IN_MONTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


def _check_rrule_fields(body: str) -> None:
    """Reject rules that would make the engine spin: zero interval, sub-minute frequency, dates that never exist."""
    p = _parse_rrule(body)
    if p.get("FREQ", "").upper() not in ("MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise ValidationError("Repeats have to be at least a minute apart, and the repeat type was not recognised.")
    try:
        interval = int(p.get("INTERVAL", "1"))
        months = [int(x) for x in p.get("BYMONTH", "").split(",") if x] or list(range(1, 13))
        mdays = [int(x) for x in p.get("BYMONTHDAY", "").split(",") if x]
    except ValueError as e:
        raise ValidationError("That repeat rule has a number I cannot read.") from e
    if interval < 1:
        raise ValidationError("A repeat interval has to be at least 1.")
    if mdays and not any(d < 0 or any(d <= _DAYS_IN_MONTH[m - 1] for m in months if 1 <= m <= 12) for d in mdays):
        raise ValidationError("That repeat rule asks for a day that never exists.")


def validate_spec_json(d: Any, now: Any = None, tz: Any = None) -> Spec:
    """The model's {"when","rrule","task",...} -> a validated Spec. Model JSON is never stored unvalidated.

    Keys: task (or request), when (ISO time, epoch, or a phrase), rrule, dtstart, until, count, interval_s,
    event {type, match, once}, kind (task|notify|routine), name, tz, grace_s.
    """
    if not isinstance(d, dict):
        raise ValidationError("The schedule has to be an object.")
    tzname, tzo = _resolve_tz(d.get("tz") or tz)
    nowd = _aware_now(now, tzo)
    ctx = _Ctx(now=nowd, tzname=tzname, tzo=tzo)
    task = d.get("task", d.get("request"))
    if not isinstance(task, str) or not task.strip():
        raise ValidationError("That job has nothing to run.")
    request = strip_schedule(task)
    if not request:
        raise ValidationError("That job has nothing to run once the time words are taken out.")
    kind_s = str(d.get("kind") or "task").lower()
    try:
        kind = Kind(kind_s)
    except ValueError as e:
        raise ValidationError(f"Unknown job kind {kind_s!r}.") from e
    rr = d.get("rrule")
    ev = d.get("event")
    iv = d.get("interval_s")
    when = d.get("when")
    given = [x for x in (bool(rr), ev is not None, iv is not None) if x]
    if len(given) > 1:
        raise ValidationError("Pick one of: a repeat rule, an interval, or an event.")
    until = d.get("until")
    count = d.get("count")
    if until is not None and count is not None:
        raise ValidationError("A repeat can end by date or by count, not both.")
    if count is not None:
        try:
            count = int(count)
        except (TypeError, ValueError) as e:
            raise ValidationError("The count has to be a number.") from e
    until_ep = _when_to_epoch(until, ctx) if until is not None else None
    if rr:
        if not isinstance(rr, str):
            raise ValidationError("The repeat rule has to be text.")
        body = rr.strip()
        if body.upper().startswith("RRULE:"):
            body = body[6:]
        up = body.upper()
        if "COUNT=" in up and "UNTIL=" in up:
            raise ValidationError("A repeat rule cannot have both COUNT and UNTIL.")
        if ("COUNT=" in up and until_ep is not None) or ("UNTIL=" in up and count is not None):
            raise ValidationError("A repeat can end by date or by count, not both.")
        try:
            from dateutil.rrule import rrulestr
            rrulestr(body, dtstart=datetime(2030, 1, 1))
        except ImportError as e:
            raise ValidationError("Repeat rules need python-dateutil installed.") from e
        except Exception as e:
            raise ValidationError(f"That repeat rule is not valid ({e}).") from e
        if "FREQ=" not in up:
            raise ValidationError("The repeat rule has no FREQ.")
        _check_rrule_fields(body)
        dt0 = _when_to_epoch(when, ctx) if when else None
        trig = Trigger(rrule=body, dtstart=dt0, until=until_ep, count=count)
        if dt0 is None:
            first = compute_next(replace(trig, dtstart=nowd.timestamp()), tzname, nowd.timestamp())
            trig.dtstart = first
    elif ev is not None:
        if not isinstance(ev, dict) or not ev.get("type"):
            raise ValidationError("An event job needs an event type.")
        trig = Trigger(event={"type": str(ev["type"]), "match": dict(ev.get("match") or {}), "once": bool(ev.get("once", True))})
    elif iv is not None:
        try:
            ivs = int(iv)
        except (TypeError, ValueError) as e:
            raise ValidationError("The interval has to be a number of seconds.") from e
        dt0 = _when_to_epoch(when, ctx) if when else nowd.timestamp() + ivs
        trig = Trigger(interval_s=ivs, dtstart=dt0, until=until_ep, count=count)
    else:
        if when is None:
            raise ValidationError("That job has no time.")
        trig = Trigger(at=_when_to_epoch(when, ctx))
        if until is not None or count is not None:
            raise ValidationError("An end date or count only makes sense for a repeat.")
    _check(trig, ctx)
    name = (d.get("name") or "").strip() or _name_for(request, kind)
    grace = d.get("grace_s")
    spec = Spec(trigger=trig, tz=tzname, request=request, name=name, kind=kind,
                grace_s=int(grace) if grace is not None else None, confidence=0.8)
    spec.human = describe(spec, nowd)
    return spec


# ================================================================================================ cron
_CRON_MACROS = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *", "@weekly": "0 0 * * 0",
                "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@hourly": "0 * * * *", "@weekdays": "0 9 * * 1-5"}
_CRON_NAMES = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10,
               "nov": 11, "dec": 12, "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def _cron_field(f: str, lo: int, hi: int) -> Optional[list]:
    if f == "*":
        return None
    out: set = set()
    for part in f.split(","):
        step = 1
        if "/" in part:
            part, st = part.split("/", 1)
            step = int(st)
            if step < 1:
                raise ValueError("bad step in cron field")
        if part in ("*", ""):
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            a, b = _cn(x), _cn(y)
        else:
            a = _cn(part)
            b = hi if step > 1 else a
        if a < lo or b > hi or a > b:
            raise ValueError(f"cron value out of range: {part}")
        out.update(range(a, b + 1, step))
    return sorted(out)


def _cn(s: str) -> int:
    s = s.strip().lower()
    return _CRON_NAMES[s] if s in _CRON_NAMES else int(s)


def cron_to_rrule(expr: str) -> str:
    """5-field cron (or @daily etc.) -> RRULE body for Trigger.rrule. Raises ValueError for what an RRULE cannot say
    (cron's day-of-month OR day-of-week rule)."""
    e = " ".join(expr.strip().lower().split())
    e = _CRON_MACROS.get(e, e)
    f = e.split(" ")
    if len(f) != 5:
        raise ValueError("a cron expression has five fields")
    minute = _cron_field(f[0], 0, 59)
    hour = _cron_field(f[1], 0, 23)
    dom = _cron_field(f[2], 1, 31)
    mon = _cron_field(f[3], 1, 12)
    dw_raw = _cron_field(f[4].replace("7", "0") if f[4] in ("7",) else f[4], 0, 7)
    dow = sorted({x % 7 for x in dw_raw}) if dw_raw else None
    if dom and dow:
        raise ValueError("cron treats day-of-month and day-of-week as OR; an RRULE cannot")
    parts: list = []
    if minute is None and hour is None:
        freq = "MINUTELY"
    elif hour is None:
        freq = "HOURLY"
    else:
        freq = "DAILY"
    if dom and freq == "DAILY":
        freq = "MONTHLY"
    elif dow and freq == "DAILY":
        freq = "WEEKLY"
    if mon and dom and freq == "MONTHLY":
        freq = "YEARLY"
    parts.append(f"FREQ={freq}")
    if mon:
        parts.append("BYMONTH=" + ",".join(map(str, mon)))
    if dom:
        parts.append("BYMONTHDAY=" + ",".join(map(str, dom)))
    if dow:
        parts.append("BYDAY=" + ",".join(_BYDAY[(d - 1) % 7] for d in dow))
    if hour is not None:
        parts.append("BYHOUR=" + ",".join(map(str, hour)))
    if minute is not None:
        parts.append("BYMINUTE=" + ",".join(map(str, minute)))
    parts.append("BYSECOND=0")
    return ";".join(parts)
