"""Reminders and alarms for Nimbus: natural-language parsing, a store that survives restarts, and a small engine.

What it understands (all typed or spoken, no cloud):

  remind me to call mum at 6pm                 one time, today (or tomorrow if 6pm has passed)
  remind me in 20 minutes to check the oven
  remind me tomorrow at 9 to send the invoice
  remind me on friday at 3pm to book the flights
  remind me every weekday at 9 to check email   repeating (daily, weekdays, weekends, named days, every N hours)
  remind me when I open Spotify to ...          context trigger: fires when that app comes to the front
  remind me every time I open Photoshop to ...  same, but keeps coming back
  set an alarm for 7am / alarm every weekday at 7
  snooze / snooze 15 minutes / remind me again in 5
  list my reminders / cancel the reminder about the oven / cancel all reminders

The parser and the store know nothing about the desktop: the daemon hands in `notify`, `sound`, `emit` and
`foreground_app` hooks. `foreground_app()` (bottom of this file) is the one OS-specific piece: Hyprland/Sway/X11 through
desktop.py, Windows through winsys.py, macOS through osascript. Where it cannot tell, app triggers simply stay quiet and
the reply says so when you set one up.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")

if WIN:
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

DEFAULT_SNOOZE = 600  # seconds
MISSED_GRACE = 24 * 3600  # a one-time reminder that came due while Nimbus was off still fires, up to a day late
KEEP_DONE = 7 * 24 * 3600
APP_COOLDOWN = 30  # an app trigger never fires twice within this many seconds

# ================================================================ parsing

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAY_ABBR = {d[:3]: i for i, d in enumerate(DAYS)}
DAY_ABBR.update({"tues": 1, "weds": 2, "thur": 3, "thurs": 3})
DAY_IDX = {**{d: i for i, d in enumerate(DAYS)}, **DAY_ABBR}
DAY_RX = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tues?|wed|weds|thu|thur|thurs|fri|sat|sun)"
TIME_RX = r"(?:\d{1,2}(?:[:.]\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?|noon|midday|midnight)"
UNIT_S = {"s": 1, "sec": 1, "second": 1, "m": 60, "min": 60, "minute": 60, "h": 3600, "hr": 3600, "hour": 3600,
          "d": 86400, "day": 86400}
WORD_N = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "forty-five": 45,
          "half an": 0.5, "half a": 0.5, "a couple of": 2, "couple of": 2, "a few": 3}
_N = r"(?:\d+(?:[.,]\d+)?|half an|half a|a couple of|couple of|a few|forty[- ]five|fifteen|twenty|thirty|an?|one|two|three|four|five|six|seven|eight|nine|ten)"
_U = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|[smh])"
DUR_RX = rf"(?:{_N}\s*{_U}(?:\s*(?:and\s+)?{_N}\s*{_U})*)"


def parse_duration(text: str) -> float | None:
    total, found = 0.0, False
    for n, u in re.findall(rf"({_N})\s*({_U})\b", text.lower()):
        n = n.replace(",", ".")
        try:
            v = float(WORD_N[n]) if n in WORD_N else float(n)
        except ValueError:
            continue
        key = u.rstrip("s") if u not in ("s", "hrs", "mins", "secs") else u
        key = {"hrs": "hr", "mins": "min", "secs": "sec"}.get(key, key)
        if key in UNIT_S:
            total += v * UNIT_S[key]
            found = True
    return total if found and total > 0 else None


def parse_clock(text: str, now: dt.datetime | None = None, *, bare_ok_pm: bool = True) -> tuple[int, int] | None:
    """'6pm' '6:30 pm' '18:30' 'noon' -> (hour, minute). A bare hour like '6' is returned as given (see resolve_time)."""
    t = text.lower().strip()
    if t in ("noon", "midday"):
        return 12, 0
    if t == "midnight":
        return 0, 0
    m = re.match(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?$", t)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    ap = (m.group(3) or "").replace(".", "")
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return h, mi


def _has_ampm(text: str) -> bool:
    return bool(re.search(r"[ap]\.?m\.?\s*$", text.strip().lower())) or text.strip().lower() in ("noon", "midday", "midnight")


def next_clock(text: str, now: dt.datetime) -> dt.datetime | None:
    """The next moment the wall clock shows `text` ('at 6' means the coming 6, am or pm)."""
    hm = parse_clock(text, now)
    if not hm:
        return None
    h, mi = hm
    cands = [now.replace(hour=h, minute=mi, second=0, microsecond=0)]
    if not _has_ampm(text) and h < 12:
        cands.append(cands[0].replace(hour=h + 12))
    cands = [c if c > now else c + dt.timedelta(days=1) for c in cands]
    return min(cands)


def _on_day(day: dt.date, text: str | None, default: tuple[int, int]) -> dt.datetime | None:
    hm = parse_clock(text, None) if text else default
    if not hm:
        return None
    return dt.datetime(day.year, day.month, day.day, hm[0], hm[1])


def next_weekday(now: dt.datetime, idx: int, *, force_next: bool = False) -> dt.date:
    ahead = (idx - now.weekday()) % 7
    if ahead == 0 and force_next:
        ahead = 7
    return (now + dt.timedelta(days=ahead)).date()


def _recur_days(word: str) -> list[int] | None:
    w = word.lower().strip()
    if w in ("day", "daily", "morning", "evening", "night", "nightly", "everyday"):
        return list(range(7))
    if w in ("weekday", "weekdays", "workday", "workdays"):
        return list(range(5))
    if w in ("weekend", "weekends"):
        return [5, 6]
    parts = [p for p in re.split(r"\s*(?:,|and|&|/)\s*", w) if p]
    idx = [DAY_IDX.get(p.rstrip("s") if p.rstrip("s") in DAY_IDX else p) for p in parts]
    return sorted(set(idx)) if idx and all(i is not None for i in idx) else None


def next_recurrence(rep: dict, after: dt.datetime) -> dt.datetime:
    """The next time a repeating reminder is due strictly after `after`."""
    if rep["kind"] == "interval":
        return after + dt.timedelta(seconds=rep["secs"])
    for add in range(0, 9):
        day = (after + dt.timedelta(days=add)).date()
        cand = dt.datetime(day.year, day.month, day.day, rep["h"], rep["m"])
        if day.weekday() in rep["days"] and cand > after:
            return cand
    return after + dt.timedelta(days=1)  # unreachable with a valid day list


def describe_rep(rep: dict) -> str:
    if rep["kind"] == "interval":
        return "every " + human(rep["secs"])
    days = rep["days"]
    clock = f"{rep['h']:02d}:{rep['m']:02d}"
    if len(days) == 7:
        d = "every day"
    elif days == list(range(5)):
        d = "every weekday"
    elif days == [5, 6]:
        d = "every weekend"
    else:
        d = "every " + ", ".join(DAYS[i].capitalize() for i in days)
    return f"{d} at {clock}"


def human(secs: float) -> str:
    secs = int(round(secs))
    d, r = divmod(secs, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    parts = [f"{d} d" if d else "", f"{h} h" if h else "", f"{m} min" if m else "", f"{s} s" if s and not (d or h) else ""]
    return " ".join(p for p in parts if p) or "0 s"


def _clean_label(label: str) -> str:
    label = re.sub(r"\s+", " ", label).strip(" ,.;:-")
    label = re.sub(r"^(?:to|that|about|of)\s+", "", label, flags=re.I)
    label = re.sub(r"\s+(?:to|that|about)$", "", label, flags=re.I)
    label = label.strip(" ,.;:-")
    return label[:1].upper() + label[1:]


APP_VERBS = r"(?:open|opens|launch|launches|start|starts|use|switch to|switch over to|go to|focus(?: on)?|get into|am in|are in)"
APP_CLAUSE = re.compile(rf"(?P<lead>every time|each time|whenever|any time|anytime|when|next time|once)\s+i\s+{APP_VERBS}\s+(?:the\s+)?"
                        rf"(?P<app>[\w.+#-]+(?:\s+[\w.+#-]+){{0,3}}?)(?P<tail>(?=\s+(?:to|that|about)\b)|\s*[,.;]?\s*$)", re.I)
RECUR_CLAUSE = re.compile(
    rf"\b(?:every|each)\s+(?P<what>(?:weekdays?|weekends?|workdays?|day|morning|evening|night|{DAY_RX}(?:\s*(?:,|and|&)\s*{DAY_RX})*s?)"
    rf"|(?P<ev_n>{_N})\s*(?P<ev_u>{_U}))(?:\s+(?:at|around|@)\s+(?P<time>{TIME_RX}))?"
    rf"|\b(?P<adv>daily|everyday|weekdays|weekends|nightly)(?:\s+(?:at|around|@)\s+(?P<time2>{TIME_RX}))?", re.I)
IN_CLAUSE = re.compile(rf"\b(?:in|after|within)\s+(?P<dur>{DUR_RX})\b", re.I)
WHEN_CLAUSE = re.compile(
    rf"\b(?:(?P<rel>tomorrow|tonight|today|this (?:morning|afternoon|evening)|next week)|(?:on\s+|next\s+|this\s+|coming\s+)(?P<day>{DAY_RX}))"
    rf"(?:\s+(?:at|around|@|by)\s+(?P<time>{TIME_RX}))?"
    rf"|\b(?:at|around|@|by)\s+(?P<time2>{TIME_RX})(?:\s+(?:on\s+)?(?P<rel2>tomorrow|today)\b)?", re.I)
HEAD_RX = re.compile(r"^(?:(?:please\s+)?remind me|set (?:a |an |my |the )?(?P<alarm>alarm|reminder)(?: for| at| to)?|wake me up|alarm|reminder:?)\s*(?:again\s+)?", re.I)

MORNING, EVENING, AFTERNOON, TONIGHT = (9, 0), (18, 0), (15, 0), (20, 0)


def parse(text: str, now: dt.datetime | None = None) -> dict | None:
    """A reminder spec from a sentence, or None if it is not a reminder request.

    {"text": label, "trigger": {"type": "time", "at": ts, "rep": {...}|None} | {"type": "app", "app": name, "every": bool}}
    """
    now = now or dt.datetime.now()
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?")).strip()
    hm = HEAD_RX.match(t)
    if not hm:
        return None
    alarm = bool(hm.group("alarm") and hm.group("alarm").lower() == "alarm") or t.lower().startswith(("wake me", "alarm"))
    rest = t[hm.end():].strip()
    if not rest:
        return None
    if alarm and re.match(rf"^{TIME_RX}(?:\s|$)", rest, re.I):
        rest = "at " + rest  # "set an alarm for 7am"

    # --- context trigger: the app coming to the front
    am = APP_CLAUSE.search(rest)
    if am:
        lead = am.group("lead").lower()
        app = am.group("app").strip()
        label = _clean_label(rest[:am.start()] + " " + rest[am.end():])
        return {"text": label or f"You opened {app}", "alarm": alarm,
                "trigger": {"type": "app", "app": app, "every": lead in ("every time", "each time", "whenever", "any time", "anytime")}}

    # things the parser cannot honour are refused (so the old rules or Claude get them) instead of silently dropped
    if re.search(r"\bevery other\b|\b(?:on\s+)?the\s+\d{1,2}(?:st|nd|rd|th)\b|\b\d{1,2}(?:st|nd|rd|th)\b"
                 r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}\b|\b\d{1,2}\s+(?:jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b", rest, re.I):
        return None
    rest = re.sub(r"\b(?:every|each)\s+(hour|minute|half hour|half an hour)\b", lambda m: "every " + {"hour": "1 hour", "minute": "1 minute"}.get(m.group(1).lower(), "30 minutes"), rest, flags=re.I)

    # --- repeating
    rm = RECUR_CLAUSE.search(rest)
    if rm:
        label = _clean_label(rest[:rm.start()] + " " + rest[rm.end():])
        if rm.group("ev_n"):
            secs = parse_duration(f"{rm.group('ev_n')} {rm.group('ev_u')}")
            if not secs or secs < 60:
                return None
            rep = {"kind": "interval", "secs": secs}
            first = now + dt.timedelta(seconds=secs)
        else:
            what = (rm.group("what") or rm.group("adv") or "").lower()
            days = _recur_days(what)
            if not days:
                return None
            tm = rm.group("time") or rm.group("time2")
            default = {"morning": MORNING, "evening": EVENING, "night": TONIGHT, "nightly": TONIGHT}.get(what, MORNING)
            hmn = parse_clock(tm) if tm else default
            if not hmn:
                return None
            rep = {"kind": "days", "days": days, "h": hmn[0], "m": hmn[1]}
            first = next_recurrence(rep, now)
        return {"text": label or ("Alarm" if alarm else "Reminder"), "alarm": alarm,
                "trigger": {"type": "time", "at": first.timestamp(), "rep": rep}}

    # --- one time
    im = IN_CLAUSE.search(rest)
    if im:
        secs = parse_duration(im.group("dur"))
        if secs:
            label = _clean_label(rest[:im.start()] + " " + rest[im.end():])
            return {"text": label or ("Alarm" if alarm else "Reminder"), "alarm": alarm,
                    "trigger": {"type": "time", "at": (now + dt.timedelta(seconds=secs)).timestamp(), "rep": None}}
    wm = WHEN_CLAUSE.search(rest)
    if wm:
        when = _when(wm, now)
        if when:
            label = _clean_label(rest[:wm.start()] + " " + rest[wm.end():])
            return {"text": label or ("Alarm" if alarm else "Reminder"), "alarm": alarm,
                    "trigger": {"type": "time", "at": when.timestamp(), "rep": None}}
    return None


def _when(m: re.Match, now: dt.datetime) -> dt.datetime | None:
    tm = m.group("time") or m.group("time2")
    rel = (m.group("rel") or m.group("rel2") or "").lower()
    day = m.group("day")
    if day:
        d = next_weekday(now, DAY_IDX[day.lower()])
        at = _on_day(d, tm, MORNING)
        if at and at <= now:
            at = _on_day(d + dt.timedelta(days=7), tm, MORNING)
        return at
    if rel == "tomorrow":
        return _on_day((now + dt.timedelta(days=1)).date(), tm, MORNING)
    if rel == "next week":
        return _on_day(next_weekday(now, 0, force_next=True), tm, MORNING)
    if rel in ("tonight", "this evening", "this afternoon", "this morning", "today"):
        default = {"tonight": TONIGHT, "this evening": EVENING, "this afternoon": AFTERNOON, "this morning": MORNING}.get(rel)
        if tm:
            at = _on_day(now.date(), tm, MORNING)
            if at and at <= now and not _has_ampm(tm) and at.hour < 12:
                at = at.replace(hour=at.hour + 12)  # "today at 6" said in the afternoon
            return at if at and at > now else None
        return _on_day(now.date(), None, default or MORNING) if default else None
    return next_clock(tm, now) if tm else None


# ---------------------------------------------------------------- the other commands

def parse_command(text: str, now: dt.datetime | None = None) -> dict | None:
    """Anything reminder-shaped -> a quick-command dict for quick.run, or None to let the old rules have it."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?")).strip()
    low = t.lower()
    sn = re.match(rf"^snooze(?:\s+(?:it|that|the (?:reminder|alarm)))?(?:\s+(?:for|by))?(?:\s+(?P<dur>{DUR_RX}))?$", low)
    if sn:
        return {"do": "rem_snooze", "secs": parse_duration(sn.group("dur")) if sn.group("dur") else None}
    sn = re.match(rf"^(?:remind me|ring|alert me|ping me) again(?:\s+(?:in|after))?\s+(?P<dur>{DUR_RX}|\d+)$", low)
    if sn:
        dur = sn.group("dur")
        return {"do": "rem_snooze", "secs": parse_duration(dur) or (float(dur) * 60 if dur.isdigit() else None)}  # a bare "5" is minutes
    sn = re.match(rf"^(?:snooze|remind me again|ring again|try again)\s+(?:until|till|at)\s+(?P<t>{TIME_RX}|tomorrow)$", low)
    if sn:
        nowd = now or dt.datetime.now()
        at = _on_day((nowd + dt.timedelta(days=1)).date(), None, MORNING) if sn.group("t") == "tomorrow" else next_clock(sn.group("t"), nowd)
        return {"do": "rem_snooze", "secs": (at - nowd).total_seconds()} if at else None
    if re.match(r"^(?:what(?:'s| is| are)|show|list|tell me|do i have|any|how many)\b.*\b(?:reminders?|alarms?)\b.*$|^(?:my )?(?:reminders?|alarms?)$", low):
        if "set" in low.split() and "how" in low:
            return None
        return {"do": "rem_list"}
    wm = re.match(r"^(?:cancel|delete|remove|clear|forget|stop)\s+(?:the\s+|my\s+|that\s+)?(?P<what>.+?)\s+(?:reminders?|alarms?)$", low)
    if wm and wm.group("what").strip() not in ("my", "the", "that", "a") and not re.search(r"\b(?:all|every|last|latest|next|first|previous|this|that|it|timer|timers)\b", wm.group("what")) \
            and re.search(r"[a-z0-9]", wm.group("what")):
        return {"do": "rem_cancel", "which": wm.group("what").strip(), "all": False}  # "cancel the water reminder", "the 1:23 reminder"
    cm = re.match(r"^(?:cancel|delete|remove|clear|forget|stop)\s+(?:all\s+(?:of\s+)?)?(?:the\s+|my\s+|that\s+)?(?:(?P<all>all)\s+)?(?:(?:reminders?|alarms?))"
                  r"(?:\s+(?:about|for|called|named|to)\s+(?P<what>.+))?$", low)
    if cm:
        return {"do": "rem_cancel", "which": (cm.group("what") or "").strip(), "all": bool(cm.group("all")) or " all " in f" {low} " or bool(re.search(r"(?:reminders|alarms)$", low.split(" about ")[0].split(" for ")[0]))}
    spec = parse(t, now)
    if spec:
        return {"do": "rem_add", "spec": spec}
    return None


# ================================================================ store + engine

class Reminders:
    """Persistent reminders. Everything the OS has to do goes through the hooks below, so the tests can swap them."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(STATE, "reminders.json")
        self.items: list[dict] = []
        self.lock = threading.RLock()
        self.loaded = False
        self.started = False
        self.emit = lambda ev, data: None
        self.notify = lambda title, body="": None
        self.sound = lambda name="alarm": None
        self.foreground_app = foreground_app
        self.clock = time.time
        self._inside: dict[str, bool] = {}  # app trigger id -> was the app in front at the last look
        self._last_rung: list[str] = []

    # ------------------------------------------------ persistence
    def load(self) -> None:
        with self.lock:
            if self.loaded:
                return
            self.loaded = True
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
                self.items = [r for r in data.get("items", []) if isinstance(r, dict) and r.get("id")]
                self._last_rung = [i for i in data.get("last_rung", []) if isinstance(i, str)][-5:]
            except (OSError, ValueError, AttributeError):
                self.items = []

    def save(self) -> None:
        with self.lock:
            cutoff = self.clock() - KEEP_DONE
            self.items = [r for r in self.items if r["status"] == "active" or (r.get("fired_at") or 0) > cutoff]
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"items": self.items, "last_rung": self._last_rung}, f, indent=1)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass  # Windows: the file already lives in the user's own profile
            os.replace(tmp, self.path)

    # ------------------------------------------------ commands
    def add(self, spec: dict) -> dict:
        self.load()
        r = {"id": f"r{time.time_ns()}", "text": spec["text"], "alarm": bool(spec.get("alarm")), "trigger": dict(spec["trigger"]),
             "status": "active", "created": self.clock(), "fired_at": None, "count": 0}
        with self.lock:
            self.items.append(r)
            self.save()
        return r

    def active(self) -> list[dict]:
        self.load()
        with self.lock:
            return sorted((r for r in self.items if r["status"] == "active"),
                          key=lambda r: (r["trigger"]["type"] != "time", r["trigger"].get("at", 0)))

    NOISE = {"the", "a", "my", "to", "that", "reminder", "reminders", "alarm", "alarms", "about", "for", "called", "named", "of", "please"}

    @staticmethod
    def _forms(x: str) -> list[str]:
        """The word and its plain stems: "drinking" also looks for "drink", "plants" for "plant"."""
        out = [x]
        for suf in ("ing", "ed", "es", "s"):
            if x.endswith(suf) and len(x) - len(suf) >= 3:
                out.append(x[:-len(suf)])
        return out

    def find(self, which: str) -> list[dict]:
        """Active reminders a phrase points at: every word of it is in the text (or app), and a clock time ("1:23",
        "9 am") matches when the reminder rings. "water", "the 1:23 one", "about the oven"."""
        w = (which or "").lower().strip()
        clock = re.search(r"(?<![\d:])(\d{1,2}):(\d{2})\s*(am|pm)?\b|(?<![\d:])(\d{1,2})\s*(am|pm)\b", w)
        if clock:
            w = w.replace(clock.group(0), " ")
        words = [x for x in re.findall(r"\w+", w) if x not in self.NOISE]
        if not words and not clock:
            return []
        out = []
        for r in self.active():
            if clock:
                tr = r["trigger"]
                if tr.get("type") != "time" or not tr.get("at"):
                    continue
                h, m = int(clock.group(1) or clock.group(4)), int(clock.group(2) or 0)
                mer = clock.group(3) or clock.group(5)
                d = dt.datetime.fromtimestamp(tr["at"])
                if mer:
                    h = h % 12 + (12 if mer == "pm" else 0)
                    hour_ok = d.hour == h
                else:
                    hour_ok = d.hour % 12 == h % 12
                if not (hour_ok and d.minute == m):
                    continue
            hay = (r["text"] + " " + r["trigger"].get("app", "")).lower()
            if all(any(v in hay for v in self._forms(x)) for x in words):
                out.append(r)
        return out

    def cancel(self, which: str = "", all_: bool = False) -> list[dict]:
        self.load()
        with self.lock:
            act = self.active()
            if all_:
                hit = act
            elif (which or "").strip():
                hit = self.find(which)
            else:
                hit = act[:1]
            for r in hit:
                r["status"] = "cancelled"
                r["fired_at"] = self.clock()
            self.save()
        return hit

    def cancel_id(self, rid: str) -> bool:
        self.load()
        with self.lock:
            r = next((x for x in self.items if x["id"] == rid and x["status"] == "active"), None)
            if r:
                r["status"] = "cancelled"
                r["fired_at"] = self.clock()
                self.save()
            return bool(r)

    def snooze(self, secs: float | None = None, rid: str | None = None) -> dict | None:
        """Ring the reminder again later. Without an id: the one that rang last."""
        self.load()
        secs = secs or DEFAULT_SNOOZE
        with self.lock:
            rid = rid or (self._last_rung[-1] if self._last_rung else None)
            src = next((r for r in self.items if r["id"] == rid), None)
            if not src:
                return None
            at = self.clock() + secs
            if src["status"] == "done" and src["trigger"]["type"] == "time" and not src["trigger"].get("rep"):
                src["trigger"]["at"] = at
                src["status"] = "active"
                src["snoozed"] = src.get("snoozed", 0) + 1
                self.save()
                return src
            clone = {"id": f"r{time.time_ns()}", "text": src["text"], "alarm": src["alarm"],
                     "trigger": {"type": "time", "at": at, "rep": None}, "status": "active", "created": self.clock(),
                     "fired_at": None, "count": 0, "snoozed": src.get("snoozed", 0) + 1}
            self.items.append(clone)
            self.save()
            return clone

    # ------------------------------------------------ engine
    def start(self, emit=None) -> None:
        self.load()
        if emit:
            self.emit = emit
        if self.started:
            return
        self.started = True
        self.catch_up()
        threading.Thread(target=self._loop, daemon=True, name="nimbus-reminders").start()

    def catch_up(self) -> None:
        """After a restart: a one-time reminder that came due while Nimbus was off rings now (marked as late);
        a repeating one just moves on to its next slot."""
        now = self.clock()
        for r in list(self.active()):
            tr = r["trigger"]
            if tr["type"] != "time" or tr["at"] > now:
                continue
            late = now - tr["at"]
            if tr.get("rep"):
                self._advance(r, now)
                if late <= 3600:
                    self.ring(r, late=late)
            elif late <= MISSED_GRACE:
                r["status"] = "done"
                self.ring(r, late=late)
            else:
                r["status"] = "done"
                r["fired_at"] = now
        self.save()

    def _loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # never let a bad record or a flaky window query end the watcher
                pass
            time.sleep(1.0)

    def tick(self, front: str | None | bool = False) -> list[dict]:
        """One look at the clock and the front window; returns what rang. `front` lets a test pass the app."""
        now = self.clock()
        rang: list[dict] = []
        with self.lock:
            act = self.active()
        for r in act:
            tr = r["trigger"]
            if tr["type"] == "time" and tr["at"] <= now:
                if tr.get("rep"):
                    self._advance(r, now)
                else:
                    r["status"] = "done"
                self.ring(r)
                rang.append(r)
        apps = [r for r in act if r["trigger"]["type"] == "app" and r["status"] == "active"]
        if apps:
            if front is False:
                front = self.foreground_app()
            for r in apps:
                if front is None:
                    continue
                inside = app_matches(r["trigger"]["app"], front)
                was = self._inside.get(r["id"])
                self._inside[r["id"]] = inside
                if inside and was is False and now - (r["fired_at"] or 0) > APP_COOLDOWN:
                    if not r["trigger"].get("every"):
                        r["status"] = "done"
                    self.ring(r)
                    rang.append(r)
        if rang:
            with self.lock:
                self.save()
        return rang

    def _advance(self, r: dict, now: float) -> None:
        rep = r["trigger"]["rep"]
        base = dt.datetime.fromtimestamp(max(now, r["trigger"]["at"]))
        r["trigger"]["at"] = next_recurrence(rep, base).timestamp()

    def ring(self, r: dict, late: float = 0) -> None:
        r["fired_at"] = self.clock()
        r["count"] = r.get("count", 0) + 1
        self._last_rung = [i for i in self._last_rung if i != r["id"]][-4:] + [r["id"]]
        title = "Alarm" if r["alarm"] else "Reminder"
        body = r["text"] if r["text"] not in ("Reminder", "Alarm") else ""
        if r["trigger"]["type"] == "app":
            body = body or f"You opened {r['trigger']['app']}"
        if late > 90:
            body = (body + f" (late by {human(late)})").strip()
        try:
            self.notify(title, body)
            self.sound("alarm-clock-elapsed")
        except Exception:
            pass
        self.emit("card", {"type": "ring", "kind": "alarm" if r["alarm"] else "reminder", "label": body or title,
                           "id": r["id"], "snooze": True,
                           "name": "" if r["text"] in ("Reminder", "Alarm") else r["text"],
                           "created": r.get("created"), "at": r["trigger"].get("at")})
        self.emit("say", f"{title}: {body}" if body else title)

    # ------------------------------------------------ for the cards and the list
    def card_for(self, r: dict) -> dict:
        tr = r["trigger"]
        if tr["type"] == "app":
            return {"type": "info", "icon": "notifications", "title": r["text"],
                    "text": f"When you open {tr['app']}" + (" · every time" if tr.get("every") else "")}
        when = dt.datetime.fromtimestamp(tr["at"])
        return {"type": "reminder", "id": r["id"], "label": r["text"], "at": tr["at"],
                "when": f"in {human(tr['at'] - self.clock())} · {when.strftime('%H:%M')}"
                        + (f" · {describe_rep(tr['rep'])}" if tr.get("rep") else "")}

    def summary(self, r: dict) -> str:
        tr = r["trigger"]
        if tr["type"] == "app":
            return f"{r['text']} (when you open {tr['app']})"
        when = dt.datetime.fromtimestamp(tr["at"])
        s = f"{r['text']} ({describe_rep(tr['rep']) if tr.get('rep') else when.strftime('%a %H:%M')})"
        return s


# ================================================================ app matching + the OS adapter

ALIASES = {"vscode": ("code",), "vs code": ("code",), "visual studio code": ("code",), "chrome": ("chrome", "chromium"),
           "google chrome": ("chrome", "chromium"), "edge": ("msedge",), "word": ("winword",), "excel": ("excel",),
           "powerpoint": ("powerpnt",), "terminal": ("kitty", "alacritty", "wezterm", "windowsterminal", "gnometerminal", "konsole", "terminal"),
           "premiere": ("premiere",), "file manager": ("explorer", "nautilus", "dolphin", "thunar", "finder")}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def app_matches(wanted: str, front: str | None) -> bool:
    """Is the app the user named the one in front? `front` is a class / program name / window title, lower or not."""
    if not front:
        return False
    w, f = _norm(wanted), _norm(front)
    if not w:
        return False
    toks = set(re.findall(r"[a-z0-9]+", front.lower()))
    names = [w] + [_norm(a) for a in ALIASES.get(wanted.lower().strip(), ())]
    # short names ("code", "word", "edge") must be a whole word of the class / exe / title, longer ones may sit inside it ("spotify")
    return any((n in toks) if len(n) < 5 else (n in f) for n in names)


def foreground_app() -> str | None:
    """Name, window class and title of what the user is working in (Nimbus' own bar skipped), or None if unknown.
    Read-only queries only."""
    try:
        if WIN:
            import winsys
            hwnd = winsys.top_window()
            if not hwnd:
                return None
            import desktop
            w = next((x for x in desktop.list_windows() if str(x.get("address")) == str(hwnd)), {})
            return " ".join(p for p in (os.path.splitext(os.path.basename(winsys.window_exe(hwnd) or ""))[0], w.get("class", ""), w.get("title", "")) if p)
        if MAC:
            r = subprocess.run(["osascript", "-e", 'tell application "System Events" to get name of first application process whose frontmost is true'],
                               capture_output=True, text=True, timeout=3, encoding="utf-8")
            name = r.stdout.strip()
            return name if r.returncode == 0 and name and name.lower() != "nimbus" else None
        import desktop
        ws = desktop.list_windows()
        ws = [w for w in ws if not re.search(r"quickshell|nimbus", f"{w.get('class', '')}", re.I)]
        if not ws:
            return None
        w = min(ws, key=lambda x: x.get("recent", 99))
        return f"{w.get('class', '')} {w.get('title', '')}".strip() or None
    except Exception:
        return None


def app_triggers_supported() -> bool:
    """False where we cannot see the front window at all (a bare TTY, a Wayland compositor without a query tool)."""
    return foreground_app() is not None


def notify_os(title: str, body: str = "") -> None:
    """The OS notification: notify-send on Linux, a toast on Windows, osascript on macOS. Never raises."""
    import shutil
    try:
        if WIN:
            import winsys
            winsys.toast(title, body)
        elif MAC:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            subprocess.Popen(["osascript", "-e", f'display notification "{esc(body)}" with title "{esc(title)}"'])
        elif shutil.which("notify-send"):
            subprocess.Popen(["notify-send", "-a", "Nimbus", "-u", "critical", "--", title, body])
    except Exception:
        pass


def sound_os(name: str = "alarm") -> None:
    import shutil
    try:
        if WIN:
            import winsys
            winsys.sound(name)
        elif MAC:
            subprocess.Popen(["afplay", "/System/Library/Sounds/Glass.aiff"])
        else:
            f = f"/usr/share/sounds/freedesktop/stereo/{name}.oga"
            for player in ("paplay", "pw-play"):
                if shutil.which(player) and os.path.exists(f):
                    subprocess.Popen([player, f])
                    break
    except Exception:
        pass
