"""Data providers for the gallery widgets. Each is `fn(ctx, params) -> dict` and returns plain data (or {"error": ...}).
Actions are `fn(ctx, params, args) -> dict` and live in ACTIONS[provider][action_id]."""
from __future__ import annotations

import datetime as dt
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Callable

from . import adapters, content
from .store import Store


@dataclass
class Ctx:
    store: Store
    now: Callable[[], dt.datetime] = dt.datetime.now   # naive local time; tests pass a fixed clock
    state: dict = field(default_factory=dict)          # per-widget memory between refreshes (network deltas)


def _hm(t: dt.datetime, twelve: bool, seconds: bool) -> str:
    if twelve:
        s = t.strftime("%I:%M:%S %p" if seconds else "%I:%M %p")
        return s.lstrip("0")
    return t.strftime("%H:%M:%S" if seconds else "%H:%M")


# ---------------------------------------------------------------- clock

def clock(ctx: Ctx, p: dict) -> dict:
    now, zone = ctx.now(), str(p.get("timezone") or "").strip()
    if zone:
        try:
            from zoneinfo import ZoneInfo
            now = dt.datetime.now(ZoneInfo(zone)).replace(tzinfo=None)
        except Exception:  # noqa: BLE001  (unknown zone, or no tz database on Windows without tzdata)
            return {"error": f"Unknown time zone: {zone}"}
    return {"time": _hm(now, p.get("hours") == "12", bool(p.get("seconds"))),
            "date": f"{now:%A}, {now.day} {now:%B}", "zone": zone or "Local time"}


# ---------------------------------------------------------------- calendar agenda (a local .ics file)

def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        elif line:
            out.append(line)
    return out


def _ics_value(v: str):
    v = v.strip()
    if re.fullmatch(r"\d{8}", v):
        return dt.datetime.strptime(v, "%Y%m%d"), True
    m = re.fullmatch(r"(\d{8}T\d{6})(Z?)", v)
    if not m:
        return None, False
    t = dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    if m.group(2):  # UTC: show in local time
        t = t.replace(tzinfo=dt.timezone.utc).astimezone().replace(tzinfo=None)
    return t, False


def _unescape(s: str) -> str:
    return s.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def parse_ics(text: str) -> list[dict]:
    """Events as {title, start, allday, rrule}. Local/floating and UTC times; TZID times are read as local."""
    events, cur = [], None
    for line in _unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if cur and cur.get("start"):
                events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, _, val = line.partition(":")
            name = key.split(";")[0].upper()
            if name == "SUMMARY":
                cur["title"] = _unescape(val)
            elif name == "DTSTART":
                cur["start"], cur["allday"] = _ics_value(val)
            elif name == "RRULE":
                cur["rrule"] = dict(kv.split("=", 1) for kv in val.split(";") if "=" in kv)
    return events


def _occurrences(ev: dict, lo: dt.datetime, hi: dt.datetime) -> list[dt.datetime]:
    """Start times of an event inside [lo, hi). Simple repeats only: daily, weekly, monthly, yearly with INTERVAL, COUNT, UNTIL."""
    start, rule = ev["start"], ev.get("rrule")
    if not rule:
        return [start] if lo <= start < hi else []
    freq, step = rule.get("FREQ"), max(1, int(rule.get("INTERVAL", "1") or 1))
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    until = _ics_value(rule["UNTIL"])[0] if rule.get("UNTIL") else None
    out, n, cur = [], 0, start
    while cur < hi and n < 2000 and (count is None or n < count) and (until is None or cur <= until + dt.timedelta(days=1)):
        if cur >= lo:
            out.append(cur)
        n += 1
        if freq == "DAILY":
            cur = start + dt.timedelta(days=step * n)
        elif freq == "WEEKLY":
            cur = start + dt.timedelta(weeks=step * n)
        elif freq in ("MONTHLY", "YEARLY"):
            months = step * n * (12 if freq == "YEARLY" else 1)
            y, m = divmod(start.month - 1 + months, 12)
            try:
                cur = start.replace(year=start.year + y, month=m + 1)
            except ValueError:  # the 31st in a short month: skip that one
                cur = start.replace(year=start.year + y, month=m + 1, day=28)
        else:
            break
    return out


def _when(t: dt.datetime, allday: bool, today: dt.date, twelve: bool) -> str:
    d = t.date()
    day = "Today" if d == today else "Tomorrow" if d == today + dt.timedelta(days=1) else f"{t:%a} {t.day} {t:%b}"
    return f"{day} · all day" if allday else f"{day} · {_hm(t, twelve, False)}"


def calendar(ctx: Ctx, p: dict) -> dict:
    path = str(p.get("ics_path") or "").strip() or os.path.join(adapters.config_dir(), "calendar.ics")
    path = os.path.expanduser(path)
    if not os.path.isfile(path):
        return {"items": [], "hint": "Put a calendar export (.ics) at " + path + " or set its path in the widget."}
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            events = parse_ics(f.read())
    except OSError as e:
        return {"error": f"Cannot read the calendar file: {e.strerror or e}"}
    now = ctx.now()
    lo = now.replace(hour=0, minute=0, second=0, microsecond=0)
    hi = lo + dt.timedelta(days=max(1, int(p.get("days") or 7)))
    found = []
    for ev in events:
        for t in _occurrences(ev, lo, hi):
            if ev.get("allday") or t >= now - dt.timedelta(minutes=30):  # timed events already over drop off
                found.append((t, ev))
    found.sort(key=lambda x: x[0])
    twelve = p.get("hours") == "12"
    items = [{"id": f"{i}", "title": ev.get("title") or "(no title)", "sub": _when(t, bool(ev.get("allday")), now.date(), twelve)}
             for i, (t, ev) in enumerate(found[:max(1, int(p.get("limit") or 5))])]
    return {"items": items, "hint": "" if items else "Nothing coming up"}


# ---------------------------------------------------------------- weather

def weather(ctx: Ctx, p: dict) -> dict:
    try:
        c = adapters.weather(str(p.get("place") or "").strip())
    except Exception as e:  # noqa: BLE001  (offline, unknown city, or Nimbus needs to ask for the city first)
        return {"error": str(e) or "Weather is not available right now"}
    return {"place": c.get("place", ""), "temp": f"{c.get('temp', '?')}°", "cond": c.get("cond", ""),
            "icon": c.get("icon", "cloud"), "range": f"{c.get('low', '?')}° / {c.get('high', '?')}°",
            "extra": f"Feels like {c.get('feels', '?')}° · wind {c.get('wind', '?')} km/h"}


# ---------------------------------------------------------------- system monitor

def _gb(b: float) -> str:
    return f"{b / 2**30:.1f} GB"


def sysmon(ctx: Ctx, p: dict) -> dict:
    try:
        s = adapters.sysinfo()
    except adapters.Unsupported as e:
        return {"error": str(e)}
    out = {"cpu": s["cpu"], "cpu_text": f"{s['cpu']}%",
           "ram": round(100 * s["ram_used"] / s["ram_total"]), "ram_text": f"{_gb(s['ram_used'])} / {_gb(s['ram_total'])}",
           "disk": round(100 * s["disk_used"] / s["disk_total"]), "disk_text": f"{_gb(s['disk_total'] - s['disk_used'])} free"}
    if s.get("battery") is not None:
        out.update(battery=s["battery"], battery_text=f"{s['battery']}%")
    return out


# ---------------------------------------------------------------- now playing

def nowplaying(ctx: Ctx, p: dict) -> dict:
    try:
        c = adapters.media_now()
    except adapters.Unsupported as e:
        return {"error": str(e)}
    except Exception:  # noqa: BLE001  (RuntimeError "nothing is playing", a missing player service, ...)
        return {"title": "Nothing playing", "artist": "", "state": "", "buttons": []}
    return {"title": c.get("title") or "Unknown title", "artist": c.get("artist", ""),
            "state": "Playing" if c.get("playing") else "Paused",
            "buttons": [{"id": "previous", "label": "Previous", "action": "previous"},
                        {"id": "toggle", "label": "Pause" if c.get("playing") else "Play", "action": "toggle"},
                        {"id": "next", "label": "Next", "action": "next"}]}


def nowplaying_control(ctx: Ctx, p: dict, args: dict) -> dict:
    what = str(args.get("action") or args.get("id") or "")
    if what not in ("previous", "next", "toggle"):
        return {"ok": False, "error": "Unknown media action"}
    try:
        adapters.media_control(what)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}
    return {"ok": True}


# ---------------------------------------------------------------- todo list

def _todo_key(p: dict) -> str:
    return "todo:" + (re.sub(r"[^\w -]", "", str(p.get("list") or "")).strip() or "Tasks")


def todo(ctx: Ctx, p: dict) -> dict:
    items = ctx.store.data(_todo_key(p), [])
    items = [i for i in items if isinstance(i, dict) and i.get("id")]
    shown = sorted(items, key=lambda i: bool(i.get("done")))[:max(1, int(p.get("limit") or 6))]
    open_n = sum(1 for i in items if not i.get("done"))
    return {"title": str(p.get("list") or "Tasks"), "count": f"{open_n} to do" if open_n else "All done",
            "items": [{"id": i["id"], "title": i.get("title", ""), "checked": bool(i.get("done"))} for i in shown]}


def todo_add(ctx: Ctx, p: dict, args: dict) -> dict:
    text = " ".join(str(args.get("text") or "").split())[:200]
    if not text:
        return {"ok": False, "error": "Type the task first"}
    key = _todo_key(p)
    items = ctx.store.data(key, [])
    items.append({"id": uuid.uuid4().hex[:8], "title": text, "done": False})
    ctx.store.set_data(key, items)
    return {"ok": True}


def todo_toggle(ctx: Ctx, p: dict, args: dict) -> dict:
    key = _todo_key(p)
    items = ctx.store.data(key, [])
    for i in items:
        if i.get("id") == args.get("id"):
            i["done"] = not i.get("done")
            ctx.store.set_data(key, items)
            return {"ok": True}
    return {"ok": False, "error": "No such task"}


def todo_remove(ctx: Ctx, p: dict, args: dict) -> dict:
    key = _todo_key(p)
    items = ctx.store.data(key, [])
    kept = [i for i in items if i.get("id") != args.get("id")]
    if len(kept) == len(items):
        return {"ok": False, "error": "No such task"}
    ctx.store.set_data(key, kept)
    return {"ok": True}


def todo_clear_done(ctx: Ctx, p: dict, args: dict) -> dict:
    key = _todo_key(p)
    items = ctx.store.data(key, [])
    ctx.store.set_data(key, [i for i in items if not i.get("done")])
    return {"ok": True, "removed": sum(1 for i in items if i.get("done"))}


# ---------------------------------------------------------------- countdown

def countdown(ctx: Ctx, p: dict) -> dict:
    now = ctx.now()
    raw = str(p.get("date") or "").strip()
    label = str(p.get("label") or "").strip()
    if not raw:
        target = dt.datetime(now.year + 1, 1, 1)
        label = label or "New Year"
    else:
        try:
            target = dt.datetime.fromisoformat(raw)
        except ValueError:
            return {"error": "Date should look like 2027-03-14 or 2027-03-14 18:30"}
        if target.tzinfo is not None:  # "...Z" or "+05:30": compare in local time like everything else here
            target = target.astimezone().replace(tzinfo=None)
    label = label or "Countdown"
    secs = (target - now).total_seconds()
    if abs(secs) < 86400 and target.date() == now.date() and "T" not in raw and " " not in raw:
        big, sub = "Today", f"{target.day} {target:%B %Y}"
    elif secs >= 0:
        days, rest = divmod(int(secs), 86400)
        hours = rest // 3600
        big = f"{days} day{'s' if days != 1 else ''}" if days else f"{hours} h {rest % 3600 // 60} min"
        sub = f"until {target.day} {target:%B %Y}"
    else:
        days = int(-secs // 86400)
        big, sub = f"{days} day{'s' if days != 1 else ''} ago", f"since {target.day} {target:%B %Y}"
    return {"label": label, "big": big, "sub": sub}


# ---------------------------------------------------------------- quote / word of the day

def daily(ctx: Ctx, p: dict) -> dict:
    day = ctx.now().date().toordinal()
    if p.get("kind") == "word":
        w, d = content.WORDS[day % len(content.WORDS)]
        return {"kicker": "Word of the day", "text": w, "by": d}
    q, by = content.QUOTES[day % len(content.QUOTES)]
    return {"kicker": "Quote of the day", "text": q, "by": by}


# ---------------------------------------------------------------- quick launch

DEFAULT_LAUNCH = {"linux": "Browser | browser\nFiles | files\nTerminal | terminal",
                  "windows": "Browser | edge\nFiles | explorer\nTerminal | wt",
                  "darwin": "Browser | Safari\nFiles | Finder\nTerminal | Terminal"}


def launch_targets(p: dict) -> list[tuple[str, str]]:
    raw = str(p.get("buttons") or "").strip() or DEFAULT_LAUNCH[adapters.OS]
    out = []
    for line in raw.splitlines():
        label, sep, target = (x.strip() for x in line.partition("|"))
        if not sep:
            label, target = line.strip(), line.strip()
        if label and target:
            out.append((label[:24], target))
    return out[:8]


def quicklaunch(ctx: Ctx, p: dict) -> dict:
    return {"buttons": [{"id": str(i), "label": l, "action": "launch"} for i, (l, _) in enumerate(launch_targets(p))]}


def quicklaunch_open(ctx: Ctx, p: dict, args: dict) -> dict:
    """Only buttons the user configured can be launched, by position: a widget message cannot name any other command."""
    targets = launch_targets(p)
    try:
        label, target = targets[int(args.get("id"))]
    except (TypeError, ValueError, IndexError):
        return {"ok": False, "error": "No such button"}
    try:
        adapters.launch(target)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Could not open {label}: {e}"}
    return {"ok": True}


# ---------------------------------------------------------------- network speed

def _rate(bps: float) -> str:
    for unit, size in (("GB/s", 2**30), ("MB/s", 2**20), ("KB/s", 2**10)):
        if bps >= size:
            return f"{bps / size:.1f} {unit}"
    return f"{bps:.0f} B/s"


def netspeed(ctx: Ctx, p: dict) -> dict:
    try:
        rx, tx = adapters.net_counters()
    except adapters.Unsupported as e:
        return {"error": str(e)}
    t = ctx.now().timestamp()
    last = ctx.state.get("net")
    ctx.state["net"] = (t, rx, tx)
    if not last or t <= last[0] or rx < last[1] or tx < last[2]:  # first reading, or the counters reset
        return {"down": "–", "up": "–", "note": "Measuring…"}
    dtm = t - last[0]
    return {"down": _rate((rx - last[1]) / dtm), "up": _rate((tx - last[2]) / dtm), "note": ""}


PROVIDERS: dict[str, Callable] = {
    "clock": clock, "calendar": calendar, "weather": weather, "sysmon": sysmon, "nowplaying": nowplaying,
    "todo": todo, "countdown": countdown, "daily": daily, "quicklaunch": quicklaunch, "netspeed": netspeed,
}

ACTIONS: dict[str, dict[str, Callable]] = {
    "nowplaying": {"previous": nowplaying_control, "toggle": nowplaying_control, "next": nowplaying_control},
    "todo": {"add": todo_add, "toggle": todo_toggle, "remove": todo_remove, "clear_done": todo_clear_done},
    "quicklaunch": {"launch": quicklaunch_open},
}
