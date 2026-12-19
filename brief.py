"""Daily brief: one card (and an optional spoken line) for "what's my day".

Pulls today's calendar, unread mail, weather, reminders and timers, and the newest notes. Every part is optional: a part
that is not set up, or that fails, is left out and never stops the rest. Parts are fetched in parallel with a time limit.

Settings live in memory slots (~/.config/nimbus/memory.json), changed by voice or typing:
  brief_time   "HH:MM", when the brief appears by itself each day; empty = off (the default)
  brief_speak  "1" = also read it aloud when it appears by itself

Privacy: mail is read-only (nothing is marked read), only counts and the newest few subjects are used, and nothing here
writes mail text or passwords to any log.
"""
from __future__ import annotations

import datetime as dt
import email
import email.utils
import imaplib
import json
import os
import re
import threading
import time
import win_store

import integrations
import memory

LIMIT = 12  # seconds to wait for the slowest part
STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(os.path.expanduser("~"), ".local", "state")), "nimbus")
CATCH_UP = 3 * 3600  # started up to this long after the set time: still show today's brief


def _quick():
    import quick  # imported late: quick imports this module's helpers through run()
    return quick


# ---------------------------------------------------------------- parts: each returns (say, lines) or None

def part_calendar() -> tuple[str, list[str]] | None:
    s, e, _ = integrations.day_bounds("today")
    now = dt.datetime.now()
    evs = [x for x in integrations.events(s, e) if x["all_day"] or x["end"] > now]
    if not evs:
        return "nothing left on your calendar", ["Calendar: nothing left today"]
    lines = [f"{integrations._when(x)}  {x['title']}" + (f" · {x['where']}" if x["where"] else "") for x in evs[:6]]
    if len(evs) > 6:
        lines.append(f"and {len(evs) - 6} more")
    timed = [x for x in evs if not x["all_day"]]
    say = f"{len(evs)} on your calendar" + (f", first {timed[0]['title']} at {integrations._when(timed[0])}" if timed else "")
    return say, lines


def part_mail() -> tuple[str, list[str]] | None:
    import email.header
    c = integrations._mail_cfg()
    box = imaplib.IMAP4_SSL(c["host"], timeout=10)
    try:
        box.login(c["user"], c["password"])
        box.select("INBOX", readonly=True)  # read-only: never marks anything as read
        unseen = box.search(None, "UNSEEN")[1][0].split()
        flagged = box.search(None, "UNSEEN", "FLAGGED")[1][0].split()
        subjects = []
        for i in reversed(unseen[-3:]):
            msg = box.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")[1][0][1]
            h = email.message_from_bytes(msg)
            name, addr = email.utils.parseaddr(integrations._dec(h.get("From", "")))
            subjects.append(f"{name or addr}: {integrations._dec(h.get('Subject', '(no subject)'))}")
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    if not unseen:
        return "no unread mail", ["Mail: inbox zero"]
    head = f"Mail: {len(unseen)} unread" + (f", {len(flagged)} starred" if flagged else "")
    say = f"{len(unseen)} unread email{'s' if len(unseen) != 1 else ''}" + (f", {len(flagged)} starred" if flagged else "")
    return say, [head] + ["  " + s for s in subjects]


def part_weather() -> tuple[str, list[str]] | None:
    card = _quick().weather()["card"]
    line = f"{card['temp']}° {card['cond'].lower()}, {card['low']}° to {card['high']}° today in {card['place']}"
    return f"{card['temp']} degrees and {card['cond'].lower()}, high of {card['high']}", ["Weather: " + line]


def part_reminders() -> tuple[str, list[str]] | None:
    q = _quick()
    end = dt.datetime.now().replace(hour=23, minute=59, second=59).timestamp()
    items = sorted((t for t in list(q.TIMERS.items) if t["at"] <= end), key=lambda t: t["at"])
    if not items:
        return None
    lines = []
    for t in items[:5]:
        when = dt.datetime.fromtimestamp(t["at"]).strftime(q.tf("%-I:%M %p")).replace(":00 ", " ")
        lines.append(f"{'Timer' if t['kind'] == 'timer' else 'Reminder'} {when}  {t['label'] or ''}".rstrip())
    n = len(items)
    return f"{n} reminder{'s' if n != 1 else ''} or timer{'s' if n != 1 else ''} today", lines


def part_notes() -> tuple[str, list[str]] | None:
    notes = _quick().read_notes(3)
    if not notes:
        return None
    return "", ["Notes"] + ["  " + n for n in notes]


PARTS = [("calendar", part_calendar), ("mail", part_mail), ("weather", part_weather),
         ("reminders", part_reminders), ("notes", part_notes)]


def gather(parts=None, limit: float = LIMIT) -> dict[str, tuple[str, list[str]] | None]:
    """Run all parts at once; a part that is slow, not set up or broken comes back as None."""
    out: dict = {}

    def run(name, fn):
        try:
            out[name] = fn()
        except Exception:  # noqa: BLE001  (NotSetUp, network, parse errors: leave the part out, say nothing about why)
            out[name] = None
    threads = []
    for name, fn in parts or PARTS:
        th = threading.Thread(target=run, args=(name, fn), daemon=True)
        th.start()
        threads.append(th)
    end = time.time() + limit
    for th in threads:
        th.join(max(0.0, end - time.time()))
    return {name: out.get(name) for name, _ in (parts or PARTS)}


def greeting(now: dt.datetime | None = None) -> str:
    h = (now or dt.datetime.now()).hour
    return "Good morning" if h < 12 else "Good afternoon" if h < 18 else "Good evening"


def compose(got: dict, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    items: list[str] = []
    said: list[str] = []
    for name, _ in PARTS:
        r = got.get(name)
        if not r:
            continue
        if r[0]:
            said.append(r[0])
        items += r[1]
    day = now.strftime(win_store.tf("%A %-d %B"))
    if not items:
        return {"say": f"{greeting(now)}. I could not reach your calendar, mail or weather. Say set up calendar to start.",
                "card": {"type": "info", "icon": "wb_sunny", "title": day,
                         "text": "Nothing to show yet. Add a calendar or mail account and the brief fills in."}}
    say = f"{greeting(now)}. " + ". ".join(s[0].upper() + s[1:] for s in said) + "." if said else greeting(now) + "."
    return {"say": say, "card": {"type": "notes", "title": day, "items": items, "icon": "wb_sunny"}}


def build() -> dict:
    return compose(gather())


# ---------------------------------------------------------------- settings

def get_settings() -> dict:
    return {"time": memory.slot("brief_time"), "speak": memory.slot("brief_speak") == "1"}


def parse_clock(text: str) -> str:
    """'8am', '7:30 pm', '19:00', 'noon' -> 'HH:MM', or '' if it is not a time of day."""
    t = text.lower().strip()
    if t in ("noon", "midday"):
        return "12:00"
    m = re.match(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$", t)
    if not m:
        return ""
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return f"{h:02d}:{mi:02d}" if h < 24 and mi < 60 else ""


def configure(action: str, arg: str = "") -> dict:
    if action == "set_time":
        hhmm = parse_clock(arg)
        if not hhmm:
            raise ValueError(f"I didn't get the time '{arg}'")
        memory.set_slot("brief_time", hhmm)
        shown = dt.datetime.strptime(hhmm, "%H:%M").strftime(win_store.tf("%-I:%M %p")).replace(":00 ", " ")
        return {"say": f"Your daily brief will show every day at {shown}",
                "card": {"type": "info", "icon": "wb_sunny", "title": "Daily brief", "text": f"Every day at {shown}"}}
    if action == "off":
        memory.set_slot("brief_time", "")
        return {"say": "Daily brief turned off", "card": {"type": "info", "icon": "wb_sunny", "title": "Daily brief",
                                                         "text": "Off. Say what's my day any time to see it."}}
    if action in ("speak_on", "speak_off"):
        memory.set_slot("brief_speak", "1" if action == "speak_on" else "0")
        return {"say": "I'll read it out" if action == "speak_on" else "I'll only show it",
                "card": {"type": "info", "icon": "wb_sunny", "title": "Daily brief",
                         "text": "Read aloud when it appears" if action == "speak_on" else "Shown, not read aloud"}}
    s = get_settings()
    return {"say": "Daily brief is " + (f"on at {s['time']}" if s["time"] else "off"),
            "card": {"type": "info", "icon": "wb_sunny", "title": "Daily brief",
                     "text": (f"Every day at {s['time']}" if s["time"] else "Off") + (", read aloud" if s["speak"] else "")}}


# ---------------------------------------------------------------- the daily schedule

def _state_path() -> str:
    return os.path.join(STATE, "brief.json")


def _last_run() -> str:
    try:
        return str(json.load(open(_state_path(), encoding="utf-8")).get("last", ""))
    except (OSError, ValueError):
        return ""


def _mark_run(day: str) -> None:
    os.makedirs(STATE, exist_ok=True)
    json.dump({"last": day}, open(_state_path(), "w", encoding="utf-8"))


def due(now: dt.datetime, hhmm: str, last: str) -> bool:
    """True once per day: from the set time until CATCH_UP seconds later, if today's brief has not been shown."""
    if not hhmm or last == now.strftime("%Y-%m-%d"):
        return False
    try:
        h, m = (int(x) for x in hhmm.split(":"))
    except ValueError:
        return False
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return 0 <= (now - at).total_seconds() <= CATCH_UP


def start_scheduler(emit) -> threading.Thread:
    def loop():
        while True:
            time.sleep(30)
            try:
                now = dt.datetime.now()
                s = get_settings()
                if not due(now, s["time"], _last_run()):
                    continue
                _mark_run(now.strftime("%Y-%m-%d"))  # first, so a slow or failed fetch is never retried in a loop
                r = build()
                emit("card", r["card"])
                if s["speak"]:
                    emit("say", r["say"])
            except Exception:  # noqa: BLE001
                pass
    th = threading.Thread(target=loop, daemon=True)
    th.start()
    return th
