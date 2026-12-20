"""Smart breaks: eye (20-20-20), stretch/posture and water nudges that only run while you are actually working.

The engine (`Breaks`) is plain logic over three injected sources, so tests drive it with a fake clock:
  clock()   -> epoch seconds
  idle()    -> seconds since the last keyboard/mouse input, or None when this OS cannot tell
  context() -> a reason string when nudges must stay quiet (call, fullscreen, do not disturb), else ""

Time only counts toward a nudge while the user is active. Being idle (or the PC sleeping) for `idle_reset_min`
resets every timer, because walking away already was the break. A call, a fullscreen window, do-not-disturb, quiet
hours or a manual pause stop the clock without resetting it. "later" snoozes a nudge once (a second "later" is a
skip), "skip" drops it and stretches the next gap, "I drank a glass" logs water. Water has a daily goal and a streak.

OS adapters (`os_idle`, `os_context`) exist for Linux (Wayland/X11) and Windows; macOS falls back to the parts it can
do and otherwise assumes "active, no context", so nudges still work, just without the pauses it cannot see.
Settings live in <config dir>/breaks.json (chmod 600), progress in <state dir>/breaks.json.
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

import quick

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
KINDS = ("eye", "stretch", "water")
TICK = 20  # seconds between checks
PENDING_TTL = 15 * 60  # an unanswered nudge stops counting as "pending" after this long
KEEP_DAYS = 90
ML = {"glass": 250, "cup": 250, "bottle": 500, "ml": 1, "l": 1000, "liter": 1000, "litre": 1000}
WORDS = {"a": 1, "an": 1, "one": 1, "another": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "half": 0.5}

DEFAULTS = {
    "enabled": True,
    "eye": True, "stretch": True, "water": True,   # per-nudge toggles
    "eye_min": 20, "stretch_min": 45, "water_min": 60,  # base gap between nudges, in active minutes
    "idle_reset_min": 5,       # idle this long = you took a break: every timer restarts
    "cooldown_min": 5,         # never two nudges closer than this
    "snooze_min": 10,
    "quiet_start": "", "quiet_end": "",  # "22:00" / "08:00" (may wrap past midnight); empty = off
    "glass_ml": 250, "goal_ml": 2000,
    "day_start": 8, "day_end": 22,  # waking hours the water pace is measured over
    "notify": True,            # also send a desktop notification, not just the card in the bar
}

TEXT = {
    "eye": ("Eye break", "visibility", "Look at something 20 feet away for 20 seconds."),
    "stretch": ("Stretch", "self_improvement", "Stand up, roll your shoulders and fix your posture."),
    "water": ("Water", "water_drop", "Time for a glass of water."),
}


def _dir(base: str) -> str:
    os.makedirs(base, exist_ok=True)
    return base


def _read(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path: str, data, private: bool = False) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    if private and not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _sh(*cmd: str, timeout: float = 2) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _have(tool: str) -> bool:
    import shutil
    return shutil.which(tool) is not None


# ================================================================ OS adapters (each one never raises)

def os_idle() -> float | None:
    """Seconds since the last input, or None when this system gives no way to know."""
    try:
        if WIN:
            import ctypes

            class LII(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
            info = LII(ctypes.sizeof(LII), 0)
            if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
                return None
            return max(0.0, (ctypes.windll.kernel32.GetTickCount() - info.dwTime) / 1000.0)
        if MAC:
            m = re.search(r"HIDIdleTime\"\s*=\s*(\d+)", _sh("ioreg", "-c", "IOHIDSystem"))
            return int(m.group(1)) / 1e9 if m else None
        if "yes" in _sh("loginctl", "show-session", "self", "-p", "LockedHint", "--value").lower():
            return 1e9  # screen locked: away
        if _have("xprintidle"):
            v = _sh("xprintidle")
            if v.isdigit():
                return int(v) / 1000.0
        out = _sh("gdbus", "call", "--session", "--dest", "org.gnome.Mutter.IdleMonitor",
                  "--object-path", "/org/gnome/Mutter/IdleMonitor/Core",
                  "--method", "org.gnome.Mutter.IdleMonitor.GetIdletime")
        m = re.search(r"(\d+)", out)
        return int(m.group(1)) / 1000.0 if m else None
    except Exception:
        return None


CALL_APPS = re.compile(r"zoom|teams|discord|slack|skype|webex|jitsi|meet|signal|telegram|whatsapp|chrom|firefox|brave|webrtc|"
                       r"vesktop|element|facetime", re.I)
NOT_CALLS = re.compile(r"nimbus|python|whisper|speech|alsa plug-in|pipewire|arecord|parec|obs\b", re.I)


def _linux_in_call() -> bool:
    out = _sh("pactl", "list", "source-outputs") if _have("pactl") else ""
    for block in out.split("Source Output #")[1:]:
        if re.search(r"Corked:\s*yes", block):
            continue
        names = " ".join(re.findall(r'(?:application\.name|application\.process\.binary) = "([^"]*)"', block))
        if names and CALL_APPS.search(names) and not NOT_CALLS.search(names):
            return True
    return False


def _win_in_call() -> bool:
    import winreg
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    for sub in ("", "NonPackaged"):
        try:
            root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + ("\\" + sub if sub else ""))
        except OSError:
            continue
        i = 0
        while True:
            try:
                name = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(root, name) as k:
                    start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                    stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
            except OSError:
                continue
            if start and not stop and not NOT_CALLS.search(name):
                return True
    return False


def _linux_fullscreen() -> bool:
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and _have("hyprctl"):
        try:
            w = json.loads(_sh("hyprctl", "activewindow", "-j") or "{}")
            return bool(w.get("fullscreen"))
        except ValueError:
            return False
    if os.environ.get("SWAYSOCK") and _have("swaymsg"):
        try:
            def walk(n):
                if n.get("focused"):
                    return n.get("fullscreen_mode", 0) > 0
                return any(walk(c) for c in n.get("nodes", []) + n.get("floating_nodes", []))
            return walk(json.loads(_sh("swaymsg", "-t", "get_tree") or "{}"))
        except ValueError:
            return False
    if os.environ.get("DISPLAY") and _have("xdotool") and _have("xprop"):
        wid = _sh("xdotool", "getactivewindow")
        return "_NET_WM_STATE_FULLSCREEN" in _sh("xprop", "-id", wid, "_NET_WM_STATE") if wid else False
    return False


def _win_fullscreen() -> bool:
    import ctypes
    state = ctypes.c_int(0)
    if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) != 0:
        return False
    return state.value in (2, 3, 4)  # busy (fullscreen app), Direct3D fullscreen, presentation mode


def _linux_dnd() -> bool:
    if _have("caelestia"):
        return "true" in _sh("caelestia", "shell", "notifs", "isDndEnabled")
    if _have("makoctl"):
        return "do-not-disturb" in _sh("makoctl", "mode")
    if _have("swaync-client"):
        return "true" in _sh("swaync-client", "-D")
    if _have("dunstctl"):
        return "true" in _sh("dunstctl", "is-paused")
    if _have("gsettings"):
        return "false" in _sh("gsettings", "get", "org.gnome.desktop.notifications", "show-banners")
    return False


def _win_dnd() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\PushNotifications") as k:
            return winreg.QueryValueEx(k, "ToastEnabled")[0] == 0
    except OSError:
        return False


def os_context() -> str:
    """Why nudges must wait right now, or ''. Each check is guarded: a missing tool just means 'not detected'."""
    checks = ([("call", _win_in_call), ("fullscreen", _win_fullscreen), ("do not disturb", _win_dnd)] if WIN else
              [] if MAC else
              [("call", _linux_in_call), ("fullscreen", _linux_fullscreen), ("do not disturb", _linux_dnd)])
    for why, fn in checks:
        try:
            if fn():
                return why
        except Exception:
            pass
    return ""


# ================================================================ engine

def _hm(s: str) -> int | None:
    m = re.match(r"^\s*(\d{1,2})(?::(\d\d))?\s*(am|pm)?\s*$", str(s or ""), re.I)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    if ap == "am" and h == 12:
        h = 0
    return h * 60 + mi if h < 24 and mi < 60 else None


def _in_quiet(cfg: dict, when: dt.datetime) -> bool:
    a, b = _hm(cfg.get("quiet_start")), _hm(cfg.get("quiet_end"))
    if a is None or b is None or a == b:
        return False
    cur = when.hour * 60 + when.minute
    return a <= cur < b if a < b else (cur >= a or cur < b)


class Breaks:
    def __init__(self, clock=time.time, idle=os_idle, context=os_context, deliver=None,
                 cfg_path: str | None = None, state_path: str | None = None) -> None:
        self.clock, self.idle, self.context = clock, idle, context
        self.deliver = deliver or (lambda kind, text, info: None)
        self.cfg_path = cfg_path or os.path.join(_dir(quick.CONFIG_DIR), "breaks.json")
        self.state_path = state_path or os.path.join(_dir(quick.STATE), "breaks.json")
        self.lock = threading.RLock()
        self.cfg = dict(DEFAULTS, **{k: v for k, v in _read(self.cfg_path, {}).items() if k in DEFAULTS})
        st = _read(self.state_path, {})
        self.days: dict = st.get("days", {})
        self.mult: dict = {k: float(st.get("mult", {}).get(k, 1.0)) for k in KINDS}
        self.acc = {k: 0.0 for k in KINDS}       # active seconds since the last nudge/log of each kind
        self.last_tick: float | None = None
        self.last_nudge = -1e12
        self.pending: dict | None = None        # {"kind", "at", "snoozed"}
        self.snoozed_once = {k: False for k in KINDS}
        self.paused_until = 0.0
        self.paused_why = ""

    # ---- storage
    def save_cfg(self) -> None:
        _write(self.cfg_path, self.cfg, private=True)

    def save_state(self) -> None:
        cut = (dt.datetime.fromtimestamp(self.clock()) - dt.timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        self.days = {d: v for d, v in self.days.items() if d >= cut}
        _write(self.state_path, {"days": self.days, "mult": self.mult}, private=True)

    def today(self) -> dict:
        key = dt.datetime.fromtimestamp(self.clock()).strftime("%Y-%m-%d")
        return self.days.setdefault(key, {"water_ml": 0, "eye": 0, "stretch": 0, "skipped": 0})

    # ---- cadence
    def interval(self, kind: str) -> float:
        base = float(self.cfg.get(f"{kind}_min", DEFAULTS[f"{kind}_min"])) * 60
        base = max(base, 5 * 60)
        f = self.mult[kind]
        if kind == "water":  # adaptive: behind the day's pace -> sooner, well ahead -> later
            f *= {"behind": 0.75, "ahead": 1.4}.get(self.water_pace(), 1.0)
        return base * f

    def water_pace(self) -> str:
        goal = max(1, int(self.cfg["goal_ml"]))
        drunk = self.today()["water_ml"]
        now = dt.datetime.fromtimestamp(self.clock())
        s, e = self.cfg["day_start"], max(self.cfg["day_start"] + 1, self.cfg["day_end"])
        frac = min(1.0, max(0.0, ((now.hour + now.minute / 60) - s) / (e - s)))
        got = drunk / goal
        return "behind" if got < frac - 0.15 else "ahead" if got > frac + 0.15 else "on"

    def kind_on(self, kind: str) -> bool:
        if not (self.cfg["enabled"] and self.cfg.get(kind)):
            return False
        return not (kind == "water" and self.today()["water_ml"] >= self.cfg["goal_ml"])  # goal met: stop nagging

    def why_quiet(self) -> str:
        now = self.clock()
        if now < self.paused_until:
            return "paused"
        if _in_quiet(self.cfg, dt.datetime.fromtimestamp(now)):
            return "quiet hours"
        return self.context() or ""

    # ---- the clock
    def tick(self) -> str | None:
        """Advance by the time since the last tick. Returns the kind nudged, if any."""
        with self.lock:
            now = self.clock()
            last, self.last_tick = self.last_tick, now
            if last is None:
                return None
            dt_s = now - last
            if self.pending and now - self.pending["at"] > PENDING_TTL:
                self.pending = None
            idle = self.idle()
            if dt_s > max(180, TICK * 6) or (idle is not None and idle >= self.cfg["idle_reset_min"] * 60):
                self.acc = {k: 0.0 for k in KINDS}  # asleep or away: that was the break
                self.snoozed_once = {k: False for k in KINDS}
                self.pending = None
                return None
            self.paused_why = self.why_quiet()
            if self.paused_why or (idle is not None and idle >= 90):
                return None  # time stops, nothing resets
            for k in KINDS:
                if self.kind_on(k):
                    self.acc[k] += dt_s
            if now - self.last_nudge < self.cfg["cooldown_min"] * 60:
                return None
            due = [(self.acc[k] / self.interval(k), k) for k in KINDS if self.kind_on(k) and self.acc[k] >= self.interval(k)]
            if not due:
                return None
            kind = max(due)[1]
            self._fire(kind, now)
            return kind

    def _fire(self, kind: str, now: float) -> None:
        self.acc[kind] = 0.0
        self.last_nudge = now
        self.pending = {"kind": kind, "at": now, "snoozed": self.snoozed_once[kind]}
        text = TEXT[kind][2]
        if kind == "water":
            d = self.today()["water_ml"]
            text = f"Time for a glass of water. {self.glasses(d)} of {self.glasses(self.cfg['goal_ml'])} glasses today."
        info = {"title": TEXT[kind][0], "icon": TEXT[kind][1], "snooze_left": not self.pending["snoozed"], "kind": kind, "at": now}
        if kind == "water":  # the bloom card draws a glass filled to today's level, so it needs the numbers, not just the sentence
            gl = max(1, self.cfg["glass_ml"])
            info["cups"], info["goal"] = round(self.today()["water_ml"] / gl, 2), round(self.cfg["goal_ml"] / gl, 2)
        elif kind == "eye":
            info["seconds"] = 20
        self.deliver(kind, text, info)

    def glasses(self, ml: float) -> str:
        g = ml / max(1, self.cfg["glass_ml"])
        return str(int(g)) if abs(g - round(g)) < 0.05 else f"{g:.1f}"

    # ---- answers to a nudge
    def has_pending(self) -> bool:
        with self.lock:
            return bool(self.pending) and self.clock() - self.pending["at"] <= PENDING_TTL

    def snooze(self) -> str:
        with self.lock:
            p = self.pending
            if not p:
                return "No break reminder to snooze"
            k = p["kind"]
            if self.snoozed_once[k]:  # already snoozed once: a second "later" means skip
                return self.skip()
            self.snoozed_once[k] = True
            self.acc[k] = max(0.0, self.interval(k) - self.cfg["snooze_min"] * 60)
            self.pending = None
            return f"Okay, {TEXT[k][0].lower()} again in {self.cfg['snooze_min']} minutes"

    def skip(self) -> str:
        with self.lock:
            p = self.pending
            if not p:
                return "No break reminder to skip"
            k = p["kind"]
            self.acc[k] = 0.0
            self.snoozed_once[k] = False
            self.mult[k] = min(2.0, self.mult[k] * 1.25)  # skipped nudges come a bit less often
            self.today()["skipped"] += 1
            self.pending = None
            self.save_state()
            return f"Skipped. I'll ask less often about {TEXT[k][0].lower()}"

    def log_water(self, ml: float) -> str:
        with self.lock:
            d = self.today()
            d["water_ml"] = int(d["water_ml"] + ml)
            self.acc["water"] = 0.0
            self.snoozed_once["water"] = False
            self.mult["water"] = max(1.0, self.mult["water"] * 0.8)
            if self.pending and self.pending["kind"] == "water":
                self.pending = None
            self.save_state()
            goal = self.cfg["goal_ml"]
            if d["water_ml"] >= goal:
                s = self.streak()
                return f"Logged. Daily water goal reached, {s} day streak" if s > 1 else "Logged. Daily water goal reached"
            return f"Logged. {self.glasses(d['water_ml'])} of {self.glasses(goal)} glasses today"

    def log_break(self, kind: str) -> str:
        with self.lock:
            self.today()[kind] += 1
            self.acc[kind] = 0.0
            self.snoozed_once[kind] = False
            self.mult[kind] = max(1.0, self.mult[kind] * 0.8)
            if self.pending and self.pending["kind"] == kind:
                self.pending = None
            self.save_state()
            return f"Nice. {self.today()[kind]} {TEXT[kind][0].lower()}{'s' if self.today()[kind] != 1 else ''} today"

    # ---- stats
    def streak(self) -> int:
        """Days in a row the water goal was met. Today counts once it is met; otherwise the run up to yesterday."""
        goal = self.cfg["goal_ml"]
        day = dt.datetime.fromtimestamp(self.clock()).date()
        if self.days.get(day.isoformat(), {}).get("water_ml", 0) < goal:
            day -= dt.timedelta(days=1)
        n = 0
        while self.days.get(day.isoformat(), {}).get("water_ml", 0) >= goal:
            n += 1
            day -= dt.timedelta(days=1)
        return n

    def brief_line(self) -> str:
        """One line for the daily brief: yesterday's totals and the streak. '' when there is nothing to say."""
        with self.lock:
            if not self.cfg["enabled"]:
                return ""
            y = (dt.datetime.fromtimestamp(self.clock()).date() - dt.timedelta(days=1)).isoformat()
            d = self.days.get(y)
            if not d:
                return ""
            bits = []
            if self.cfg["water"]:
                bits.append(f"water {self.glasses(d['water_ml'])}/{self.glasses(self.cfg['goal_ml'])} glasses")
            if self.cfg["eye"] and d.get("eye"):
                bits.append(f"{d['eye']} eye break{'s' if d['eye'] != 1 else ''}")
            if self.cfg["stretch"] and d.get("stretch"):
                bits.append(f"{d['stretch']} stretch{'es' if d['stretch'] != 1 else ''}")
            s = self.streak()
            line = "Yesterday: " + ", ".join(bits) if bits else ""
            if s >= 2 and self.cfg["water"]:
                line += f"{'. ' if line else ''}{s} day water streak"
            return line

    def status(self) -> tuple[str, str]:
        with self.lock:
            d = self.today()
            why = self.why_quiet() if self.cfg["enabled"] else "off"
            title = f"{self.glasses(d['water_ml'])} of {self.glasses(self.cfg['goal_ml'])} glasses"
            lines = [f"Eye breaks {d['eye']}, stretches {d['stretch']} today", f"Water streak: {self.streak()} days"]
            if why:
                lines.append(f"Nudges waiting: {why}")
            return title, ". ".join(lines)

    # ---- settings
    def set_toggle(self, what: str, on: bool) -> str:
        with self.lock:
            if what == "all":
                self.cfg["enabled"] = on
            else:
                self.cfg[what] = on
                if on:
                    self.cfg["enabled"] = True
            self.save_cfg()
            name = "Break reminders" if what == "all" else f"{TEXT[what][0]} reminders"
            return f"{name} {'on' if on else 'off'}"

    def set_quiet(self, a: str | None, b: str | None) -> str:
        with self.lock:
            if a is None:
                self.cfg["quiet_start"] = self.cfg["quiet_end"] = ""
                self.save_cfg()
                return "Quiet hours off"
            if _hm(a) is None or _hm(b) is None:
                raise ValueError("I didn't get those times")
            self.cfg["quiet_start"], self.cfg["quiet_end"] = f"{_hm(a) // 60:02d}:{_hm(a) % 60:02d}", f"{_hm(b) // 60:02d}:{_hm(b) % 60:02d}"
            self.save_cfg()
            return f"Quiet hours {self.cfg['quiet_start']} to {self.cfg['quiet_end']}"

    def set_goal(self, ml: int) -> str:
        with self.lock:
            self.cfg["goal_ml"] = max(250, min(8000, int(ml)))
            self.save_cfg()
            return f"Water goal {self.glasses(self.cfg['goal_ml'])} glasses"

    def pause(self, secs: float) -> str:
        with self.lock:
            self.paused_until = self.clock() + secs if secs > 0 else 0.0
            return "Break reminders paused" if secs > 0 else "Break reminders back on"


# ================================================================ words -> actions (called from quick.py)

NUM = r"(a|an|one|another|two|three|four|five|six|half|\d+(?:\.\d+)?)"
UNIT = r"(glass(?:es)?|cups?|bottles?|ml|millilit(?:er|re)s?|lit(?:er|re)s?|l)"
NOUN = {"eye": "eye", "eyes": "eye", "stretch": "stretch", "stretching": "stretch", "posture": "stretch",
        "water": "water", "hydration": "water", "break": "all", "breaks": "all", "all": "all"}


def _amount(n: str | None, unit: str | None) -> float:
    q = float(WORDS.get((n or "a").lower(), n if n and n[0].isdigit() else 1))
    u = (unit or "glass").lower()
    u = ("ml" if u.startswith("milli") else "liter" if u.startswith("lit") or u == "l" else
         "glass" if u.startswith("glass") else "cup" if u.startswith("cup") else "bottle" if u.startswith("bottle") else u)
    return q * ML.get(u, 250)


def parse(text: str) -> dict | None:
    """Turn a phrase into {"do": "breaks", ...} or None. Only claims phrases that are clearly about breaks or water."""
    t = text.strip().lower()
    m = re.match(rf"^(?:i\s+)?(?:just\s+|have\s+)?(?:drank|had|finished|downed|drunk)\s+(?:{NUM}\s+)?{UNIT}(?:\s+of\s+water)?$", t)
    if m:
        return {"do": "breaks", "act": "water", "ml": _amount(m.group(1), m.group(2))}
    if re.match(r"^(?:i\s+)?(?:just\s+)?(?:drank|had|finished)\s+(?:some\s+|my\s+)?water$|^(?:log|add)\s+(?:a\s+)?(?:glass of\s+)?water$", t):
        return {"do": "breaks", "act": "water", "ml": None}
    m = re.match(rf"^(?:log|add)\s+{NUM}?\s*{UNIT}(?:\s+of\s+water)?$", t)
    if m and (m.group(1) or m.group(2)):
        return {"do": "breaks", "act": "water", "ml": _amount(m.group(1), m.group(2))}
    if re.match(r"^i\s+(?:just\s+)?(?:stretched|did (?:a|my|some) (?:stretch(?:es|ing)?|posture check)|took (?:a|my) (?:stretch )?break)$", t):
        return {"do": "breaks", "act": "done", "kind": "stretch"}
    if re.match(r"^i\s+(?:just\s+)?(?:rested my eyes|looked away|did (?:a|my) (?:eye|20[- ]20[- ]20) break|took an eye break)$", t):
        return {"do": "breaks", "act": "done", "kind": "eye"}
    if re.match(r"^(?:later|snooze(?: (?:it|that|this|the (?:break|reminder|nudge)))?|not now|remind me later)$", t):
        return {"do": "breaks", "act": "snooze"}
    if re.match(r"^skip(?: (?:it|that|this|the (?:break|reminder|nudge|stretch)))?$", t):
        return {"do": "breaks", "act": "skip"}
    m = re.match(r"^(?:turn|switch)\s+(on|off)\s+(?:the\s+|my\s+)?(eye|eyes|stretch|stretching|posture|water|hydration|break|breaks|all)"
                 r"(?:\s+(?:breaks?|reminders?|nudges?))*$|^(enable|disable)\s+(?:the\s+|my\s+)?(eye|eyes|stretch|stretching|posture|water|hydration|break|breaks|all)"
                 r"(?:\s+(?:breaks?|reminders?|nudges?))*$", t)
    if m:
        on = (m.group(1) or m.group(3)) in ("on", "enable")
        return {"do": "breaks", "act": "toggle", "what": NOUN[m.group(2) or m.group(4)], "on": on}
    m = re.match(r"^(?:set\s+)?quiet hours\s+(?:from\s+)?(\d{1,2}(?::\d\d)?\s*(?:am|pm)?)\s*(?:to|until|till|-)\s*(\d{1,2}(?::\d\d)?\s*(?:am|pm)?)$", t)
    if m:
        return {"do": "breaks", "act": "quiet", "a": m.group(1), "b": m.group(2)}
    if re.match(r"^(?:turn off |clear |no )quiet hours$", t):
        return {"do": "breaks", "act": "quiet", "a": None, "b": None}
    m = re.match(r"^set (?:my )?water goal (?:to )?(\d+(?:\.\d+)?)\s*(glasses|glass|ml|l|liters|litres)?$", t)
    if m:
        unit = m.group(2) or "glass"
        return {"do": "breaks", "act": "goal", "unit": unit, "n": float(m.group(1))}
    m = re.match(r"^(?:pause|mute|silence)\s+(?:my\s+)?(?:breaks|nudges|break reminders|reminders)(?:\s+for\s+(\d+)\s*(min|mins|minutes|hours?|h))?$", t)
    if m:
        n = int(m.group(1) or 60)
        return {"do": "breaks", "act": "pause", "secs": n * (3600 if (m.group(2) or "min").startswith("h") else 60)}
    if re.match(r"^(?:resume|unpause)\s+(?:my\s+)?(?:breaks|nudges|break reminders)$", t):
        return {"do": "breaks", "act": "pause", "secs": 0}
    if re.match(r"^(?:how (?:much|many)(?: water| glasses)?.*(?:drunk|drank|had|today)|(?:water|break|hydration) (?:status|stats|streak)|"
                r"how am i doing(?: on (?:water|breaks))?|what(?:'s| is) my water streak)$", t):
        return {"do": "breaks", "act": "status"}
    return None


ENGINE: Breaks | None = None


def engine() -> Breaks:
    global ENGINE
    if ENGINE is None:
        ENGINE = Breaks(deliver=_deliver_default)
    return ENGINE


_EMIT = lambda ev, data: None  # noqa: E731


def _deliver_default(kind: str, text: str, info: dict) -> None:
    card = {"type": "info", "icon": info["icon"], "title": info["title"],
            "text": text + ("  Say \"later\" or \"skip\"." if kind else "")}
    for k in ("kind", "at", "snooze_left", "cups", "goal", "seconds"):  # the bloom card's figure and buttons read these
        if k in info:
            card[k] = info[k]
    _EMIT("card", card)
    if engine().cfg.get("notify"):
        try:
            if WIN:
                import winsys
                winsys.toast(info["title"], text)
            elif _have("notify-send"):
                subprocess.Popen(["notify-send", "-a", "Nimbus", info["title"], text])
        except Exception:
            pass


def start(emit) -> Breaks:
    """Called once by the daemon: nudges arrive as cards through `emit`. Safe to call twice."""
    global _EMIT
    _EMIT = emit
    eng = engine()
    if getattr(eng, "_thread", None) is None:
        def loop():
            while True:
                time.sleep(TICK)
                try:
                    eng.tick()
                except Exception:
                    pass
        eng._thread = threading.Thread(target=loop, daemon=True)
        eng._thread.start()
    return eng


def match(text: str) -> dict | None:
    """Rule hook for quick.py. 'later' and 'skip' only count while a nudge is waiting for an answer."""
    a = parse(text)
    if a and a["act"] in ("snooze", "skip") and not engine().has_pending():
        return None
    return a


def handle(a: dict, emit=None) -> dict | str:
    e = engine()
    act = a["act"]
    if act == "water":
        ml = a.get("ml") or e.cfg["glass_ml"]
        return e.log_water(ml)
    if act == "done":
        return e.log_break(a["kind"])
    if act == "snooze":
        return e.snooze()
    if act == "skip":
        return e.skip()
    if act == "toggle":
        return e.set_toggle(a["what"], a["on"])
    if act == "quiet":
        return e.set_quiet(a["a"], a["b"])
    if act == "goal":
        n, unit = a["n"], a["unit"]
        return e.set_goal(n * (e.cfg["glass_ml"] if unit.startswith("glass") else 1000 if unit.startswith(("l", "lit")) and unit != "ml" else 1))
    if act == "pause":
        return e.pause(a["secs"])
    title, text = e.status()
    return {"say": f"{title} today. {text}", "card": {"type": "info", "icon": "water_drop", "title": title, "text": text}}
