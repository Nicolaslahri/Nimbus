"""Notification center: Nimbus keeps a private log of the desktop notifications you get, ranks them, tells you what you
missed, and holds them quietly while a do-not-disturb rule is active.

Capture, behind small per-OS adapters:
  Linux    `dbus-monitor` on the session bus, watching org.freedesktop.Notifications.Notify (read only).
  Windows  UserNotificationListener through the `winrt` packages, where Windows grants access (it needs the user to
           allow "Notification access"; unpackaged apps often cannot get it, and then Nimbus says so).
  macOS    no public API: the center stays empty and says why. Nothing breaks.

Rules for this module:
  - It only READS notifications. It never invokes a notification action and has no way to reply or send anything;
    drafting a reply is the job of the normal assistant, which asks before sending.
  - The log holds message text, so it is kept in the state folder with owner-only permissions, capped in size and age.
  - Do-not-disturb here is Nimbus's own: held notifications are logged and summarised later. It does not hide the
    banners your desktop shows (use "turn on do not disturb" for that).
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
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

MAX_ITEMS = 500           # notifications kept
MAX_AGE = 7 * 86400       # seconds
PRIO_NAMES = {3: "urgent", 2: "important", 1: "normal", 0: "low"}


def _private_write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(tmp, 0o600)  # no-op on Windows; the profile folder is already per user
    except OSError:
        pass
    os.replace(tmp, path)


# ================================================================ ranking

URGENT = re.compile(r"\b(urgent|asap|emergency|security alert|verification code|one[- ]time (?:code|password)|otp|"
                    r"failed (?:login|sign[- ]?in)|suspicious|payment (?:failed|declined)|incoming call|missed call|"
                    r"critical|battery (?:is )?critically|low battery|fire|overdue)\b", re.I)
PEOPLE_APPS = ("whatsapp", "telegram", "signal", "discord", "slack", "teams", "messages", "element", "messenger",
               "thunderbird", "mail", "gmail", "outlook", "evolution", "calendar", "zoom", "skype", "sms", "kdeconnect")
LOW_APPS = ("spotify", "packagekit", "software", "discover", "update", "steam", "flatpak", "snap", "nimbus",
            "transmission", "qbittorrent", "nm-applet", "networkmanager", "blueman")
LOW_TEXT = re.compile(r"\b(\d+% off|sale|promo(?:tion)?|newsletter|update available|updates? (?:are )?available|"
                      r"download(?:ed| complete)|now playing|connected|disconnected)\b", re.I)
MENTION = re.compile(r"(@\w+|mentioned you|replied to|reacted|new message|is calling|invited you|reminder)", re.I)


def classify(app: str, summary: str, body: str = "", urgency: int = 1, category: str = "") -> int:
    """3 urgent, 2 important, 1 normal, 0 low. Plain rules, instant, no model."""
    text = f"{summary} {body}"
    a = (app or "").lower()
    cat = (category or "").lower()
    if urgency >= 2 or URGENT.search(text):
        return 3
    if urgency == 0 or any(x in a for x in LOW_APPS) or LOW_TEXT.search(text) or cat.startswith(("transfer", "device")):
        return 0
    if any(x in a for x in PEOPLE_APPS) or cat.startswith(("im", "email")) or MENTION.search(text):
        return 2
    return 1


_CODE_CONTEXT = re.compile(r"\b(?:code|otp|passcode|password|pin|one[- ]time|verification|security|2fa|token)\b", re.I)
_CODE_DIGITS = re.compile(r"\b(?:[A-Z]{1,3}-)?\d{3}[- ]?\d{3,5}\b|\b\d{4,8}\b")


def make_note(app: str, summary: str, body: str = "", urgency: int = 1, category: str = "",
              ts: float | None = None) -> dict:
    ts = time.time() if ts is None else ts
    clean = lambda s: re.sub(r"<[^>]+>", "", re.sub(r"\s+", " ", str(s or ""))).strip()  # noqa: E731
    app = clean(app) or "Unknown"
    summary, body = clean(summary), clean(body)
    if _CODE_CONTEXT.search(f"{summary} {body}"):  # the code and the words that give it away may sit in different fields
        summary, body = _CODE_DIGITS.sub("••••", summary), _CODE_DIGITS.sub("••••", body)
    return {"id": f"{int(ts * 1000)}-{abs(hash((app, summary, body))) % 10**6}", "ts": ts, "app": app,
            "summary": summary[:200], "body": body[:500], "prio": classify(app, summary, body, urgency, category),
            "held": "", "seen": False}


# ================================================================ do not disturb rules

DEFAULT_RULES = {"capture": True, "dnd_until": 0, "dnd": False, "quiet": None, "mute_apps": [], "vip_apps": [],
                 "allow_urgent": True}


class Rules:
    """Saved in the config folder as notification-rules.json (owner only)."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(CONFIG_DIR, "notification-rules.json")
        self.data = dict(DEFAULT_RULES)
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            self.data.update({k: v for k, v in saved.items() if k in DEFAULT_RULES})
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        _private_write(self.path, json.dumps(self.data, indent=1))

    @staticmethod
    def _minutes(hhmm: str) -> int:
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)

    def in_quiet_hours(self, now: dt.datetime) -> bool:
        q = self.data.get("quiet")
        if not q:
            return False
        try:
            s, e = self._minutes(q["start"]), self._minutes(q["end"])
        except (KeyError, ValueError, AttributeError):
            return False
        cur = now.hour * 60 + now.minute
        return (s <= cur < e) if s <= e else (cur >= s or cur < e)

    def quiet_now(self, now: dt.datetime) -> str:
        """Why notifications are being held right now, or ''."""
        if self.data.get("dnd"):
            return "do not disturb"
        if self.data.get("dnd_until", 0) > now.timestamp():
            return "do not disturb"
        if self.in_quiet_hours(now):
            return "quiet hours"
        return ""

    def holds(self, note: dict, now: dt.datetime) -> str:
        """'' to let a notification through, or the reason it is held."""
        app = note["app"].lower()
        if any(m.lower() in app for m in self.data["mute_apps"]):
            return "muted app"
        why = self.quiet_now(now)
        if not why:
            return ""
        if any(v.lower() in app for v in self.data["vip_apps"]):
            return ""
        if self.data["allow_urgent"] and note["prio"] >= 3:
            return ""
        return why


# ================================================================ the log

class Center:
    def __init__(self, path: str | None = None, rules: Rules | None = None) -> None:
        self.path = path or os.path.join(STATE, "notifications.json")
        self.rules = rules or Rules()
        self.lock = threading.RLock()
        self.items: list[dict] = []
        self.status = {"source": "", "ok": False, "why": "not started"}
        self.pending_clear = 0.0
        self.was_quiet = ""
        try:
            with open(self.path, encoding="utf-8") as f:
                self.items = [n for n in json.load(f) if isinstance(n, dict) and "ts" in n]
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        _private_write(self.path, json.dumps(self.items))

    def add(self, note: dict, now: dt.datetime | None = None) -> dict | None:
        """Record one notification; returns it, or None when capture is off or it is a repeat."""
        if not self.rules.data.get("capture", True):
            return None
        now = now or dt.datetime.fromtimestamp(note["ts"])
        with self.lock:
            for old in self.items[-8:]:  # the same banner twice within 3 s is one notification
                if (old["app"], old["summary"], old["body"]) == (note["app"], note["summary"], note["body"]) \
                        and abs(old["ts"] - note["ts"]) < 3:
                    return None
            note["held"] = self.rules.holds(note, now)
            self.items.append(note)
            cut = time.time() - MAX_AGE
            self.items = [n for n in self.items if n["ts"] >= cut][-MAX_ITEMS:]
            self.save()
        return note

    def unseen(self) -> list[dict]:
        with self.lock:
            return [n for n in self.items if not n["seen"]]

    def since(self, ts: float) -> list[dict]:
        with self.lock:
            return [n for n in self.items if n["ts"] >= ts]

    def mark_seen(self, notes: list[dict]) -> None:
        with self.lock:
            ids = {n["id"] for n in notes}
            for n in self.items:
                if n["id"] in ids:
                    n["seen"] = True
            self.save()

    def clear(self) -> int:
        with self.lock:
            n = len(self.items)
            self.items = []
            self.save()
            return n

    def tick(self, emit, now: dt.datetime | None = None) -> None:
        """Called every few seconds: when a quiet period ends, show what was held."""
        now = now or dt.datetime.now()
        why = self.rules.quiet_now(now)
        if self.was_quiet and not why:
            held = [n for n in self.unseen() if n["held"] and n["held"] != "muted app"]
            if held:
                emit("card", digest_card(held, f"Held while {self.was_quiet} was on"))
        self.was_quiet = why


# ================================================================ summaries

def _when(ts: float, now: float) -> str:
    d = dt.datetime.fromtimestamp(ts)
    if now - ts < 60:
        return "just now"
    if now - ts < 3600:
        return f"{int((now - ts) // 60)} min ago"
    return d.strftime("%H:%M") if d.date() == dt.datetime.fromtimestamp(now).date() else d.strftime("%a %H:%M")


def digest(notes: list[dict], now: float | None = None, limit: int = 6) -> tuple[str, list[str]]:
    """(spoken summary, card lines): most important first, grouped per app, counts for the rest."""
    now = time.time() if now is None else now
    if not notes:
        return "Nothing missed", []
    ranked = sorted(notes, key=lambda n: (-n["prio"], -n["ts"]))
    by_app: dict[str, list[dict]] = {}
    for n in ranked:
        by_app.setdefault(n["app"], []).append(n)
    lines: list[str] = []
    for app, ns in sorted(by_app.items(), key=lambda kv: (-kv[1][0]["prio"], -kv[1][0]["ts"])):
        top = ns[0]
        text = top["summary"] + (": " + top["body"] if top["body"] else "")
        extra = f" (+{len(ns) - 1} more)" if len(ns) > 1 else ""
        mark = "! " if top["prio"] >= 3 else ""
        lines.append(f"{mark}{app}: {text[:90]}{extra} · {_when(top['ts'], now)}")
    urgent = sum(1 for n in notes if n["prio"] >= 3)
    important = sum(1 for n in notes if n["prio"] == 2)
    low = sum(1 for n in notes if n["prio"] == 0)
    parts = [f"{len(notes)} notification{'s' if len(notes) != 1 else ''} from {len(by_app)} app{'s' if len(by_app) != 1 else ''}"]
    if urgent:
        parts.append(f"{urgent} urgent")
    if important:
        parts.append(f"{important} important")
    if low:
        parts.append(f"{low} low priority")
    say = ", ".join(parts)
    first = ranked[0]
    if first["prio"] >= 2:
        say += f". Top: {first['app']}, {first['summary']}"
    if len(lines) > limit:
        lines = lines[:limit] + [f"and {len(lines) - limit} more apps"]
    return say, lines


def digest_card(notes: list[dict], title: str = "") -> dict:
    say, lines = digest(notes)
    return {"type": "notes", "title": title or "What you missed", "items": lines, "icon": "notifications"}


# ================================================================ Linux: dbus-monitor parser

_HEADER = re.compile(r"^(method call|method return|signal|error)\b")


class DbusNotifyParser:
    """Turns `dbus-monitor` text into notifications. Feed it one line at a time; returns a note when one is complete."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.active = False
        self.strings: list[str] = []
        self.open_str: list[str] | None = None
        self.in_array = False
        self.arrays: list[list[str]] = []
        self.done = False

    def _finish(self) -> dict | None:
        note = None
        if self.active and len(self.strings) >= 4 and (self.strings[2] or self.strings[3]):
            hints = " ".join(self.arrays[1]) if len(self.arrays) > 1 else ""
            u = re.search(r'string "urgency"\s+variant\s+byte\s+(\d)', hints)
            c = re.search(r'string "category"\s+variant\s+string "([^"]*)"', hints)
            note = make_note(self.strings[0], self.strings[2], self.strings[3],
                             int(u.group(1)) if u else 1, c.group(1) if c else "")
        self.reset()
        return note

    def _close_string(self) -> None:
        if self.open_str is not None:
            text = "\n".join(self.open_str)
            self.strings.append(text[:-1] if text.endswith('"') else text)
            self.open_str = None

    def feed(self, line: str) -> dict | None:
        line = line.rstrip("\n")
        if _HEADER.match(line):
            note = self._finish()
            self.active = line.startswith("method call") and "member=Notify" in line \
                and "org.freedesktop.Notifications" in line
            return note
        if not self.active:
            return None
        s = line.strip()
        flat = line.startswith("   ") and not line.startswith("    ")
        if self.open_str is not None:
            if flat and re.match(r'(string "|array \[|uint32 |int32 )', s):
                self._close_string()
            else:
                self.open_str.append(line)
                return None
        if self.in_array:
            if flat and s == "]":
                self.in_array = False
            else:
                self.arrays[-1].append(s)
            return None
        if flat and s.startswith('string "'):
            body = s[len('string "'):]
            if body.endswith('"') and len(self.strings) < 3:
                self.strings.append(body[:-1])
            else:
                self.open_str = [body]  # the body (4th string) may continue on later lines; the next argument closes it
        elif flat and s.startswith("array ["):
            if s.endswith("]"):
                self.arrays.append([])
            else:
                self.arrays.append([])
                self.in_array = True
        elif flat and s.startswith("int32 "):
            self._close_string()
            if len(self.arrays) >= 2:
                return self._finish()
        return None


def _flush_pending(parser: DbusNotifyParser) -> dict | None:
    parser._close_string()
    return parser._finish()


# ================================================================ adapters

class Listener:
    """One capture source. start(on_note) runs it in a thread; status says whether it works and why not."""
    name = ""

    def start(self, on_note) -> dict:
        raise NotImplementedError

    def stop(self) -> None:
        pass


class DbusListener(Listener):
    name = "dbus"

    def __init__(self, popen=subprocess.Popen, which=None) -> None:
        import shutil
        self.popen = popen
        self.which = which or shutil.which
        self.proc = None

    def start(self, on_note) -> dict:
        exe = self.which("dbus-monitor")
        if not exe:
            return {"source": self.name, "ok": False, "why": "dbus-monitor is not installed"}
        try:
            self.proc = self.popen([exe, "--session", "interface='org.freedesktop.Notifications',member='Notify'"],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as e:
            return {"source": self.name, "ok": False, "why": str(e)}

        def pump():
            parser = DbusNotifyParser()
            for line in self.proc.stdout:
                note = parser.feed(line)
                if note:
                    on_note(note)
            tail = _flush_pending(parser)
            if tail:
                on_note(tail)
        threading.Thread(target=pump, daemon=True, name="nimbus-notify-dbus").start()
        return {"source": self.name, "ok": True, "why": ""}

    def stop(self) -> None:
        if self.proc:
            try:
                self.proc.terminate()
            except OSError:
                pass


def _winrt_fetch():
    """Real Windows reader. Returns a fetch() -> list of dicts, or raises RuntimeError(reason)."""
    try:
        from winrt.windows.ui.notifications import NotificationKinds  # type: ignore
        from winrt.windows.ui.notifications.management import UserNotificationListener, UserNotificationListenerAccessStatus  # type: ignore
        import asyncio
    except ImportError as e:
        raise RuntimeError("the 'winrt-Windows.UI.Notifications.Management' package is not installed") from e
    listener = UserNotificationListener.current

    async def _go():
        st = await listener.request_access_async()
        if st != UserNotificationListenerAccessStatus.ALLOWED:
            raise RuntimeError("Windows has not allowed notification access (Settings > Privacy > Notifications)")
        out = []
        for n in await listener.get_notifications_async(NotificationKinds.TOAST):
            try:
                texts = [t.text for t in n.notification.visual.bindings[0].get_text_elements()]
            except Exception:  # noqa: BLE001
                texts = []
            out.append({"key": n.id, "app": n.app_info.display_info.display_name,
                        "summary": texts[0] if texts else "", "body": " ".join(texts[1:]),
                        "ts": n.creation_time.timestamp() if hasattr(n.creation_time, "timestamp") else time.time()})
        return out

    def fetch():
        return asyncio.run(_go())
    fetch()  # probe once so a refusal is reported now, not silently every poll
    return fetch


class WindowsListener(Listener):
    name = "windows"

    def __init__(self, fetch_factory=_winrt_fetch, interval: float = 3.0) -> None:
        self.factory = fetch_factory
        self.interval = interval
        self.stopped = threading.Event()

    def start(self, on_note) -> dict:
        try:
            fetch = self.factory()
        except RuntimeError as e:
            return {"source": self.name, "ok": False, "why": str(e)}
        except Exception as e:  # noqa: BLE001
            return {"source": self.name, "ok": False, "why": f"{type(e).__name__}: {e}"}
        seen: set = set()

        def poll():
            first = True
            while not self.stopped.is_set():
                try:
                    for r in fetch():
                        if r["key"] in seen:
                            continue
                        seen.add(r["key"])
                        if first and time.time() - r.get("ts", 0) > 3600:
                            continue  # old toasts still in the action center from before Nimbus started
                        on_note(make_note(r["app"], r["summary"], r["body"], 1, "", r.get("ts")))
                except Exception:  # noqa: BLE001
                    pass
                first = False
                self.stopped.wait(self.interval)
        threading.Thread(target=poll, daemon=True, name="nimbus-notify-win").start()
        return {"source": self.name, "ok": True, "why": ""}

    def stop(self) -> None:
        self.stopped.set()


class NullListener(Listener):
    def __init__(self, name: str, why: str) -> None:
        self.name, self.why = name, why

    def start(self, on_note) -> dict:
        return {"source": self.name, "ok": False, "why": self.why}


def pick_listener(platform: str | None = None) -> Listener:
    p = platform or sys.platform
    if p.startswith("win"):
        return WindowsListener()
    if p == "darwin":
        return NullListener("macos", "macOS has no public way to read other apps' notifications")
    return DbusListener()


# ================================================================ running it

CENTER: Center | None = None
_LISTENER: Listener | None = None


def center() -> Center:
    global CENTER
    if CENTER is None:
        CENTER = Center()
    return CENTER


def held_since(ts: float) -> int:
    """How many notifications were held (quiet hours, do-not-disturb, focus) since ts. Muted apps are not counted: they were never meant to be seen."""
    try:
        return sum(1 for n in center().since(ts) if n.get("held") and n.get("held") != "muted app")
    except Exception:  # noqa: BLE001
        return 0


def start(emit, listener: Listener | None = None, tick_every: float = 5.0) -> dict:
    """Begin capturing. Safe to call anywhere: failures become a status, never an exception."""
    global _LISTENER
    c = center()
    try:
        if not c.rules.data.get("capture", True):
            c.status = {"source": "", "ok": False, "why": "capture is off"}
            return c.status
        _LISTENER = listener or pick_listener()
        c.status = _LISTENER.start(lambda n: c.add(n))
    except Exception as e:  # noqa: BLE001
        c.status = {"source": "", "ok": False, "why": f"{type(e).__name__}: {e}"}
        return c.status

    def loop():
        while True:
            time.sleep(tick_every)
            try:
                c.tick(emit)
            except Exception:  # noqa: BLE001
                pass
    threading.Thread(target=loop, daemon=True, name="nimbus-notify-tick").start()
    return c.status


# ================================================================ the words (installed into quick.py)

def _dur(text: str) -> int:
    """'an hour', '2 hours', '30 minutes', 'half an hour' -> seconds (0 when unclear)."""
    t = text.lower().strip()
    if re.search(r"half an? hour", t):
        return 1800
    m = re.search(r"(\d+(?:\.\d+)?|an?|one|two|three|four|five|six|seven|eight|ten)\s*(h(?:ou)?rs?|hours?|min(?:ute)?s?|m)\b", t)
    if not m:
        return 0
    words = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ten": 10}
    n = float(words.get(m.group(1), m.group(1)) if m.group(1) in words else m.group(1))
    return int(n * (3600 if m.group(2).startswith("h") else 60))


def _hhmm(text: str) -> str | None:
    m = re.match(r"^\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*$", text.strip(), re.I)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def _meeting_live() -> bool:
    """While a meeting is being recorded "what did I miss" means the meeting (meeting_notes), not the notification log."""
    try:
        import meeting_capture
        return bool(meeting_capture.active())
    except Exception:  # noqa: BLE001
        return False


def install(quick_module) -> None:
    """Add the notification phrases to quick's rule list (ahead of the generic do-not-disturb rule)."""
    import re as _re
    q = quick_module
    rules = [
        (r"^what(?:'s| is| did| have)?\s*i\s+miss(?:ed)?(?:\s+(?:in|over|during|for)\s+the\s+(?:last|past)\s+(.+?))?(?: while i was (?:away|out|gone|busy))?$"
         r"|^(?:did i|have i)\s+miss(?:ed)?\s+(?:anything|something)(?:\s+(?:in|over|during)\s+the\s+(?:last|past)\s+(.+?))?$"
         r"|^what happened while i was (?:away|out|gone|busy)$"
         r"|^(?:any|show|read|check|list)(?: me)?(?: my| the)?(?: new| unread| missed)?\s*notifications?(?:\s+(?:from|in)\s+the\s+(?:last|past)\s+(.+?))?$"
         r"|^(?:do i have|have i got)\s+(?:any\s+)?(?:new\s+)?notifications?$",
         lambda m: None if _meeting_live() else {"do": "notif_missed", "window": next((x for x in m.groups() if x), "")}),
        (r"^(?:do not disturb|dnd|silence (?:my )?notifications|quiet mode)\s+for\s+(.+)$",
         lambda m: {"do": "notif_dnd", "secs": _dur(m.group(1))} if _dur(m.group(1)) else None),
        (r"^(?:quiet hours|do not disturb|dnd)\s+(?:from\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s*(?:to|until|till|-)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)$",
         lambda m: {"do": "notif_quiet", "start": _hhmm(m.group(1)), "end": _hhmm(m.group(2))}
         if _hhmm(m.group(1)) and _hhmm(m.group(2)) else None),
        (r"^(?:(?:turn off|stop|disable|end|cancel) quiet hours|(?:turn off|stop|end) (?:nimbus )?(?:do not disturb|dnd) rules?)$",
         lambda m: {"do": "notif_quiet", "start": None, "end": None}),
        (r"^(?:mute|silence|hold|block)\s+(?:notifications\s+from|notifications\s+for)\s+(.+)$"
         r"|^(?:mute|silence)\s+(?!(?:my|the|all|these|those|any)\s+notifications$)(.+?)\s+notifications$",
         lambda m: {"do": "notif_mute", "app": next(x for x in m.groups() if x).strip(), "on": True}),
        # "notifications" must be in the phrase: a bare "unmute the mic" or "unmute sound" belongs to the device commands
        (r"^(?:unmute|unsilence|unblock)\s+notifications\s+from\s+(.+)$|^(?:unmute|unsilence|unblock)\s+(?!(?:my|the|all|these|those|any)\s+notifications$)(.+?)\s+notifications$",
         lambda m: {"do": "notif_mute", "app": next(x for x in m.groups() if x).strip(), "on": False}),
        (r"^(?:always allow|let through)\s+notifications\s+from\s+(.+)$|^(?:always allow|let through)\s+(.+?)\s+notifications$"
         r"|^(?:priority|vip) app\s+(.+)$",
         lambda m: {"do": "notif_vip", "app": next(x for x in m.groups() if x).strip(), "on": True}),
        (r"^(?:stop|disable|turn off)\s+(?:capturing|saving|logging|recording)\s+(?:my\s+)?notifications$",
         lambda m: {"do": "notif_capture", "on": False}),
        (r"^(?:start|enable|turn on)\s+(?:capturing|saving|logging|recording)\s+(?:my\s+)?notifications$",
         lambda m: {"do": "notif_capture", "on": True}),
        (r"^(?:clear|delete|erase|wipe)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+)?notifications(?: history| log)?$",
         lambda m: {"do": "notif_clear", "confirm": False}),
        (r"^(?:yes,?\s*)?(?:confirm|go ahead and)?\s*(?:yes,?\s*)?(?:clear|delete|erase|wipe)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+)?notifications$"
         r"|^yes,? (?:clear|delete) (?:them|notifications)$",
         lambda m: {"do": "notif_clear", "confirm": True}),
        (r"^notification (?:status|settings|rules)$",
         lambda m: {"do": "notif_status"}),
    ]
    for pat, fn in rules:
        q.RULES.insert(len([r for r in q.RULES if getattr(r[1], "_notif", False)]), (_re.compile(pat, _re.I), _tag(fn)))
    q.LABELS.update({"notif_missed": "Notifications", "notif_dnd": "Do not disturb", "notif_quiet": "Quiet hours",
                     "notif_mute": "Notifications", "notif_vip": "Notifications", "notif_capture": "Notifications",
                     "notif_clear": "Notifications", "notif_status": "Notifications"})


def _tag(fn):
    fn._notif = True
    return fn


def run(a: dict, emit=None, now: dt.datetime | None = None, c: Center | None = None) -> dict:
    """Do one notification command. Returns {"say", "card"} like quick's own commands."""
    c = c or center()
    now = now or dt.datetime.now()
    do = a["do"]
    r = c.rules
    info = lambda title, text, icon="notifications": {"say": title, "card": {"type": "info", "icon": icon, "title": title, "text": text}}  # noqa: E731
    if do == "notif_missed":
        if a.get("window"):
            secs = _dur(a["window"]) or 3600
            notes = c.since(now.timestamp() - secs)
            say, _ = digest(notes, now.timestamp())
            res = {"say": say, "card": digest_card(notes, f"Last {a['window']}")} if notes else info("Nothing missed", f"No notifications in the last {a['window']}.")
        else:
            notes = c.unseen()
            if not notes and not c.status.get("ok"):
                return info("I can't see notifications", c.status.get("why") or "capture is not running", "notifications_off")
            say, _ = digest(notes, now.timestamp())
            res = {"say": say, "card": digest_card(notes)} if notes else info("Nothing missed", "No new notifications.")
            c.mark_seen(notes)
        return res
    if do == "notif_dnd":
        r.data["dnd_until"] = now.timestamp() + a["secs"]
        r.save()
        until = dt.datetime.fromtimestamp(r.data["dnd_until"]).strftime("%H:%M")
        return info(f"Holding notifications until {until}",
                    "Nimbus logs them quietly and tells you what you missed. Urgent ones still come through. Desktop banners are unchanged.",
                    "notifications_paused")
    if do == "notif_quiet":
        if not a.get("start"):
            r.data["quiet"] = None
            r.data["dnd_until"] = 0
            r.data["dnd"] = False
            r.save()
            return info("Quiet hours off", "Nimbus no longer holds notifications.")
        r.data["quiet"] = {"start": a["start"], "end": a["end"]}
        r.save()
        return info(f"Quiet hours {a['start']} to {a['end']}", "Notifications in that window are held and summarised afterwards.", "bedtime")
    if do in ("notif_mute", "notif_vip"):
        key = "mute_apps" if do == "notif_mute" else "vip_apps"
        app = a["app"].strip().lower()
        lst = [x for x in r.data[key] if x != app]
        if a["on"]:
            lst.append(app)
        r.data[key] = lst
        r.save()
        verb = {("notif_mute", True): "Muting", ("notif_mute", False): "Unmuted", ("notif_vip", True): "Always allowing"}.get((do, a["on"]), "Updated")
        return info(f"{verb} {a['app']}", "Muted apps are still logged, but never shown as missed urgently." if do == "notif_mute" else "These always get through quiet hours.")
    if do == "notif_capture":
        r.data["capture"] = bool(a["on"])
        r.save()
        if not a["on"]:
            return info("Notification capture off", "Nimbus stops recording new notifications. Restart Nimbus to fully stop the listener; saved ones stay until you clear them.")
        return info("Notification capture on", "Restart Nimbus to start the listener.")
    if do == "notif_clear":
        n = len(c.items)
        if not a.get("confirm"):
            if not n:
                return info("Nothing saved", "The notification log is already empty.")
            c.pending_clear = time.time() + 60
            return info(f"Delete {n} saved notifications?", "This cannot be undone. Say \"yes, clear notifications\" within a minute to confirm.", "delete")
        if time.time() > c.pending_clear:
            return info("Not cleared", "Say \"clear notifications\" first, then confirm.", "delete")
        c.pending_clear = 0
        return info(f"Deleted {c.clear()} notifications", "The log is empty.", "delete")
    if do == "notif_status":
        q = r.data["quiet"]
        lines = [("Listening via " + c.status["source"]) if c.status.get("ok") else ("Not listening: " + (c.status.get("why") or "not started")),
                 f"{len(c.items)} saved, {len(c.unseen())} unseen",
                 f"Quiet hours: {q['start']} to {q['end']}" if q else "Quiet hours: none",
                 "Do not disturb: " + ("on" if r.quiet_now(now) == "do not disturb" else "off")]
        if r.data["mute_apps"]:
            lines.append("Muted: " + ", ".join(r.data["mute_apps"]))
        if r.data["vip_apps"]:
            lines.append("Always allowed: " + ", ".join(r.data["vip_apps"]))
        return {"say": lines[0], "card": {"type": "notes", "title": "Notifications", "items": lines, "icon": "notifications"}}
    raise ValueError(f"unknown notification command {do}")
