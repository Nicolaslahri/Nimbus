"""Calendar and mail, without OAuth apps or API keys, for any provider.

Calendar: reads the calendar's secret iCal address (Google: Settings > your calendar > "Secret address in iCal
format"; Outlook and Zoho have the same), asked for once and saved in memory. Adding an event opens the provider's
prefilled "new event" page, so the user checks it and presses Save.

Mail: IMAP with an app password kept in a file (never in the config itself). Writing mail opens a prefilled compose
page; nothing is ever sent without the user pressing Send.
"""
from __future__ import annotations

import datetime as dt
import email
import email.header
import email.utils
import imaplib
import json
import os
import re
import time
import urllib.parse
import urllib.request

import memory
import win_store

UA = {"User-Agent": "Nimbus desktop assistant"}
_cache: dict = {}


class NotSetUp(Exception):
    """The integration needs a one-time setup only the user can do; the message says how."""


# ================================================================ calendar (iCal)

def _unfold(text: str) -> list[str]:
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def _parse_dt(value: str, params: str) -> tuple[dt.datetime, bool]:
    """(local naive datetime, all_day)."""
    v = value.strip()
    if "VALUE=DATE" in params and "T" not in v or re.fullmatch(r"\d{8}", v):
        return dt.datetime.strptime(v[:8], "%Y%m%d"), True
    if v.endswith("Z"):
        u = dt.datetime.strptime(v, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt.timezone.utc)
        return u.astimezone().replace(tzinfo=None), False
    m = re.search(r"TZID=([^;:]+)", params)
    naive = dt.datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if m:
        try:
            from zoneinfo import ZoneInfo
            return naive.replace(tzinfo=ZoneInfo(m.group(1))).astimezone().replace(tzinfo=None), False
        except Exception:  # noqa: BLE001
            pass
    return naive, False


WEEKDAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _occurrences(ev: dict, start: dt.datetime, end: dt.datetime) -> list[dt.datetime]:
    """Start times of an event between start and end, following the common RRULEs (daily, weekly with BYDAY,
    monthly by day of month, yearly; INTERVAL, COUNT, UNTIL, EXDATE)."""
    s0: dt.datetime = ev["start"]
    rule = ev.get("rrule")
    if not rule:
        return [s0] if start <= s0 < end or (s0 < start < s0 + ev["dur"]) else []
    r = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    freq, step = r.get("FREQ", ""), int(r.get("INTERVAL", "1"))
    count = int(r["COUNT"]) if "COUNT" in r else None
    until = _parse_dt(r["UNTIL"], "")[0] if "UNTIL" in r else None
    bydays = [WEEKDAYS.index(d[-2:]) for d in r.get("BYDAY", "").split(",") if d[-2:] in WEEKDAYS]
    out, n, t = [], 0, s0
    for _ in range(5000):
        cands = [t]
        if freq == "WEEKLY" and bydays:
            week0 = t - dt.timedelta(days=t.weekday())
            cands = sorted(week0 + dt.timedelta(days=d) for d in bydays)
            cands = [c.replace(hour=s0.hour, minute=s0.minute, second=s0.second) for c in cands if c >= s0.replace(hour=0, minute=0, second=0)]
        for c in cands:
            if c < s0:
                continue
            if (until and c > until) or (count is not None and n >= count) or c >= end:
                return out
            n += 1
            if c not in ev.get("exdates", ()) and (start <= c or c + ev["dur"] > start):
                out.append(c)
        if freq == "DAILY":
            t += dt.timedelta(days=step)
        elif freq == "WEEKLY":
            t += dt.timedelta(weeks=step)
        elif freq == "MONTHLY":
            m = t.month - 1 + step
            try:
                t = t.replace(year=t.year + m // 12, month=m % 12 + 1)
            except ValueError:  # the 31st in a short month: skip it, as calendars do
                t = t.replace(day=1, year=t.year + m // 12, month=m % 12 + 1)
        elif freq == "YEARLY":
            t = t.replace(year=t.year + step)
        else:
            return out
    return out


def _fetch_ics(url: str) -> str:
    url = re.sub(r"^webcal://", "https://", url.strip())
    hit = _cache.get(url)
    if hit and time.time() - hit[0] < 300:  # five minutes: fast repeats, still fresh
        return hit[1]
    text = urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=10).read().decode("utf-8", "replace")
    if "BEGIN:VCALENDAR" not in text:
        raise ValueError("that address is not an iCal calendar")
    _cache[url] = (time.time(), text)
    return text


def calendar_urls() -> list[str]:
    v = memory.slot("calendar_url")
    return [u for u in re.split(r"[\s,]+", v) if u] if v else []


def events(start: dt.datetime, end: dt.datetime) -> list[dict]:
    import mailcal  # native accounts (CalDAV, Outlook); lazy because mailcal imports this module
    urls = calendar_urls()
    if not urls and not mailcal.can_read_calendar():
        raise NotSetUp("calendar")
    out: list[dict] = mailcal.events(start, end) if mailcal.can_read_calendar() else []
    for url in urls:
        out += parse_ics(_fetch_ics(url), start, end)
    return sorted(out, key=lambda e: (not e["all_day"], e["start"]))


def parse_ics(text: str, start: dt.datetime, end: dt.datetime) -> list[dict]:
    """Events (recurrences expanded) between start and end in one iCal text; also used for CalDAV and mailcal."""
    out: list[dict] = []
    cur: dict | None = None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {"exdates": set(), "attendees": []}
        elif line == "END:VEVENT" and cur is not None:
            if "start" in cur and cur.get("status") != "CANCELLED":
                cur.setdefault("dur", (cur.pop("end", None) or cur["start"] + dt.timedelta(hours=1)) - cur["start"])
                cur.pop("end", None)
                for t in _occurrences(cur, start, end):
                    out.append({"title": cur.get("title", "(no title)"), "start": t, "end": t + cur["dur"],
                                "all_day": cur.get("all_day", False), "where": cur.get("where", ""),
                                "attendees": cur.get("attendees", []), "description": cur.get("description", "")})
            cur = None
        elif cur is not None and ":" in line:
            key, val = line.split(":", 1)
            name, _, params = key.partition(";")
            if name == "SUMMARY":
                cur["title"] = val.replace("\\,", ",").replace("\\;", ";").strip()
            elif name == "LOCATION":
                cur["where"] = val.replace("\\,", ",").strip()
            elif name in ("ATTENDEE", "ORGANIZER"):
                cn = re.search(r'CN=("[^"]*"|[^;:]*)', params)
                mail = re.sub(r"(?i)^mailto:", "", val).strip()
                who = (cn.group(1).strip('"') if cn else "") or mail.split("@")[0]
                if who and not any(x["email"] == mail and mail for x in cur["attendees"]):
                    cur["attendees"].append({"name": who, "email": mail})
            elif name == "DESCRIPTION":
                cur["description"] = val.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";")
            elif name == "DTSTART":
                cur["start"], cur["all_day"] = _parse_dt(val, params)
            elif name == "DTEND":
                cur["end"] = _parse_dt(val, params)[0]
            elif name == "RRULE":
                cur["rrule"] = val
            elif name == "EXDATE":
                for v in val.split(","):
                    cur["exdates"].add(_parse_dt(v, params)[0])
            elif name == "STATUS":
                cur["status"] = val.strip()
            elif name == "RECURRENCE-ID":
                cur["rrule"] = None  # a moved single occurrence: treated as its own event
    return sorted(out, key=lambda e: (not e["all_day"], e["start"]))


def check_calendar_url(text: str) -> str:
    url = text.strip()
    if not re.match(r"^(https?|webcal)://", url):
        raise ValueError("Paste the calendar's secret iCal address (it starts with https://)")
    _fetch_ics(url)
    return url


def day_bounds(day: str) -> tuple[dt.datetime, dt.datetime, str]:
    today = dt.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if day == "tomorrow":
        s = today + dt.timedelta(days=1)
        return s, s + dt.timedelta(days=1), "Tomorrow"
    if day in ("week", "this week"):
        return dt.datetime.now(), today + dt.timedelta(days=7), "This week"
    for i, name in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")):
        if day == name:
            ahead = (i - today.weekday()) % 7 or 7
            s = today + dt.timedelta(days=ahead)
            return s, s + dt.timedelta(days=1), name.capitalize()
    return today, today + dt.timedelta(days=1), "Today"


_tf = win_store.tf  # not quick.tf: quick imports this module


def _when(e: dict, with_day: bool = False) -> str:
    day = f"{e['start']:%a} {e['start'].day} · " if with_day else ""  # no %-d: Windows spells that %#d
    return day + ("All day" if e["all_day"] else f"{e['start'].hour % 12 or 12}:{e['start']:%M %p}".replace(":00 ", " "))


def agenda(day: str = "today") -> dict:
    s, e, label = day_bounds(day)
    evs = events(s, e)
    multi = (e - s).days > 1
    items = [f"{_when(x, multi)}  {x['title']}" + (f" · {x['where']}" if x["where"] else "") for x in evs]
    if not evs:
        say = f"Nothing on your calendar {label.lower() if label != 'Today' else 'today'}"
    else:
        timed = [x for x in evs if not x["all_day"]]
        say = f"{len(evs)} thing{'s' if len(evs) != 1 else ''} {label.lower() if label != 'Today' else 'today'}" + (
            f", first {timed[0]['title']} at {_when(timed[0])}" if timed else "")
    return {"say": say, "card": {"type": "notes", "title": f"{label}'s calendar" if label in ("Today", "Tomorrow") else label,
                                 "items": items or ["Nothing planned"], "icon": "calendar_month"}}


def next_event() -> dict:
    now = dt.datetime.now()
    evs = [x for x in events(now, now + dt.timedelta(days=14)) if not x["all_day"] and x["end"] > now]
    if not evs:
        return {"say": "Nothing coming up in the next two weeks"}
    x = evs[0]
    mins = (x["start"] - now).total_seconds() / 60
    rel = "now" if mins <= 0 else f"in {int(mins)} min" if mins < 90 else _when(x, x["start"].date() != now.date())
    return {"say": f"{x['title']} {rel}" + (f" at {x['where']}" if x["where"] else ""),
            "card": {"type": "info", "icon": "event", "title": x["title"],
                     "text": f"{_when(x, x['start'].date() != now.date())} · {rel}" + (f" · {x['where']}" if x["where"] else "")}}


def free_at(day: str, hour: int, minute: int = 0, ampm: str = "") -> dict:
    """"am I free at 3": real events overlapping that time, or a plain yes. Bare 1-6 means afternoon, 7-11 morning."""
    if not ampm:
        hour = hour + 12 if 1 <= hour <= 6 else hour
    elif ampm == "pm" and hour < 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    s, _, label = day_bounds(day)
    at = s.replace(hour=hour % 24, minute=minute % 60)
    evs = [x for x in events(at - dt.timedelta(hours=12), at + dt.timedelta(hours=12))
           if not x["all_day"] and x["start"] <= at < x["end"]]
    when = f"{at.hour % 12 or 12}:{at:%M %p}".replace(":00 ", " ")
    if not evs:
        return {"say": f"Yes, nothing on your calendar at {when} {label.lower() if label != 'Today' else 'today'}"}
    x = evs[0]
    return {"say": f"No, {x['title']} is on at that time ({_when(x)} to {x['end'].hour % 12 or 12}:{x['end']:%M %p})".replace(":00 ", " "),
            "card": {"type": "info", "icon": "event", "title": x["title"], "text": f"{_when(x)} · {x['where'] or label}"}}


def add_event_url(title: str, start: dt.datetime | None, all_day: bool = False, minutes: int = 60) -> str:
    """Google Calendar's prefilled new-event page (the user presses Save)."""
    q = {"action": "TEMPLATE", "text": title}
    if start:
        if all_day:
            q["dates"] = f"{start:%Y%m%d}/{start + dt.timedelta(days=1):%Y%m%d}"
        else:
            end = start + dt.timedelta(minutes=minutes)
            q["dates"] = f"{start:%Y%m%dT%H%M%S}/{end:%Y%m%dT%H%M%S}"
    return "https://calendar.google.com/calendar/render?" + urllib.parse.urlencode(q)


# ================================================================ mail (IMAP)

def _read_secret(path: str) -> str:
    """The first line of a password file; utf-8-sig so a Notepad-saved BOM is not part of the password."""
    with open(os.path.expanduser(path), encoding="utf-8-sig") as f:
        return f.read().strip()


def _mail_cfg() -> dict:
    try:
        with open(os.path.join(os.path.dirname(memory.PATH), "config.json"), encoding="utf-8-sig") as f:  # %APPDATA%\\nimbus on Windows
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    m = cfg.get("mail") or {}
    if not (m.get("user") and m.get("password_file") and os.path.exists(os.path.expanduser(m["password_file"]))):
        raise NotSetUp("mail")
    host = m.get("imap") or {"gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com",
                             "outlook.com": "outlook.office365.com", "hotmail.com": "outlook.office365.com",
                             "live.com": "outlook.office365.com", "yahoo.com": "imap.mail.yahoo.com",
                             "icloud.com": "imap.mail.me.com", "zoho.com": "imap.zoho.com",
                             "zohomail.in": "imap.zoho.in"}.get(m["user"].split("@")[-1].lower(), "")
    if not host:
        raise NotSetUp("mail")
    return {"host": host, "user": m["user"], "password": _read_secret(m["password_file"])}


def mail_configured() -> bool:
    """True when the old IMAP app-password setup exists. Without it (and without a mailcal account), mail questions go to
    the signed-in webmail in the user's browser through the normal model path, not to a setup card."""
    try:
        _mail_cfg()
        return True
    except (NotSetUp, OSError, ValueError):
        return False


def _dec(s: str) -> str:
    try:
        return str(email.header.make_header(email.header.decode_header(s or ""))).strip()
    except Exception:  # noqa: BLE001
        return (s or "").strip()


def unread(sender: str = "", limit: int = 8) -> dict:
    c = _mail_cfg()
    box = imaplib.IMAP4_SSL(c["host"], timeout=10)
    try:
        box.login(c["user"], c["password"])
        box.select("INBOX", readonly=True)  # read-only: checking never marks anything as read
        crit = ["UNSEEN"] + (["FROM", f'"{sender}"'] if sender else [])
        _, data = box.search(None, *crit)
        ids = data[0].split()
        rows = []
        for i in reversed(ids[-limit:]):
            _, msg = box.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            h = email.message_from_bytes(msg[0][1])
            name, addr = email.utils.parseaddr(_dec(h.get("From", "")))
            rows.append(f"{name or addr}: {_dec(h.get('Subject', '(no subject)'))}")
    finally:
        try:
            box.logout()
        except Exception:  # noqa: BLE001
            pass
    who = f" from {sender}" if sender else ""
    if not ids:
        return {"say": f"No unread mail{who}", "card": {"type": "info", "icon": "mark_email_read", "title": "Inbox zero" if not sender else f"Nothing from {sender}",
                                                        "text": "No unread mail"}}
    say = f"{len(ids)} unread{who}. Latest: {rows[0]}"
    return {"say": say, "card": {"type": "notes", "title": f"{len(ids)} unread{who}", "items": rows, "icon": "mail"}}


def compose_url(to: str = "", subject: str = "", body: str = "") -> str:
    q = {"view": "cm", "fs": "1"}
    if to:
        q["to"] = to
    if subject:
        q["su"] = subject
    if body:
        q["body"] = body
    return "https://mail.google.com/mail/?" + urllib.parse.urlencode(q)


SETUP = {
    "calendar": ("Paste your calendar's secret iCal address", "Google Calendar: Settings, click your calendar, "
                 "\"Secret address in iCal format\". Outlook and Zoho have the same. Type or paste it here."),
    "mail": ("Mail needs a one-time setup", "Make an app password at your mail provider, save it in a file, and add "
             "\"mail\": {\"user\": \"you@gmail.com\", \"password_file\": \"<config folder>/mail-password\"} "
             "to config.json in the Nimbus config folder (~/.config/nimbus, or %APPDATA%\\nimbus on Windows)"),
}
