"""Managing scheduled jobs by voice or text (Part 3).

    "list my scheduled jobs"      "what's on tomorrow"       "when is my next job"
    "cancel the 9 am one"         "cancel the music one"     "delete all reminders"
    "move it to 10"               "push it back an hour"     "snooze it for 10 minutes"
    "pause all jobs"              "pause jobs for today"     "resume the music one"
    "run it now"                  "rename it to X"           "what did the music one do"
    "undo"                        (answers: "yes", "no", "2", "the second one", "all of them")

Public API
    match(text)            -> {"do": "schedule", "op": ..., ...} | None     (quick.match hook; never raises)
    run_action(a, emit, attended=True) -> spoken text                       (quick.run hook; emit("say"|"card", x))
    card_action(what, arg, emit)       -> button presses on the confirm/pick cards (job_yes, job_no, job_pick)
    resolve(which, jobs, last_ref=None, ...) -> Resolution                  (refer to jobs by id, number, time, content)
    note_ref(job_id)       call after creating or announcing a job so "it" / "that one" means that job
    bind(engine=..., ...)  point the module at an Engine (defaults to scheduler.SCHED.engine); used by tests
    register_op(op, fn) / register_matcher(fn)   let other parts add ops (e.g. "add") to the same action entry point

Rules that keep this safe:
  * match() claims a phrase only when it is clearly about jobs (a job noun, "the 9 am one", a number, "it" right
    after a job was mentioned) or when the words resolve to a real job. "pause the music" stays a media command;
    a bare "cancel" stays the stop word that cancels a countdown.
  * cancelling is soft (state CANCELLED, kept 7 days) and "undo" brings it back.
  * more than one job affected (cancel, pause, run now, move, snooze) always asks first. Unattended callers
    (attended=False, e.g. a scheduled job whose request is a management phrase) never get that answer, so they hold.
  * two or more equal matches ask "which one?" with a numbered card instead of guessing.
"""
from __future__ import annotations

import copy
import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from .model import Job, Kind, State, Trigger, ValidationError

log = logging.getLogger("nimbus.scheduler.commands")

REF_TTL_S = 600        # "it" means the last mentioned job for 10 minutes
PENDING_TTL_S = 60     # time to answer "which one?" / "are you sure?"
UNDO_TTL_S = 600
SPOKEN_MAX = 5         # jobs read out loud; the rest only on the card

LIVE = (State.ACTIVE, State.PAUSED, State.RUNNING, State.HELD)
OP_STATES = {  # which jobs an op may touch
    "list": LIVE, "next": LIVE,
    "cancel": LIVE + (State.MISSED, State.FAILED),
    "pause": (State.ACTIVE, State.HELD, State.RUNNING),
    "resume": (State.PAUSED,),
    "move": LIVE + (State.DONE, State.MISSED, State.FAILED),
    "shift": LIVE + (State.DONE, State.MISSED, State.FAILED),
    "snooze": LIVE + (State.DONE, State.MISSED, State.FAILED),
    "rename": LIVE + (State.DONE, State.MISSED, State.FAILED),
    "run_now": LIVE + (State.DONE, State.MISSED, State.FAILED),
    "what_did": LIVE + (State.DONE, State.MISSED, State.FAILED, State.CANCELLED),
    "undo": (State.CANCELLED,),
}
BULK_CONFIRM = {"cancel", "pause", "run_now", "move", "shift", "snooze"}
DAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
DAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


# ============================================================================================ context
class _Ctx:
    def __init__(self) -> None:
        self.engine: Any = None
        self.parse_when: Optional[Callable] = None
        self.countdown_active: Callable[[], bool] = lambda: False
        self.lock = threading.RLock()
        self.reset_state()

    def reset_state(self) -> None:
        self.last_ref: Optional[tuple[str, float]] = None
        self.last_list: Optional[tuple[list, float]] = None
        self.pending: Optional[dict] = None
        self.undo: Optional[dict] = None


CTX = _Ctx()
_OPS: dict[str, Callable] = {}
_MATCHERS: list[Callable] = []


def bind(engine: Any = None, parse_when: Optional[Callable] = None,
         countdown_active: Optional[Callable[[], bool]] = None, reset: bool = True) -> None:
    """Point at an Engine (None = scheduler.SCHED.engine at call time). parse_when(text, job, now) -> Trigger|None
    overrides the parser lookup. countdown_active() -> True while a run-time countdown card is up (then a bare
    "cancel that" belongs to the countdown, not to us)."""
    CTX.engine = engine
    CTX.parse_when = parse_when
    if countdown_active is not None:
        CTX.countdown_active = countdown_active
    if reset:
        CTX.reset_state()


def reset() -> None:
    CTX.reset_state()


def register_op(op: str, fn: Callable[[dict, Callable], Any]) -> None:
    """fn(action, emit) -> spoken text; reached through run_action for ops this module does not know."""
    _OPS[op] = fn


def register_matcher(fn: Callable[[str], Optional[dict]]) -> None:
    """fn(text) -> action | None, tried after the management phrases."""
    _MATCHERS.append(fn)


def _engine() -> Any:
    if CTX.engine is not None:
        return CTX.engine
    try:
        from . import SCHED
        return SCHED.engine
    except Exception:  # noqa: BLE001
        return None


def _now() -> float:
    e = _engine()
    return e.clock() if e is not None else __import__("time").time()


def _tzname() -> str:
    e = _engine()
    return getattr(e, "tz", None) or "UTC"


def note_ref(job_id: str) -> None:
    """Remember the job the user is probably talking about next ("it", "that one", "move it to 10")."""
    CTX.last_ref = (job_id, _now())


def _valid_ref() -> Optional[str]:
    r = CTX.last_ref
    if r and _now() - r[1] <= REF_TTL_S:
        return r[0]
    return None


def _jobs(states: Any = None) -> list[Job]:
    e = _engine()
    return e.store.all(states) if e is not None else []


# ============================================================================================ text helpers
NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
             "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
             "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
             "forty": 40, "fifty": 50, "sixty": 60, "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5,
             "chhe": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
            "ninth": 9, "tenth": 10, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5, "6th": 6, "7th": 7,
            "8th": 8, "9th": 9, "10th": 10}
STOP = set("""the a an my me our that this those these it its one ones job jobs reminder reminders scheduled schedule
 schedules task tasks please of for to at on in from and with called named about thing things there any also just
 only kya wala wali vala ka ki ko hai karo kar do saare sab all every everything other another so then now""".split())
JOB_NOUN = re.compile(r"\b(?:jobs?|reminders?|schedules?|scheduled)\b")
SCHEDULING_WORDS = re.compile(
    r"\b(?:in|after)\s+(?:\d+|an?|half|one|two|three|four|five|ten|fifteen|twenty|thirty)\s*(?:and a half\s*)?"
    r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b|\bevery\b|\bfrom now\b")


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip().rstrip(".!?").strip())
    t = re.sub(r"^(?:hey\s+|ok\s+|okay\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+|"
               r"can i\s+|i want to\s+|i'd like to\s+|go ahead and\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    return t.lower().replace("’", "'")


def _num(s: str) -> Optional[float]:
    s = s.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    return float(NUM_WORDS[s]) if s in NUM_WORDS else None


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


# ---- durations and clock times ------------------------------------------------------------------------------
_UNIT = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60,
         "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "d": 86400, "day": 86400,
         "days": 86400, "w": 604800, "week": 604800, "weeks": 604800, "ghanta": 3600, "ghante": 3600}
_AMTW = r"(?:a couple of|couple of|a few|few|an|a|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|thirty|forty five|forty|sixty)"
_DUR_RX = rf"(?:(\d+(?:\.\d+)?)\s*|\b({_AMTW})\s+)([a-z]+)"


def parse_duration(text: str) -> Optional[int]:
    """'an hour', 'half an hour', '1.5 hours', '10 min', 'an hour and a half', '2 hours 30 minutes' -> seconds."""
    t = (text or "").lower().strip().replace("-", " ")
    t = re.sub(r"^(?:by|for|another|about|around)\s+", "", t)
    if re.fullmatch(r"(?:half an? hour|half hour|aadha ghanta)", t):
        return 1800
    if re.fullmatch(r"(?:a|an|one) quarter(?: of an hour)?|quarter of an hour|quarter hour", t):
        return 900
    m = re.fullmatch(r"(?:an?|one) (hour|hr|day|week) and (?:a )?half", t)
    if m:
        return int(_UNIT[m.group(1)] * 1.5)
    total, seen = 0.0, False
    for dig, word, unit in re.findall(_DUR_RX, t):
        u = _UNIT.get(unit)
        if u is None:
            return None
        if dig:
            n: Optional[float] = float(dig)
        elif word in ("a couple of", "couple of"):
            n = 2.0
        elif word in ("a few", "few"):
            n = 3.0
        elif word in ("a", "an"):
            n = 1.0
        elif word == "forty five":
            n = 45.0
        else:
            n = _num(word)
        if n is None:
            return None
        total += n * u
        seen = True
    rest = re.sub(_DUR_RX, "", t)
    rest = re.sub(r"\band\b|,", "", rest).strip()
    return int(total) if seen and not rest else None


_TOD = re.compile(r"(?:at\s+)?\b(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*(?P<mer>a\.?m\.?|p\.?m\.?|o'?clock|baje)?(?!\d)",
                  re.I)


def parse_tod(text: str) -> Optional[tuple[int, int, Optional[str]]]:
    """'10', '10:30', '6 pm', 'noon', 'at 18:00' -> (hour, minute, 'am'|'pm'|None). hour is 0-23 once meridiem or
    24h is known, else 1-12 with meridiem None."""
    t = (text or "").lower().strip()
    if re.search(r"\bnoon\b|\bmidday\b", t):
        return 12, 0, "pm"
    if re.search(r"\bmidnight\b", t):
        return 0, 0, "am"
    m = _TOD.search(t)
    if not m:
        return None
    h, mi = int(m.group("h")), int(m.group("m") or 0)
    mer = (m.group("mer") or "").replace(".", "")
    if h > 24 or mi > 59 or (h == 24 and mi):
        return None
    if mer.startswith("a"):
        mer = "am"
    elif mer.startswith("p"):
        mer = "pm"
    else:
        mer = ""
    if not mer:
        if re.search(r"\b(?:morning|subah|savere)\b", t):
            mer = "am"
        elif re.search(r"\b(?:evening|afternoon|night|tonight|shaam|raat|dopahar)\b", t):
            mer = "pm"
    if mer:
        if h > 12:
            return h % 24, mi, None
        h = (h % 12) + (12 if mer == "pm" else 0)
        return h, mi, mer
    if h >= 13 or h == 0 or h == 24 or (m.group("m") and len(m.group("h")) == 2 and h >= 13):
        return h % 24, mi, None
    return h, mi, None


def _clock_str(h: int, m: int) -> str:
    ap = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12} {ap}" if m == 0 else f"{h12}:{m:02d} {ap}"


def _local(ts: float, tzname: str) -> datetime:
    from .engine import get_tz   # winfix-r5: falls back to UTC when tzdata is missing
    return datetime.fromtimestamp(ts, get_tz(tzname))


def _day_words(ts: float, now: float, tzname: str) -> str:
    d, n = _local(ts, tzname), _local(now, tzname)
    diff = (d.date() - n.date()).days
    if diff == 0:
        return "today"
    if diff == 1:
        return "tomorrow"
    if 1 < diff < 7:
        return d.strftime("%A")
    return d.strftime("%b ") + str(d.day)


def when_text(ts: Optional[float], now: float, tzname: str) -> str:
    """'in 20 minutes', 'today at 3:40 pm', 'tomorrow at 9 am', 'Monday at 9 am'."""
    if ts is None:
        return "no time"
    delta = ts - now
    if 0 <= delta < 90:
        return "in a moment"
    if 0 < delta < 3600:
        return "in " + _plural(round(delta / 60), "minute")
    d = _local(ts, tzname)
    return f"{_day_words(ts, now, tzname)} at {_clock_str(d.hour, d.minute)}"


def _rrule_parts(rr: str) -> dict:
    out: dict = {}
    for part in (rr or "").replace("RRULE:", "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.upper()] = v
    return out


def _rrule_times(rr: str) -> Optional[tuple[int, int]]:
    p = _rrule_parts(rr)
    if "BYHOUR" in p and "," not in p["BYHOUR"]:
        return int(p["BYHOUR"]), int(p.get("BYMINUTE", "0").split(",")[0])
    return None


def recurrence_text(trig: Trigger) -> str:
    if trig.interval_s:
        iv = trig.interval_s
        return "every " + (_plural(iv // 3600, "hour") if iv % 3600 == 0 else
                           _plural(iv // 60, "minute") if iv % 60 == 0 else f"{iv} seconds")
    p = _rrule_parts(trig.rrule or "")
    freq, iv = p.get("FREQ", ""), int(p.get("INTERVAL", "1") or 1)
    by = p.get("BYDAY", "")
    tm = _rrule_times(trig.rrule or "")
    at = f" at {_clock_str(*tm)}" if tm else ""
    if freq == "WEEKLY" and by:
        days = by.split(",")
        if days == ["MO", "TU", "WE", "TH", "FR"]:
            return "every weekday" + at
        if days == ["SA", "SU"] or days == ["SU", "SA"]:
            return "every weekend" + at
        names = [DAY_NAMES[DAY_CODES.index(d)].capitalize() for d in days if d in DAY_CODES]
        return "every " + " and ".join(names) + at
    if freq == "DAILY":
        return ("every day" if iv == 1 else f"every {iv} days") + at
    if freq == "WEEKLY":
        return ("every week" if iv == 1 else f"every {iv} weeks") + at
    if freq == "MONTHLY":
        return "every month" + at
    if freq == "HOURLY":
        return "every hour" if iv == 1 else f"every {iv} hours"
    if freq == "MINUTELY":
        return f"every {_plural(iv, 'minute')}"
    return "on a repeat"


def job_when(job: Job, now: float) -> str:
    """The 'when' part of a job in plain words, including its state when it is not simply waiting."""
    tz = job.tz or _tzname()
    trig = job.trigger
    if trig.event is not None:
        ev = trig.event
        name = (ev.get("match") or {}).get("name", "")
        base = f"when {name or ev.get('type', 'something')} " + ("finishes" if ev.get("type") in
                                                                   ("job_finished", "process_exit") else "happens")
    elif trig.recurring:
        base = recurrence_text(trig)
        if job.next_run is not None and job.state in (State.ACTIVE, State.RUNNING, State.HELD):
            base += f", next {when_text(job.next_run, now, tz)}"
    else:
        base = when_text(job.next_run if job.next_run is not None else trig.at, now, tz)
    tag = {State.PAUSED: "paused", State.HELD: "held, waiting for you", State.MISSED: "missed", State.DONE: "done",
           State.FAILED: "failed", State.CANCELLED: "cancelled", State.RUNNING: "running now"}.get(job.state)
    return f"{base} ({tag})" if tag else base


def job_line(job: Job, now: float) -> str:
    return f"{job.name}, {job_when(job, now)}"


def _names(jobs: list[Job], limit: int = 3) -> str:
    n = [j.name for j in jobs[:limit]]
    more = len(jobs) - limit
    return ", ".join(n) + (f" and {more} more" if more > 0 else "")


# ============================================================================================ resolving
@dataclass
class Ref:
    raw: str = ""
    ids: list = field(default_factory=list)
    number: Optional[int] = None
    hm: Optional[tuple] = None             # (h, m, mer) from parse_tod, minute_given
    minute_given: bool = False
    day: Optional[str] = None              # today|tomorrow|monday...
    kind: Optional[Kind] = None
    tokens: list = field(default_factory=list)
    pronoun: bool = False
    every: bool = False                    # all / every / everything
    noun: bool = False                     # a job noun was said
    one: bool = False                      # "... one"
    ordinal_next: bool = False

    @property
    def strong(self) -> bool:
        return bool(self.noun or self.number or self.hm or self.day or self.ids or self.pronoun)


@dataclass
class Resolution:
    jobs: list
    ambiguous: bool = False
    reason: str = ""     # "" | "none" | "which" | "ambiguous"


_PRON = {"", "it", "that", "this", "that one", "this one", "the last one", "last one", "the last", "last",
         "the latest", "latest", "the one i just made", "the one i just set", "the new one", "the job", "that job",
         "this job", "the one", "it again", "them"}


def parse_ref(which: str, job_ids: Optional[set] = None) -> Ref:
    s = _norm(which or "")
    r = Ref(raw=s)
    s = re.sub(r"^(?:and |then |also )", "", s)
    if s in _PRON or re.fullmatch(r"(?:the |that |this )?(?:last|latest|newest|new|previous) (?:one|job|reminder|schedule)", s):
        r.pronoun = True
        return r
    if job_ids:
        for tok in re.findall(r"#?([a-z0-9]{6})\b", s):
            if tok in job_ids:
                r.ids.append(tok)
                s = s.replace(tok, " ")
    if re.search(r"\b(?:all|every|everything|each|saare|sab)\b", s):
        r.every = True
    r.noun = bool(JOB_NOUN.search(s))
    if re.search(r"\b(?:jobs|reminders|schedules)\b", s):
        r.every = True  # a bare plural means all of them ("pause jobs for today")
    r.one = bool(re.search(r"\bones?\b", s))
    if re.search(r"\b(?:reminders?)\b", s):
        r.kind = Kind.NOTIFY
    # clock time
    m = re.search(r"(?:\bat\s+)?\b\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?|o'?clock|baje)\b|\bat\s+\d{1,2}(?::\d{2})?\b|"
                  r"\b\d{1,2}:\d{2}\b|\bnoon\b|\bmidnight\b", s)
    if m:
        tod = parse_tod(m.group(0) + (" morning" if re.search(r"\bmorning\b", s) else
                                       " evening" if re.search(r"\b(?:evening|night)\b", s) else ""))
        if tod:
            r.hm = tod
            r.minute_given = bool(re.search(r":\d{2}", m.group(0)))
            s = s.replace(m.group(0), " ")
    # number / ordinal
    m = re.search(r"\b(?:job|number|no|num|item|reminder)\.?\s*#?\s*(\d+|" + "|".join(NUM_WORDS) + r")\b|#(\d+)", s)
    if m:
        v = m.group(1) or m.group(2)
        r.number = int(v) if v.isdigit() else NUM_WORDS[v]
        s = s.replace(m.group(0), " ")
    else:
        m = re.search(r"\b(" + "|".join(ORDINALS) + r")\b", s)
        if m:
            r.number = ORDINALS[m.group(1)]
            s = s.replace(m.group(0), " ")
        elif re.fullmatch(r"\s*\d{1,2}\s*", s):
            r.number = int(s)
            s = " "
        elif re.fullmatch(r"\s*(?:" + "|".join(k for k in NUM_WORDS if k not in ("do", "teen")) + r")\s*", s):
            r.number = NUM_WORDS[s.strip()]
            s = " "
    if re.search(r"\b(?:next|soonest|upcoming|earliest)\b", s):
        r.ordinal_next = True
    # day
    m = re.search(r"\b(today|tonight|tomorrow|aaj|kal|" + "|".join(DAY_NAMES) + r")(?:'s|s)?\b", s)
    if m:
        r.day = {"tonight": "today", "aaj": "today", "kal": "tomorrow"}.get(m.group(1), m.group(1))
        s = s.replace(m.group(0), " ")
    toks = [w for w in re.findall(r"[a-z0-9']+", s) if w not in STOP and w not in ("morning", "evening", "night",
                                                                                   "afternoon", "next", "soonest",
                                                                                   "upcoming", "earliest", "am", "pm")]
    r.tokens = toks
    return r


def _stem(w: str) -> str:
    for suf in ("ing", "ed", "es", "s"):
        if len(w) > len(suf) + 3 and w.endswith(suf):
            return w[: -len(suf)]
    return w


_SYN = {"song": "music", "songs": "music", "spotify": "music", "tune": "music", "tunes": "music",
        "screen": "lock", "email": "mail", "emails": "mail", "meeting": "call"}


def _content_score(tokens: list, job: Job) -> float:
    if not tokens:
        return 0.0
    hay = re.findall(r"[a-z0-9']+", f"{job.name} {job.request}".lower())
    hay_s = {_stem(w) for w in hay} | set(hay)
    got = 0
    for t in tokens:
        t = _SYN.get(t, t)
        ts = _stem(t)
        if t in hay_s or ts in hay_s or any(h.startswith(ts) and len(ts) >= 3 for h in hay_s) or \
                (len(ts) >= 4 and any(ts in h for h in hay_s)):
            got += 1
    return got / len(tokens)


def job_times(job: Job) -> list[tuple[int, int]]:
    """Local (hour, minute) pairs this job fires at: next run, rrule BYHOUR/BYMINUTE."""
    out: list[tuple[int, int]] = []
    tz = job.tz or _tzname()
    if job.next_run is not None:
        d = _local(job.next_run, tz)
        out.append((d.hour, d.minute))
    elif job.trigger.at is not None:
        d = _local(job.trigger.at, tz)
        out.append((d.hour, d.minute))
    if job.trigger.rrule:
        rt = _rrule_times(job.trigger.rrule)
        if rt and rt not in out:
            out.append(rt)
    return out


def _hm_match(job: Job, ref: Ref) -> int:
    """0 no, 1 hour matches, 2 hour and minute match."""
    h, m, mer = ref.hm  # type: ignore[misc]
    best = 0
    for jh, jm in job_times(job):
        hour_ok = (jh == h) if (mer or h >= 13 or h == 0) else (jh % 12 == h % 12)
        if not hour_ok:
            continue
        best = max(best, 2 if (jm == m) else (1 if not ref.minute_given else 0))
    return best


def _day_match(job: Job, day: str, now: float) -> bool:
    tz = job.tz or _tzname()
    if day in DAY_NAMES:
        wd = DAY_NAMES.index(day)
        if job.next_run is not None and _local(job.next_run, tz).weekday() == wd:
            return True
        by = _rrule_parts(job.trigger.rrule or "").get("BYDAY", "")
        return DAY_CODES[wd] in by.split(",")
    target = _local(now, tz).date() + timedelta(days=1 if day == "tomorrow" else 0)
    if job.next_run is not None and _local(job.next_run, tz).date() == target:
        return True
    if job.trigger.recurring:
        by = _rrule_parts(job.trigger.rrule or "").get("BYDAY", "")
        if not by:
            return job.trigger.rrule is not None and "FREQ=DAILY" in job.trigger.rrule.upper()
        return DAY_CODES[target.weekday()] in by.split(",")
    return False


def resolve(which: str, jobs: list[Job], last_ref: Optional[str] = None, now: Optional[float] = None,
            last_list: Optional[list] = None) -> Resolution:
    """Pick the jobs a phrase refers to. Order: explicit id > list number > time of day / day / kind filters and
    content words > "it"/"that"/"the last one" (last_ref). Several equally good matches => ambiguous."""
    now = _now() if now is None else now
    jobs = list(jobs)
    ids = {j.id for j in jobs}
    ref = parse_ref(which, ids)
    by_id = {j.id: j for j in jobs}
    order = sorted(jobs, key=lambda j: (j.next_run is None, j.next_run or 0, j.created_at))

    if ref.ids:
        got = [by_id[i] for i in ref.ids if i in by_id]
        return Resolution(got, reason="" if got else "none")
    if ref.pronoun:
        if last_ref and last_ref in by_id:
            return Resolution([by_id[last_ref]])
        if re.search(r"\b(?:last|latest|newest|new|previous)\b", ref.raw) and jobs:
            return Resolution([max(enumerate(jobs), key=lambda p: (p[1].created_at, p[0]))[1]])
        return Resolution([], reason="which")
    if ref.number is not None:
        seq = [by_id[i] for i in (last_list or []) if i in by_id] or order
        if 1 <= ref.number <= len(seq):
            return Resolution([seq[ref.number - 1]])
        return Resolution([], reason="none")

    cand = jobs
    if ref.kind is not None:
        cand = [j for j in cand if j.kind == ref.kind]
    if ref.day:
        cand = [j for j in cand if _day_match(j, ref.day, now)]
    exact: dict[str, int] = {}
    if ref.hm:
        keep = []
        for j in cand:
            q = _hm_match(j, ref)
            if q:
                keep.append(j)
                exact[j.id] = q
        cand = keep
    scored = [(j, _content_score(ref.tokens, j)) for j in cand]
    if ref.tokens:
        scored = [(j, s) for j, s in scored if s > 0]
        if not ref.every and scored:
            top = max(s for _, s in scored)
            scored = [(j, s) for j, s in scored if s == top]
    if ref.ordinal_next and scored:
        scored.sort(key=lambda p: (p[0].next_run is None, p[0].next_run or 0))
        return Resolution([scored[0][0]])
    if ref.hm and not ref.every and len(scored) > 1 and ref.minute_given is False:
        best = max(exact.get(j.id, 0) for j, _ in scored)
        scored = [(j, s) for j, s in scored if exact.get(j.id, 0) == best]
    got = [j for j, _ in scored]
    got.sort(key=lambda j: (j.next_run is None, j.next_run or 0, j.created_at))
    if not got:
        has_filter = ref.tokens or ref.hm or ref.day or ref.kind or ref.every or ref.noun
        return Resolution([], reason="none" if has_filter else "which")
    if ref.every or len(got) == 1:
        return Resolution(got)
    return Resolution(got, ambiguous=True, reason="ambiguous")


# ============================================================================================ when parsing
_WHEN_VOCAB = set("""in at on by to for until till next every each tomorrow today tonight noon midnight morning evening
 afternoon night hour hours hr hrs minute minutes min mins second seconds day days week weeks weekday weekdays weekend
 weekends daily weekly hourly monthly and a an half o'clock oclock baje kal aaj parso subah shaam raat dopahar am pm
 the of st nd rd th from now same time back forward later earlier another couple few quarter""".split()) | \
    set(DAY_NAMES) | set(NUM_WORDS) | {d[:3] for d in DAY_NAMES} | {"mon", "tue", "tues", "wed", "thu", "thur", "thurs"}


def looks_like_when(s: str) -> bool:
    s = (s or "").lower().strip()
    if not s:
        return False
    toks = re.findall(r"[a-z']+|\d+(?::\d+)?(?:\.\d+)?", s)
    if not toks:
        return False
    if not any(re.match(r"\d", t) or t in _WHEN_VOCAB for t in toks):
        return False
    return all(re.match(r"\d", t) or t in _WHEN_VOCAB for t in toks)


@dataclass
class When:
    trigger: Optional[Trigger] = None   # a full new trigger
    hm: Optional[tuple] = None          # time-of-day only: (h, m, mer)
    time_only: bool = False
    delta_s: Optional[int] = None


def _dow_list(s: str) -> list[str]:
    out = []
    for i, name in enumerate(DAY_NAMES):
        if re.search(rf"\b{name[:3]}(?:{name[3:]}|s)?\b", s):
            out.append(DAY_CODES[i])
    return out


def own_when(text: str, job: Job, now: float) -> When:
    """Small built-in reading of the times a user says when moving a job. The real parser (Part 1) is tried first
    by parse_trigger(); this only has to cover the common cases."""
    t = _norm(text)
    t = re.sub(r"^(?:to|for|until|till|at|on)\s+", "", t).strip()
    tzname = job.tz or _tzname()
    from .engine import get_tz, local_to_epoch
    tz = get_tz(tzname)
    nl = _local(now, tzname)
    old_tod = None
    if job.next_run is not None:
        d = _local(job.next_run, tzname)
        old_tod = (d.hour, d.minute)
    elif job.trigger.rrule and _rrule_times(job.trigger.rrule):
        old_tod = _rrule_times(job.trigger.rrule)

    # recurrence
    rec = re.match(r"^(?:every|each)\s+(?:(\d+|\w+)\s+)?(minutes?|mins?|hours?|hrs?)\b\s*(.*)$", t)
    if rec and (rec.group(1) is None or _num(rec.group(1)) or rec.group(1) in ("other",)):
        n = int(_num(rec.group(1) or "1") or 1)
        unit = 60 if rec.group(2).startswith("m") else 3600
        return When(trigger=Trigger(interval_s=n * unit, dtstart=now))
    rec_words = re.match(r"^(?:every|each)\b(.*)$|^(daily|weekly|hourly)\b(.*)$", t)
    if rec_words:
        body = (rec_words.group(1) or rec_words.group(3) or "").strip()
        word = rec_words.group(2)
        if word == "hourly" or re.match(r"^(?:hour|hr)\b", body):
            return When(trigger=Trigger(interval_s=3600, dtstart=now))
        tod = parse_tod(body) if re.search(r"\d|noon|midnight", body) else None
        hh, mm = (tod[0], tod[1]) if tod else (old_tod or (nl.hour, nl.minute))
        if tod and tod[2] is None and tod[0] <= 12 and old_tod:  # bare "at 9": keep the old am/pm
            hh = tod[0] % 12 + (12 if old_tod[0] >= 12 else 0)
        base = f"BYHOUR={hh};BYMINUTE={mm}"
        iv = re.match(r"^(?:other|(\d+|\w+))\s+(day|week)s?\b", body)
        if iv:
            n = 2 if body.startswith("other") else int(_num(iv.group(1)) or 1)
            freq = "DAILY" if iv.group(2) == "day" else "WEEKLY"
            extra = "" if freq == "DAILY" else f";BYDAY={DAY_CODES[nl.weekday()]}"
            return When(trigger=Trigger(rrule=f"FREQ={freq};INTERVAL={n}{extra};{base}", dtstart=now))
        if re.search(r"\bweekdays?\b", body):
            return When(trigger=Trigger(rrule=f"FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;{base}", dtstart=now))
        if re.search(r"\bweekends?\b", body):
            return When(trigger=Trigger(rrule=f"FREQ=WEEKLY;BYDAY=SA,SU;{base}", dtstart=now))
        days = _dow_list(body)
        if days:
            return When(trigger=Trigger(rrule=f"FREQ=WEEKLY;BYDAY={','.join(days)};{base}", dtstart=now))
        if word == "weekly" or re.match(r"^week\b", body):
            return When(trigger=Trigger(rrule=f"FREQ=WEEKLY;BYDAY={DAY_CODES[nl.weekday()]};{base}", dtstart=now))
        if word == "daily" or re.match(r"^(?:day|morning|evening|night)\b", body) or not body or tod:
            return When(trigger=Trigger(rrule=f"FREQ=DAILY;{base}", dtstart=now))
        raise ValidationError("I didn't catch how often")

    # relative: "in an hour", "in 20 minutes"
    m = re.match(r"^(?:in|after)\s+(.+?)(?:\s+from now)?$", t) or re.match(r"^(.+?)\s+from now$", t)
    if m:
        dur = parse_duration(m.group(1))
        if dur:
            return When(trigger=Trigger(at=now + dur), delta_s=dur)
    dur_only = parse_duration(t) if re.search(r"[a-z]", t) and not re.search(r"\b(?:am|pm)\b", t) else None
    if dur_only and not re.search(r"\d\s*(?:am|pm)|o'?clock|:\d\d", t):
        return When(delta_s=dur_only)

    # absolute: [day] [at] time
    day_off: Optional[int] = None
    explicit_day = False
    dm = re.search(r"\b(today|tonight|aaj|tomorrow|kal|parso|day after tomorrow)\b", t)
    if dm:
        day_off = {"today": 0, "tonight": 0, "aaj": 0, "tomorrow": 1, "kal": 1, "parso": 2,
                   "day after tomorrow": 2}[dm.group(1)]
        explicit_day = True
    else:
        wm = re.search(r"\b(?:(next)\s+)?(" + "|".join(DAY_NAMES) + r")\b", t)
        if wm:
            wd = DAY_NAMES.index(wm.group(2))
            day_off = (wd - nl.weekday()) % 7
            if wm.group(1) and day_off == 0:
                day_off = 7
            explicit_day = True
    tod = parse_tod(re.sub(r"\b(?:today|tonight|tomorrow|day after tomorrow|next|" + "|".join(DAY_NAMES) + r")\b", " ", t)) \
        if re.search(r"\d|noon|midnight", t) else None
    if tod is None and day_off is not None:
        tod = (9, 0, "am") if not old_tod else (old_tod[0], old_tod[1], None)
    if tod is None:
        raise ValidationError("I didn't catch the time")
    h, mi, mer = tod
    if day_off is None:
        return When(hm=tod, time_only=True)

    def at(offset: int, hh: int) -> float:
        d = (nl + timedelta(days=offset)).replace(hour=hh, minute=mi, second=0, microsecond=0, tzinfo=None)
        return local_to_epoch(d, tz)
    cands = [h] if (mer or h >= 13 or h == 0) else ([h % 12 + 12, h % 12] if (old_tod and old_tod[0] >= 12) else [h % 12, h % 12 + 12])
    for hh in cands:
        ts = at(day_off, hh)
        if ts > now + 30:
            return When(trigger=Trigger(at=ts))
    if explicit_day and day_off > 0:
        return When(trigger=Trigger(at=at(day_off, cands[0])))
    raise ValidationError("that time has already passed")


def _sameday_time(job: Job, tod: tuple, now: float) -> Trigger:
    """'move it to 10' for a one-shot: the same date as before (or today), the am/pm that makes sense."""
    from .engine import get_tz, local_to_epoch
    tzname = job.tz or _tzname()
    tz = get_tz(tzname)
    h, mi, mer = tod
    ref_ts = job.next_run if job.next_run is not None else (job.trigger.at or now)
    base = _local(max(ref_ts, now - 12 * 3600), tzname)
    old_h = _local(ref_ts, tzname).hour
    hours = [h] if (mer or h >= 13 or h == 0) else ([h % 12 + 12, h % 12] if old_h >= 12 else [h % 12, h % 12 + 12])
    if mer == "pm" or mer == "am":
        hours = [h]
    for add in (0, 1, 2):
        for hh in hours:
            d = (base + timedelta(days=add)).replace(hour=hh, minute=mi, second=0, microsecond=0, tzinfo=None)
            ts = local_to_epoch(d, tz)
            if ts > now + 30:
                return Trigger(at=ts)
    raise ValidationError("that time has already passed")


def _retime_rrule(rr: str, h: int, m: int) -> str:
    p = _rrule_parts(rr)
    p["BYHOUR"], p["BYMINUTE"] = str(h), str(m)
    p.pop("BYSECOND", None)
    return ";".join(f"{k}={v}" for k, v in p.items())


def parse_trigger(text: str, job: Job, now: float) -> Trigger:
    """Resolve a spoken 'when' for an existing job into a new Trigger. Raises ValidationError with a sayable message."""
    if job.trigger.event is not None and not re.search(r"\b(?:every|at|in|tomorrow|today)\b", text):
        raise ValidationError("that job runs when something happens, not at a time")
    w = own_when(text, job, now) if _safe_own(text) else None
    if w and w.time_only:
        if job.trigger.rrule:
            if _rrule_parts(job.trigger.rrule).get("FREQ") in ("HOURLY", "MINUTELY", "SECONDLY"):
                raise ValidationError("that job repeats on an interval; say how often instead")
            h, mi, mer = w.hm  # type: ignore[misc]
            if mer is None and h <= 12:
                old = _rrule_times(job.trigger.rrule)
                h = h % 12 + (12 if old and old[0] >= 12 else 0)
            t = copy.deepcopy(job.trigger)
            t.rrule = _retime_rrule(job.trigger.rrule, h % 24, mi)
            return t
        if job.trigger.interval_s:
            raise ValidationError("that job repeats on an interval; say how often instead")
        return _sameday_time(job, w.hm, now)  # type: ignore[arg-type]
    if w and w.trigger is not None:
        return w.trigger
    if w and w.delta_s:
        return Trigger(at=now + w.delta_s)
    # the real parser, when it is installed
    t = _via_parser(text, job, now)
    if t is not None:
        return t
    raise ValidationError(f"I didn't catch the time in '{text}'")


def _safe_own(text: str) -> bool:
    return True


def _via_parser(text: str, job: Job, now: float) -> Optional[Trigger]:
    fn = CTX.parse_when
    if fn is None:
        try:
            from . import parser as P  # Part 1
        except ImportError:
            return None

        def fn(txt: str, j: Job, n: float) -> Optional[Trigger]:  # noqa: E306
            res = P.parse(f"{txt} do it", now=n, tz=j.tz)
            return res.spec.trigger if res else None
    try:
        return fn(text, job, now)
    except ValidationError:
        raise
    except Exception:  # noqa: BLE001
        log.debug("parser could not read %r", text, exc_info=True)
        return None


# ============================================================================================ matching
_VERB_CANCEL = r"(?:cancel|delete|remove|drop|scrap|kill|get rid of|clear|discard)"
_VERB_PAUSE = r"(?:pause|suspend|hold|disable|freeze|mute)"
_VERB_RESUME = r"(?:resume|unpause|un-pause|re-?enable|enable|restart|continue|reactivate|turn back on)"


def _act(op: str, **kw: Any) -> dict:
    d = {"do": "schedule", "op": op}
    d.update({k: v for k, v in kw.items() if v not in (None, "", False)})
    return d


def _resolves(which: str, op: str) -> bool:
    e = _engine()
    if e is None:
        return False
    try:
        return bool(resolve(which, _jobs(OP_STATES[op]), _valid_ref(), _now(), _last_list_ids()).jobs)
    except Exception:  # noqa: BLE001
        return False


def _last_list_ids() -> Optional[list]:
    ll = CTX.last_list
    return ll[0] if ll and _now() - ll[1] <= REF_TTL_S else None


def _claimable(op: str, which: str, strong_only: bool = False) -> bool:
    """Is this phrase about jobs and not, say, the music or a file?"""
    if _engine() is None:
        return False
    if SCHEDULING_WORDS.search(which):
        return False
    ref = parse_ref(which, {j.id for j in _jobs()})
    if ref.pronoun:
        return bool(_valid_ref()) and not CTX.countdown_active()
    if ref.every and not ref.noun:
        return False
    if ref.strong:
        return True
    if strong_only:
        return ref.one  # "pause the music one" is ours; "pause the music" is the media command
    return _resolves(which, op)


def _pending_answer(t: str) -> Optional[dict]:
    p = CTX.pending
    if not p or _now() - p["ts"] > PENDING_TTL_S:
        CTX.pending = None
        return None
    yes = r"(?:yes|yeah|yep|yup|sure|ok|okay|confirm|do it|go ahead|go on|proceed|please do|haan|ha|kar do|theek hai)"
    no = r"(?:no|nope|nah|don'?t|do not|never ?mind|forget it|leave it|stop|abort|cancel(?: that| it)?|nahi|rehne do)"
    if p["kind"] in ("add", "add_confirm"):
        from . import create
        return _act("answer", text=t) if create.pending_claims(t, p) else None
    if p["kind"] == "confirm":
        if re.fullmatch(yes + r"(?: please)?", t) or re.fullmatch(no + r"(?: please)?", t):
            return _act("answer", text=t)
        return None
    # choose / choose_rem: number, ordinal, "all", no, or any words that narrow it down
    if re.fullmatch(no, t) or re.fullmatch(r"(?:all|both|everything|all of them|every one|all of these)", t):
        return _act("answer", text=t)
    if re.fullmatch(r"(?:(?:the|number|no|#)\s*)?(?:\d+|" + "|".join(list(ORDINALS) + list(NUM_WORDS)) + r")(?:\s+one)?", t):
        return _act("answer", text=t)
    if re.fullmatch(r"(?:the )?(?:first|last|next|earlier|later|soonest) (?:one)?", t):
        return _act("answer", text=t)
    if len(t.split()) <= 6 and not re.match(_VERB_CANCEL + "|" + _VERB_PAUSE + "|move|run|what|list|show", t):
        return _act("answer", text=t)
    return None


def match(text: str) -> Optional[dict]:
    """quick.match hook. Returns a {"do":"schedule",...} action for job-management phrases, else None."""
    try:
        return _match(text)
    except Exception:  # noqa: BLE001
        log.exception("scheduler.commands.match failed")
        return None


def _match(text: str) -> Optional[dict]:
    t = _norm(text)
    if not t:
        return None
    a = _pending_answer(t)
    if a:
        return a
    for fn in (_m_list, _m_undo, _m_what_did, _m_rename, _m_snooze, _m_shift, _m_move, _m_cancel, _m_pause,
               _m_resume, _m_run):
        r = fn(t)
        if r:
            return r
    for fn in list(_MATCHERS):
        try:
            r = fn(text)
        except Exception:  # noqa: BLE001
            log.exception("registered matcher failed")
            continue
        if r:
            return r
    return None


def _day_filter(s: str) -> str:
    m = re.search(r"\b(today|tonight|tomorrow|this week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", s)
    return {"tonight": "today"}.get(m.group(1), m.group(1)) if m else ""


def _m_list(t: str) -> Optional[dict]:
    if re.fullmatch(r"when(?:'s| is| will)? (?:my |the )?next (?:scheduled )?(?:job|reminder|one|thing)(?: (?:run|fire|go off|happen))?", t) \
            or re.fullmatch(r"what(?:'s| is)? (?:my |the )?next (?:scheduled )?(?:job|reminder)", t):
        return _act("next")
    if re.match(r"(?:what|which|do i have|have i got|is there|are there|how many)\b", t) or \
            re.match(r"(?:list|show|read|display|open|give|tell|see|check)\b", t):
        noun = re.search(r"\b(?:scheduled|schedule|jobs?|reminders?|coming up|lined up|queued|on deck|cron)\b", t)
        if not noun:
            return None
        if re.search(r"\b(?:what did|what happened|did)\b", t) or _pronoun_verbs(t):
            return None
        strong = re.search(r"\b(?:scheduled|schedule|jobs?|coming up|lined up|queued|cron)\b", t)
        kind = "reminder" if re.search(r"\breminders?\b", t) and not strong else ""
        if re.search(r"\b(?:calendar|events?|meetings?|email|mail|weather)\b", t) and not re.search(r"\b(?:jobs?|scheduled)\b", t):
            return None
        if kind and not any(j.kind == Kind.NOTIFY for j in _jobs(LIVE)):
            return None  # nothing of ours: leave "my reminders" to whatever else handles them
        if _engine() is None:
            return None
        return _act("list", day=_day_filter(t), kind=kind or ("reminder" if re.search(r"\breminders\b", t) else ""))
    return None


def _pronoun_verbs(t: str) -> bool:
    return bool(re.match(rf"(?:{_VERB_CANCEL}|{_VERB_PAUSE}|{_VERB_RESUME}|move|snooze|run)\b", t))


def _m_undo(t: str) -> Optional[dict]:
    u = CTX.undo
    live = bool(u and _now() - u["ts"] <= UNDO_TTL_S)
    if re.fullmatch(r"undo(?: that| it| the (?:cancel|cancell?ation|move|pause|change))?|bring (?:it|them|that|those) back|"
                    r"put (?:it|them|that|those) back|never ?mind(?: the)? (?:cancel|cancell?ation)|take that back|"
                    r"un-?cancel(?: it| that| them)?|restore (?:it|them|that|those)", t):
        return _act("undo") if live else None
    m = re.fullmatch(r"(?:restore|bring back|un-?cancel|undelete|revive)\s+(?P<w>.+)", t)
    if m and _engine() is not None and (JOB_NOUN.search(m.group("w")) or _resolves(m.group("w"), "undo")):
        return _act("undo", which=m.group("w"))
    return None


def _m_what_did(t: str) -> Optional[dict]:
    m = re.fullmatch(r"what (?:did|has|have|happened (?:with|to|on)|was the result of|about) (?P<w>.+?)(?: (?:do|say|run|result|happen))?", t) \
        or re.fullmatch(r"(?:did|has) (?P<w>.+?) (?:run|go off|fire|work)(?: yet)?", t) \
        or re.fullmatch(r"how did (?P<w>.+?) go", t)
    if not m:
        return None
    w = m.group("w").strip()
    if _claimable("what_did", w):
        return _act("what_did", which=w)
    return None


def _m_rename(t: str) -> Optional[dict]:
    m = re.fullmatch(r"(?:rename|call|label|name)\s+(?P<w>.+?)\s+(?:to|as|:)\s+(?P<n>.+)", t)
    if m and _claimable("rename", m.group("w"), strong_only=True) and not SCHEDULING_WORDS.search(m.group("n")):
        return _act("rename", which=m.group("w"), name=m.group("n").strip())
    return None


def _m_snooze(t: str) -> Optional[dict]:
    m = re.fullmatch(r"snooze\s*(?P<w>.*?)\s*(?:(?:for|by)\s+)?(?P<d>(?:\d+(?:\.\d+)?|an?|one|two|three|five|ten|fifteen|twenty|thirty|half an?|a couple of)\s*(?:and a half\s*)?(?:minutes?|mins?|hours?|hrs?|seconds?|days?)|half an hour|an hour and a half)?", t)
    if not m or (not m.group("w") and not m.group("d")):
        return None
    w = re.sub(r"\s+(?:for|by)$", "", m.group("w").strip())
    d = m.group("d") or ""
    if d and not parse_duration(d):
        return None
    if _claimable("snooze", w):
        return _act("snooze", which=w, by=d or "10 minutes")
    return None


def _m_shift(t: str) -> Optional[dict]:
    m = re.fullmatch(r"(?P<v>push|delay|postpone|bring forward|move up|pull in|advance)\s+(?P<w>.+?)\s+(?:back\s+)?(?:by|for)\s+(?P<d>.+)", t) \
        or re.fullmatch(r"(?P<v>push|delay|postpone|bring forward|move up|pull in)\s+(?P<w>.+?)\s+back\s+(?P<d>.+)", t) \
        or re.fullmatch(r"(?P<v>move)\s+(?P<w>.+?)\s+(?P<dir>back|forward|earlier|later)\s+(?:by\s+)?(?P<d>.+)", t) \
        or re.fullmatch(r"(?P<v>bring|pull)\s+(?P<w>.+?)\s+(?P<dir>forward)\s+(?:by\s+)?(?P<d>.+)", t) \
        or re.fullmatch(r"(?P<v>push|delay|postpone)\s+(?P<d>(?:an?|\d+|half)\s.+?)\s*", t)
    if not m:
        return None
    gd = m.groupdict()
    d = gd["d"]
    if not parse_duration(d):
        return None
    w = gd.get("w") or ""
    back = not (gd["v"] in ("bring forward", "move up", "pull in", "advance") or gd.get("dir") in ("forward", "earlier"))
    if gd["v"] in ("bring", "pull"):
        back = False
    if _claimable("shift", w):
        return _act("shift", which=w, by=d, forward=not back)
    return None


def _split_move(t: str) -> Optional[tuple[str, str]]:
    """'move X to Y' -> (X, Y): split at the first to/until/till/for whose tail reads as a time, else at 'at'."""
    m = re.match(r"(?:move|reschedule|shift|change|set|put|push|postpone|switch)\s+(.+)$", t)
    if not m:
        return None
    body = m.group(1)
    for sep in (r"\s(?:to|until|till|for)\s", r"\s(?:at)\s"):
        for sm in re.finditer(sep, body):
            w, when = body[: sm.start()].strip(), body[sm.end():].strip()
            if sep.endswith("(?:at)\\s") and re.search(r"\s(?:to|until|till|for)\s", w + " "):
                continue
            if w and looks_like_when(when) and not re.match(r"(?:every|each|daily|weekly|hourly)\b", w):
                return w, when
    return None


def _m_move(t: str) -> Optional[dict]:
    sp = _split_move(t)
    if sp and _claimable("move", sp[0]):
        return _act("move", which=sp[0], when=sp[1])
    m = re.fullmatch(r"(?:make|change|set|turn)\s+(?P<w>.+?)\s+(?:to\s+)?(?P<when>(?:every|each|daily|weekly|hourly)\b.*)", t)
    if m and looks_like_when(m.group("when")) and _claimable("move", m.group("w")):
        return _act("move", which=m.group("w").strip(), when=m.group("when").strip())
    return None


def _m_cancel(t: str) -> Optional[dict]:
    m = re.fullmatch(_VERB_CANCEL + r"\s+(?P<w>.+)", t)
    if not m:
        m2 = re.fullmatch(r"(?:stop|turn off)\s+(?P<w>(?:all |every )?(?:my )?(?:scheduled )?(?:jobs?|reminders?|schedule)(?: .*)?)", t)
        if not m2:
            return None
        m = m2
    w = m.group("w").strip()
    w = re.sub(r"^(?:for me\s+)?", "", w)
    if not w or _claimable("cancel", w):
        ref = parse_ref(w, {j.id for j in _jobs()})
        return _act("cancel", which=w, all=ref.every and ref.noun)
    return None


def _until(s: str) -> str:
    m = re.search(r"\b((?:for|until|till)\s+.+)$", s)
    return m.group(1) if m else ""


def _m_pause(t: str) -> Optional[dict]:
    m = re.fullmatch(_VERB_PAUSE + r"\s+(?P<w>.+)", t) or \
        re.fullmatch(r"(?:stop|turn off)\s+(?P<w>.*(?:\bjobs?\b|\bschedule\b|\bscheduled\b).*)", t) or \
        re.fullmatch(r"(?:turn)\s+(?P<w>.+?)\s+off", t)
    if not m:
        return None
    w = m.group("w").strip()
    until = _until(w)
    if until:
        w = w[: -len(until)].strip()
    if not w and until and _engine() is not None:
        w = "all jobs"
    if _claimable("pause", w, strong_only=True):
        ref = parse_ref(w, {j.id for j in _jobs()})
        return _act("pause", which=w, until=until, all=ref.every)
    return None


def _m_resume(t: str) -> Optional[dict]:
    m = re.fullmatch(_VERB_RESUME + r"\s+(?P<w>.+)", t) or re.fullmatch(r"(?:turn)\s+(?P<w>.+?)\s+back on", t) \
        or re.fullmatch(r"(?:un-?pause)\s+(?P<w>.+)", t)
    if not m:
        return None
    w = m.group("w").strip()
    if _claimable("resume", w, strong_only=True):
        ref = parse_ref(w, {j.id for j in _jobs()})
        return _act("resume", which=w, all=ref.every)
    return None


def _m_run(t: str) -> Optional[dict]:
    m = re.fullmatch(r"(?:run|execute|fire|trigger|start|do|go)\s+(?P<w>.*?)\s*(?:right now|now|immediately|right away|early|today)", t) \
        or re.fullmatch(r"(?:run|execute|fire|trigger)\s+(?P<w>.*(?:\bjobs?\b|\bone\b|\breminders?\b).*)", t)
    if not m:
        return None
    w = m.group("w").strip()
    if not w and not _valid_ref():
        return None
    if re.match(r"(?:the )?(?:code|tests?|script|build|command|macro|routine)\b", w):
        return None
    if _claimable("run_now", w or "it", strong_only=True):
        ref = parse_ref(w, {j.id for j in _jobs()})
        return _act("run_now", which=w, all=ref.every)
    return None


# ============================================================================================ running
def _say(emit: Callable, text: str, card: Optional[dict] = None) -> str:
    if card:
        emit("card", card)
    if text:
        emit("say", text)
    return text


def _scope(op: str, states: Optional[tuple] = None) -> list[Job]:
    return _jobs(states or OP_STATES.get(op, LIVE))


def _card_jobs(jobs: list[Job], now: float) -> list[dict]:
    return [{"n": i + 1, "id": j.id, "name": j.name, "when": job_when(j, now), "state": j.state.value,
             "kind": j.kind.value, "risk": list(j.risk), "needs_confirm": j.needs_confirm,
             "next_run": j.next_run} for i, j in enumerate(jobs)]


def _card(kind: str, title: str, jobs: list[Job], now: float, **kw: Any) -> dict:
    """Card payload. `text` is a plain-text rendering so a generic info card can show it when no job_* card exists."""
    rows = _card_jobs(jobs, now)
    c = {"type": kind, "title": title, "jobs": rows, "icon": "schedule",
         "text": "\n".join(f"{r['n']}. {r['name']} · {r['when']}" for r in rows)}
    c.update(kw)
    return c


def _list(action: dict, emit: Callable) -> str:
    now = _now()
    tz = _tzname()
    jobs = sorted(_scope("list"), key=lambda j: (j.next_run is None, j.next_run or 0, j.created_at))
    day, kind = action.get("day", ""), action.get("kind", "")
    if kind:
        jobs = [j for j in jobs if j.kind == Kind.NOTIFY]
    if day == "this week":
        jobs = [j for j in jobs if j.next_run is None or j.next_run - now < 7 * 86400]
    elif day:
        jobs = [j for j in jobs if _day_match(j, day, now)]
    label = (f" for {day}" if day and day != "this week" else " this week" if day else "")
    noun = "reminder" if kind else "job"
    if not jobs:
        return _say(emit, f"Nothing scheduled{label}." if not kind else f"No reminders{label}.",
                    {"type": "job_list", "title": f"No {noun}s{label}", "jobs": [], "icon": "schedule", "text": ""})
    CTX.last_list = ([j.id for j in jobs], now)
    if len(jobs) == 1:
        note_ref(jobs[0].id)
    shown = jobs[:SPOKEN_MAX]
    parts = [f"{i + 1}: {job_line(j, now)}" for i, j in enumerate(shown)]
    more = len(jobs) - len(shown)
    head = f"You have {_plural(len(jobs), noun)}{label}. "
    spoken = head + ". ".join(parts) + (f". And {more} more on the card." if more else ".")
    return _say(emit, spoken, _card("job_list", f"{_plural(len(jobs), noun).capitalize()}{label}", jobs, now))


def _next(action: dict, emit: Callable) -> str:
    now = _now()
    jobs = [j for j in _scope("next") if j.next_run is not None and j.state in (State.ACTIVE, State.HELD)]
    if not jobs:
        return _say(emit, "Nothing is scheduled to run.")
    j = min(jobs, key=lambda x: x.next_run)  # type: ignore[arg-type,return-value]
    note_ref(j.id)
    return _say(emit, f"Next up: {job_line(j, now)}.",
                _card("job_list", "Next job", [j], now))


def _need_jobs(action: dict, op: str, emit: Callable, states: Optional[tuple] = None) -> Optional[list[Job]]:
    """Resolve action['which'] to jobs, asking back when it is unclear. None = a question or an answer was emitted."""
    jobs = _scope(op, states)
    which = action.get("which", "")
    if action.get("all") and not which:
        which = "all jobs"
    res = resolve(which, jobs, _valid_ref(), _now(), _last_list_ids())
    if res.reason == "which" or (not res.jobs and not which.strip()):
        _say(emit, "Which job? Say its time, its name, or ask me to list them." if jobs else "There is no such job.")
        return None
    if res.reason == "none" or not res.jobs:
        _say(emit, _none_text(which, op, bool(jobs)))
        return None
    if res.ambiguous:
        _ask_which(op, res.jobs, action, emit)
        return None
    return res.jobs


def _none_text(which: str, op: str, any_jobs: bool) -> str:
    if not any_jobs and op == "cancel" and which.strip():
        return f"I couldn't find a reminder or job like '{which.strip()}'."
    if not any_jobs:
        return {"resume": "No jobs are paused.", "pause": "Nothing to pause.", "undo": "Nothing was cancelled recently."}.get(op, "No jobs match.")
    return f"I couldn't find a job like '{which.strip()}'. Say 'list my jobs' to see them."


def _ask_which(op: str, jobs: list[Job], action: dict, emit: Callable) -> None:
    now = _now()
    jobs = jobs[:9]
    CTX.pending = {"kind": "choose", "op": op, "ids": [j.id for j in jobs], "action": action, "ts": now}
    CTX.last_list = ([j.id for j in jobs], now)
    spoken = "Which one? " + ". ".join(f"{i + 1}: {job_line(j, now)}" for i, j in enumerate(jobs[:4])) + \
             (f". Or {len(jobs) - 4} more." if len(jobs) > 4 else ".")
    _say(emit, spoken, _card("job_pick", f"Which job to {op.replace('_', ' ')}?", jobs, now, op=op))


def _confirm_text(op: str, jobs: list[Job], action: dict) -> str:
    n = len(jobs)
    what = {"cancel": f"Cancel {_plural(n, 'job')}", "pause": f"Pause {_plural(n, 'job')}",
            "run_now": f"Run {_plural(n, 'job')} now", "move": f"Move {_plural(n, 'job')}",
            "shift": f"Move {_plural(n, 'job')}", "snooze": f"Snooze {_plural(n, 'job')}"}.get(op, op)
    return f"{what}: {_names(jobs)}?"


def _confirm(op: str, jobs: list[Job], action: dict, emit: Callable, attended: bool) -> str:
    text = _confirm_text(op, jobs, action)
    if not attended:
        return _say(emit, f"Held: {text.rstrip('?')} needs your OK and nobody is here to answer. Nothing changed.")
    now = _now()
    CTX.pending = {"kind": "confirm", "op": op, "ids": [j.id for j in jobs], "action": action, "ts": now}
    return _say(emit, text + " Say yes or no.",
                _card("job_confirm", text, jobs, now, op=op,
                      buttons=[{"label": "Yes", "do": "job_yes"}, {"label": "No", "do": "job_no"}]))


def _execute(op: str, jobs: list[Job], action: dict, emit: Callable) -> str:
    """Do the thing to already-chosen jobs. Reports per-job failures instead of stopping."""
    e = _engine()
    now = _now()
    ok: list[Job] = []
    bad: list[str] = []
    undo_ids: list = []
    for j in jobs:
        cur = e.store.get(j.id)
        if cur is None:
            bad.append(f"{j.name} is gone")
            continue
        try:
            before = copy.deepcopy(cur)
            if op == "cancel":
                e.cancel(cur.id)
                undo_ids.append(cur.id)
            elif op == "pause":
                e.pause(cur.id, until=_pause_until(action.get("until", ""), now, cur))
            elif op == "resume":
                e.resume(cur.id)
                undo_ids.append(cur.id)
            elif op == "run_now":
                e.fire_now(cur.id)
            elif op in ("move", "shift", "snooze"):
                trig = _new_trigger(op, action, cur, now)
                e.reschedule(cur.id, trig)
                undo_ids.append((cur.id, before.trigger, before.tz, before.state.value))
            else:
                raise ValidationError(f"I can't {op} jobs")
            ok.append(e.store.get(cur.id) or cur)
        except (ValidationError, KeyError) as ex:
            bad.append(f"{cur.name}: {ex.args[0] if ex.args else ex}")
        except Exception as ex:  # noqa: BLE001
            log.exception("job %s failed", op)
            bad.append(f"{cur.name}: {ex}")
    if ok:
        note_ref(ok[-1].id)
        if undo_ids:
            CTX.undo = {"op": op, "items": undo_ids, "ts": now}
    return _report(op, ok, bad, action, emit, now)


def _pause_until(text: str, now: float, job: Job) -> Optional[float]:
    s = (text or "").strip()
    if not s:
        return None
    tz = job.tz or _tzname()
    if re.search(r"\b(?:today|the day|rest of the day|tonight)\b", s):
        d = _local(now, tz)
        from .engine import get_tz, local_to_epoch
        return local_to_epoch((d + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None), get_tz(tz))
    m = re.match(r"(?:for)\s+(.+)", s)
    if m:
        dur = parse_duration(m.group(1))
        if dur:
            return now + dur
    m = re.match(r"(?:until|till)\s+(.+)", s)
    if m:
        w = own_when(m.group(1), job, now)
        if w.trigger is not None and w.trigger.at is not None:
            return w.trigger.at
        if w.hm:
            return _sameday_time(job, w.hm, now).at
    raise ValidationError(f"I didn't catch how long to pause ('{s}')")


def _new_trigger(op: str, action: dict, job: Job, now: float) -> Trigger:
    if job.trigger.event is not None:
        raise ValidationError("it runs on an event, not at a time")
    if op == "move":
        return parse_trigger(action.get("when", ""), job, now)
    dur = parse_duration(action.get("by", "") or "10 minutes")
    if not dur:
        raise ValidationError("I didn't catch how long")
    if op == "shift":
        dur = -dur if action.get("forward") else dur
    base = job.next_run
    if op == "snooze" and (job.state in (State.DONE, State.MISSED, State.HELD, State.FAILED) or base is None or base < now):
        base = now
    if base is None:
        base = now
    if job.trigger.recurring:
        tm = _rrule_times(job.trigger.rrule or "")
        if not tm:
            raise ValidationError("it repeats; tell me the new time instead")
        total = tm[0] * 60 + tm[1] + dur // 60
        if not 0 <= total < 1440:
            raise ValidationError("that would push it past midnight; tell me the new time instead")
        t = copy.deepcopy(job.trigger)
        t.rrule = _retime_rrule(job.trigger.rrule or "", total // 60, total % 60)
        return t
    new = base + dur
    if new <= now and op != "snooze":
        raise ValidationError("that time has already passed")
    return Trigger(at=max(new, now + 5))


def _report(op: str, ok: list[Job], bad: list[str], action: dict, emit: Callable, now: float) -> str:
    n = len(ok)
    parts: list[str] = []
    if ok:
        one = ok[0]
        if op == "cancel":
            parts.append(f"Cancelled {one.name}." if n == 1 else f"Cancelled {n} jobs.")
            parts.append("Say undo to bring it back." if n == 1 else "Say undo to bring them back.")
        elif op == "pause":
            until = action.get("until")
            tail = f" {until}" if until else ""
            parts.append(f"Paused {one.name}{tail}." if n == 1 else f"Paused {n} jobs{tail}.")
        elif op == "resume":
            parts.append(f"Resumed {one.name}, {job_when(one, now)}." if n == 1 else f"Resumed {n} jobs.")
        elif op == "run_now":
            parts.append(f"Running {one.name} now." if n == 1 else f"Running {n} jobs now.")
            if any(j.needs_confirm for j in ok):
                parts.append("Some need your OK first, so a countdown will show.")
        else:
            parts.append(f"Moved {one.name} to {job_when(one, now)}." if n == 1 else f"Moved {n} jobs.")
            if n == 1:
                parts.append("Say undo to put it back.")
    parts.extend(bad)
    text = " ".join(parts) or "Nothing changed."
    card = None
    if ok:
        card = _card("job_changed", text.split(".")[0], ok, now, op=op)
    return _say(emit, text, card)


def _what_did(action: dict, emit: Callable) -> str:
    jobs = _need_jobs(action, "what_did", emit)
    if jobs is None:
        return ""
    j = jobs[0]
    note_ref(j.id)
    runs = [h for h in j.history if h.outcome in ("ok", "failed", "held", "missed", "ran", "late", "cancelled", "interrupted")]
    now = _now()
    if not runs:
        return _say(emit, f"{j.name} hasn't run yet. It's {job_when(j, now)}.")
    h = runs[-1]
    when = when_text(h.ts, now, j.tz or _tzname()).replace("in a moment", "just now")
    if h.ts < now and when.startswith("in "):
        when = "earlier"
    words = {"ok": "ran fine", "ran": "ran", "late": "ran late", "failed": "failed", "held": "was held for your OK",
             "missed": "was missed", "cancelled": "was cancelled", "interrupted": "was interrupted"}[h.outcome]
    detail = (h.result_text or h.detail or "").strip()
    text = f"{j.name} {words} {when}." + (f" {detail[:160]}" if detail else "")
    return _say(emit, text, {"type": "job_result", "id": j.id, "name": j.name, "ok": h.outcome in ("ok", "ran", "late"),
                             "text": detail})


def _rename(action: dict, emit: Callable) -> str:
    jobs = _need_jobs(action, "rename", emit)
    if jobs is None:
        return ""
    if len(jobs) > 1:
        return _say(emit, "I can rename one job at a time.")
    name = action.get("name", "").strip()
    if not name:
        return _say(emit, "Rename it to what?")
    old = jobs[0].name
    _engine().store.update(jobs[0].id, name=name[:80])
    note_ref(jobs[0].id)
    return _say(emit, f"Renamed {old} to {name[:80]}.")


def _undo(action: dict, emit: Callable) -> str:
    e = _engine()
    now = _now()
    u = CTX.undo
    if action.get("which"):
        res = resolve(action["which"], _scope("undo"), _valid_ref(), now, _last_list_ids())
        if res.ambiguous:
            _ask_which("undo", res.jobs, action, emit)
            return ""
        if not res.jobs:
            return _say(emit, "I couldn't find a cancelled job like that.")
        items: list = [j.id for j in res.jobs]
        op = "cancel"
    elif u and now - u["ts"] <= UNDO_TTL_S:
        items, op = u["items"], u["op"]
    else:
        return _say(emit, "There's nothing to undo.")
    done: list[Job] = []
    for it in items:
        try:
            if op == "cancel":
                done.append(e.restore(it))
            elif op == "resume":
                done.append(e.pause(it))
            elif op == "pause":
                done.append(e.resume(it))
            elif op in ("move", "shift", "snooze"):
                jid, trig, tz, _st = it
                spec = type("Spec", (), {"trigger": trig, "tz": tz})()
                done.append(e.reschedule(jid, spec))
        except (ValidationError, KeyError) as ex:
            return _say(emit, f"I couldn't undo that: {ex.args[0] if ex.args else ex}")
    if not action.get("which"):
        CTX.undo = None
    if not done:
        return _say(emit, "There's nothing to undo.")
    note_ref(done[-1].id)
    what = {"cancel": "Restored", "resume": "Paused again", "pause": "Resumed", "move": "Put back",
            "shift": "Put back", "snooze": "Put back"}[op]
    n = len(done)
    return _say(emit, f"{what} {done[0].name}." if n == 1 else f"{what} {n} jobs.",
                _card("job_changed", f"{what} {_plural(n, 'job')}", done, _now(), op="undo"))


def _answer(action: dict, emit: Callable) -> str:
    p = CTX.pending
    t = _norm(action.get("text", ""))
    if not p or _now() - p["ts"] > PENDING_TTL_S:
        CTX.pending = None
        return _say(emit, "Nothing to confirm.")
    yes = bool(re.fullmatch(r"(?:yes|yeah|yep|yup|sure|ok|okay|confirm|do it|go ahead|go on|proceed|please do|haan|ha|kar do|theek hai)(?: please)?", t))
    no = bool(re.fullmatch(r"(?:no|nope|nah|don'?t|do not|never ?mind|forget it|leave it|stop|abort|cancel(?: that| it)?|nahi|rehne do)(?: please)?", t))
    e = _engine()
    if p["kind"] in ("add", "add_confirm"):
        from . import create
        return create.answer(p, action.get("text", ""), emit)
    if p["kind"] == "confirm":
        CTX.pending = None
        if no or not yes:
            return _say(emit, "Okay, I left them alone.", {"type": "cancelled", "id": "job_confirm"})
        jobs = [j for j in (e.store.get(i) for i in p["ids"]) if j is not None]
        if not jobs:
            return _say(emit, "Those jobs are gone.")
        return _execute(p["op"], jobs, p["action"], emit)
    if p["kind"] == "choose_rem":
        return _answer_mixed(p, t, no, action, emit)
    # choose
    cands = [j for j in (e.store.get(i) for i in p["ids"]) if j is not None]
    if no:
        CTX.pending = None
        return _say(emit, "Okay, never mind.", {"type": "cancelled", "id": "job_pick"})
    if not cands:
        CTX.pending = None
        return _say(emit, "Those jobs are gone.")
    if re.fullmatch(r"(?:all|both|everything|all of them|every one|all of these)", t):
        picked = cands
    else:
        tt = t
        if re.fullmatch(r"(?:the )?(?:first|last|next|earlier|later|soonest)(?: one)?", tt):
            picked = [cands[-1]] if tt.find("last") >= 0 or "later" in tt else [cands[0]]
        else:
            res = resolve(tt, cands, None, _now(), p["ids"])
            if not res.jobs:
                return _say(emit, "I didn't get that. Say a number, a name, or all.")
            if res.ambiguous:
                p["ids"] = [j.id for j in res.jobs]
                p["ts"] = _now()
                return _say(emit, "Still more than one. " + ". ".join(f"{i + 1}: {job_line(j, _now())}"
                                                                      for i, j in enumerate(res.jobs[:4])) + ".")
            picked = res.jobs
    CTX.pending = None
    return _dispatch_jobs(p["op"], picked, p["action"], emit, attended=True)


def _dispatch_jobs(op: str, jobs: list[Job], action: dict, emit: Callable, attended: bool) -> str:
    if op in BULK_CONFIRM and len(jobs) > 1:
        return _confirm(op, jobs, action, emit, attended)
    if op == "cancel" and len(jobs) == 1 and jobs[0].state == State.RUNNING:
        pass  # cancelling a running job is allowed; engine tells the runner
    return _execute(op, jobs, action, emit)


def _legacy_reminders(which: str) -> list[dict]:
    """Reminders from the older reminder store ("remind me in 10 minutes to ...") that a phrase points at."""
    try:
        import quick
        return quick.REMINDERS.find(which)
    except Exception:  # noqa: BLE001
        return []


def _rem_line(r: dict) -> str:
    try:
        import quick
        return quick.REMINDERS.summary(r)
    except Exception:  # noqa: BLE001
        return r.get("text", "reminder")


def _cancel_reminders(rems: list[dict], emit: Callable) -> list[dict]:
    import quick
    gone = []
    for r in rems:
        if quick.REMINDERS.cancel_id(r["id"]):
            gone.append(r)
            emit("card", {"type": "cancelled", "id": r["id"]})
    return gone


_REM_FILLER = {"all", "every", "of", "the", "my", "that", "this", "a", "an", "reminder", "reminders", "alarm", "alarms", "about", "for",
               "called", "named", "to", "please", "me", "at", "on", "first", "next", "soonest", "last", "latest"}


def _reminders_named(which: str) -> tuple:
    """Words that include "reminder": "the water reminder", "reminders about water", "all water reminders", "that reminder",
    "the first reminder". Returns (reminders, user_said_all)."""
    try:
        import quick
        quick.REMINDERS.load()
        low = which.lower()
        words = [w for w in re.findall(r"[a-z0-9:]+", low) if w not in _REM_FILLER]
        rems = quick.REMINDERS.find(" ".join(words)) if words else quick.REMINDERS.active()
    except Exception:  # noqa: BLE001
        return [], False
    if len(words) == 1:  # "the second reminder", "reminder 2": the position in "what are my reminders"
        n = ORDINALS.get(words[0]) or NUM_WORDS.get(words[0]) or (int(re.sub(r"\D", "", words[0])) if re.fullmatch(r"\d{1,2}(?:st|nd|rd|th)?", words[0]) else None)
        if n:
            act = quick.REMINDERS.active()
            return ([act[n - 1]] if 1 <= n <= len(act) else []), False
    pos = re.search(r"\b(first|next|soonest|last|latest)\b", low)
    if pos and rems:
        rems = [rems[-1]] if pos.group(1) in ("last", "latest") else [rems[0]]
    return rems, bool(re.search(r"\b(?:all|every)\b", low))


def _cancel_with_reminders(action: dict, emit: Callable) -> Optional[str]:
    """"cancel the water reminder": the words may name a reminder in the reminder store as well as a scheduler job.
    Returns None to let the normal job path handle it (no reminder involved)."""
    which = (action.get("which") or "").strip()
    if not which:
        return None
    named = bool(re.search(r"\b(?:reminders?|alarms?)\b", which.lower()))
    if action.get("all") and not named:
        return None
    if named:
        rems, many = _reminders_named(which)
        if not rems:
            return None
        if (many or action.get("all")) and len(rems) > 1:  # "cancel all water reminders": the user said all
            gone = _cancel_reminders(rems, emit)
            return _say(emit, f"Cancelled {len(gone)} reminders: " + ", ".join(_rem_line(r) for r in gone) + ".")
    else:
        ref = parse_ref(which, {j.id for j in _jobs()})
        if ref.ids or ref.pronoun or ref.number is not None or ref.every:
            return None
        rems = _legacy_reminders(which)
    if not rems:
        return None
    jobs = []
    try:
        jobs = list(resolve(which, _scope("cancel"), _valid_ref(), _now(), _last_list_ids()).jobs)
    except Exception:  # noqa: BLE001
        pass
    if not jobs and len(rems) == 1:
        gone = _cancel_reminders(rems, emit)
        return _say(emit, f"Cancelled the reminder: {_rem_line(gone[0])}." if gone else "That reminder is already gone.")
    entries = [{"k": "job", "id": j.id, "line": job_line(j, _now())} for j in jobs] + \
              [{"k": "rem", "id": r["id"], "line": _rem_line(r)} for r in rems]
    entries = entries[:9]
    now = _now()
    CTX.pending = {"kind": "choose_rem", "op": "cancel", "ids": [x["id"] for x in entries], "entries": entries,
                   "action": action, "ts": now}
    spoken = "Which one? " + ". ".join(f"{i + 1}: {x['line']}" for i, x in enumerate(entries[:4])) + \
             (f". Or {len(entries) - 4} more." if len(entries) > 4 else ".")
    card = {"type": "job_pick", "title": "Which one to cancel?", "icon": "schedule",
            "jobs": [{"n": i + 1, "id": x["id"], "name": x["line"], "when": ""} for i, x in enumerate(entries)],
            "text": "\n".join(f"{i + 1}. {x['line']}" for i, x in enumerate(entries)), "op": "cancel"}
    return _say(emit, spoken, card)


def _answer_mixed(p: dict, t: str, no: bool, action: dict, emit: Callable) -> str:
    entries = p["entries"]
    if no:
        CTX.pending = None
        return _say(emit, "Okay, never mind.", {"type": "cancelled", "id": "job_pick"})
    picked = None
    if re.fullmatch(r"(?:all|both|everything|all of them|every one|all of these)", t):
        picked = entries
    elif re.fullmatch(r"(?:the )?(?:first|last|next|earlier|later|soonest)(?: one)?", t):
        picked = [entries[-1]] if ("last" in t or "later" in t) else [entries[0]]
    else:
        m = re.fullmatch(r"(?:(?:the|number|no|#)\s*)?(\d+|" + "|".join(list(ORDINALS) + list(NUM_WORDS)) + r")(?:\s+one)?", t)
        if m:
            n = int(m.group(1)) if m.group(1).isdigit() else ORDINALS.get(m.group(1)) or NUM_WORDS.get(m.group(1))
            if n and 1 <= n <= len(entries):
                picked = [entries[n - 1]]
        else:
            words = [w for w in re.findall(r"[a-z0-9]+", t) if w not in STOP]
            hit = [x for x in entries if words and all(w in x["line"].lower() for w in words)]
            if hit:
                if len(hit) > 1:
                    p["entries"] = hit
                    p["ids"] = [x["id"] for x in hit]
                    p["ts"] = _now()
                    return _say(emit, "Still more than one. " + ". ".join(f"{i + 1}: {x['line']}" for i, x in enumerate(hit[:4])) + ".")
                picked = hit
    if not picked:
        return _say(emit, "I didn't get that. Say a number, a name, or all.")
    CTX.pending = None
    names = []
    rems = [x for x in picked if x["k"] == "rem"]
    if rems:
        import quick
        for r in _cancel_reminders([r for r in quick.REMINDERS.active() if r["id"] in {x["id"] for x in rems}], emit):
            names.append(_rem_line(r))
    e = _engine()
    jobs = [j for j in (e.store.get(x["id"]) for x in picked if x["k"] == "job") if j is not None]
    if jobs:
        _execute("cancel", jobs, action, lambda kind, data: emit(kind, data) if kind == "card" else None)
        names += [j.name for j in jobs]
    if not names:
        return _say(emit, "Those are gone.")
    return _say(emit, "Cancelled " + ", ".join(names) + ".")


def run_action(action: dict, emit: Callable, attended: bool = True) -> str:
    """quick.run hook. emit("say", text) / emit("card", dict). Returns the spoken text.
    attended=False (a scheduled job issuing the command) means nobody can answer: anything that needs a yes holds."""
    op = action.get("op", "")
    with CTX.lock:
        try:
            if op in _OPS:
                return _OPS[op](action, emit)
            e = _engine()
            if e is None:
                return _say(emit, "The scheduler isn't running.")
            if op == "list":
                return _list(action, emit)
            if op == "next":
                return _next(action, emit)
            if op == "answer":
                return _answer(action, emit)
            if op == "undo":
                return _undo(action, emit)
            if op == "what_did":
                return _what_did(action, emit)
            if op == "rename":
                return _rename(action, emit)
            if op in ("cancel", "delete"):
                op = "cancel"
                done = _cancel_with_reminders(action, emit)
                if done is not None:
                    return done
            if op in ("cancel", "pause", "resume", "run_now", "move", "shift", "snooze"):
                jobs = _need_jobs(action, op, emit)
                if jobs is None:
                    return ""
                return _dispatch_jobs(op, jobs, action, emit, attended)
            return _say(emit, f"I don't know how to {op} a job.")
        except ValidationError as ex:
            return _say(emit, str(ex.args[0]) if ex.args else "That didn't work.")
        except Exception:  # noqa: BLE001
            log.exception("scheduler command %s failed", op)
            return _say(emit, "Something went wrong with that job command.")


def card_action(what: str, arg: Any, emit: Callable) -> bool:
    """Buttons on the job cards. Returns True when handled (quick.card_action delegates job_* here)."""
    if what == "job_yes":
        run_action(_act("answer", text="yes"), emit)
    elif what == "job_no":
        run_action(_act("answer", text="no"), emit)
    elif what == "job_pick":
        p = CTX.pending
        if p and p["kind"] in ("choose", "choose_rem"):
            idx = arg if isinstance(arg, int) else None
            if idx is None and isinstance(arg, str):
                idx = (p["ids"].index(arg) + 1) if arg in p["ids"] else (int(arg) if arg.isdigit() else None)
            run_action(_act("answer", text=str(idx or "")), emit)
    elif what == "job_undo":
        run_action(_act("undo"), emit)
    else:
        return False
    return True
