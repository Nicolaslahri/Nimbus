"""Scheduled prompts: cron for AI tasks.

"Every weekday at 9am check my inbox and summarise" -> a stored prompt plus a cron-like schedule. A scheduler thread
inside the daemon fires it when due (and catches up once after a restart if the run was missed a little while ago),
runs it through the normal task pipeline with the action guard on, and puts the result in the bar as a card.

Distinct from reminders (a fixed sentence, no model) and routines (a fixed list of commands, no model): the prompt is
handed to the assistant fresh each time.

The module is independent of the rest of Nimbus (the daemon passes in how to run a prompt, how to show a card, how to
notify), so it is testable with a fake clock and a fake runner.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import threading
import time

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

MIN_INTERVAL_MIN = 15      # a model call every minute would burn the user's plan: nothing more frequent than this
MAX_SCHEDULES = 30
CATCH_UP_S = 3600          # a run missed by less than this (the PC was off, Nimbus restarted) still happens, once
CONFIRM_S = 60             # "delete schedule X" must be said again (or confirmed) within this long
RESULT_CHARS = 1500

# Added to every scheduled prompt: nobody is at the keyboard, so anything that reaches other people or removes things
# waits for the user instead of happening.
HEADLESS_NOTE = ("[Scheduled run: the user is not at the computer. Do not send, post, buy or delete anything; if the "
                 "task needs that, say what is waiting for their approval instead. Finish with a short summary of "
                 "what you found or did.]")


class ScheduleError(ValueError):
    """Something the user can fix by rephrasing; the message is safe to say aloud."""


# ================================================================ cron

DAY_NAMES = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]


def _field(spec: str, lo: int, hi: int, dow: bool = False) -> set[int]:
    top = 7 if dow else hi
    out: set[int] = set()
    for part in spec.split(","):
        rng, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step < 1:
            raise ScheduleError("bad cron step")
        if rng in ("*", ""):
            a, b = lo, hi
        elif "-" in rng:
            a, b = (int(x) for x in rng.split("-", 1))
        else:
            a = int(rng)
            b = top if step_s else a
        if a < lo or b > top or a > b:
            raise ScheduleError(f"cron value out of range: {spec}")
        out.update(range(a, b + 1, step))
    return {0 if (dow and v == 7) else v for v in out}


def parse_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int], bool, bool]:
    f = expr.split()
    if len(f) != 5:
        raise ScheduleError("a schedule needs five cron fields")
    return (_field(f[0], 0, 59), _field(f[1], 0, 23), _field(f[2], 1, 31), _field(f[3], 1, 12),
            _field(f[4], 0, 6, dow=True), f[2] != "*", f[4] != "*")


def next_fire(expr: str, after: dt.datetime) -> dt.datetime:
    """The first minute strictly after `after` that matches the cron expression (local naive time)."""
    mins, hours, doms, months, dows, dom_set, dow_set = parse_cron(expr)
    start = after.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
    day = start.date()
    for _ in range(366 * 5):
        py_dow = (day.weekday() + 1) % 7  # cron: Sunday is 0
        if dom_set and dow_set:  # cron rule: when both are restricted, either may match
            day_ok = day.day in doms or py_dow in dows
        else:
            day_ok = day.day in doms and py_dow in dows
        if day.month in months and day_ok:
            for h in sorted(hours):
                for m in sorted(mins):
                    c = dt.datetime(day.year, day.month, day.day, h, m)
                    if c >= start:
                        return c
        day += dt.timedelta(days=1)
    raise ScheduleError("that schedule never happens")


def _clock12(h: int, m: int) -> str:
    return f"{(h % 12) or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def describe(expr: str) -> str:
    """A cron expression the way a person says it."""
    mi, ho, dom, mon, dow = expr.split()
    if mi.startswith("*/") and ho == dom == mon == dow == "*":
        return f"Every {mi[2:]} minutes"
    if mi == "0" and ho == "*":
        base = "Every hour"
    elif mi == "0" and ho.startswith("*/"):
        base = f"Every {ho[2:]} hours"
    else:
        base = ""
    if dom != "*":
        day = f"Monthly on the {_ordinal(int(dom))}" if dom.isdigit() else f"On days {dom} of the month"
    elif dow == "*":
        day = "Every day"
    elif dow == "1-5":
        day = "Weekdays"
    elif dow in ("0,6", "6,0"):
        day = "Weekends"
    else:
        names = [DAY_NAMES[d].capitalize() + "s" for d in sorted(_field(dow, 0, 6, True))]
        day = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
    if base:
        return base if dom == dow == "*" else f"{base}, {day.lower()}"
    try:
        times = [_clock12(int(h), int(mi)) for h in ho.split(",")]
    except ValueError:
        return f"{day}, cron {expr}"
    return f"{day} at " + " and ".join(times)


# ================================================================ words -> cron

_NUMS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
         "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45}
_NUM = r"(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty five)"
_DAY = r"(mondays?|tuesdays?|wednesdays?|thursdays?|fridays?|saturdays?|sundays?)"
_DAY_ABBR = {"mon": 1, "tue": 2, "tues": 2, "wed": 3, "thu": 4, "thur": 4, "thurs": 4, "fri": 5, "sat": 6, "sun": 0}
_PARTS = {"morning": (9, 0), "afternoon": (14, 0), "evening": (18, 0), "night": (21, 0)}

# each token: (name, regex); tried in order at the current position
_TOKENS = [
    ("interval", re.compile(r"(?:every|each)\s+" + _NUM + r"?\s*(minutes?|mins?|hours?|hrs?)\b")),
    ("halfhour", re.compile(r"every\s+half\s*(?:an?\s+)?hour\b")),
    ("hourly", re.compile(r"hourly\b")),
    ("daily", re.compile(r"(?:every\s*day|each\s+day|daily|every\s+single\s+day)\b")),
    ("weekdays", re.compile(r"(?:(?:on|every|each)\s+)?(?:weekdays?|working\s+days?|business\s+days?)\b")),
    ("weekends", re.compile(r"(?:(?:on|every|each)\s+)?weekends?\b")),
    ("weekly", re.compile(r"(?:every|each)\s+week\b|weekly\b")),
    ("monthly", re.compile(r"(?:every|each)\s+month\b|monthly\b")),
    ("partofday", re.compile(r"(?:every|each|in the)\s+(morning|afternoon|evening|night)s?\b")),
    ("day", re.compile(r"(?:(every|each)\s+|on\s+)?" + _DAY + r"\b")),
    ("dayabbr", re.compile(r"(?:every|each)\s+(mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\b")),
    ("dom", re.compile(r"(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)\b(?:\s+of\s+(?:the|every|each)\s+month)?")),
    ("firstof", re.compile(r"(?:on\s+)?the\s+first\s+of\s+(?:the|every|each)\s+month\b")),
    ("time12", re.compile(r"(?:at\s+|around\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?!\w)")),
    ("time24", re.compile(r"(?:at\s+|around\s+)?([01]?\d|2[0-3]):([0-5]\d)\b")),
    ("timeword", re.compile(r"(?:at\s+)?(noon|midday|midnight)\b")),
    ("timebare", re.compile(r"at\s+(\d{1,2})(?![\d:]|\s*(?:min|hour|hr|sec))\b")),
]
_FILLER = re.compile(r"(?:,|and|&|then|also|plus|at|on|the|each|every|in|of)\b\s*|,\s*")


def _num(s: str) -> int:
    s = s.strip()
    return int(s) if s.isdigit() else _NUMS[s]


class _Spec:
    def __init__(self) -> None:
        self.anchored = False       # something said how often ("every", "daily", "weekdays", ...)
        self.days: set[int] = set()
        self.dom: int | None = None
        self.freq = ""              # "", "daily", "weekdays", "weekends", "weekly", "monthly", "interval"
        self.minutes = 0            # interval in minutes
        self.times: list[tuple[int, int]] = []

    def cron(self) -> str:
        dow = "*"
        if self.days:
            dow = ",".join(str(d) for d in sorted(self.days))
        elif self.freq == "weekdays":
            dow = "1-5"
        elif self.freq == "weekends":
            dow = "0,6"
        elif self.freq == "weekly":
            dow = "1"
        dom = str(self.dom) if self.dom else "1" if self.freq == "monthly" else "*"
        if self.freq == "interval":
            if self.minutes < MIN_INTERVAL_MIN:
                raise ScheduleError(f"That is too often: a prompt can run every {MIN_INTERVAL_MIN} minutes at most")
            if self.minutes < 60:
                if 60 % self.minutes:
                    raise ScheduleError("Use an interval that divides the hour evenly, like 15, 20, 30 or 60 minutes")
                return f"*/{self.minutes} * * * {dow}"
            if self.minutes % 60:
                raise ScheduleError("Use a whole number of hours")
            h = self.minutes // 60
            if h > 12:
                raise ScheduleError("For more than twelve hours, say 'every day at ...'")
            return f"0 {'*' if h == 1 else '*/' + str(h)} * * {dow}"
        times = sorted(set(self.times or [(9, 0)]))
        if len({m for _, m in times}) > 1:
            raise ScheduleError("Give every time the same minutes, like 9:30 and 17:30, or make two schedules")
        return f"{times[0][1]} {','.join(str(h) for h, _ in times)} {dom} * {dow}"


def _consume(text: str) -> tuple[_Spec, str]:
    """Read schedule words from the start of text; return what they mean and the text that is left over."""
    s = _Spec()
    pos = 0
    while True:
        rest = text[pos:]
        lead = len(rest) - len(rest.lstrip())
        p = pos + lead
        tok_text = text[p:]
        hit = None
        for attempt in range(2):  # as it stands, then after a filler word ("and", "at", ...)
            q = p
            if attempt == 1:
                f = _FILLER.match(tok_text)
                if not f:
                    continue
                q = p + f.end()
            for name, rx in _TOKENS:
                m = rx.match(text, q)
                if m:
                    hit = (name, m, q)
                    break
            if hit:
                break
        if not hit:
            return s, text[pos:].strip()
        name, m, _q = hit
        g = m.groups()
        if name == "interval":
            n = _num(g[0]) if g[0] else 1
            s.freq, s.anchored = "interval", True
            s.minutes = n * (60 if g[1].startswith(("h",)) else 1)
        elif name == "halfhour":
            s.freq, s.anchored, s.minutes = "interval", True, 30
        elif name == "hourly":
            s.freq, s.anchored, s.minutes = "interval", True, 60
        elif name in ("daily", "weekdays", "weekends", "weekly", "monthly"):
            s.freq, s.anchored = name, True
        elif name == "partofday":
            s.anchored = True
            s.freq = s.freq or "daily"
            s.times.append(_PARTS[g[0]])
        elif name == "day":
            word = g[1]
            if not (g[0] or word.endswith("s") or s.anchored):
                return s, text[pos:].strip()  # "on friday": a one-off, not a schedule
            s.days.add(DAY_NAMES.index(word.rstrip("s")))
            s.anchored = True
        elif name == "dayabbr":
            s.days.add(_DAY_ABBR[g[0]])
            s.anchored = True
        elif name == "dom":
            if not 1 <= int(g[0]) <= 31:
                return s, text[pos:].strip()
            s.dom, s.freq = int(g[0]), s.freq or "monthly"
            s.anchored = True
        elif name == "firstof":
            s.dom, s.freq, s.anchored = 1, s.freq or "monthly", True
        elif name == "time12":
            h, mi = int(g[0]), int(g[1] or 0)
            ap = g[2].replace(".", "")
            if not 1 <= h <= 12 or mi > 59:
                return s, text[pos:].strip()
            s.times.append(((h % 12) + (12 if ap == "pm" else 0), mi))
        elif name == "time24":
            s.times.append((int(g[0]), int(g[1])))
        elif name == "timeword":
            s.times.append({"noon": (12, 0), "midday": (12, 0), "midnight": (0, 0)}[g[0]])
        elif name == "timebare":
            h = int(g[0])
            if h > 23:
                return s, text[pos:].strip()
            s.times.append((h + 12 if 1 <= h <= 6 else h, 0))
        pos = m.end()


def parse_schedule(phrase: str) -> tuple[str, str]:
    """('0 9 * * 1-5', 'Weekdays at 9:00 AM') from a phrase that is only schedule words."""
    s, rest = _consume(_clean(phrase))
    if not s.anchored or rest:
        raise ScheduleError(f"I did not understand the schedule '{phrase}'")
    cron = s.cron()
    return cron, describe(cron)


def _clean(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip().lower())
    t = re.sub(r"o'?clock", "", t)
    return t.strip()


_PREFIX = re.compile(r"^(?:please\s+)?(?:(?:schedule|set up|setup|create|add|make)\s+(?:me\s+)?(?:a\s+|an\s+)?"
                     r"(?:(?:new|recurring|repeating|scheduled|daily|weekly)\s+)*(?:task|prompt|job|automation)?\s*"
                     r"(?:for|to|that|so that|which)?\s*|schedule\s*[:,-]\s*)", re.I)
_LEAD_JUNK = re.compile(r"^(?:then\s+|to\s+|and\s+|please\s+|,\s*|:\s*|-\s*)+", re.I)
_TRAIL_JUNK = re.compile(r"(?:\s+(?:on|at|every|each|and|then|in|,))+$|[\s,.;:]+$", re.I)
_START = re.compile(r"\b(?:every|each|daily|weekdays?|weekends?|weekly|monthly|hourly|(?:mondays|tuesdays|wednesdays|"
                    r"thursdays|fridays|saturdays|sundays))\b", re.I)


def split_request(text: str) -> tuple[str, str, str] | None:
    """'every weekday at 9am check my inbox' -> (cron, human, prompt). None when it is not a scheduling request."""
    t = _clean(text)
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?", "", t)
    stripped = _PREFIX.sub("", t, count=1) if _PREFIX.match(t) else t
    for cand in {stripped, t}:
        if _START.match(cand) or re.match(r"^(?:on\s+)?the\s+(?:\d{1,2}(?:st|nd|rd|th)|first)\s+of\s+(?:the|every|each)\s+month", cand) or re.match(r"^(?:on\s+)?(?:weekdays?|weekends?|mondays|tuesdays|wednesdays|thursdays|"
                                          r"fridays|saturdays|sundays)\b", cand):
            s, rest = _consume(cand)
            prompt = _TRAIL_JUNK.sub("", _LEAD_JUNK.sub("", rest)).strip(" .")
            if s.anchored and prompt:
                cron = s.cron()
                return cron, describe(cron), _orig_case(text, prompt)
    # "check my inbox and summarise every weekday at 9am"
    for m in _START.finditer(stripped):
        if m.start() == 0:
            continue
        s, rest = _consume(stripped[m.start():])
        if s.anchored and not rest:
            prompt = _TRAIL_JUNK.sub("", stripped[:m.start()].rstrip()).strip(" ,.")
            if prompt and prompt not in ("every", "each", "on", "at", "and", "then", "in"):
                cron = s.cron()
                return cron, describe(cron), _orig_case(text, prompt)
    return None


def _orig_case(original: str, lowered: str) -> str:
    """The prompt as the user wrote it (names and paths keep their capitals), found by position in the original."""
    flat = re.sub(r"\s+", " ", original.strip())
    i = flat.lower().find(lowered)
    return flat[i:i + len(lowered)] if i >= 0 else lowered


# ================================================================ the store and the scheduler

def _name_of(prompt: str) -> str:
    words = re.sub(r"[^\w\s'/.-]", "", prompt).split()
    n = " ".join(words[:6])
    return (n[:40].rstrip() or "Scheduled prompt")[:1].upper() + (n[:40].rstrip() or "Scheduled prompt")[1:]


class Scheduler:
    """Schedules kept in a JSON file; due ones run one at a time through `runner` (see Daemon.run_scheduled)."""

    def __init__(self, path: str | None = None, runner=None, emit=None, notify=None, clock=time.time,
                 submit=None) -> None:
        self.path = path or os.path.join(STATE, "schedules.json")
        self.runner = runner      # runner(prompt: str, name: str) -> {"ok": bool, "text": str}
        self.emit = emit or (lambda ev, data: None)
        self.notify = notify or (lambda title, body="": None)
        self.clock = clock
        self.lock = threading.RLock()
        self.items: list[dict] = []
        self.pending_delete: tuple[str, float] | None = None
        self._queue: list = []
        self._wake = threading.Event()
        self._worker: threading.Thread | None = None
        self._ticker: threading.Thread | None = None
        self._submit = submit or self._enqueue
        self._load()

    # ---- storage
    def _now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(self.clock())

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                items = json.load(f)
        except (OSError, ValueError):
            items = []
        self.items = [i for i in items if isinstance(i, dict) and i.get("id") and i.get("cron") and i.get("prompt")]
        for i in self.items:
            i["running"] = False
            try:
                nxt = i.get("next_at") or 0
                if i.get("paused") or not nxt or nxt < self.clock() - CATCH_UP_S:
                    i["next_at"] = self._next(i["cron"])
            except ScheduleError:
                i["paused"] = True

    def _save(self) -> None:
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        tmp = self.path + ".tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp, flags, 0o600)  # prompts and results can be private
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump([{k: v for k, v in i.items() if k != "running"} for i in self.items], f, ensure_ascii=False)
        os.replace(tmp, self.path)
        if not WIN:
            os.chmod(self.path, 0o600)

    def _next(self, cron: str) -> float:
        return next_fire(cron, self._now()).timestamp()

    # ---- the commands
    def add(self, prompt: str, cron: str, human: str, name: str = "") -> dict:
        prompt = prompt.strip()
        if _START.match(_clean(prompt)) and split_request(prompt):
            raise ScheduleError("A scheduled prompt cannot schedule another one")
        with self.lock:
            if len(self.items) >= MAX_SCHEDULES:
                raise ScheduleError("That is a lot of schedules; delete one first")
            item = {"id": f"s{time.time_ns()}", "name": name or _name_of(prompt), "prompt": prompt, "cron": cron,
                    "human": human, "paused": False, "created": self.clock(), "next_at": self._next(cron),
                    "runs": 0, "last": None}
            self.items.append(item)
            self._save()
        return item

    def find(self, which: str = "") -> dict:
        which = (which or "").strip().lower().strip("\"' ")
        with self.lock:
            if not self.items:
                raise ScheduleError("You have no scheduled prompts")
            if not which:
                if len(self.items) == 1:
                    return self.items[0]
                raise ScheduleError("Which one? " + "; ".join(f"{n}. {i['name']}" for n, i in enumerate(self.items, 1)))
            m = re.fullmatch(r"(?:number\s+|no\.?\s*|#)?(\d+)", which)
            if m:
                n = int(m.group(1))
                if 1 <= n <= len(self.items):
                    return self.items[n - 1]
                raise ScheduleError(f"There is no schedule number {n}")
            words = [w for w in re.findall(r"[\w']+", which) if w not in ("the", "my", "one", "schedule", "about", "for")]
            scored = []
            for i in self.items:
                hay = (i["name"] + " " + i["prompt"]).lower()
                hits = sum(w in hay for w in words)
                if words and hits == len(words):
                    scored.append((hits, i))
            if len(scored) == 1:
                return scored[0][1]
            if not scored:
                raise ScheduleError(f"I found no schedule called {which}")
            raise ScheduleError("More than one matches: " + "; ".join(i["name"] for _, i in scored))

    def set_paused(self, which: str, paused: bool) -> list[dict]:
        with self.lock:
            hit = list(self.items) if which.strip().lower() in ("all", "everything") else [self.find(which)]
            for i in hit:
                i["paused"] = paused
                if not paused:
                    i["next_at"] = self._next(i["cron"])  # no catch-up for what was missed while paused
            self._save()
        return hit

    def delete(self, which: str, confirmed: bool = False) -> dict | None:
        """The first call only asks; the same call again (or confirm_delete) within CONFIRM_S removes it."""
        with self.lock:
            item = self.find(which)
            armed = self.pending_delete
            if confirmed or (armed and armed[0] == item["id"] and self.clock() - armed[1] <= CONFIRM_S):
                self.items = [i for i in self.items if i["id"] != item["id"]]
                self.pending_delete = None
                self._save()
                return item
            self.pending_delete = (item["id"], self.clock())
            return None

    def confirm_delete(self) -> dict:
        with self.lock:
            armed = self.pending_delete
            if not armed or self.clock() - armed[1] > CONFIRM_S:
                raise ScheduleError("There is nothing waiting to be deleted")
            item = next((i for i in self.items if i["id"] == armed[0]), None)
            if not item:
                raise ScheduleError("That schedule is already gone")
            self.items = [i for i in self.items if i["id"] != item["id"]]
            self.pending_delete = None
            self._save()
            return item

    def run_now(self, which: str) -> dict:
        item = self.find(which)
        if item.get("running"):
            raise ScheduleError(f"{item['name']} is already running")
        self._fire(item)
        return item

    # ---- firing
    def tick(self, now: float | None = None) -> list[str]:
        """Start whatever is due. Returns the ids started (the work itself runs on the worker)."""
        now = self.clock() if now is None else now
        fired = []
        with self.lock:
            for i in self.items:
                if i.get("paused") or i.get("next_at", 0) > now:
                    continue
                late = now - i["next_at"]
                try:
                    i["next_at"] = next_fire(i["cron"], dt.datetime.fromtimestamp(now)).timestamp()
                except ScheduleError:
                    i["paused"] = True
                if late <= CATCH_UP_S and not i.get("running"):
                    self._fire(i)
                    fired.append(i["id"])
            if fired or any(i.get("next_at", 0) <= now for i in self.items):
                self._save()
        return fired

    def _fire(self, item: dict) -> None:
        item["running"] = True
        self._submit(lambda: self.execute(item["id"]))

    def execute(self, sid: str) -> None:
        """Run one schedule's prompt and show the result. Never raises."""
        with self.lock:
            item = next((i for i in self.items if i["id"] == sid), None)
            if not item:
                return
            item["running"] = True
            prompt, name = item["prompt"], item["name"]
        try:
            if not self.runner:
                raise RuntimeError("Nimbus is not ready to run prompts yet")
            r = self.runner(prompt, name) or {}
            ok = bool(r.get("ok", True))
            text = str(r.get("text") or ("Done" if ok else "It did not finish")).strip()
        except Exception as e:  # noqa: BLE001
            ok, text = False, f"It failed: {e}"
        text = text[:RESULT_CHARS]
        with self.lock:
            item = next((i for i in self.items if i["id"] == sid), None)
            if item:
                item["running"] = False
                item["runs"] = item.get("runs", 0) + 1
                item["last"] = {"at": self.clock(), "ok": ok, "text": text}
                self._save()
        self.show(name, ok, text)

    def show(self, name: str, ok: bool, text: str) -> None:
        """The result as a card in the bar (and a desktop notification, since nobody may be looking)."""
        try:
            if ok:
                self.emit("card", {"type": "answer", "q": name, "text": text})
            else:
                self.emit("card", {"type": "info", "icon": "error", "title": f"{name} did not finish", "text": text})
            self.notify(name if ok else f"{name} did not finish", text[:200])
        except Exception:  # noqa: BLE001
            pass

    # ---- background threads (started by the daemon, never on import)
    def _enqueue(self, fn) -> None:
        with self.lock:
            self._queue.append(fn)
        self._wake.set()

    def _work(self) -> None:
        while True:
            self._wake.wait()
            while True:
                with self.lock:
                    fn = self._queue.pop(0) if self._queue else None
                    if not fn:
                        self._wake.clear()
                        break
                try:
                    fn()
                except Exception:  # noqa: BLE001
                    pass

    def _tick_loop(self) -> None:
        while True:
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(15)

    def start(self) -> None:
        if self._ticker:
            return
        self._worker = threading.Thread(target=self._work, daemon=True)
        self._ticker = threading.Thread(target=self._tick_loop, daemon=True)
        self._worker.start()
        self._ticker.start()


_SCHED: Scheduler | None = None


def get() -> Scheduler:
    global _SCHED
    if _SCHED is None:
        _SCHED = Scheduler()
    return _SCHED


def start(runner, emit, notify) -> Scheduler:
    """Called once by the daemon: wire in how to run a prompt and show a card, then start the clock."""
    s = get()
    s.runner, s.emit, s.notify = runner, emit, notify
    s.start()
    return s


# ================================================================ the words, for quick.py

_SCHED_WORD = r"(?:schedules?|scheduled\s+(?:prompts?|tasks?|jobs?)|recurring\s+(?:prompts?|tasks?))"
_RULES = [
    ("list", re.compile(r"^(?:list|show|what(?:'s| is| are))\s+(?:all\s+)?(?:(?:of\s+)?my\s+|the\s+)?" + _SCHED_WORD + r"$"
                        r"|^what(?:'s| is)\s+scheduled$|^(?:list|show)\s+(?:my\s+)?scheduled$", re.I)),
    ("pause_all", re.compile(r"^(?:pause|stop|disable)\s+(?:all\s+)?(?:my\s+)?(?:all\s+)?" + _SCHED_WORD + r"$", re.I)),
    ("pause", re.compile(r"^(?:pause|stop|disable)\s+(?:the\s+|my\s+)?" + _SCHED_WORD + r"\s*(.*)$", re.I)),
    ("resume", re.compile(r"^(?:resume|unpause|enable|restart|continue)\s+(?:the\s+|my\s+)?" + _SCHED_WORD + r"\s*(.*)$", re.I)),
    ("run", re.compile(r"^run\s+(?:the\s+)?" + _SCHED_WORD + r"\s+(.+?)(?:\s+now)?$", re.I)),
    ("run2", re.compile(r"^run\s+(?:the\s+)?(.+?)\s+" + _SCHED_WORD + r"(?:\s+now)?$", re.I)),
    ("confirm", re.compile(r"^(?:yes,?\s+|please\s+)?confirm\s+(?:the\s+)?(?:delet\w+|removal)(?:\s+of\s+(?:the\s+)?" + _SCHED_WORD + r")?$"
                           r"|^yes,?\s+delete\s+(?:the\s+|that\s+)?" + _SCHED_WORD + r"$", re.I)),
    ("delete", re.compile(r"^(?:delete|remove|cancel)\s+(?:the\s+|my\s+)?" + _SCHED_WORD + r"\s*(.*)$", re.I)),
    ("last", re.compile(r"^(?:show|what(?:'s| is| was))\s+(?:me\s+)?(?:the\s+)?(?:last\s+)?(?:result|output|answer)\s+(?:of|from)\s+"
                        r"(?:the\s+)?" + _SCHED_WORD + r"\s*(.*)$"
                        r"|^what did\s+(?:the\s+)?" + _SCHED_WORD + r"\s+(.+?)\s+(?:say|find|do)$", re.I)),
]


def match(text: str) -> tuple[str, dict] | None:
    """('Schedule', {'do': 'schedule_prompt', ...}) when the text is about scheduled prompts, else None."""
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+)?", "", t, flags=re.I)
    for kind, rx in _RULES:
        m = rx.match(t)
        if m:
            which = " ".join(g for g in m.groups() if g).strip() if m.groups() else ""
            if kind == "pause_all":
                which = "all"
            if kind == "resume" and not which and re.search(r"\ball\b", t, re.I):
                which = "all"
            if kind == "run2":
                kind = "run"
            return "Schedule", {"do": "schedule_prompt", "what": kind, "which": which}
    try:
        got = split_request(t)
    except ScheduleError as e:
        return "Schedule", {"do": "schedule_prompt", "what": "error", "message": str(e)}
    if got:
        cron, human, prompt = got
        if len(prompt.split()) < 2 and not re.search(r"\d|\bat\b|\bevery\b", t, re.I):
            return None  # "daily brief" is the daily brief, not a job that says "brief": a job needs a time or a task of its own
        return "Schedule", {"do": "schedule_prompt", "what": "add", "prompt": prompt, "cron": cron, "human": human}
    return None


def _say(text: str, card: dict | None = None) -> dict:
    r: dict = {"say": text}
    if card:
        r["card"] = card
    return r


def _when(ts: float, now: float | None = None) -> str:
    d = dt.datetime.fromtimestamp(ts)
    today = dt.datetime.fromtimestamp(time.time() if now is None else now).date()
    day = ("today" if d.date() == today else "tomorrow" if d.date() == today + dt.timedelta(days=1)
           else d.strftime("%a %d %b"))
    return f"{day} {_clock12(d.hour, d.minute)}"


def run(a: dict, emit=None, sched: Scheduler | None = None) -> dict:
    """Do one scheduling command. Returns {'say', 'card'} for quick.run; raises ScheduleError with a sayable message."""
    s = sched or get()
    what = a.get("what")
    if what == "error":
        raise ScheduleError(a.get("message", "I could not read that schedule"))
    if what == "add":
        item = s.add(a["prompt"], a["cron"], a["human"])
        return _say(f"Scheduled: {item['human'].lower()}, {item['name'].lower()}",
                    {"type": "info", "icon": "event_repeat", "title": item["human"],
                     "text": f"{item['prompt']}\nNext run {_when(item['next_at'], s.clock())}. Say 'run schedule {item['name'].split()[0].lower()}' "
                             "to try it now."})
    if what == "list":
        if not s.items:
            return _say("You have no scheduled prompts",
                        {"type": "info", "icon": "event_repeat", "title": "No scheduled prompts",
                         "text": "Try: every weekday at 9am check my inbox and summarise"})
        lines = [f"{n}. {i['name']} · {i['human']}" + (" · paused" if i.get("paused") else f" · next {_when(i['next_at'], s.clock())}")
                 for n, i in enumerate(s.items, 1)]
        return _say(f"{len(s.items)} scheduled prompt{'s' if len(s.items) != 1 else ''}",
                    {"type": "info", "icon": "event_repeat", "title": f"{len(s.items)} scheduled", "text": "\n".join(lines)})
    if what in ("pause", "resume", "pause_all"):
        hit = s.set_paused(a.get("which", ""), what != "resume")
        word = "Resumed" if what == "resume" else "Paused"
        label = hit[0]["name"] if len(hit) == 1 else f"{len(hit)} schedules"
        return _say(f"{word} {label}", {"type": "info", "icon": "play_circle" if what == "resume" else "pause_circle",
                                        "title": f"{word} {label}", "text": ""})
    if what == "run":
        item = s.run_now(a.get("which", ""))
        return _say(f"Running {item['name']} now", {"type": "info", "icon": "play_arrow",
                                                    "title": f"Running {item['name']}", "text": "The result lands here as a card."})
    if what == "delete":
        item = s.delete(a.get("which", ""))
        if item is None:
            armed = next(i for i in s.items if i["id"] == s.pending_delete[0])
            return _say(f"Delete {armed['name']}? Say confirm delete to remove it",
                        {"type": "info", "icon": "delete", "title": f"Delete {armed['name']}?",
                         "text": f"{armed['human']}. Say 'confirm delete' within a minute, or ignore this to keep it."})
        return _say(f"Deleted {item['name']}", {"type": "info", "icon": "delete", "title": f"Deleted {item['name']}", "text": ""})
    if what == "confirm":
        item = s.confirm_delete()
        return _say(f"Deleted {item['name']}", {"type": "info", "icon": "delete", "title": f"Deleted {item['name']}", "text": ""})
    if what == "last":
        item = s.find(a.get("which", ""))
        last = item.get("last")
        if not last:
            return _say(f"{item['name']} has not run yet")
        return _say(item["name"], {"type": "answer", "q": f"{item['name']} · {_when(last['at'], s.clock())}", "text": last["text"]})
    raise ScheduleError("I did not understand that schedule command")
