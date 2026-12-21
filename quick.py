"""Instant commands: the everyday things people ask an assistant, done without a model (~10-300 ms).

match(text) -> (say, args) or None. run(args, emit) does it and returns a result line; emit("card", {...}) shows a
card in the bar (weather, timer, now playing, system, calculation, conversion, screenshot, reminder, notes, info).

Every command checks which tools this machine has, so the same words work on any Linux desktop; a Windows branch
sits beside the Linux one where it is cheap to add.
"""
from __future__ import annotations

import ast
import ctypes
import datetime as dt
import json
import math
import operator
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

import finance_insights
import accessibility
import clipboard_hist
import devtools
import filecmds
import hinglish
import focus as focus_mod
import homeassistant
import imageprep
import inbox
import integrations
import mailcal
import mediactl
import media_cmd
import tasks_notes
import journal
import memory
import notes
import phone_link as phone  # the KDE Connect module (the phone/ package is the remote-access gateway)
import stickies
import reminders
import screenshots
import memory_review
import scamcheck

import schedule_prompts
import win_models
import win_store

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:  # config (and memory) in %APPDATA%\\nimbus, state in %LOCALAPPDATA%\\nimbus\\state
    CONFIG_DIR = win_store.config_dir()  # NIMBUS_CONFIG / NIMBUS_DATA override these (docs/WINDOWS.md)
    STATE = win_store.state_dir()
elif sys.platform == "darwin":  # macOS groundwork: see macsys.py and docs/MACOS.md
    CONFIG_DIR = win_store.config_dir() if (win_store.data_root() or os.environ.get("NIMBUS_CONFIG")) else \
        os.path.join(HOME, "Library", "Application Support", "nimbus")
    STATE = win_store.state_dir() if win_store.data_root() else os.path.join(CONFIG_DIR, "state")
else:
    CONFIG_DIR = win_store.config_dir()
    STATE = win_store.state_dir()
UA = {"User-Agent": "Nimbus desktop assistant"}


NeedConfirm = devtools.NeedConfirm  # nimbusd asks the user, then runs the command again with approval


class Declined(ValueError):
    """The user said no to a question Nimbus asked before doing something; nothing is done and the question is dropped."""


class NeedInfo(Exception):
    """A command needs something only the user can tell: Nimbus asks, saves the answer, and runs the command again."""

    def __init__(self, question: str, slot: str, then: dict, hint: str = "") -> None:
        super().__init__(question)
        self.question, self.slot, self.then, self.hint = question, slot, then, hint


def tf(fmt: str) -> str:
    """strftime format that also works on Windows, which spells "no leading zero" %# instead of %-."""
    return win_store.tf(fmt)


def have(tool: str) -> bool:
    return shutil.which(tool) is not None


def sh(*cmd: str, timeout: float = 6) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def get_json(url: str, timeout: float = 6):
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout))


NUM_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve "
                                         "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
NUM_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90, "a": 1, "an": 1, "half an": 0.5,
                  "half a": 0.5, "a couple of": 2, "a few": 3})


def num(s: str) -> float:
    s = s.strip().lower()
    if s in NUM_WORDS:
        return float(NUM_WORDS[s])
    return float(s.replace(",", ""))


# ================================================================ time, timers, reminders

UNIT_S = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "m": 60, "min": 60, "mins": 60, "minute": 60,
          "minutes": 60, "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600}
DUR = r"((?:\d+(?:[.,]\d+)?|half an|half a|a couple of|a few|an|a|[a-z]+)\s*(?:s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)" \
      r"(?:\s*(?:and\s+)?(?:\d+|[a-z]+)\s*(?:s|secs?|seconds?|m|mins?|minutes?))?)"


def seconds_of(text: str) -> float | None:
    total, found = 0.0, False
    for n, u in re.findall(r"(\d+(?:[.,]\d+)?|half an|half a|a couple of|a few|an|a|[a-z]+)\s*"
                           r"(s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)\b", text.lower()):
        try:
            total += num(n) * UNIT_S[u]
            found = True
        except (ValueError, KeyError):
            continue
    return total if found and total > 0 else None


def clock_of(text: str) -> dt.datetime | None:
    """'6pm', '6:30 pm', '18:30', 'noon' -> the next such time."""
    t = text.lower().strip()
    now = dt.datetime.now()
    if t in ("noon", "midday"):
        h, m = 12, 0
    elif t == "midnight":
        h, m = 0, 0
    else:
        mm = re.match(r"^(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$", t)
        if not mm:
            return None
        h, m = int(mm.group(1)), int(mm.group(2) or 0)
        ap = (mm.group(3) or "").replace(".", "")
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        elif not ap and h < 12 and dt.datetime(now.year, now.month, now.day, h, m) < now:
            h += 12  # "at 6" in the evening means 18:00
    if h > 23 or m > 59:
        return None
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at if at > now else at + dt.timedelta(days=1)


def human(secs: float) -> str:
    secs = int(round(secs))
    h, r = divmod(secs, 3600)
    m, s = divmod(r, 60)
    parts = [f"{h} h" if h else "", f"{m} min" if m else "", f"{s} s" if s and not h else ""]
    return " ".join(p for p in parts if p) or "0 s"


class Timers:
    """Timers and reminders that survive a restart (kept in ~/.local/state/nimbus/timers.json)."""

    def __init__(self) -> None:
        self.path = os.path.join(STATE, "timers.json")
        self.items: list[dict] = []
        self.rung: dict[str, dict] = {}      # id -> {kind, label} of what rang lately, so a Snooze can ring it again
        self.lock = threading.Lock()
        self.emit = lambda ev, data: None
        try:
            self.items = [t for t in win_store.read_json(self.path, []) if t.get("paused") or t["at"] > time.time() - 60]
        except (TypeError, KeyError):
            pass
        threading.Thread(target=self._loop, daemon=True).start()

    def save(self) -> None:
        try:
            win_store.write_json_atomic(self.path, self.items)
        except OSError:  # a timer still runs this session if the disk is busy
            pass

    def add(self, kind: str, at: float, label: str) -> dict:
        t = {"id": f"t{time.time_ns()}", "kind": kind, "at": at, "start": time.time(), "label": label}
        with self.lock:
            self.items.append(t)
            self.save()
        return t

    def cancel(self, which: str = "") -> list[dict]:
        with self.lock:
            hit = [t for t in self.items if not which or which.lower() in t["label"].lower() or which == t["kind"]]
            if not which and hit:
                hit = [min(hit, key=lambda t: t["at"])]
            self.items = [t for t in self.items if t not in hit]
            self.save()
        return hit

    def _loop(self) -> None:
        while True:
            time.sleep(0.5)
            now = time.time()
            with self.lock:
                due = [t for t in self.items if t["at"] <= now and not t.get("paused")]
                if due:
                    self.items = [t for t in self.items if t not in due]
                    self.save()
            for t in due:
                self.ring(t)

    def find(self, tid: str) -> dict | None:
        return next((t for t in self.items if t["id"] == tid), None)

    def pause(self, tid: str) -> dict | None:
        """Freeze a running timer (the bloom's Pause). The time left is kept; nothing rings while it is paused."""
        with self.lock:
            t = self.find(tid)
            if not t or t.get("paused"):
                return t
            t["paused"] = True
            t["left"] = max(0.0, t["at"] - time.time())
            self.save()
            return t

    def resume(self, tid: str) -> dict | None:
        with self.lock:
            t = self.find(tid)
            if not t or not t.get("paused"):
                return t
            t["at"] = time.time() + float(t.pop("left", 0) or 0)
            t.pop("paused", None)
            self.save()
            return t

    def snooze(self, tid: str, secs: float = 300) -> dict | None:
        """Ring a timer that just finished again later: a new timer with the same label (the old one is gone)."""
        old = self.rung.get(tid)
        if not old:
            return None
        return self.add(old["kind"], time.time() + secs, old["label"])

    @staticmethod
    def card_for(t: dict, total: float | None = None) -> dict:
        """The timer card: `ends` is when it rings, or (paused) `left` seconds are frozen."""
        total = total if total is not None else max(1.0, t["at"] - t.get("start", t["at"]))
        card = {"type": "timer", "id": t["id"], "label": t["label"] or "Timer", "ends": t["at"], "total": total}
        if t.get("paused"):
            card.update(paused=True, left=t.get("left", 0))
        return card

    def ring(self, t: dict) -> None:
        title = "Timer done" if t["kind"] == "timer" else "Reminder"
        body = t["label"] or ("Your timer is up" if t["kind"] == "timer" else "")
        notify(title, body)
        sound("alarm-clock-elapsed")
        self.rung[t["id"]] = {"kind": t["kind"], "label": t["label"]}
        if len(self.rung) > 8:
            self.rung.pop(next(iter(self.rung)))
        self.emit("card", {"type": "ring", "kind": t["kind"], "label": body, "name": t["label"], "id": t["id"], "snooze": True,
                           "created": t.get("start")})
        self.emit("say", f"{title}: {body}" if body else title)


TIMERS = Timers()
REMINDERS = reminders.Reminders()  # repeating / app-triggered reminders; nimbusd starts its watcher
REMINDERS.notify, REMINDERS.sound = reminders.notify_os, reminders.sound_os


def _music(method: str) -> str:
    p = None if WIN else _active_player()
    if not p:
        raise RuntimeError("no player")
    sh("dbus-send", "--session", "--type=method_call", f"--dest={p}", "/org/mpris/MediaPlayer2",
       f"org.mpris.MediaPlayer2.Player.{method}")
    return method


FOCUS = focus_mod.Focus(STATE, focus_mod.Hooks(
    dnd=lambda on: dnd(on), music_play=lambda: _music("Play"), music_pause=lambda: _music("Pause"),
    notify=lambda title, body: notify(title, body), sound=lambda n: sound(n),
    held_since=lambda ts: notifications.held_since(ts)))


def notify(title: str, body: str = "") -> None:
    if have("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Nimbus", "-u", "critical", "--", title, body])
    elif WIN:
        import winsys
        winsys.toast(title, body)


ON_SOUND = None   # nimbusd sets this: tells the listener a chime is playing, so it is not heard as speech


def sound(name: str) -> None:
    if ON_SOUND is not None:
        try:
            ON_SOUND(name)
        except Exception:  # noqa: BLE001
            pass
    f = f"/usr/share/sounds/freedesktop/stereo/{name}.oga"
    if have("paplay") and os.path.exists(f):
        subprocess.Popen(["paplay", f])
    elif have("pw-play") and os.path.exists(f):
        subprocess.Popen(["pw-play", f])
    elif WIN:
        import winsys
        winsys.sound(name)


# ================================================================ weather (Open-Meteo: free, no key)

WMO = {0: ("Clear", "clear_day"), 1: ("Mostly clear", "partly_cloudy_day"), 2: ("Partly cloudy", "partly_cloudy_day"),
       3: ("Cloudy", "cloud"), 45: ("Fog", "foggy"), 48: ("Fog", "foggy"), 51: ("Light drizzle", "rainy"),
       53: ("Drizzle", "rainy"), 55: ("Heavy drizzle", "rainy"), 61: ("Light rain", "rainy"), 63: ("Rain", "rainy"),
       65: ("Heavy rain", "rainy"), 66: ("Freezing rain", "rainy"), 67: ("Freezing rain", "rainy"),
       71: ("Light snow", "weather_snowy"), 73: ("Snow", "weather_snowy"), 75: ("Heavy snow", "weather_snowy"),
       77: ("Snow grains", "weather_snowy"), 80: ("Showers", "rainy"), 81: ("Showers", "rainy"),
       82: ("Heavy showers", "rainy"), 85: ("Snow showers", "weather_snowy"), 86: ("Snow showers", "weather_snowy"),
       95: ("Thunderstorm", "thunderstorm"), 96: ("Thunderstorm", "thunderstorm"), 99: ("Thunderstorm", "thunderstorm")}
_PLACES = os.path.join(win_store.cache_dir(), "nimbus-places.json") if (WIN or win_store.data_root()) else \
    os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "nimbus-places.json")
_loaded = win_store.read_json(_PLACES, {})  # where named places are, kept across restarts: a lookup takes seconds
_place_cache: dict = {k: v for k, v in _loaded.items() if k} if isinstance(_loaded, dict) else {}


def place_of(name: str = "") -> dict:
    """{name, lat, lon}: a named place, or where this computer is (by IP), remembered for the session."""
    key = name.lower().strip()
    if key in _place_cache:
        return _place_cache[key]
    if key:
        r = get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&language=en&format=json&name="
                     + urllib.parse.quote(name))
        if not r.get("results"):
            raise ValueError(f"I could not find a place called {name}")
        g = r["results"][0]
        p = {"name": g["name"], "lat": g["latitude"], "lon": g["longitude"]}
        _place_cache[key] = p
        try:
            win_store.write_json_atomic(_PLACES, {k: v for k, v in _place_cache.items() if k})
        except OSError:
            pass
    else:
        saved = memory.slot("weather_place") or _config().get("weather_place")
        if saved:
            return place_of(saved)
        hint, geo = "", {}
        try:
            geo = get_json("https://ipapi.co/json/", timeout=3) or {}
            hint = geo.get("city") or ""
        except Exception:  # noqa: BLE001
            pass
        if hint:  # the network says where we are: use it at once (and keep it) instead of asking every time
            try:
                p = place_of(hint)
            except Exception:  # noqa: BLE001
                p = None
                if isinstance(geo.get("latitude"), (int, float)) and isinstance(geo.get("longitude"), (int, float)):
                    p = {"name": hint, "lat": geo["latitude"], "lon": geo["longitude"]}  # the lookup failed: its own coordinates do
            if p:
                memory.set_slot("weather_place", hint)
                _place_cache[key] = p
                return p
        raise NeedInfo("Which city are you in? I'll remember it.", "weather_place", {"do": "weather"}, hint)
    _place_cache[key] = p
    return p


YES = re.compile(r"^\W*(yes|yeah|yep|yup|right|correct|that'?s right|that'?s it|sure|ok(ay)?|haan?|ha)\b", re.I)


def answer_slot(slot: str, text: str, hint: str = "") -> str:
    """Check and save the user's answer to a NeedInfo question; returns the saved value (raises ValueError)."""
    t = re.sub(r"^\W*(?:i(?:'m| am) in|i live in|it'?s|in|my city is|the city is)\s+", "", text.strip(), flags=re.I)
    t = t.strip(" .!?,")
    if slot == "ha_url":       # Home Assistant: kept in its own private file, never in memory.json
        homeassistant.save_config(url=YES_HINT(text, hint))
        return homeassistant.load_config()["url"]
    if slot == "ha_token":
        homeassistant.save_config(token=text)
        return "saved"
    if slot == "ha_confirm":
        if YES.match(text):
            return "yes"
        if NO.match(text):
            raise Declined("Okay, I won't")
        raise ValueError("Say yes or no")   # anything longer than that is treated as a new request by the caller
    if slot == "ha_pick":
        return homeassistant.set_pick(text)
    if YES.match(text) and hint:
        t = hint
    if slot == "confirm":  # a yes/no before something that sends or deletes; never saved
        if not YES.match(text):
            raise ValueError("Cancelled")
        return "yes"
    if slot == "weather_place":
        p = place_of(t)  # raises ValueError when there is no such place
        t = p["name"]
    elif slot == "calendar_url":
        t = integrations.check_calendar_url(text)
    elif slot == "dev_project":
        t = devtools.check_project(text)
    memory.set_slot(slot, t)
    return t


NO = re.compile(r"^\W*(no|nope|nah|cancel|stop|don'?t|never ?mind|negative)\b", re.I)


def YES_HINT(text: str, hint: str) -> str:
    return hint if hint and YES.match(text) else text


_wx_cache: dict = {}
_WX_FILE = os.path.join(os.path.dirname(_PLACES), "weather.json")  # speed-live: forecasts kept across restarts
_wx_loaded = False
_wx_busy: set = set()  # urls being refreshed right now
_wx_lock = threading.Lock()


def _wx_disk() -> None:
    """Load the forecasts saved by an earlier run into _wx_cache (once): the first weather question after a start
    then shows them at once instead of waiting on the network."""
    global _wx_loaded
    if _wx_loaded:
        return
    _wx_loaded = True
    try:
        with open(_WX_FILE, encoding="utf-8") as f:
            for url, (ts, data) in json.load(f).items():
                _wx_cache.setdefault(url, (float(ts), data))
    except (OSError, ValueError, TypeError):
        pass


def _wx_fetch(url: str, timeout: float = 30):
    """One forecast from the service; remembered in memory and on disk."""
    r = get_json(url, timeout=timeout)
    now = time.time()
    with _wx_lock:
        _wx_cache[url] = (now, r)
        keep = dict(sorted(_wx_cache.items(), key=lambda kv: -kv[1][0])[:4])
        try:
            os.makedirs(os.path.dirname(_WX_FILE), exist_ok=True)
            tmp = _WX_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({k: [v[0], v[1]] for k, v in keep.items()}, f)
            os.replace(tmp, _WX_FILE)
        except OSError:
            pass
    return r


def _wx_refresh(url: str) -> None:
    """Fetch a fresh forecast in the background (one at a time per url); failures are ignored."""
    if url in _wx_busy:
        return
    _wx_busy.add(url)

    def go():
        try:
            _wx_fetch(url)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _wx_busy.discard(url)
    threading.Thread(target=go, daemon=True).start()


def _wx_url(p: dict) -> str:
    return (f"https://api.open-meteo.com/v1/forecast?latitude={p['lat']:.3f}&longitude={p['lon']:.3f}"
            "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,is_day"
            "&hourly=temperature_2m,weather_code,is_day&daily=weather_code,temperature_2m_max,temperature_2m_min"
            "&timezone=auto&forecast_days=3")


def weather(where: str = "", day: str = "") -> dict:
    p = place_of(where)
    url = _wx_url(p)
    # A forecast under 15 minutes old is shown at once. One up to 6 hours old (kept on disk across restarts, and
    # refreshed at boot and hourly by prefetch_weather) is shown at once too, while a fresh one is fetched in the
    # background for next time. Only with nothing saved does the answer wait for the network (a slow request falls back
    # to nothing, so it waits up to 30 s).
    _wx_disk()
    hit = _wx_cache.get(url)
    age = time.time() - hit[0] if hit else 0
    if hit and age < 900:
        r = hit[1]
    elif hit and age < 6 * 3600:
        r = hit[1]
        _wx_refresh(url)
    else:
        try:
            r = _wx_fetch(url, timeout=30)
        except Exception:  # noqa: BLE001
            if not hit:
                raise RuntimeError("the weather service did not answer") from None
            r = hit[1]  # older than 6 h, but better than nothing
    c = r["current"]
    cond, icon = WMO.get(c["weather_code"], ("", "cloud"))
    if not c.get("is_day", 1) and icon in ("clear_day", "partly_cloudy_day"):
        icon = {"clear_day": "clear_night", "partly_cloudy_day": "partly_cloudy_night"}[icon]
    now_i = next((i for i, t in enumerate(r["hourly"]["time"]) if t >= c["time"][:13]), 0)
    hours = []
    for i in range(now_i + 1, min(now_i + 4, len(r["hourly"]["time"]))):
        ic = WMO.get(r["hourly"]["weather_code"][i], ("", "cloud"))[1]
        if not r["hourly"]["is_day"][i]:
            ic = {"clear_day": "clear_night", "partly_cloudy_day": "partly_cloudy_night"}.get(ic, ic)
        hours.append({"t": dt.datetime.fromisoformat(r["hourly"]["time"][i]).strftime(tf("%-I %p")),
                      "icon": ic,
                      "temp": round(r["hourly"]["temperature_2m"][i])})
    d = r["daily"]
    rain_until = _rain_until(r["hourly"], now_i)
    card = {"type": "weather", "place": p["name"], "temp": round(c["temperature_2m"]), "cond": cond, "icon": icon,
            "age_min": round(age / 60) if age >= 900 else 0,
            "feels": round(c["apparent_temperature"]), "wind": round(c["wind_speed_10m"]),
            "low": round(d["temperature_2m_min"][0]), "high": round(d["temperature_2m_max"][0]), "hours": hours}
    if rain_until:
        card["rain_until"] = rain_until
    if day == "tomorrow":
        tc, ti = WMO.get(d["weather_code"][1], ("", "cloud"))
        card.update(title="Tomorrow", temp=round(d["temperature_2m_max"][1]), cond=tc, icon=ti,
                    low=round(d["temperature_2m_min"][1]), high=round(d["temperature_2m_max"][1]))
        say = f"Tomorrow in {p['name']}: {tc.lower()}, {card['low']} to {card['high']} degrees."
    else:
        say = f"{p['name']}: {round(c['temperature_2m'])} degrees, {cond.lower()}, feels like {card['feels']}."
    return {"say": say, "card": card}


_RAIN_CODES = set(range(51, 68)) | {80, 81, 82, 95, 96, 99}


def _rain_until(hourly: dict, now_i: int) -> str:
    """When the rain that is falling now stops, as a clock word ("midnight", "3 PM"); "" when it is dry now or the
    forecast ends before the rain does."""
    codes, times = hourly.get("weather_code") or [], hourly.get("time") or []
    if now_i >= len(codes) or codes[now_i] not in _RAIN_CODES:
        return ""
    for i in range(now_i + 1, len(codes)):
        if codes[i] not in _RAIN_CODES:
            at = dt.datetime.fromisoformat(times[i])
            return "midnight" if at.hour == 0 else "noon" if at.hour == 12 else at.strftime(tf("%-I %p"))
    return ""


_wx_thread: threading.Thread | None = None


def prefetch_weather(first_delay: float = 3.0, every: float = 3600.0, force: bool = False) -> threading.Thread | None:
    """Start (once) a daemon thread that loads the forecast shortly after boot and then every hour, so a weather
    question is answered from the cache. Does nothing under a test runner."""
    global _wx_thread
    if _wx_thread or (not force and ("unittest" in sys.modules or "pytest" in sys.modules or os.environ.get("NIMBUS_TEST"))):
        return _wx_thread

    def loop():
        time.sleep(first_delay)
        while True:
            try:
                _wx_fetch(_wx_url(place_of()))  # always fresh: the answer itself never waits on this
            except Exception:  # noqa: BLE001  (no network, or no place chosen yet: try again next hour)
                pass
            time.sleep(every)
    _wx_thread = threading.Thread(target=loop, daemon=True, name="wx-prefetch")
    _wx_thread.start()
    return _wx_thread


def _config() -> dict:
    try:
        return json.load(open(os.path.join(CONFIG_DIR, "config.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ================================================================ maths and conversions

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
       ast.Pow: operator.pow, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos,
       ast.FloorDiv: operator.floordiv}
FUNCS = {"sqrt": math.sqrt, "sin": lambda x: math.sin(math.radians(x)), "cos": lambda x: math.cos(math.radians(x)),
         "tan": lambda x: math.tan(math.radians(x)), "log": math.log10, "ln": math.log, "abs": abs, "round": round}


def safe_eval(expr: str) -> float:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Pow) and abs(b) > 100:
                raise ValueError("too big")
            return OPS[type(n.op)](a, b)
        if isinstance(n, ast.UnaryOp) and type(n.op) in OPS:
            return OPS[type(n.op)](ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in FUNCS and len(n.args) == 1:
            return FUNCS[n.func.id](ev(n.args[0]))
        if isinstance(n, ast.Name) and n.id in ("pi", "e"):
            return getattr(math, n.id)
        raise ValueError("not arithmetic")
    return ev(ast.parse(expr, mode="eval"))


def spoken_math(t: str) -> str:
    """'15 percent of 240' -> '15/100*240'; 'twelve times 7' -> '12*7'."""
    s = t.lower().strip().rstrip("?").replace(",", "")
    for w, n in sorted(NUM_WORDS.items(), key=lambda kv: -len(kv[0])):
        if isinstance(n, int) and w not in ("a", "an"):
            s = re.sub(rf"\b{w}\b", str(n), s)
    m = re.match(r"^([\d.]+)\s*(?:%|percent)\s+of\s+([\d.]+)$", s)
    if m:
        return f"{m.group(1)}/100*{m.group(2)}"
    m = re.match(r"^(?:the\s+)?square root of\s+([\d.]+)$", s)
    if m:
        return f"sqrt({m.group(1)})"
    for a, b in (("plus", "+"), ("minus", "-"), ("times", "*"), ("multiplied by", "*"), ("x", "*"), ("×", "*"),
                 ("divided by", "/"), ("over", "/"), ("÷", "/"), ("to the power of", "**"), ("squared", "**2"),
                 ("cubed", "**3"), ("mod", "%"), ("^", "**")):
        s = re.sub(rf"(?<=[\d\s)]){re.escape(a)}(?=[\s\d(]|$)" if a.isalpha() else re.escape(a), f" {b} ", s)
    return s


def fmt(x: float) -> str:
    if abs(x - round(x)) < 1e-9:
        return f"{int(round(x)):,}"
    return f"{x:,.4f}".rstrip("0").rstrip(".")


UNITS = {  # to a base unit per dimension
    "length": {"mm": .001, "millimeter": .001, "millimetre": .001, "cm": .01, "centimeter": .01, "centimetre": .01,
               "m": 1, "meter": 1, "metre": 1, "km": 1000, "kilometer": 1000, "kilometre": 1000, "in": .0254,
               "inch": .0254, "inches": .0254, "ft": .3048, "foot": .3048, "feet": .3048, "yd": .9144, "yard": .9144,
               "mi": 1609.344, "mile": 1609.344},
    "mass": {"mg": 1e-6, "g": .001, "gram": .001, "kg": 1, "kilo": 1, "kilogram": 1, "lb": .45359237,
             "lbs": .45359237, "pound": .45359237, "oz": .028349523, "ounce": .028349523, "ton": 1000,
             "tonne": 1000, "stone": 6.35029},
    "volume": {"ml": .001, "milliliter": .001, "millilitre": .001, "l": 1, "liter": 1, "litre": 1,
               "gallon": 3.785411784, "gal": 3.785411784, "cup": .2365882365, "pint": .473176473,
               "fl oz": .0295735296, "tbsp": .0147867648, "tsp": .00492892159},
    "speed": {"kmh": 1, "km/h": 1, "kph": 1, "mph": 1.609344, "m/s": 3.6, "knot": 1.852, "knots": 1.852},
    "data": {"b": 1, "byte": 1, "kb": 1e3, "mb": 1e6, "gb": 1e9, "tb": 1e12, "kib": 1024, "mib": 1024 ** 2,
             "gib": 1024 ** 3, "tib": 1024 ** 4},
    "time": {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 604800, "year": 31557600},
}
TEMPS = {"c": "c", "celsius": "c", "centigrade": "c", "f": "f", "fahrenheit": "f", "k": "k", "kelvin": "k"}
CURRENCY = {"dollar": "USD", "usd": "USD", "$": "USD", "euro": "EUR", "eur": "EUR", "€": "EUR", "rupee": "INR",
            "inr": "INR", "rs": "INR", "₹": "INR", "pound sterling": "GBP", "gbp": "GBP", "£": "GBP", "yen": "JPY",
            "jpy": "JPY", "dirham": "AED", "aed": "AED", "yuan": "CNY", "cny": "CNY", "franc": "CHF", "chf": "CHF",
            "canadian dollar": "CAD", "cad": "CAD", "australian dollar": "AUD", "aud": "AUD", "ruble": "RUB",
            "won": "KRW", "baht": "THB", "ringgit": "MYR", "singapore dollar": "SGD", "sgd": "SGD", "riyal": "SAR"}


def unit_key(u: str) -> str:
    u = u.lower().strip().rstrip(".")
    for cand in (u, u[:-1] if u.endswith("s") else u, u[:-2] if u.endswith("es") else u):
        if cand in TEMPS or cand in CURRENCY or any(cand in d for d in UNITS.values()):
            return cand
    return u


def known_unit(u: str) -> bool:
    k = unit_key(u)
    return k in TEMPS or k in CURRENCY or any(k in d for d in UNITS.values())


CURRENCY_NAME = {"USD": "US dollars", "EUR": "euros", "INR": "rupees", "GBP": "pounds", "JPY": "yen", "AED": "dirhams",
                 "CNY": "yuan", "CHF": "Swiss francs", "CAD": "Canadian dollars", "AUD": "Australian dollars",
                 "RUB": "roubles", "KRW": "won", "THB": "baht", "MYR": "ringgit", "SGD": "Singapore dollars", "SAR": "riyals"}
CURRENCY_SYMBOL = {"USD": "$", "EUR": "€", "INR": "₹", "GBP": "£", "JPY": "¥", "CNY": "¥", "KRW": "₩", "RUB": "₽", "THB": "฿"}


def convert(amount: float, a: str, b: str) -> dict:
    ka, kb = unit_key(a), unit_key(b)
    extra: dict = {}     # a currency also says its rate and symbol (the bloom's "at today's rate" line and the orb's glyph)
    if ka in TEMPS and kb in TEMPS:
        x, fa, fb = amount, TEMPS[ka], TEMPS[kb]
        c = x if fa == "c" else (x - 32) * 5 / 9 if fa == "f" else x - 273.15
        y = c if fb == "c" else c * 9 / 5 + 32 if fb == "f" else c + 273.15
        sa, sb = f"{fmt(amount)} °{fa.upper()}", f"{y:.1f} °{fb.upper()}" if fb != "k" else f"{y:.1f} K"
    elif ka in CURRENCY and kb in CURRENCY:
        ca, cb = CURRENCY[ka], CURRENCY[kb]
        r = get_json(f"https://api.frankfurter.app/latest?amount={amount}&from={ca}&to={cb}")
        y = r["rates"][cb]
        sa, sb = f"{fmt(amount)} {ca}", f"{y:,.2f} {cb}"
        extra = {"rate": f"{y / amount:.4g}" if amount else "", "symbol": CURRENCY_SYMBOL.get(cb, cb),
                 "from_text": f"{fmt(amount)} {CURRENCY_NAME.get(ca, ca)}",
                 "to_text": f"{y:,.2f} {CURRENCY_SYMBOL.get(cb, cb)}"}
    else:
        for dim in UNITS.values():
            if ka in dim and kb in dim:
                y = amount * dim[ka] / dim[kb]
                sa, sb = f"{fmt(amount)} {a}", f"{fmt(round(y, 2 if y >= 1 else 4))} {b}"
                break
        else:
            raise ValueError(f"I can't convert {a} to {b}")
    return {"say": f"{sa} is {sb}", "card": {"type": "convert", "from": sa, "to": sb, **extra}}


# ================================================================ screenshots

def screenshot(kind: str = "screen") -> dict:
    try:
        got = screenshots.capture(kind)
    except screenshots.ShotError as e:
        raise RuntimeError(str(e)) from e
    if got.get("cancelled"):
        return {"say": "Cancelled"}
    screenshots.copy_image(got["path"])
    return {"say": "Screenshot saved and copied", "card": {"type": "shot", "path": got["path"]}}


def _contact_email(name: str) -> str:
    """An address the user taught Nimbus ("Rahul's email is ..."), or an empty string."""
    if "@" in name:
        return name
    for f in memory.facts():
        if name.split()[0].lower() in f.lower():
            mm = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", f)
            if mm:
                return mm.group(0)
    return ""


def _shot_source(a: dict) -> dict:
    """A fresh capture, or the newest saved screenshot; {"say": ...} when there is nothing to work with."""
    if a.get("fresh"):
        got = screenshots.capture(a.get("kind") or "screen")
        return {"say": "Cancelled"} if got.get("cancelled") else got
    path = screenshots.last_shot()
    return {"path": path} if path else {"say": "There is no screenshot yet"}


def shot_extras(a: dict, confirm=None):
    """share / annotate / copy for screenshots (spoken: "screenshot this and send it to Rahul")."""
    do = a["do"]
    try:
        src = _shot_source(a)
        if "path" not in src:
            return src
        path = src["path"]
        if do == "shot_copy":
            return "Copied the screenshot" if screenshots.copy_image(path) else "No clipboard tool for pictures here"
        if do == "shot_annotate":
            return {"say": "Draw on it, then press Done", "card": {"type": "shot", "path": path, "annotate": True}}
        if a.get("fresh"):
            screenshots.copy_image(path)
        say = screenshots.share(path, a["to"], _config(), confirm=confirm, open_url=open_path, contact_email=_contact_email)
        return {"say": say, "card": {"type": "shot", "path": path}}
    except screenshots.ShotError as e:
        return str(e)
    except (OSError, subprocess.SubprocessError, ImportError) as e:  # network down, command failed, Pillow missing
        return f"Couldn't do that with the screenshot: {e}"


# ================================================================ system

def batteries() -> list[dict]:
    """The computer's own battery (scope System) and wireless devices' (mouse, keyboard, headset...)."""
    out = []
    if WIN:
        import winsys
        b = winsys.battery()
        return [{"name": "Battery", "pct": b["pct"], "charging": b["charging"], "device": False}] if b else []
    base = "/sys/class/power_supply"
    for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        p = f"{base}/{d}"

        def rd(f):
            try:
                return open(f"{p}/{f}", encoding="utf-8", errors="replace").read().strip()
            except OSError:
                return ""
        if rd("type") != "Battery" or not rd("capacity"):
            continue
        device = rd("scope") == "Device"
        name = rd("model_name") or d
        name = re.sub(r"\b(LIGHTSPEED|Wireless|RGB|Mechanical|Gaming)\b", "", name).strip()
        name = re.sub(r"\s+", " ", name)[:24]
        out.append({"name": name if device else "Battery", "pct": int(rd("capacity")),
                    "charging": rd("status") == "Charging", "device": device})
    return out


def cpu_percent() -> int:
    if WIN:
        import winsys
        return winsys.cpu_percent()

    def snap():
        v = list(map(int, open("/proc/stat", encoding="utf-8").readline().split()[1:]))
        return sum(v), v[3] + v[4]
    t1, i1 = snap()
    time.sleep(0.25)
    t2, i2 = snap()
    return round(100 * (1 - (i2 - i1) / max(1, t2 - t1)))


def gpu_info() -> dict | None:
    """NVIDIA load and memory from nvidia-smi (~50 ms), or None without one."""
    exe = win_models.nvidia_smi()
    if not exe:
        return None
    return win_models.parse_gpu_line(win_models.run_smi(
        exe, ["--query-gpu=name,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"]))


def _proc_name(pid: int, fallback: str) -> str:
    fallback = fallback.strip()
    if WIN:  # nvidia-smi gives a full path with spaces, e.g. C:\Program Files\App\app.exe
        base = re.split(r"[\\/]", fallback)[-1] or fallback
        return re.sub(r"(?i)\.exe$", "", base)
    try:
        return open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace").read().strip() or os.path.basename(fallback.split()[0])
    except (OSError, IndexError):
        return os.path.basename(fallback.split()[0]) if fallback.split() else fallback


def _win_top_users(what: str, n: int) -> list[tuple[str, str]]:
    """Heaviest processes by CPU or RAM through psutil, grouped by executable name."""
    try:
        import psutil
    except ImportError:
        return []
    agg: dict[str, float] = {}
    procs = []
    for p in psutil.process_iter(["name", "memory_info"]):
        try:
            if what == "cpu":
                p.cpu_percent(None)  # prime; the real value is read after one short interval below
            procs.append(p)
        except (psutil.Error, OSError):
            continue
    if what == "cpu":
        time.sleep(0.3)
    ncpu = psutil.cpu_count() or 1
    for p in procs:
        try:
            name = re.sub(r"(?i)\.exe$", "", p.info.get("name") or "")
            if not name or name.lower() in ("system idle process", "idle"):
                continue
            v = p.cpu_percent(None) / ncpu if what == "cpu" else float(p.info["memory_info"].rss)
            agg[name] = agg.get(name, 0) + v
        except (psutil.Error, OSError, AttributeError, TypeError):
            continue
    best = sorted(agg.items(), key=lambda kv: -kv[1])[:n]
    if what == "cpu":
        return [(k, f"{v:.0f}%") for k, v in best]
    return [(k, f"{v / 2**30:.1f} GB" if v >= 2**30 else f"{v / 2**20:.0f} MB") for k, v in best]


def top_users(what: str, n: int = 3) -> list[tuple[str, str]]:
    """The processes using the most GPU memory, CPU or RAM: [(name, amount)]."""
    if WIN:
        import win_sysinfo
        if what == "gpu":
            return win_sysinfo.gpu_users(n)  # gpu_users: any vendor, not just NVIDIA
        return win_sysinfo.cpu_ram_users(what, n) or _win_top_users(what, n)  # winfix-r3:sysinfo  ntdll fast path, cached
    if what == "gpu":
        exe = win_models.nvidia_smi()
        if not exe:
            return []
        out = win_models.run_smi(exe, ["--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])
        seen = win_models.parse_compute_apps(out, None if WIN else _proc_name, keep_na=WIN)
        if WIN:  # WDDM hides per-process memory: still name the processes, as "in use" rather than "0 MB"
            return win_models.format_gpu_users(seen, n)
        if not seen and not WIN:  # graphics-only processes: the full table lists them with their memory
            out = subprocess.run([exe], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3).stdout
            for m in re.finditer(r"^\|\s+\d+\s+\S+\s+\S+\s+(\d+)\s+[CG+]+\s+(\S+)\s+(\d+)MiB", out, re.M):
                k = _proc_name(int(m.group(1)), m.group(2))
                seen[k] = seen.get(k, 0) + int(m.group(3))
        return [(k, f"{v / 1024:.1f} GB" if v >= 1024 else f"{v} MB")
                for k, v in sorted(seen.items(), key=lambda kv: -kv[1])[:n]]
    key = "%cpu" if what == "cpu" else "rss"
    out = subprocess.run(["ps", "-eo", f"comm,{key}", f"--sort=-{key}", "--no-headers"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=3).stdout
    agg: dict[str, float] = {}
    for line in out.splitlines():
        parts = line.rsplit(None, 1)
        if len(parts) == 2:
            try:
                agg[parts[0]] = agg.get(parts[0], 0) + float(parts[1])
            except ValueError:
                pass
    best = sorted(agg.items(), key=lambda kv: -kv[1])[:n]
    if what == "cpu":
        return [(k, f"{v:.0f}%") for k, v in best]
    return [(k, f"{v / 1048576:.1f} GB" if v >= 1048576 else f"{v / 1024:.0f} MB") for k, v in best]


def system_card(focus: str = "", top: bool = False) -> dict:
    rows = []
    bats = batteries()
    for b in bats:
        if not b["device"] or focus == "battery":
            icon = "battery_charging_full" if b["charging"] else "battery_full" if not b["device"] else "bolt"
            rows.append({"label": b["name"], "icon": icon, "pct": b["pct"], "text": f"{b['pct']}%", "battery": True})
    rows.append({"label": "CPU", "icon": "memory", "pct": cpu_percent(), "text": ""})
    g = gpu_info()
    if g:
        # winfix-r3:sysinfo  plain ASCII separator on Windows: the middle dot showed up as mojibake in the row
        rows.append({"label": "GPU", "icon": "developer_board", "pct": g["util"],
                     "text": f"{g['util']}%{'  -  ' if WIN else '  ·  '}{g['used'] * 1.048576 / 1000:.1f} / {g['total'] * 1.048576 / 1000:.0f} GB"})
    if WIN:
        import winsys
        used, total = winsys.memory()
        tot, av = total // 1024, (total - used) // 1024  # kB, like /proc/meminfo
    else:
        mem = dict(re.findall(r"^(\w+):\s+(\d+)", open("/proc/meminfo", encoding="utf-8").read(), re.M))
        tot, av = int(mem["MemTotal"]), int(mem["MemAvailable"])
    rows.append({"label": "RAM", "icon": "memory_alt", "pct": round(100 * (tot - av) / tot),
                 "text": f"{(tot - av) / 1048576:.1f} / {tot / 1048576:.0f} GB"})
    du = shutil.disk_usage(HOME)
    rows.append({"label": "Disk", "icon": "hard_drive", "pct": round(100 * du.used / du.total),
                 "text": f"{du.free / 1e9:.0f} GB free"})
    for r in rows:
        r["text"] = r["text"] or f"{r['pct']}%"
    pick = {"battery": "Battery", "cpu": "CPU", "ram": "RAM", "memory": "RAM", "disk": "Disk", "storage": "Disk",
            "space": "Disk", "gpu": "GPU"}.get(focus)
    if top and focus in ("gpu", "cpu", "ram", "memory"):
        users = top_users("ram" if focus == "memory" else focus)
        r = next((r for r in rows if r["label"] == pick), None)
        head = f"{r['label']} {r['text']}" if r else focus.upper()
        if not users:
            return {"say": head, "card": {"type": "system", "rows": rows}}
        say = f"{head}. Most of it: " + ", ".join(f"{k} {v}" for k, v in users)
        rows = [x for x in rows if x["label"] == pick] + [
            {"label": k, "icon": "bolt", "pct": 0, "text": v} for k, v in users]
        return {"say": say, "card": {"type": "system", "rows": rows, "title": f"What's using your {pick or focus}"}}
    r = next((r for r in rows if pick and r["label"].startswith(pick)), None)
    if pick == "Battery":
        if not bats:
            say = "No batteries here"
        else:
            say = ", ".join(f"{b['name']} {b['pct']}%" for b in bats)
            rows = [r for r in rows if r.get("battery")]
        return {"say": say, "card": {"type": "system", "rows": rows, "title": "Batteries"}}
    elif r:
        say = f"{r['label']}: {r['text']}"
    else:
        say = ", ".join(f"{r['label']} {r['text']}" for r in rows)
    return {"say": say, "card": {"type": "system", "rows": rows}}


def ip_card() -> dict:
    if WIN:
        import winsys
        local = winsys.local_ip()
    else:
        local = sh("sh", "-c", "ip -4 route get 1.1.1.1 2>/dev/null | grep -oP 'src \\K[\\d.]+'") or "?"
    try:
        public = urllib.request.urlopen("https://api.ipify.org", timeout=4).read().decode()
    except OSError:
        public = "offline"
    return {"say": f"Local {local}, public {public}",
            "card": {"type": "info", "icon": "lan", "title": f"Local {local}", "text": f"Public {public}"}}


# ================================================================ devices and settings

def set_brightness(arg: str) -> str:
    """Laptop screens through brightnessctl (backlight devices only: it would otherwise pick a keyboard LED);
    desktop monitors over DDC/CI, scaled to the monitor's own maximum (some top out at 50, not 100).
    Windows: the laptop panel through WMI, monitors through DDC/CI (winsys)."""
    if WIN:
        import winsys
        return winsys.set_brightness(arg)
    if have("brightnessctl") and sh("brightnessctl", "-l", "-c", "backlight", "-m"):
        v = {"up": "+10%", "down": "10%-", "max": "100%", "min": "5%"}.get(arg, arg if arg.endswith("%") else f"{arg}%")
        out = sh("brightnessctl", "-c", "backlight", "-m", "set", v)
        if out:
            return f"Brightness {out.split(',')[3]}"
    ddc = "/usr/bin/ddcutil" if os.path.exists("/usr/bin/ddcutil") else shutil.which("ddcutil")  # the real one, not a wrapper
    if ddc:
        fast = ["--sleep-multiplier", "0.5"]
        cur = re.search(r"current value =\s*(\d+), max value =\s*(\d+)", sh(ddc, *fast, "getvcp", "10", timeout=8))
        if not cur:
            raise RuntimeError("the monitor did not answer over DDC/CI (is DDC/CI on in its menu?)")
        now, top = int(cur.group(1)), max(1, int(cur.group(2)))
        pct = round(now * 100 / top)
        want = {"up": pct + 10, "down": pct - 10, "max": 100, "min": 5}.get(arg)
        want = max(0, min(100, want if want is not None else int(str(arg).rstrip("%"))))
        sh(ddc, *fast, "--noverify", "setvcp", "10", str(round(want * top / 100)), timeout=8)
        return f"Brightness {want}%"
    raise RuntimeError("no brightness control here (install brightnessctl for laptops, ddcutil for monitors)")


def radio(what: str, on: bool) -> str:
    if WIN:
        import winsys
        kinds = {"wifi": ("wifi",), "bluetooth": ("bluetooth",), "airplane": ("wifi", "bluetooth", "mobile")}[what]
        got = winsys.radios(kinds, (not on) if what == "airplane" else on)
        return {"wifi": f"Wi-Fi {'on' if on else 'off'}", "bluetooth": f"Bluetooth {'on' if on else 'off'}",
                "airplane": f"Airplane mode {'on' if on else 'off'}"}[what]
    if what == "wifi":
        if have("nmcli"):
            sh("nmcli", "radio", "wifi", "on" if on else "off")
            return f"Wi-Fi {'on' if on else 'off'}"
    if what == "bluetooth":
        if have("bluetoothctl"):
            if on and have("rfkill"):
                sh("rfkill", "unblock", "bluetooth")
            sh("bluetoothctl", "power", "on" if on else "off")
            return f"Bluetooth {'on' if on else 'off'}"
    if what == "airplane" and have("nmcli"):
        sh("nmcli", "radio", "all", "off" if on else "on")
        return f"Airplane mode {'on' if on else 'off'}"
    raise RuntimeError(f"can't switch {what} here")


def bt_devices() -> list[tuple[str, str]]:
    if WIN:
        import winsys
        return [("", n) for n in winsys.bt_devices()]
    return re.findall(r"Device ([0-9A-F:]{17}) (.+)", sh("bluetoothctl", "devices"))


def bt_connect(name: str, on: bool = True) -> str:
    import audio_devices  # outputs, per-app routing and Bluetooth live there (Linux, Windows, macOS adapters)
    return audio_devices.bluetooth_device(name, on)


def audio_output(name: str) -> str:
    import audio_devices
    return audio_devices.switch_default(name)


def mic_mute(state: str) -> str:
    if WIN:
        import winsys
        return "Mic muted" if winsys.mic_mute({"on": True, "off": False}.get(state)) else "Mic on"
    if have("wpctl"):
        sh("wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", {"on": "1", "off": "0"}.get(state, "toggle"))
        muted = "MUTED" in sh("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@")
        return "Mic muted" if muted else "Mic on"
    if have("pactl"):
        sh("pactl", "set-source-mute", "@DEFAULT_SOURCE@", {"on": "1", "off": "0"}.get(state, "toggle"))
        return "Mic toggled"
    raise RuntimeError("no audio control here")


def dnd(on: bool | None) -> str:
    if WIN:
        import winsys
        return winsys.dnd(on)
    if have("caelestia"):
        fn = {True: "enableDnd", False: "disableDnd", None: "toggleDnd"}[on]
        sh("caelestia", "shell", "notifs", fn)
        st = sh("caelestia", "shell", "notifs", "isDndEnabled")
        return "Do not disturb " + ("on" if "true" in st else "off")
    if have("makoctl"):
        sh("makoctl", "mode", "-a" if on else "-r", "do-not-disturb") if on is not None else sh("makoctl", "mode", "-t", "do-not-disturb")
        return "Do not disturb toggled"
    if have("swaync-client"):
        sh("swaync-client", "-dn" if on else "-df" if on is False else "-d")
        return "Do not disturb " + ("on" if on else "off" if on is False else "toggled")
    if have("dunstctl"):
        sh("dunstctl", "set-paused", "true" if on else "false" if on is False else "toggle")
        return "Do not disturb " + ("on" if on else "off" if on is False else "toggled")
    if have("gsettings"):
        sh("gsettings", "set", "org.gnome.desktop.notifications", "show-banners", "false" if on else "true")
        return "Do not disturb " + ("on" if on else "off")
    raise RuntimeError("no notification daemon control found")


def night_light(on: bool) -> str:
    if WIN:  # no public switch: open the page that has it
        os.startfile("ms-settings:nightlight")  # noqa: S606
        return f"Opened Night light settings: Windows has no way for Nimbus to turn it {'on' if on else 'off'} itself"
    if have("hyprsunset") or os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        if have("hyprsunset"):
            subprocess.run(["pkill", "-x", "hyprsunset"])
            if on:
                subprocess.Popen(["hyprsunset", "-t", "4000"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            return f"Night light {'on' if on else 'off'}"
    if have("gammastep"):
        subprocess.run(["pkill", "-x", "gammastep"])
        if on:
            subprocess.Popen(["gammastep", "-O", "4000"], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Night light {'on' if on else 'off'}"
    if have("gsettings"):
        sh("gsettings", "set", "org.gnome.settings-daemon.plugins.color", "night-light-enabled", str(on).lower())
        return f"Night light {'on' if on else 'off'}"
    raise RuntimeError("no night light tool (install hyprsunset or gammastep)")


def lock() -> str:
    if WIN:
        import winsys
        winsys.lock()
        return "Locked"
    if have("caelestia"):
        sh("caelestia", "shell", "lock", "lock")
    elif have("hyprlock") and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        subprocess.Popen(["hyprlock"], start_new_session=True)
    elif have("loginctl"):
        sh("loginctl", "lock-session")
    return "Locked"


POWER = {"sleep": ["systemctl", "suspend"], "suspend": ["systemctl", "suspend"], "hibernate": ["systemctl", "hibernate"],
         "restart": ["systemctl", "reboot"], "reboot": ["systemctl", "reboot"], "shut down": ["systemctl", "poweroff"],
         "shutdown": ["systemctl", "poweroff"], "power off": ["systemctl", "poweroff"],
         "log out": ["loginctl", "terminate-user", os.environ.get("USER", "")]}
if WIN:
    import winsys
    POWER.update(winsys.POWER)
_pending_power: dict = {}


def _win_sleep() -> None:
    """Sleep, not hibernate: `rundll32 powrprof.dll,SetSuspendState 0,1,0` hibernates when hibernation is enabled
    (the Windows default), so call the API directly with bHibernate=FALSE. If that fails, ask .NET for a Suspend."""
    try:
        fn = ctypes.WinDLL("powrprof").SetSuspendState
        fn.argtypes = [ctypes.c_ubyte] * 3
        fn.restype = ctypes.c_ubyte
        if fn(0, 1, 0):  # hibernate=False, forceCritical=True, disableWakeEvent=False
            return
    except (OSError, AttributeError):
        pass
    import winsys
    winsys.ps("Add-Type -AssemblyName System.Windows.Forms; "
              "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)", timeout=30)


def power(what: str, emit) -> str:
    """Sleep / restart / shut down after 5 s, so a mistake can be stopped (say stop, or press Esc twice)."""
    cmd = POWER[what]
    cancel = threading.Event()
    _pending_power["cancel"] = cancel
    emit("card", {"type": "info", "icon": "power_settings_new", "title": what.capitalize() + " in 5 s",
                  "text": "Say stop or press Esc twice to cancel", "countdown": 5})

    def go():
        if not cancel.wait(5):
            if WIN and what in ("sleep", "suspend"):
                _win_sleep()
            elif WIN:
                subprocess.Popen(cmd, creationflags=0x08000000, stdin=subprocess.DEVNULL)  # CREATE_NO_WINDOW
            else:
                subprocess.Popen(cmd, start_new_session=True)
        _pending_power.pop("cancel", None)
    threading.Thread(target=go, daemon=True).start()
    return f"{what} in 5 seconds"


def cancel_power() -> bool:
    c = _pending_power.pop("cancel", None)
    if c:
        c.set()
        return True
    return False


SETTINGS_PAGES = {
    "wifi": [["nm-connection-editor"], ["gnome-control-center", "wifi"], ["systemsettings", "kcm_networkmanagement"]],
    "network": [["nm-connection-editor"], ["gnome-control-center", "network"], ["systemsettings", "kcm_networkmanagement"]],
    "bluetooth": [["blueman-manager"], ["blueberry"], ["gnome-control-center", "bluetooth"], ["systemsettings", "kcm_bluetooth"],
                  ["overskride"]],
    "sound": [["pavucontrol"], ["pwvucontrol"], ["gnome-control-center", "sound"], ["systemsettings", "kcm_pulseaudio"]],
    "display": [["nwg-displays"], ["wdisplays"], ["gnome-control-center", "display"], ["systemsettings", "kcm_kscreen"]],
    "power": [["gnome-control-center", "power"], ["systemsettings", "kcm_powerdevilprofilesconfig"]],
    "settings": [["gnome-control-center"], ["systemsettings"], ["xfce4-settings-manager"]],
}


TERMINAL_PAGES = {  # last resort: the text-mode tools most systems have
    "wifi": [["foot", "nmtui"], ["kitty", "nmtui"], ["konsole", "-e", "nmtui"], ["gnome-terminal", "--", "nmtui"]],
    "network": [["foot", "nmtui"], ["kitty", "nmtui"], ["konsole", "-e", "nmtui"], ["gnome-terminal", "--", "nmtui"]],
    "bluetooth": [["foot", "bluetoothctl"], ["kitty", "bluetoothctl"], ["konsole", "-e", "bluetoothctl"]],
}


def open_settings(page: str) -> str:
    if WIN:
        import winsys
        r = winsys.open_settings(page)
        return "Opened settings" if page == "settings" else r  # winfix-r2:apps-keys: not "Opened settings settings"
    if have("caelestia"):  # Caelestia's own settings app (Nexus); its pages are one click away in its sidebar
        sh("caelestia", "shell", "nexus", "open")
        return "Opened settings" + ("" if page == "settings" else f": {page} is in the sidebar")
    for cmd in SETTINGS_PAGES.get(page, SETTINGS_PAGES["settings"]) + TERMINAL_PAGES.get(page, []):
        if have(cmd[0]):
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return "Opened settings" if page == "settings" else f"Opened {page} settings"  # winfix-r2:apps-keys
    raise RuntimeError(f"no settings app for {page} found")


# ================================================================ media extras (MPRIS; Windows: system media sessions)

def _win_players(art: bool = False) -> list[dict]:
    import winsys
    try:
        return winsys.media_sessions(art)
    except ImportError as e:
        raise RuntimeError("media info needs the winrt packages (run the Nimbus setup again)") from e


def _win_active(ss: list[dict]) -> dict | None:
    for state in ("Playing", "Paused"):
        hit = [s for s in ss if s["status"] == state]
        if hit:
            return next((s for s in hit if s["current"]), hit[0])
    return ss[0] if ss else None


def _win_now_playing() -> dict:
    p = _win_active(_win_players(True))
    if not p:
        raise RuntimeError("nothing is playing")
    title, artist = p["title"], p["artist"]
    say = f"{title} by {artist}" if artist else title or "Something with no title"
    return {"say": say, "card": {"type": "media", "title": title, "artist": artist, "art": p["art"], "pos": p["pos"],
                                 "len": p["len"], "playing": p["status"] == "Playing", "player": p["id"]}}


def _win_media_extra(what: str, arg: float) -> str:
    import desktop
    import winsys
    ss = _win_players()
    if what in ("shuffle", "repeat"):
        able = [x for x in ss if x["can_" + what]]
        p = next((x for x in able if x["status"] == "Playing"), able[0] if able else None) \
            or next((x for x in ss if x["id"] == "spotify"), None)  # Spotify: its own shortcut below
        if not p:
            raise RuntimeError(f"no player here can {what}")
    else:
        p = _win_active(ss)
        if not p:
            raise RuntimeError("nothing is playing")
    if what == "seek":
        top = p["len"] - 1 if p["len"] > 1 else 1e9
        winsys.media_command(p["sid"], "position", max(0, min(top, p["pos"] + arg)))
        return f"{'Forward' if arg > 0 else 'Back'} {abs(int(arg))} s"
    if what == "restart":
        winsys.media_command(p["sid"], "position", 0)
        return "From the start"
    if what in ("shuffle", "repeat"):
        def is_on():
            return next((x[what] for x in _win_players() if x["sid"] == p["sid"]), None)
        if p[what] == bool(arg):
            return f"{what.capitalize()} is already {'on' if arg else 'off'}"
        if p["can_" + what]:
            winsys.media_command(p["sid"], what, bool(arg))
            for _ in range(10):
                time.sleep(0.15)
                if is_on() == bool(arg):
                    break
        if is_on() != bool(arg) and p["id"] == "spotify":
            w = next((x for x in desktop.list_windows() if winsys.window_exe(int(x["address"])).lower() == "spotify.exe"), None)
            if w:  # Spotify's own shortcut in its window, then back to where the user was
                prev = (desktop.active_window() or {}).get("address", "")
                desktop.focus_window(w["address"])
                time.sleep(0.25)
                hands = desktop.Hands(False)
                for _ in range(3):
                    hands.keys("ctrl+s" if what == "shuffle" else "ctrl+r")
                    time.sleep(0.35)
                    if is_on() == bool(arg):
                        break
                if prev:
                    desktop.focus_window(prev)
        if is_on() != bool(arg):
            raise RuntimeError(f"the player did not change {what}")
        return f"{what.capitalize()} {'on' if arg else 'off'}"
    raise ValueError(what)


def _players() -> list[str]:
    out = sh("dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.DBus", "/org/freedesktop/DBus",
             "org.freedesktop.DBus.ListNames")
    return re.findall(r'"(org\.mpris\.MediaPlayer2\.[^"]+)"', out)


def _prop(bus: str, name: str) -> str:
    return sh("dbus-send", "--session", "--print-reply", f"--dest={bus}", "/org/mpris/MediaPlayer2",
              "org.freedesktop.DBus.Properties.Get", "string:org.mpris.MediaPlayer2.Player", f"string:{name}")


VISIBLE_PLAYER = None  # set by nimbusd: returns the bus of the media app in front, if any


def _active_player() -> str | None:
    if WIN:
        try:
            p = _win_active(_win_players())
        except Exception:  # noqa: BLE001
            return None
        return "winmedia." + p["id"] if p else None
    ps = _players()
    try:  # the player on screen (Spotify / mpv / VLC in front) beats whichever one happens to be playing...
        seen = VISIBLE_PLAYER() if VISIBLE_PLAYER else None
    except Exception:  # noqa: BLE001
        seen = None
    playing = [p for p in ps if '"Playing"' in _prop(p, "PlaybackStatus")]
    if seen in ps and (seen in playing or not playing):  # r23: ...but never a paused one over one that actually plays
        return seen
    return (playing or [p for p in ps if '"Paused"' in _prop(p, "PlaybackStatus")] or ps or [None])[0]


BROWSER_MEDIA = None  # set by nimbusd: a media card for the browser tab that plays through the extension bridge, or None


def now_playing() -> dict:
    r = _now_playing()
    mediactl.decorate(r["card"])  # which service it is, and whether a like button would work
    return r


def _now_playing() -> dict:
    if WIN:
        return _win_now_playing()
    if sys.platform == "darwin":  # no MPRIS here: mediactl asks Music and Spotify through AppleScript
        try:
            return mediactl.now_playing()
        except mediactl.NothingPlaying as e:
            raise RuntimeError(str(e)) from None
    p = _active_player()
    if not p or '"Playing"' not in _prop(p, "PlaybackStatus"):  # r23: nothing plays over MPRIS: a browser tab may (extension bridge)
        try:
            bc = BROWSER_MEDIA() if BROWSER_MEDIA else None
        except Exception:  # noqa: BLE001
            bc = None
        if bc:
            return bc
    if not p:
        raise RuntimeError("nothing is playing")
    md = _prop(p, "Metadata")

    def field(k):
        m = re.search(rf'"{re.escape(k)}"\s+variant\s+(?:array \[\s+)?(?:string|int64|uint64|double) "?([^"\n]*)"?', md)
        return m.group(1).strip() if m else ""
    title, artist, art = field("xesam:title"), field("xesam:artist"), field("mpris:artUrl")
    length = int(field("mpris:length") or 0) / 1e6
    pos = re.search(r"int64 (\d+)", _prop(p, "Position"))
    pos = int(pos.group(1)) / 1e6 if pos else 0
    playing = '"Playing"' in _prop(p, "PlaybackStatus")
    if art.startswith("https://i.scdn.co"):  # Spotify's old art host
        art = art.replace("https://open.spotify.com/image/", "https://i.scdn.co/image/")
    say = f"{title} by {artist}" if artist else title or "Something with no title"
    return {"say": say, "card": {"type": "media", "title": title, "artist": artist, "art": art, "pos": pos,
                                 "len": length, "playing": playing, "player": p.split(".")[3]}}


_MEDIA_LAST: dict = {}


def media_card_changed(card: dict, force: bool = False) -> bool:
    """Is this media card news? The bar polls the player; a card is sent only when the track or the playing state
    changed, or the position jumped (a seek, not just time passing). `force` for a button the user just pressed."""
    now = time.time()
    last = _MEDIA_LAST.get("card")
    _MEDIA_LAST["card"] = (dict(card), now)
    if force or last is None:
        return True
    old, then = last
    if (old.get("title"), old.get("artist"), old.get("player")) != (card.get("title"), card.get("artist"), card.get("player")):
        return True
    if bool(old.get("playing")) != bool(card.get("playing")):
        return True
    expected = float(old.get("pos") or 0) + ((now - then) if old.get("playing") else 0)
    return abs(float(card.get("pos") or 0) - expected) > 3.0


def emit_media(emit, card: dict, force: bool = False) -> None:
    card["quiet"] = True
    if media_card_changed(card, force):
        emit("card", card)


def media_extra(what: str, arg: float = 0) -> str:
    if WIN:
        return _win_media_extra(what, arg)
    p = _active_player()
    if what in ("shuffle", "repeat"):  # browsers have neither: use a player that does (Spotify...)
        name = "Shuffle" if what == "shuffle" else "LoopStatus"
        able = [x for x in _players() if "variant" in _prop(x, name)]
        p = next((x for x in able if '"Playing"' in _prop(x, "PlaybackStatus")), able[0] if able else None)
        if not p:
            raise RuntimeError(f"no player here can {what}")
    if not p:
        raise RuntimeError("nothing is playing")
    base = ["dbus-send", "--session", "--type=method_call", f"--dest={p}", "/org/mpris/MediaPlayer2"]
    setp = ["dbus-send", "--session", "--print-reply", f"--dest={p}", "/org/mpris/MediaPlayer2",
            "org.freedesktop.DBus.Properties.Set", "string:org.mpris.MediaPlayer2.Player"]
    if what == "seek":
        sh(*base, "org.mpris.MediaPlayer2.Player.Seek", f"int64:{int(arg * 1e6)}")
        return f"{'Forward' if arg > 0 else 'Back'} {abs(int(arg))} s"
    if what == "restart":
        tid = re.search(r'"mpris:trackid"\s+variant\s+(?:object path|string) "([^"]+)"', _prop(p, "Metadata"))
        if tid:
            sh(*base, "org.mpris.MediaPlayer2.Player.SetPosition", f"objpath:{tid.group(1)}", "int64:0")
        else:
            sh(*base, "org.mpris.MediaPlayer2.Player.Seek", "int64:-36000000000")
        return "From the start"
    if what in ("shuffle", "repeat"):
        name = "Shuffle" if what == "shuffle" else "LoopStatus"
        is_on = lambda: ("true" in _prop(p, name)) if what == "shuffle" else ('"None"' not in _prop(p, name))
        if is_on() == bool(arg):
            return f"{what.capitalize()} is already {'on' if arg else 'off'}"
        if what == "shuffle":
            sh(*setp, "string:Shuffle", f"variant:boolean:{'true' if arg else 'false'}")
        else:
            sh(*setp, "string:LoopStatus", f"variant:string:{'Playlist' if arg else 'None'}")
        for _ in range(10):  # Spotify applies it but reports the change late
            time.sleep(0.15)
            if is_on() == bool(arg):
                break
        if is_on() != bool(arg) and "spotify" in p:
            # Spotify's Linux app ignores these over MPRIS: press its own shortcut in its window, then go back
            import desktop
            w = next((x for x in desktop.list_windows() if "spotify" in x.get("class", "").lower()), None)
            if w:
                prev = (desktop.active_window() or {}).get("address", "")
                desktop.focus_window(w["address"])
                time.sleep(0.25)
                hands = desktop.Hands(False)
                for _ in range(3):  # repeat cycles off -> all -> one: press until it matches
                    hands.keys("ctrl+s" if what == "shuffle" else "ctrl+r")
                    time.sleep(0.35)
                    if is_on() == bool(arg):
                        break
                if prev:
                    desktop.focus_window(prev)
        if is_on() != bool(arg):
            raise RuntimeError(f"the player did not change {what}")
        return f"{what.capitalize()} {'on' if arg else 'off'}"
    raise ValueError(what)


# ================================================================ notes, clipboard, files

NOTES = os.path.join(HOME, "Documents", "Nimbus notes.md")
if WIN:  # Documents may live in OneDrive
    import winsys
    NOTES = os.path.join(winsys.known_folder("documents"), "Nimbus notes.md")


def add_note(text: str) -> dict:
    return notes.add_note(text)  # dated Markdown in the notes folder (see notes.py)


def read_notes(n: int = 5) -> list[str]:
    return notes.recent(n)


def clipboard() -> str:
    if WIN:
        import winsys
        return winsys.clipboard_get()
    if have("wl-paste"):
        return sh("wl-paste", "-n")
    if have("xclip"):
        return sh("xclip", "-selection", "clipboard", "-o")
    return ""


def clipboard_card() -> tuple[str, str]:
    """(say, card text): the copied text, or the names of copied files when that is what the clipboard holds."""
    c = clipboard()
    if c:
        return c[:200], c[:400]
    try:
        import win_files
        files = win_files.clipboard_files()
    except Exception:  # noqa: BLE001
        files = []
    if files:
        names = ", ".join(os.path.basename(f) for f in files[:5]) + (f" and {len(files) - 5} more" if len(files) > 5 else "")
        return f"{len(files)} file{'s' * (len(files) != 1)} copied: {names}", "\n".join(files[:8])
    return "The clipboard is empty", "Empty"


def open_path(path: str) -> None:
    if WIN:
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def last_download() -> dict:
    if WIN:
        import winsys
        d = winsys.known_folder("downloads")
    else:
        d = os.path.join(HOME, "Downloads")
    files = [os.path.join(d, f) for f in os.listdir(d) if not f.startswith(".") and not f.endswith((".part", ".crdownload"))]
    if not files:
        raise RuntimeError("Downloads is empty")
    f = max(files, key=os.path.getmtime)
    open_path(f)
    return {"say": f"Opened {os.path.basename(f)}", "card": {"type": "info", "icon": "download",
                                                            "title": os.path.basename(f), "text": "Opened"}}


def file_hits(name: str) -> list[str]:
    """Paths of files in the user's folders whose name matches, best first."""
    name = name.strip().strip('"')
    hits: list[str] = []
    if WIN:
        import winsys
        hits = winsys.search_files(name)
    elif have("fd"):
        hits = sh("fd", "-i", "--max-results", "8", "-t", "f", name, HOME, timeout=8).splitlines()
    if not hits and have("locate"):
        hits = [h for h in sh("locate", "-i", "-l", "8", name, timeout=8).splitlines() if h.startswith(HOME)]
    hits.sort(key=lambda p: (os.path.basename(p).lower() != name.lower(), "/." in p, len(p)))
    return hits


def find_file(name: str) -> dict:
    name = name.strip().strip('"')
    hits = file_hits(name)
    if not hits:
        raise RuntimeError(f"no file called {name}")
    open_path(hits[0])
    return {"say": f"Opened {os.path.basename(hits[0])}",
            "card": {"type": "info", "icon": "description", "title": os.path.basename(hits[0]),
                     "text": hits[0].replace(HOME, "~")}}


def newest_download() -> str:
    if WIN:
        import winsys
        d = winsys.known_folder("downloads")
    else:
        d = os.path.join(HOME, "Downloads")
    files = [os.path.join(d, f) for f in os.listdir(d)
             if not f.startswith(".") and not f.endswith((".part", ".crdownload")) and os.path.isfile(os.path.join(d, f))]
    if not files:
        raise RuntimeError("Downloads is empty")
    return max(files, key=os.path.getmtime)


def reveal_file(name: str = "") -> dict:
    """Show a file (the newest download when no name) selected in its folder."""
    import win_files
    if name:
        hits = file_hits(name)
        if not hits:
            raise RuntimeError(f"no file called {name}")
        f = hits[0]
    else:
        f = newest_download()
    win_files.reveal(f)
    return {"say": f"Showing {os.path.basename(f)}", "card": {"type": "info", "icon": "folder_open",
                                                             "title": os.path.basename(f), "text": "Shown in its folder"}}


def recent_card(open_first: bool = False) -> dict:
    import win_files
    items = win_files.recent_files(8)
    if not items:
        raise RuntimeError("no recent files")
    if open_first:
        open_path(items[0]["open"])
        return {"say": f"Opened {items[0]['name']}", "card": {"type": "info", "icon": "history",
                                                              "title": items[0]["name"], "text": "Opened"}}
    names = [i["name"] for i in items]
    return {"say": "; ".join(names[:3]), "card": {"type": "notes", "items": names}}


def trash_last_download() -> dict:
    import win_files
    f = newest_download()
    win_files.trash(f)
    return {"say": f"Moved {os.path.basename(f)} to the trash", "card": {"type": "info", "icon": "delete",
            "title": os.path.basename(f), "text": "In the trash: you can restore it"}}


def _win_window_cmd(what: str, target: str, ws: str) -> str:
    import desktop
    import win_windows
    import winsys
    if what == "gotodesktop":  # winfix-r2:windows-desktops
        return win_windows.switch_desktop(int(ws))
    if target:
        w = win_windows.find_window(target, skip_pids=desktop.own_pids(), all_desktops=what in ("move", "movefollow"))
        if not w:
            return f"I can't find a window like {target}"  # winfix-r2:apps-keys: a plain answer, not a logged RuntimeError
        hwnd = int(w["address"])
    else:
        hwnd = winsys.top_window()  # not Nimbus' own bar, which has the focus while a command is typed
        if not hwnd:
            return "There is no window to do that to"  # winfix-r2:apps-keys
    if what == "snap":
        region = win_windows.snap_name(ws)
        if not region:
            raise RuntimeError(f"I do not know the screen part '{ws}'")
        return win_windows.snap(hwnd, region)
    if what == "monitor":
        return win_windows.to_monitor(hwnd, -1 if ws == "prev" else 1)
    if what == "restore":
        return win_windows.restore(hwnd)
    if what in ("pin", "unpin"):
        return win_windows.always_on_top(hwnd, what == "pin")
    if what in ("minimize", "maximize", "close", "kill"):
        return winsys.window_op(hwnd, what)
    if what == "fullscreen":  # F11 is what nearly every program (browsers, players) means by it
        desktop.focus_window(str(hwnd))
        time.sleep(0.2)
        desktop.Hands(False).keys("f11")
        return "Fullscreen"
    if what in ("move", "movefollow"):  # winfix-r2:windows-desktops  verified, and the user stays where they are
        return win_windows.move_to_desktop(hwnd, int(ws), follow=what == "movefollow")
    raise ValueError(what)


def _hide_empty_special() -> None:
    """A scratchpad (special workspace) left on screen with nothing in it dims every monitor and eats every click
    (owner report 2026-12-20: Spotify lived in special:music, "minimize" moved it out, the empty scratchpad stayed up).
    Put away any shown special workspace that no window is in any more."""
    try:
        time.sleep(0.05)
        used = {c.get("workspace", {}).get("name", "") for c in json.loads(sh("hyprctl", "clients", "-j") or "[]")}
        for m in json.loads(sh("hyprctl", "monitors", "-j") or "[]"):
            sp = (m.get("specialWorkspace") or {}).get("name", "")
            if sp.startswith("special:") and sp not in used:
                sh("hyprctl", "dispatch", f'hl.dsp.workspace.toggle_special("{sp[8:]}")')
    except Exception:  # noqa: BLE001 - best effort; never fail the minimize itself
        pass


BROWSER_FULLSCREEN = None   # set by the daemon: () -> "exited" | "not" | None (no browser)


def exit_fullscreen(target: str = "") -> str:
    """Leave full screen: the page's own (a YouTube video, via the extension) first, then the window's."""
    tl = (target or "").lower()
    browserish = not tl or re.search(r"chrome|chromium|browser|firefox|brave|edge|youtube|video|tab", tl)
    if browserish and BROWSER_FULLSCREEN is not None:
        try:
            r = BROWSER_FULLSCREEN()
        except Exception:  # noqa: BLE001
            r = None
        if r == "exited":
            return "Left full screen"
    if WIN:
        return "Nothing is full screen"
    try:
        clients = json.loads(sh("hyprctl", "clients", "-j") or "[]")
        active = json.loads(sh("hyprctl", "activewindow", "-j") or "{}")
    except (ValueError, OSError):
        clients, active = [], {}
    pick = None
    if tl and not re.fullmatch(r"(?:the\s+)?(?:video|window|browser|tab)", tl):
        pick = next((c for c in clients if c.get("fullscreen") and (tl in c.get("class", "").lower() or tl in c.get("title", "").lower())), None)
    pick = pick or (active if active.get("fullscreen") else None) or next((c for c in clients if c.get("fullscreen")), None)
    if not pick:
        return "Nothing is full screen"
    addr = pick.get("address", "")
    if addr and addr != active.get("address"):
        sh("hyprctl", "dispatch", f'hl.dsp.focus({{window="address:{addr}"}})')
    # the same toggle window_cmd uses, with the mode the window is in (2 full screen -> mode 0, 1 maximized -> mode 1)
    sh("hyprctl", "dispatch", f'hl.dsp.window.fullscreen({{mode={0 if int(pick.get("fullscreen") or 0) >= 2 else 1}}})')
    return "Left full screen"


def window_cmd(what: str, target: str = "", ws: str = "") -> str:
    """Minimize / maximize / fullscreen / move to workspace / close / force quit, for the active or a named window."""
    if WIN:
        return _win_window_cmd(what, target, ws)
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        if what in ("close", "kill") and target:
            # only a process that really has this name: `pkill -f scroll` matches nothing useful (or too much)
            if not sh("pgrep", "-xi", target):
                return f"No {target} window is open"
            sh(*(["pkill", "-xi", target] if what == "close" else ["pkill", "-9", "-xi", target]))
            return f"Closed {target}"
        if have("xdotool") and what in ("minimize",):
            sh("xdotool", "getactivewindow", "windowminimize")
            return "Minimized"
        raise RuntimeError(f"window control '{what}' is only built for Hyprland so far")
    import desktop
    sel = ""
    pid = 0
    clients = json.loads(sh("hyprctl", "clients", "-j") or "[]")
    if target:
        want = re.sub(r"[^a-z0-9]", "", target.lower())
        try:
            on_screen = str(json.loads(sh("hyprctl", "activeworkspace", "-j") or "{}").get("name", ""))
        except ValueError:
            on_screen = ""
        # The one on the workspace in front first, then the most recently used: never the list's order.
        hits = [c for c in clients if want and not desktop.is_own_window(c)
                and (want in re.sub(r"[^a-z0-9]", "", c["class"].lower())
                     or want in re.sub(r"[^a-z0-9]", "", c["title"].lower()))]
        if not hits:
            if what in ("close", "kill") and not re.search(r"\b(?:tabs?|pages?|videos?|songs?|music|sites?|chats?)\b", target, re.I):
                return f"No {target} window is open"   # nothing to close: say so now (a model round trip would find the same)
            # "close both Spotify tabs": browser tabs, not a window - the model does it (live 2026-12-21)
            raise RuntimeError(f"no window like {target}")
        best = min(hits, key=lambda c: (c.get("workspace", {}).get("name") != on_screen, c.get("focusHistoryID", 99)))
        sel, pid = best["address"], best["pid"]
    else:  # "this", "it", "here": the window the user is on, never Nimbus's own bar
        w = desktop.target_window([{"address": c["address"], "class": c["class"],
                                    "workspace": c.get("workspace", {}).get("name", ""),
                                    "recent": c.get("focusHistoryID", 99)} for c in clients])
        if w:
            sel = w["address"]
            pid = next((c["pid"] for c in clients if c["address"] == sel), 0)
    win = f'window="address:{sel}"' if sel else ""

    def d(lua):
        sh("hyprctl", "dispatch", lua)
    if what in ("minimize", "move"):
        journal.note_window_change("move", address=sel)
    elif what in ("maximize", "fullscreen"):
        journal.note_window_change("mode", address=sel)
    if what == "focus":
        if not sel:
            raise RuntimeError(f"no window like {target}")
        d(f'hl.dsp.focus({{{win}}})')
        return f"Switched to {target}"
    if what == "minimize":
        d(f'hl.dsp.window.move({{workspace="special:minimized", follow=false{", " + win if win else ""}}})')
        _hide_empty_special()
        return "Minimized"
    if what in ("maximize", "fullscreen"):
        if sel:
            d(f'hl.dsp.focus({{{win}}})')
        d(f'hl.dsp.window.fullscreen({{mode={0 if what == "fullscreen" else 1}}})')
        return what.capitalize()
    if what == "move":
        d(f'hl.dsp.window.move({{workspace="{ws}", follow=false{", " + win if win else ""}}})')
        return f"Moved to workspace {ws}"
    if what == "close":
        d(f'hl.dsp.window.close({{{win}}})' if win else "hl.dsp.window.close()")
        time.sleep(0.15)
        _hide_empty_special()
        return "Closed"
    if what == "kill":
        if sel:
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        else:
            d("hl.dsp.window.kill()")
        return "Force quit"
    raise ValueError(what)


def undo_cmd(scope: str) -> dict:
    """"Undo that" (the last change) or "undo the last task" (everything the last task changed)."""
    r = journal.undo_task() if scope == "task" else journal.undo_last()
    out = {"say": r["say"]}
    if r.get("ok") or scope == "task":
        tid = r.get("task") or (journal.find(r.get("id", "")) or {}).get("task")
        if tid:
            out["card"] = journal.card(tid, title="Undone" if r.get("ok") else "")
    return out


# ================================================================ the words

ASKS = r"(?:what(?:'s|s| is)|tell me|show me|how(?:'s| is)|check|give me)?\s*(?:the\s+|my\s+)?"
RULES: list[tuple[str, callable]] = []


def rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@rule(r"^(.*(?:sticky|stickies|post-?it).*)$")
def _sticky(m):  # sticky notes: make, add to, tick off, pin, recolour, show (words live in stickies.py)
    return stickies.match(m.group(1))


@rule(r"^(?:(?:when|whenever|if|every time|each time|once)\s+.+|(?:list|show|what are)\s+(?:me\s+)?(?:all\s+)?(?:my\s+)?(?:triggers|automations)"
      r"|what triggers do i have|(?:disable|turn off|pause|enable|turn on|resume)\s+(?:the\s+)?.*(?:trigger|automation).*)$")
def _trigger_voice(m):  # event triggers: "when I plug in the monitor, move Chrome to it", "list my triggers", "disable ..."
    import triggers
    return triggers.voice_rule(m.string)


def _inbox_rule(m):
    """Inbox triage owns its phrases ("next", "archive", "reply: ...") only while a triage walk is running."""
    if not inbox.handles(m.group(0)):
        return None
    if (not inbox.active() and inbox.backend_factory is inbox.ImapBackend and not integrations.mail_configured()
            and inbox.START.match(inbox._norm(m.group(0)))):
        return None  # triage reads IMAP only; with no IMAP setup "check my inbox" goes to the signed-in webmail in the browser
    return {"do": "inbox", "text": m.group(0)}


RULES.insert(0, (re.compile(r"^.+$", re.I | re.S), _inbox_rule))  # first, so "next" means the next email, not the next track


_EXIT_FS = re.compile(r"^(?:exit|leave|close|quit|escape|get out of|come out of|turn off|undo|stop|end|cancel|no(?: more)?)\s+(?:the\s+|this\s+)?"
                      r"full[\s-]?screen(?:\s+mode)?(?:\s+(?:of|in|on|for)\s+(?:the\s+)?(.+?))?(?:\s+(?:video|window|mode))?$", re.I)


def _exit_fullscreen_rule(m):
    """'exit full screen (of Chrome)': leave full screen. Never a window close (live 2026-12-21: it was read as
    'close the window called full screen of Chrome')."""
    t = (m.group(1) or "").strip()
    return {"do": "exit_fullscreen", "target": t}


RULES.insert(1, (_EXIT_FS, _exit_fullscreen_rule))
_THING = r"(?:message|email|e-mail|mail|text|sms|call|link|site|website|page|offer|pop-?up|notification|letter|whatsapp|dm|invoice|screen|one|number)"
_SCAMMY = r"(?:a\s+)?(?:scam|scams|scammy|phishing|fraud|fraudulent|con)"
_REAL = r"(?:legit|legitimate|real|fake|genuine|safe|suspicious|trustworthy)"


@rule(r"^(?:is|does|do|could|can you tell if|check (?:if|whether))\s+(?:this|that|it|the|my)?\s*(?:\w+\s+){0,2}?" + _SCAMMY + r"\b.*$"
      r"|^(?:is|are)\s+(?:this|that|these|the|my)\s+(?:\w+\s+)?" + _THING + r"\s+(?:a\s+|really\s+)?" + _REAL + r"\b.*$"
      r"|^(?:scam|phishing)\s*check\b.*$"
      r"|^check\s+(?:this|that|it|the\s+\w+)\s+(?:for|if|is)\s+.*(?:scam|phishing|fraud|fake|legit).*$"
      r"|^(?:am i|is someone)\s+(?:being\s+)?(?:scammed|scamming me).*$")
def _scam(m):
    return {"do": "scam_check", "source": scamcheck.source_of(m.group(0))}


_ZONE_ALIAS = {"new york": "America/New_York", "nyc": "America/New_York", "la": "America/Los_Angeles", "san francisco": "America/Los_Angeles",
               "dubai": "Asia/Dubai", "delhi": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "india": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
               "bengaluru": "Asia/Kolkata", "japan": "Asia/Tokyo", "uk": "Europe/London", "england": "Europe/London", "china": "Asia/Shanghai",
               "beijing": "Asia/Shanghai", "singapore": "Asia/Singapore", "hong kong": "Asia/Hong_Kong", "seoul": "Asia/Seoul",
               "sydney": "Australia/Sydney", "paris": "Europe/Paris", "berlin": "Europe/Berlin", "rome": "Europe/Rome",
               "madrid": "Europe/Madrid", "moscow": "Europe/Moscow", "istanbul": "Europe/Istanbul", "cairo": "Africa/Cairo",
               "toronto": "America/Toronto", "chicago": "America/Chicago", "mexico city": "America/Mexico_City", "lisbon": "Europe/Lisbon",
               "porto": "Europe/Lisbon", "tokyo": "Asia/Tokyo", "london": "Europe/London", "karachi": "Asia/Karachi", "dhaka": "Asia/Dhaka"}


def _zone_for(place: str):
    """A place name -> (zoneinfo.ZoneInfo, the name to show). Raises ValueError for a place nobody can find."""
    import zoneinfo
    want = re.sub(r"\s+", " ", place.strip().lower().strip(".?!"))
    key = _ZONE_ALIAS.get(want)
    if not key:
        for z in zoneinfo.available_timezones():
            if z.split("/")[-1].replace("_", " ").lower() == want:
                key = z
                break
    if not key:
        raise ValueError(f"I don't know the time in {place.strip()}")
    return zoneinfo.ZoneInfo(key), want.title()


def world_clock(place: str, now: dt.datetime | None = None) -> dict:
    """What time it is somewhere else: the card carries the place, the weekday there and how far ahead of you it is."""
    zone, name = _zone_for(place)
    here = (now or dt.datetime.now().astimezone())
    there = here.astimezone(zone)
    delta = (there.utcoffset() - here.utcoffset()).total_seconds() / 3600
    if abs(delta) < 1e-9:
        gap = "the same time as you"
    else:
        h, m = divmod(round(abs(delta) * 60), 60)
        span = " ".join(x for x in (f"{h} hour" + ("s" if h != 1 else "") if h else "", f"{m} minutes" if m else "") if x)
        gap = f"{span} {'ahead of' if delta > 0 else 'behind'} you"
    clock = there.strftime("%H:%M")
    return {"say": f"It's {there.strftime(tf('%-I:%M %p'))} in {name}", "card": {
        "type": "info", "icon": "schedule", "title": there.strftime(tf("%-I:%M %p")), "text": f"{name}  ·  {gap}",
        "place": name, "weekday": there.strftime("%A"), "time": clock, "offset": gap}}


@rule(r"^(?:what(?:'s| is) the |tell me the |what )?time(?: is it)? in ([a-z][a-z .'-]{1,40})$")
def _time_in(m):
    return {"do": "say_time", "place": m.group(1)}


@rule(r"^(?:what(?:'s| is) the |tell me the |what )?time(?: is it)?(?: now)?$|^what time is it$|^(?:abhi\s+)?(?:kitne\s+baje\s+(?:hain?|hue)|time\s+kya\s+(?:hai|hua)|samay\s+kya\s+hai)(?:\s+abhi)?$")
def _time(m):
    return {"do": "say_time"}


@rule(r"^(?:what(?:'s| is) )?(?:the |today'?s )?(?:date|day)(?: today)?$|^what day is (?:it|today)$")
def _date(m):
    return {"do": "say_date"}


# speech-to-text mangles "start a timer" into "start us timer", "starter timer", "set one timer"...: still a timer
TIMER_VERB = r"(?:set|start|starter|starts|put|begin)"
TIMER_VERB = r"(?:set\s+up|" + TIMER_VERB[3:]
TIMER_JUNK = r"(?:a|an|the|my|us|uh|ah|um|er|one|on|of|hey|ok)"


@rule(r"^" + TIMER_VERB + r"\s+(?:" + TIMER_JUNK + r"\s+)?timer\s+(?:on\s+)?(?:for|of|to|in)\s+" + DUR + r"$"
      r"|^starter\s+timer\s+(?:for|of|to|in)\s+" + DUR + r"$")
def _timer_junk(m):
    return {"do": "timer", "secs": seconds_of(m.group(1) or m.group(2)), "label": ""}


@rule(r"^(?:set|start|put)?\s*(?:a|an)?\s*" + DUR + r"\s*timer(?:\s+(?:and\s+)?(?:for|called|named|to|call\s+it|name\s+it|label\s+it|titled)\s+(.+))?$")
def _timer1(m):
    if seconds_of(m.group(1)) is None or re.fullmatch(r"(?:us|uh|ah|um)\s*s?", m.group(1).strip(), re.I):
        return None
    return {"do": "timer", "secs": seconds_of(m.group(1)), "label": (m.group(2) or "").strip()}


@rule(r"^(?:(?:set|start|put)\s+(?:a|an)?\s*)?timer\s+(?:for|of|to)\s+" + DUR + r"(?:\s+(?:and\s+)?(?:for|called|named|to|call\s+it|name\s+it|label\s+it|titled)\s+(.+))?$")
def _timer2(m):
    return {"do": "timer", "secs": seconds_of(m.group(1)), "label": (m.group(2) or "").strip()}


@rule(r"^(?:set|start|put)\s+(?:a|an|the|my)\s+([a-z][a-z ]{1,30}?)\s+timer\s+(?:for|of|to)\s+" + DUR + r"$")
def _timer_named_first(m):   # "set a pasta timer for 5 minutes"
    secs = seconds_of(m.group(2))
    return {"do": "timer", "secs": secs, "label": m.group(1).strip()} if secs else None


@rule(r"^(?:set an alarm|wake me up)\s+(?:for|at)\s+(.+?)(?:\s+(?:for|to)\s+(.+))?$")
def _alarm(m):
    return {"do": "remind_at", "when": m.group(1), "label": m.group(2) or "Alarm"}


@rule(r"^remind me (?:in|after)\s+" + DUR + r"\s+(?:to\s+|that\s+|about\s+)?(.+)$")
def _remind_in(m):
    return {"do": "remind_in", "secs": seconds_of(m.group(1)), "label": m.group(2)}


@rule(r"^remind me (?:to\s+|that\s+|about\s+)?(.+?)\s+(?:in|after)\s+" + DUR + r"$")
def _remind_in2(m):
    return {"do": "remind_in", "secs": seconds_of(m.group(2)), "label": m.group(1)}


@rule(r"^remind me (?:at|by)\s+([\d:.]+\s*(?:am|pm|a\.m\.|p\.m\.)?|noon|midnight)\s+(?:to\s+|that\s+|about\s+)?(.+)$")
def _remind_at(m):
    return {"do": "remind_at", "when": m.group(1), "label": m.group(2)}


@rule(r"^remind me (?:to\s+|that\s+|about\s+)?(.+?)\s+(?:at|by)\s+([\d:.]+\s*(?:am|pm|a\.m\.|p\.m\.)?|noon|midnight)$")
def _remind_at2(m):
    return {"do": "remind_at", "when": m.group(2), "label": m.group(1)}


FOCUS_WORD = r"(?:focus|pomodoro|deep work)"


@rule(r"^(?:(?:start|begin|run|enter|go into|kick off|set up|do)\s+)?(?:(?:a|an|my|the)\s+)?(?:" + DUR + r"\s+)?" + FOCUS_WORD
      + r"(?:\s+(?:session|mode|timer|time|block|sprint))?(?:\s+(.+))?$")
def _focus_start(m):
    t = m.group(0).lower()
    rest = m.group(2) or ""
    verb = re.match(r"^(?:start|begin|run|enter|go into|kick off|set up|do)\b", t)
    word = re.search(FOCUS_WORD + r"\s+(?:session|mode|timer|time|block|sprint)\b", t)
    secs = seconds_of(m.group(1) or "") or seconds_of(re.sub(r"^(?:for|of)\s+", "", rest))
    if not (verb or word or secs):  # a bare "focus firefox" is the window command
        return None
    if re.match(r"^(?:on|for)\s+(?:the\s+)?(?:window|tab|terminal|browser|firefox|chrome|code)\b", rest) and not (verb or word):
        return None
    music = bool(re.search(r"\b(?:with|and|plus)\s+(?:some\s+)?(?:music|lofi|lo-fi|tunes)\b", rest))
    label = re.sub(r"\b(?:with|and|plus)\s+(?:some\s+)?(?:music|lofi|lo-fi|tunes)\b", "", rest)
    label = re.sub(r"\b(?:for\s+|of\s+)?(?:\d+(?:[.,]\d+)?|an?|half an?)\s*(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|h|m)\b",
                   "", label, flags=re.I)
    label = re.sub(r"^(?:on|called|named|for|to)\s+", "", label.strip(" ,."))
    label = re.sub(r"\s+(?:for|of)$", "", label).strip(" ,.")
    label = re.sub(r"^(?:the|my)\s+", "", label)
    return {"do": "focus", "act": "start", "secs": secs, "label": label, "music": music}


@rule(r"^(?:pause|hold|break)\s+(?:the\s+|my\s+)?(?:focus|pomodoro)(?:\s+(?:session|mode|timer))?$")
def _focus_pause(m):
    return {"do": "focus", "act": "pause"}


@rule(r"^(?:resume|continue|unpause|restart)\s+(?:the\s+|my\s+)?(?:focus|pomodoro)(?:\s+(?:session|mode|timer))?$")
def _focus_resume(m):
    return {"do": "focus", "act": "resume"}


@rule(r"^(?:stop|end|cancel|finish|quit|exit|leave)\s+(?:the\s+|my\s+)?(?:focus|pomodoro)(?:\s+(?:session|mode|timer))?$")
def _focus_stop(m):
    return {"do": "focus", "act": "stop"}


@rule(r"^(?:add|extend|give me)\s+(?:the\s+)?(?:focus(?:\s+(?:session|timer))?\s+)?" + DUR + r"(?:\s+(?:more|extra|to (?:the |my )?focus(?:\s+(?:session|timer))?))?$")
def _focus_extend(m):
    if "focus" not in m.group(0).lower():
        return None
    return {"do": "focus", "act": "extend", "secs": seconds_of(m.group(1))}


@rule(r"^(?:how(?:'s| is) (?:my |the )?focus(?:\s+(?:session|going))?(?: going)?|focus (?:status|left|remaining)|how long (?:is )?(?:left )?(?:on |in )?(?:my |the )?focus(?: session)?(?: left)?)$")
def _focus_status(m):
    return {"do": "focus", "act": "status"}


@rule(r"^(?:how (?:much|long) (?:have i|did i|i)\s+(?:focused?|focussed)(?:\s+(?:today|so far))?|(?:my |show (?:me )?(?:my )?|what(?:'s| is) my )?focus (?:stats|stat|summary|time|streak|total)(?:\s+today)?|how (?:much|long) (?:have i|did i) (?:been )?focus(?:ed|ing)(?:\s+(?:today|so far))?)$")
def _focus_stats(m):
    return {"do": "focus", "act": "stats"}


@rule(r"^(?:my |show (?:me )?(?:my )?)?focus (?:stats|summary|time) (?:this|for the|over the last|last)\s*(?:week|7 days)$|^how (?:much|long) (?:did|have) i focus(?:ed)? (?:this|last) week$")
def _focus_week(m):
    return {"do": "focus", "act": "week"}


@rule(r"^(?:cancel|stop|delete|remove|clear)\s+(?:the\s+|my\s+|all\s+(?:the\s+)?)?(timer|reminder|alarm)s?(?:\s+(?:for|called)\s+(.+))?$")
def _cancel(m):
    return {"do": "cancel_timer", "which": m.group(2) or "", "all": "all" in m.group(0).lower()}


@rule(r"^(?:how (?:much|long) (?:time )?(?:is )?left(?: on (?:the|my) timer)?|(?:show|list) (?:my |the )?(?:timers|reminders)|what timers?.*)$")
def _timers(m):
    return {"do": "list_timers"}


@rule(r"^" + ASKS + r"(?:weather|forecast|temperature)(?:\s+like)?(?:\s+(?:today|now|outside|out there))?(?:\s+(?:in|for|at)\s+([a-z .'-]+?))?(?:\s+(today|tomorrow))?\??$"
      r"|^(?:is it (?:going to )?(?:rain|snow|cold|hot|sunny))(?:ing)?(?:\s+(?:in|at)\s+([a-z .'-]+?))?(?:\s+(today|tomorrow))?\??$"
      r"|^(?:do i need an umbrella)(?:\s+(today|tomorrow))?\??$")
def _weather(m):
    g = [x for x in m.groups()]
    where = next((x for x in (g[0], g[2] if len(g) > 2 else None) if x and x.lower() not in ("today", "tomorrow")), "")
    day = next((x for x in g if x and x.lower() in ("today", "tomorrow")), "")
    return {"do": "weather", "where": (where or "").strip(), "day": day.lower()}


@rule(r"^(?:what(?:'s| is)\s+|calculate\s+|compute\s+|how much is\s+)?([\d(][\d\s.,+\-*/x×÷^()%]*[\d)%]|[\d.,]+\s*(?:%|percent)\s+of\s+[\d.,]+"
      r"|(?:the\s+)?square root of\s+[\d.]+|[\w\s.]+?\s(?:plus|minus|times|multiplied by|divided by|over|to the power of)\s[\w\s.]+|[\d.]+\s+(?:squared|cubed))\??$")
def _calc(m):
    expr = m.group(1).strip()
    if not re.search(r"\d", expr) and not re.search(r"\b(?:" + "|".join(k for k in NUM_WORDS if " " not in k) + r")\b", expr, re.I):
        return None
    return {"do": "calc", "expr": expr}


@rule(r"^(?:convert\s+|what(?:'s| is)\s+|how (?:many|much) (?:is\s+)?)?([\d.,]+|a|an|one)(?:(?<=[\d.,])\s*|\s+)([a-z°$€£₹/ ]+?)\s+(?:in|to|into|as|in to)\s+([a-z°$€£₹/ ]+?)\??$")
def _convert(m):
    if not (known_unit(m.group(2)) and known_unit(m.group(3))):
        return None  # "a dog in a car": not a unit question, so the model gets it
    return {"do": "convert", "amount": m.group(1).strip(), "a": m.group(2).replace("°", "").strip(), "b": m.group(3).replace("°", "").strip()}


@rule(r"^how many\s+([a-z ]+?)\s+(?:are\s+)?in\s+(?:a|an|one|([\d.]+))\s+([a-z ]+?)\??$")
def _convert2(m):
    if not (known_unit(m.group(3)) and known_unit(m.group(1))):
        return None
    return {"do": "convert", "amount": m.group(2) or "1", "a": m.group(3), "b": m.group(1)}


@rule(r"(?i)^(?!.*(?:song|music|playlist|video|album)).*(?:colou?r|eye ?dropper|palette|contrast|swatch|\bpick$|#[0-9a-f]{3,6}\b)")
def _palette(m):
    import colorpick  # eyedropper, palette and contrast check (numpy + Pillow, loaded only when asked)
    return colorpick.parse(m.string)


@rule(r"^(?:take|grab|capture|make)\s+(?:a\s+)?(?:screen ?shot|screen capture|snapshot)(?:\s+of\s+(?:the\s+|this\s+|an\s+|a\s+)?(window|area|region|part|selection|screen|whole screen))?$"
      r"|^screen ?shot(?:\s+(?:the|this)\s+(window|area|region|screen))?$")
def _shot(m):
    k = next((x for x in m.groups() if x), "screen").lower()
    return {"do": "screenshot", "kind": {"region": "area", "part": "area", "selection": "area", "whole screen": "screen"}.get(k, k)}


@rule(r"^(?:set\s+)?(?:the\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(\d+)\s*%?$|^(?:turn|make|set)\s+(?:the\s+)?(?:screen\s+)?brightness\s+(up|down|max|min)$"
      r"|^(brighter|dimmer|dim the screen|brighten the screen)$|^brightness\s+(up|down|max|min)$"
      r"|^(?:(?:set|turn|make)\s+)?(?:the\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(low(?:est)?|high(?:est)?|minimum|maximum|full|medium|half)$")
def _bright(m):
    g = next(x for x in m.groups() if x).lower()
    words = {"low": "20", "lowest": "min", "minimum": "min", "high": "80", "highest": "max", "maximum": "max", "full": "max", "medium": "50", "half": "50"}
    return {"do": "brightness", "arg": {"brighter": "up", "brighten the screen": "up", "dimmer": "down", "dim the screen": "down", **words}.get(g, g)}


@rule(r"^(?:turn|switch|toggle)\s+(on|off)\s+(?:the\s+)?(wi-?fi|wifi|bluetooth|airplane mode|flight mode)$"
      r"|^(?:turn|switch)\s+(?:the\s+)?(wi-?fi|wifi|bluetooth|airplane mode|flight mode)\s+(on|off)$"
      r"|^(enable|disable)\s+(?:the\s+)?(wi-?fi|wifi|bluetooth|airplane mode|flight mode)$")
def _radio(m):
    g = [x.lower() for x in m.groups() if x]
    on = any(x in ("on", "enable") for x in g)
    what = next(x for x in g if x not in ("on", "off", "enable", "disable"))
    what = {"wi-fi": "wifi", "flight mode": "airplane", "airplane mode": "airplane"}.get(what, what)
    return {"do": "radio", "what": what, "on": on}


@rule(r"^(connect|disconnect)\s+(?:to\s+)?(?:my\s+|the\s+)?(.+?)(?:\s+(?:via|over|on)\s+bluetooth)?$")
def _bt(m):
    if re.search(r"wi-?fi|internet|vpn|server|ssh", m.group(2), re.I):
        return None
    if re.match(r"(?:adobe\s+)?(?:premiere|after\s*effects|ae\b|obs|spotify|chrome|firefox|discord|steam|zoom|teams|slack|vs\s?code|photoshop|illustrator|resolve|blender)", m.group(2).strip(), re.I):
        return None   # an app, not a Bluetooth device
    return {"do": "bluetooth", "name": m.group(2), "on": m.group(1).lower() == "connect"}


@rule(r"^(?:switch|change|set|move|send)\s+(?:the\s+)?(?:audio|sound|output)\s+(?:output\s+)?to\s+(?:my\s+|the\s+)?(.+)$"
      r"|^(?:play|use)\s+(?:sound|audio)\s+(?:on|through|from)\s+(?:my\s+|the\s+)?(.+)$")
def _audio(m):
    return {"do": "audio_out", "name": next(x for x in m.groups() if x)}


DEV = (r"(?:headphones?|headset|earbuds?|earphones?|airpods|buds|speakers?|soundbar|tv|hdmi|monitor|bluetooth(?: speaker)?|usb(?: headset)?"
       r"|[\w' -]*(?:headphones|speakers|headset|buds))")


@rule(r"^(?:what(?:'s| is| are)\s+)?(?:show\s+|list\s+|open\s+)?(?:me\s+)?(?:my\s+|the\s+)?(?:audio|sound)\s+(?:outputs?|devices?)(?:\s+(?:are there|do i have))?$"
      r"|^(?:where(?:'s| is) (?:my |the )?(?:sound|audio) (?:playing|going|coming out))$|^(?:show|list)\s+(?:my\s+)?(?:output devices|bluetooth devices|speakers and headphones)$"
      r"|^(?:what(?:'s| is)\s+)?(?:my\s+|the\s+)?(?:default\s+)?(?:audio|sound)\s+output(?:\s+device)?$")
def _audio_list(m):
    return {"do": "audio_list", "focus": "bluetooth" if "bluetooth" in m.group(0).lower() else ""}


AUDIO_APPS = {"spotify", "chrome", "google chrome", "firefox", "brave", "edge", "vivaldi", "opera", "vlc", "mpv", "discord",
              "zoom", "teams", "slack", "telegram", "whatsapp", "steam", "obs", "kodi", "jellyfin", "plex", "tidal", "deezer",
              "rhythmbox", "audacious", "clementine", "amberol", "youtube", "netflix", "browser", "the browser", "apple music"}


@rule(r"^(?:play|put|move|send|route|switch|output)\s+(?!(?:the\s+)?(?:sound|audio|music|sounds)\b)(.+?)(?:'s)?(?:\s+(?:sound|audio))?\s+(?:on|to|through|via|over)\s+(?:my\s+|the\s+)?("
      + DEV + r")$")
def _audio_app(m):
    app = re.sub(r"^(?:the\s+)?", "", m.group(1).strip(), flags=re.I)
    if not app:
        return None
    # "play jazz on my speakers" asks for music, not for an app to be moved: only a known app name counts after "play"
    if m.group(0).split()[0].lower() == "play" and app.lower() not in AUDIO_APPS:
        return None
    return {"do": "audio_app", "app": app, "name": m.group(2)}


@rule(r"^(?:set|turn|put|make)\s+(?:my\s+|the\s+)?(" + DEV + r")\s+(?:volume\s+)?(?:to|at)\s+(\d{1,3})\s*(?:%|percent)?$"
      r"|^(?:set|turn)\s+(?:my\s+|the\s+)?(" + DEV + r")\s+volume\s+(?:to\s+)?(\d{1,3})\s*(?:%|percent)?$"
      r"|^(?:turn|put)\s+(?:my\s+|the\s+)?(" + DEV + r")\s+volume\s+(up|down)$"
      r"|^(?:turn\s+)?(?:my\s+|the\s+)?(" + DEV + r")\s+volume\s+(up|down)$"
      r"|^(?:turn|put)\s+(?:my\s+|the\s+)?(" + DEV + r")\s+(up|down)$")
def _audio_vol(m):
    g = [x for x in m.groups() if x]
    dev, val = g[0], g[1].lower()
    if val in ("up", "down"):
        return {"do": "audio_vol", "name": dev, "delta": 10 if val == "up" else -10}
    return {"do": "audio_vol", "name": dev, "pct": min(100, int(val))}


@rule(r"^(mute|unmute)\s+(?:my\s+|the\s+)?(" + DEV + r")$")
def _audio_mute(m):
    return {"do": "audio_mute", "name": m.group(2), "state": m.group(1).lower() == "mute"}


@rule(r"^(?:read|speak)(?: (?:out|aloud))?\s+(?:(?:this|that|the|my)\s+)?(?:selected(?: text)?|selection|highlighted(?: text)?)(?: (?:out loud|aloud|to me))?$"
      r"|^read (?:this|that|it|the clipboard|my clipboard) (?:out loud|aloud|to me)$|^read (?:out loud|to me)$")
def _read_aloud(m):
    return {"do": "tts", "what": "read"}


@rule(r"^(mute|silence|unmute|unsilence) (?:the |your |nimbus'?s? )?(?:spoken )?(?:replies|voice|answers|responses)$"
      r"|^(?:turn|switch) (on|off) (?:the |your |nimbus'?s? )?(?:spoken )?(?:replies|voice)$"
      r"|^(speak|read out) (?:the |your |my )?(?:replies|answers|responses)$")  # "talk to me" / "stop talking" / "speak faster" are Talkback's
def _tts_mute(m):
    g = (next((x for x in m.groups() if x), "speak") or "speak").lower()
    return {"do": "tts", "what": "replies", "on": g in ("on", "unmute", "unsilence", "speak", "read out")}


@rule(r"^(mute|unmute)\s+(?:my\s+|the\s+)?(?:mic|microphone)$|^(?:turn|switch)\s+(on|off)\s+(?:my\s+|the\s+)?(?:mic|microphone)$")
def _mic(m):
    g = next(x for x in m.groups() if x).lower()
    return {"do": "mic", "state": {"mute": "on", "unmute": "off", "off": "on", "on": "off"}[g]}


@rule(r"^(?:turn|switch|put|set|start|stop|enable|disable)\s+(on|off)?\s*(?:my\s+|the\s+)?(?:game|gaming)\s+mode\s*(on|off)?$"
      r"|^(?:game|gaming)\s+mode\s*(on|off)?$|^(?:enter|exit|leave|start|stop|end)\s+(?:game|gaming)\s+mode$")
def _game_mode(m):
    t = m.group(0).lower()
    if re.match(r"(?:exit|leave|end)\s", t):  # the window-close rule would take "exit ..." first
        return {"do": "profile", "what": "off"}
    for rx, fn in RULES:  # "gaming mode", "start game mode", "turn off gaming mode" belong to the modes (profiles.py), which also run this
        if fn.__name__ in ("_profile_set", "_profile_off"):
            pm = rx.match(re.sub(r"^(?:please\s+)?", "", t))
            if pm and fn(pm):
                return None
    g = next((x for x in m.groups() if x), "").lower()
    on = {"on": True, "off": False}.get(g)
    if on is None:
        on = True if re.match(r"(?:turn|switch|put|set|start|enable|enter)\b", t) else False if re.match(r"(?:stop|disable|exit|leave|end)\b", t) else None
    return {"do": "game_mode", "on": on}


def _win_app(name: str):
    """The cleaned app name when it is an app that is making sound right now (Windows only), else None."""
    if not WIN or re.sub(r"^(?:the|my)\s+", "", name.strip().lower()) in ("notifications", "notification"):
        return None  # "mute notifications" means do-not-disturb, handled by its own rule
    try:
        import win_audio
        return name if win_audio.find(name) else None
    except Exception:  # noqa: BLE001
        return None


@rule(r"^(mute|unmute)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:volume|sound|audio))?$")
def _app_mute(m):
    app = _win_app(m.group(2))
    return {"do": "app_volume", "app": app, "mute": m.group(1).lower() == "mute"} if app else None


@rule(r"^(?:(?:set|turn|put)\s+)?(?:the\s+)?(.+?)\s+(?:volume\s+)?(?:to|at)\s+(\d{1,3})\s*%?$|^(.+?)\s+volume\s+(\d{1,3})\s*%?$")
def _app_set(m):
    app = _win_app(m.group(1) or m.group(3))
    return {"do": "app_volume", "app": app, "set": int(m.group(2) or m.group(4))} if app else None


@rule(r"^turn\s+(?:the\s+)?(.+?)\s+(up|down)(?:\s+(?:by\s+)?(\d{1,3}))?$|^(?:turn\s+)?(?:the\s+)?(.+?)\s+(louder|quieter)$")
def _app_nudge(m):
    app = _win_app(m.group(1) or m.group(4))
    up = (m.group(2) or m.group(5)) in ("up", "louder")
    step = int(m.group(3) or 10)
    return {"do": "app_volume", "app": app, "change": step if up else -step} if app else None


@rule(r"^(?:turn\s+|switch\s+)?(on|off|enable|disable|toggle)\s+(?:do not disturb|dnd|notifications)$"
      r"|^(?:turn|switch)\s+(?:do not disturb|dnd)\s+(on|off)$|^(?:do not disturb|dnd)(?:\s+(on|off))?$"
      r"|^(silence|mute|unmute|unsilence) (?:my |the )?notifications$")
def _dnd(m):
    g = next((x for x in m.groups() if x), "toggle").lower()
    if "notifications" in m.group(0).lower() and g in ("on", "enable", "unmute", "unsilence"):
        return {"do": "dnd", "on": False}
    return {"do": "dnd", "on": {"on": True, "enable": True, "silence": True, "mute": True, "off": False,
                                "disable": False, "toggle": None}.get(g)}


@rule(r"^(?:turn|switch)\s+(on|off)\s+(?:the\s+)?(?:night light|night mode|blue light filter|warm (?:screen|colors))$"
      r"|^(?:turn|switch)\s+(?:the\s+)?(?:night light|night mode|blue light filter)\s+(on|off)$|^night (?:light|mode)\s*(on|off)?$")
def _night(m):
    g = next((x for x in m.groups() if x), "on").lower()
    return {"do": "night", "on": g == "on"}


@rule(r"^(?:install|add|get)\s+(?:the\s+|a\s+)?skill(?:\s*pack)?\s+(?:from\s+)?(\S.*)$")
def _skill_install(m):
    return {"do": "skill_install", "src": m.group(1).strip()}


@rule(r"^(?:confirm|yes,?\s*(?:do\s+)?)\s*(?:the\s+)?skill(?:\s*pack)?\s+install(?:ation)?$|^confirm skill$")
def _skill_confirm(m):
    return {"do": "skill_confirm"}


@rule(r"^(?:lock)\s+(?:the\s+|my\s+)?(?:screen|computer|pc|laptop)$|^lock$")
def _lock(m):
    return {"do": "lock"}


@rule(r"^(?:go to\s+|put (?:the |my )?(?:computer|pc|laptop) to\s+)?(sleep|suspend|hibernate)(?:\s+(?:the|my)\s+(?:computer|pc|laptop))?$"
      r"|^(restart|reboot|shut down|shutdown|power off|log out)(?:\s+(?:the|my)\s+(?:computer|pc|laptop))?$")
def _power(m):
    return {"do": "power", "what": next(x for x in m.groups() if x).lower()}


@rule(r"^(?:open\s+(?:the\s+)?)?(?:nimbus\s+)?settings$|^open\s+nimbus\s+settings$")
def _nimbus_settings(m):  # Nimbus's own settings window; Windows has none, so it opens the system settings as before
    return {"do": "settings", "page": "nimbus"}


@rule(r"^(?:open\s+(?:the\s+)?)?(wi-?fi|network|bluetooth|sound|audio|display|screen|power|battery)\s+settings$")
def _settings(m):
    g = (m.group(1) or "settings").lower()
    return {"do": "settings", "page": {"wi-fi": "wifi", "audio": "sound", "screen": "display", "battery": "power"}.get(g, g)}


@rule(r"^(?:what(?:'s|s| is)|who(?:'s|s| is))\s+(?:eating|using|hogging|hammering|maxing(?: out)?|killing|taking)\s+(?:up\s+)?(?:all\s+)?(?:of\s+)?(?:my|the)\s+(gpu|cpu|ram|memory)\??$"
      r"|^(?:what(?:'s| is)\s+)?(?:using|eating)\s+(?:my|the)\s+(gpu|cpu|ram|memory)\??$|^top\s+(gpu|cpu|ram|memory)\s+(?:users|processes|apps)$")
def _top(m):
    return {"do": "system", "focus": next(x for x in m.groups() if x).lower(), "top": True}


@rule(r"^(?:what(?:'s|s)?|which)\s+(?:(?:app|apps|program|programs|process|processes|application|applications|thing|one)\s+)?(?:is\s+|are\s+)?"
      r"(?:uses?|using|takes?|taking|eats?|eating|hogs?|hogging)\s+(?:up\s+)?the\s+(?:most|more)\s+(gpu|cpu|ram|memory)(?:\s+(?:on|in|of)\s+(?:my|the)\s+(?:pc|computer|laptop|machine|system))?\??$"
      r"|^(?:what|which)\s+(?:app|apps|program|programs|process|processes|application|applications)\s+(?:is\s+|are\s+)?(?:eating|using|hogging|taking)\s+(?:up\s+)?(?:my|the)\s+(gpu|cpu|ram|memory)\??$")  # winfix-r4:models-sys
def _top_most(m):
    return {"do": "system", "focus": next(x for x in m.groups() if x).lower(), "top": True}


@rule(r"^" + ASKS + r"(battery|cpu|ram|memory|disk|storage|disk space|system|computer|pc|gpu)(?:\s+(?:usage|status|level|left|space|stats|info|information|specs|details))?(?:\s+(?:is\s+)?(?:left|free|used))?\??$"
      r"|^how much (battery|ram|memory|disk space|storage|space) (?:is |do i have )?(?:left|free|used)?\??$|^how(?:'s| is) my (computer|pc|system) doing\??$|^(?:show(?: me)? )?(?:my )?(system|pc|computer) (?:info|information|stats|specs|details)\??$")
def _sys(m):
    f = next(x for x in m.groups() if x).lower().replace("disk space", "disk")
    return {"do": "system", "focus": "system" if f in ("pc", "computer") else f}


@rule(r"^" + ASKS + r"(?:ip|ip address)\??$")
def _ip(m):
    return {"do": "ip"}


@rule(r"^(?:(?:show|play|run|start|do|give|cycle through|go through|demo)(?: me)?(?: all| every| more)?(?: of)?(?: your| the| all your| all the)?(?: orb| arc)? (?:animations?|scenes|visuals|moods)(?: demo)?"
      r"|(?:orb|animation|animations) demo|(?:show(?: me)?|let me see) what (?:the|your) orb can do)\??$")
def _demo(m):
    return {"do": "demo"}


@rule(r"^(?:what(?:'s| is)\s+(?:this\s+)?(?:song|track|playing)|what song is (?:this|playing)|who(?:'s| is) (?:this|singing|playing)|name (?:of )?this song)\??$")
def _np(m):
    return {"do": "now_playing"}


@rule(r"^(?:skip|go|jump|fast)\s*(?:forward|ahead)?\s+(\d+)\s*(?:s|sec|secs|seconds)(?:\s+(?:forward|ahead))?$|^(?:forward|skip ahead)\s+(\d+)(?:\s*(?:s|seconds))?$")
def _fwd(m):
    return {"do": "media_extra", "what": "seek", "arg": float(next(x for x in m.groups() if x))}


@rule(r"^(?:go|skip|rewind|jump)\s*(?:back|backward)?\s+(\d+)\s*(?:s|sec|secs|seconds)(?:\s+(?:back|backward))?$|^rewind(?:\s+(\d+))?$")
def _back(m):
    n = next((x for x in m.groups() if x), "10")
    return {"do": "media_extra", "what": "seek", "arg": -float(n)}


@rule(r"^(?:restart|replay)\s+(?:the\s+|this\s+)?(?:song|track|video)|^(?:play (?:(?:it|this) )?)?from the (?:start|beginning)$|^start (?:the |this )?(?:song|track) (?:over|again)$")
def _restart(m):
    return {"do": "media_extra", "what": "restart"}


@rule(r"^(?:turn\s+|switch\s+)?(shuffle|repeat)\s*(on|off)?$|^(?:turn|switch)\s+(on|off)\s+(shuffle|repeat)$")
def _shuf(m):
    g = [x.lower() for x in m.groups() if x]
    what = next(x for x in g if x in ("shuffle", "repeat"))
    return {"do": "media_extra", "what": what, "arg": 0 if "off" in g else 1}


@rule(r"^(?:please\s+)?remember(?: that|:)?\s+(?!to\b)(.+)$")
def _remember(m):
    if re.match(r"^(?:this|it|that)$", m.group(1).strip(), re.I):
        return None
    return {"do": "remember", "text": m.group(1).strip()}


@rule(r"^forget (?:that |about |what i said about )?(.+)$")
def _forget(m):
    return {"do": "forget", "text": m.group(1).strip()}


@rule(r"^(?:undo (?:that )?forget(?:ting)?(?: everything)?|bring back (?:what|everything) you forgot|restore (?:my )?memory)$")
def _unforget(m):
    return {"do": "unforget"}


@rule(r"^(?:show|list|what(?:'s| is)) (?:my |the )?(?:pending|unapproved) (?:memor(?:y|ies)|lessons|facts)\??$|^pending memor(?:y|ies)$")
def _mem_pending(m):
    return {"do": "mem_review", "op": "show"}


@rule(r"^(?:yes,? )?(approve|reject) (?:the |that |this )?(?:pending )?memory(?: (\d+|all))?$|^(approve|reject) all (?:pending )?memories$")
def _mem_resolve(m):
    op, ref = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), "all")
    return {"do": "mem_review", "op": op.lower(), "ref": ref}


@rule(r"^edit (?:the |that |this )?(?:pending )?memory(?: (\d+))? to (.+)$")
def _mem_edit(m):
    return {"do": "mem_review", "op": "edit", "ref": m.group(1), "text": m.group(2).strip()}


@rule(r"^delete (?:pending )?memory (\d+)$")
def _mem_delete(m):
    return {"do": "mem_review", "op": "reject", "ref": m.group(1)}


@rule(r"^wipe (?:all )?(?:pending )?memor(?:y|ies)$")
def _mem_wipe(m):
    return {"do": "mem_review", "op": "wipe"}


@rule(r"^confirm wipe(?: memor(?:y|ies))?$")
def _mem_wipe_ok(m):
    return {"do": "mem_review", "op": "wipe_confirm"}


@rule(r"^export (?:my )?memor(?:y|ies)$")
def _mem_export(m):
    return {"do": "mem_review", "op": "export"}


@rule(r"^(?:turn |switch )?(on|off) auto[- ]?approve(?: for)?(?: memory| memories)?$")
def _mem_auto(m):
    return {"do": "mem_review", "op": "auto", "on": m.group(1).lower() == "on"}


def memory_review_action(a: dict):
    """Run a memory-review command; returns the usual {"say", "card"} reply."""
    op, ref = a["op"], a.get("ref")
    notes = lambda title, items: {"type": "notes", "title": title, "items": items}  # noqa: E731
    if op == "show":
        items = memory_review.pending()
        lines = [f"{n}. {i['text']} ({i['at'][:16]}, task {i.get('task') or '-'})" for n, i in enumerate(items, 1)]
        return {"say": f"{len(items)} waiting for your approval" if items else "Nothing is waiting for approval",
                "card": notes("Pending memories", lines[::-1][:8])} if items else "Nothing is waiting for approval"
    if op == "approve" and ref == "all":
        saved = memory_review.approve_all()
        return f"Remembered {len(saved)} thing{'s' if len(saved) != 1 else ''}" if saved else "Nothing is waiting"
    if op == "reject" and ref == "all":
        n = 0
        while memory_review.reject():
            n += 1
        return f"Dropped {n}" if n else "Nothing is waiting"
    if op in ("approve", "edit"):
        saved = memory_review.approve(ref, a.get("text", ""))
        return {"say": "Got it, I'll remember that", "card": {"type": "info", "icon": "neurology", "title": "Learned",
                                                           "text": saved}} if saved else "Nothing is waiting"
    if op == "reject":
        gone = memory_review.reject(ref)
        return f"Dropped: {gone}" if gone else "Nothing is waiting"
    if op == "wipe":
        n = memory_review.request_wipe()
        return (f"This deletes {n} pending memories. Say \"confirm wipe\" within a minute" if n else "Nothing is waiting")
    if op == "wipe_confirm":
        n = memory_review.confirm_wipe()
        return "Say \"wipe memories\" first" if n < 0 else f"Wiped {n} pending memories"
    if op == "export":
        return f"Saved your memories to {memory_review.export()}"
    if op == "auto":
        memory_review.set_auto_approve(a["on"])
        return "New lessons are remembered without asking" if a["on"] else "New lessons wait for your approval"
    return "Not sure what to do with memories"


@rule(r"^what (?:do you know|have you learned|have you learnt|do you remember) about me\??$|^what have you (?:learned|learnt|remembered)\??$|^(?:show )?(?:your|my) memory$")
def _memory(m):
    return {"do": "memory"}


@rule(r"^(?:i live in|i(?:'m| am) (?:now )?(?:in|based in|from)|my (?:city|location|home city) is|set my (?:city|location) to)\s+([a-z .'-]+)$")
def _home(m):
    return {"do": "set_place", "text": m.group(1).strip()}



DAYWORD = r"(today|tonight|tomorrow|this week|(?:on )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))"


@rule(r"^(?:what(?:'s| is)|how(?:'s| is)) (?:on )?my day(?: (?:looking|like|look like))?(?: today)?\??$|^(?:what(?:'s| is) )?(?:my |the )?(?:daily|morning) (?:brief(?:ing)?|summary|rundown)$"
      r"|^(?:brief me|(?:give me |show me )?(?:my )?(?:day(?:'s)? (?:brief|rundown|summary)|daily brief(?:ing)?)|catch me up)$")
def _brief(m):
    if m.group(0).lower().startswith("catch me up"):
        import meeting_capture
        if meeting_capture.active():
            return None  # while a meeting records, "catch me up" is the meeting catch-up (meeting_notes)
    return {"do": "brief", "act": "show"}


@rule(r"^(?:set|schedule|show|send|give)(?: me)?(?: up)?(?: my| the)? (?:daily|morning) brief(?:ing)?(?: (?:for|at|every day at|each day at|every morning at))\s+([\d:.]+\s*(?:am|pm|a\.m\.|p\.m\.)?|noon)$"
      r"|^(?:brief me|show my day)(?: every (?:day|morning))? at ([\d:.]+\s*(?:am|pm)?|noon)$")
def _brief_time(m):
    return {"do": "brief", "act": "set_time", "at": next(x for x in m.groups() if x)}


@rule(r"^(?:turn off|stop|disable|cancel)(?: my| the)? (?:daily|morning) brief(?:ing)?$")
def _brief_off(m):
    return {"do": "brief", "act": "off"}


@rule(r"^(?:turn on|enable)? ?(?:reading|read)(?: out| aloud)?(?: my| the)? (?:daily|morning) brief(?:ing)?(?: aloud| out loud)?$|^(?:daily|morning) brief(?:ing)? (?:out loud|aloud|spoken)$")
def _brief_speak_on(m):
    return {"do": "brief", "act": "speak_on"}


@rule(r"^(?:don'?t read|stop reading)(?: out| aloud)?(?: my| the)? (?:daily|morning) brief(?:ing)?(?: aloud| out loud)?$")
def _brief_speak_off(m):
    return {"do": "brief", "act": "speak_off"}


@rule(r"^(?:when is |what(?:'s| is) )?(?:my |the )?(?:daily|morning) brief(?:ing)? (?:set|time|settings?|status)\??$")
def _brief_status(m):
    return {"do": "brief", "act": "status"}


@rule(r"^(?:what(?:'s| is)(?: on)? my (?:calendar|schedule|agenda)|what do i have(?: on| planned)?|what(?:'s| is) planned|"
      r"do i have (?:any |anything )?(?:meetings?|events?|plans|anything)(?: planned)?|(?:show )?my (?:calendar|schedule|agenda)|"
      r"what(?:'s| is) (?:on )?(?:the |my )?(?:calendar|schedule|agenda)(?: for)?)\s*(?:for\s+)?" + DAYWORD + r"?\??$")
def _agenda(m):
    day = (m.group(1) or "today").replace("on ", "").replace("tonight", "today")
    return {"do": "agenda", "day": day}


@rule(r"^what(?:'?s| is) on (?:today|tomorrow)\??$|^what (?:meetings?|events?|appointments?|calls?) (?:do i have|have i got|are (?:on|there))(?: on my calendar)?\s*(?:for\s+)?" + DAYWORD + r"?\??$"
      r"|^what(?:s| is)(?: on)? my (?:calendar|schedule|agenda)\s*(?:for\s+)?" + DAYWORD + r"?\??$")
def _agenda_more(m):
    day = next((g for g in m.groups() if g), "today")
    return {"do": "agenda", "day": day.replace("on ", "").replace("tonight", "today")}


@rule(r"^(?:check|read|tell me|give me|show me|what(?:'?s| is)|how(?:'?s| is)) (?:on )?(?:my |the )?(?:calendar|schedule|agenda)(?: (?:like|looking|look like))?\s*(?:for\s+)?" + DAYWORD + r"?\??$"
      r"|^how(?:'?s| is) my (?:week|day) looking\??$|^is my (?:calendar|schedule) (?:clear|free|empty|busy)\s*(?:for\s+)?" + DAYWORD + r"?\??$")
def _agenda_check(m):
    day = next((g for g in m.groups() if g), None) or ("this week" if "week" in m.group(0).lower() else "today")
    return {"do": "agenda", "day": day.replace("on ", "").replace("tonight", "today")}


@rule(r"^(?:am i|are we|will i be) (?:free|available|busy|booked)(?:\s+" + DAYWORD + r")?(?: (?:at|around|by))?\s*(?:at\s+)?(?:(\d{1,2})(?::(\d{2}))?\s*(am|pm)?|(noon|midday))"
      r"(?:\s+(?:on\s+)?" + DAYWORD + r")?\??$")
def _free_at(m):
    day = (m.group(1) or m.group(6) or "today").replace("on ", "").replace("tonight", "today")
    if m.group(5):
        return {"do": "free_at", "hour": 12, "minute": 0, "ampm": "pm", "day": day}
    h = int(m.group(2))
    if h > 23 or (m.group(4) and not 1 <= h <= 12) or int(m.group(3) or 0) > 59:
        return None
    return {"do": "free_at", "hour": h, "minute": int(m.group(3) or 0), "ampm": (m.group(4) or "").lower(), "day": day}


@rule(r"^(?:what(?:'s| is)|when(?:'s| is)) (?:my |the )?next (?:meeting|event|appointment|call|thing)(?: on my calendar)?\??$"
      r"|^what(?:'s| is) next on my (?:calendar|schedule)\??$")
def _next_event(m):
    return {"do": "next_event"}


@rule(r"^(?:add|schedule|set up|book|create|put)\s+(?:an? |my )?(meeting|call|appointment|event|lunch|dinner|catch ?up|standup)"
      r"(?:\s+(with|about|for)\s+(.+?))?\s+" + DAYWORD + r"\s+(?:at\s+)?([\d:.]+\s*(?:am|pm)?|noon)(?:\s+(?:to|on|in) (?:my |the )?calendar)?$")
def _add_meeting(m):
    kind, prep, what, day, at = m.groups()
    title = kind.capitalize() + (f" {prep.lower()} {what}" if what else "")
    return {"do": "add_event", "title": title.strip(), "day": day.replace("on ", ""), "at": at}


@rule(r"^(?:add|put|schedule|create)\s+(?:an? (?:event|meeting|reminder) (?:called |for )?)?(.+?)\s+"
      r"(?:to|on|in) (?:my |the )?calendar(?:\s+(?:for\s+)?" + DAYWORD + r")?(?:\s+at\s+([\d:.]+\s*(?:am|pm)?|noon))?$"
      r"|^(?:schedule|add an event|create an event)\s+(.+?)\s+" + DAYWORD + r"(?:\s+at\s+([\d:.]+\s*(?:am|pm)?|noon))?$")
def _add_event(m):
    g = m.groups()
    title, day, at = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5])
    return {"do": "add_event", "title": title.strip(), "day": (day or "").replace("on ", ""), "at": at or ""}


@rule(r"^.+$")
def _meeting_archive(m):
    import meeting_archive  # answers from the user's own meeting notes; None lets everything else fall through
    q = meeting_archive.parse_question(m.group(0))
    if not q or not meeting_archive.has_meetings() and q["kind"] != "brief":
        return None
    return {"do": "meeting_brief"} if q["kind"] == "brief" else {"do": "meeting_ask", "q": m.group(0)}


def mail_ready() -> bool:
    """Is there a mail setup Nimbus itself reads (a connected account or the IMAP config)? If not, mail questions are not
    instant commands: the model reads the signed-in webmail in the browser."""
    return mailcal.connected() or integrations.mail_configured()


@rule(r"^(?:do i have |are there |any )?(?:any )?(?:new |unread )?(?:e-?mails?|mails?|messages in my inbox)(?: from ([a-z0-9 .@'-]+?))?\??$"
      r"|^check (?:my )?(?:e-?mails?|mail|inbox)(?: for (?:mail |emails? )?from ([a-z0-9 .@'-]+))?$"
      r"|^(?:did i get|have i got) (?:any )?(?:new )?(?:e-?mails?|mail)(?: from ([a-z0-9 .@'-]+?))?\??$")
def _mail(m):
    if not mail_ready():
        return None  # no mail setup: the model reads the user's signed-in webmail in the browser (same path as "summarize my inbox")
    return {"do": "mail", "from": next((x for x in m.groups() if x), "").strip()}


@rule(r"^((?:draft |write |send )?(?:a )?)repl(?:y|ies) to\s+([a-z0-9 .@'-]+?)((?:'s (?:last |latest )?(?:e-?mail|mail|message))?)"
      r"\s+(?:saying|that says|and say|with)\s+(.+)$")
def _mail_reply(m):
    # A bare "reply to Sam with ..." is a chat reply when chats are set up (messaging.py); it is an email reply when it
    # says draft/write/send or "'s email", or when only mail is connected.
    if not (m.group(1) or m.group(3)) and (_messaging.available_services() or not mailcal.connected()):
        return None
    return {"do": "mail_reply", "to": m.group(2).strip(), "text": m.group(4).strip()}


@rule(r"^(?:yes[ ,]*)?(?:please )?(?:send|add|create|confirm|go ahead(?: and (?:send|add))?)(?: it| that| the (?:reply|e-?mail|mail|draft|event|meeting))?(?: now)?$|^(?:yes|yep|yeah|sure)(?: please)?$")
def _confirm_pending(m):
    if not mailcal.pending():  # a bare "yes" belongs to other flows unless a draft is waiting
        return None
    return {"do": "confirm_pending"}


@rule(r"^(?:cancel|discard|scrap|forget|never ?mind|no)(?: it| that| the (?:reply|e-?mail|mail|draft|event|meeting))?$")
def _cancel_pending(m):
    if not mailcal.pending():
        return None
    return {"do": "cancel_pending"}


@rule(r"^(?:clean ?up|sweep|declutter|tidy) (?:my )?(?:newsletters?|inbox newsletters?)$"
      r"|^(?:find|show) (?:me )?(?:newsletters?|mailing lists?)(?: to unsubscribe(?: from)?)?$")
def _unsub_scan(m):
    return {"do": "unsub", "step": "scan"}


@rule(r"^(?:unsubscribe|unsub)(?: me)?(?: from)? ((?:all|every|everything|top \d+|first \d+|\d+(?:\s*(?:to|-|through)\s*\d+)?)"
      r"(?:(?:\s*,\s*|\s+and\s+|\s*,?\s*and\s+|\s+)\d+)*)(?: of them)?$")
def _unsub_pick(m):
    return {"do": "unsub", "step": "pick", "text": m.group(1)}


@rule(r"^(?:yes,? )?confirm (?:the )?unsubscribe$|^(?:yes,? )?go ahead (?:and )?unsubscribe$")
def _unsub_go(m):
    return {"do": "unsub", "step": "confirm"}


@rule(r"^undo (?:the )?(?:unsubscribe|newsletter cleanup)$")
def _unsub_undo(m):
    return {"do": "unsub", "step": "undo"}


@rule(r"^cancel (?:the )?unsubscribe$|^(?:never ?mind|cancel) (?:the )?newsletter(?: cleanup)?$")
def _unsub_no(m):
    return {"do": "unsub", "step": "cancel"}


@rule(r"^(?:summari[sz]e|write (?:up )?(?:the )?notes (?:for|of|from)|take notes (?:of|on|for)|give me (?:the )?notes (?:for|of|from))\s+(?:the |my |this )?(?:last |current )?(?:meeting|call)(?: notes)?$"
      r"|^(?:meeting|call) (?:notes|summary)$|^(?:summari[sz]e|stop) (?:the )?(?:meeting|call) and (?:write|take|make) (?:the )?notes$")
def _meeting_notes(m):
    return {"do": "meeting_notes", "what": "notes"}


@rule(r"^what did i miss(?: (?:in|over) the (?:last|past) (\d+|a|an|one|five|ten|fifteen|twenty|thirty) (?:min(?:ute)?s?|hours?))?(?: in the (?:meeting|call))?$|^catch me up$")
def _meeting_missed(m):
    n = (m.group(1) or "").lower() if m.lastindex else ""
    words = {"a": 1, "an": 1, "one": 1, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}
    mins = int(n) if n.isdigit() else words.get(n, 0)
    if mins and re.search(r"hour", m.group(0), re.I):
        mins *= 60
    return {"do": "meeting_notes", "what": "missed", "minutes": mins or 0}


@rule(r"^(?:list|show|what are) (?:my |the )?meeting recipes$|^meeting recipes$")
def _meeting_recipes(m):
    return {"do": "meeting_notes", "what": "recipes"}


@rule(r"^(?:run|use|apply|do)\s+(?:the\s+)?([\w :-]+?)\s+recipe(?:\s+(?:on|for)\s+(?:the |this |my )?(?:meeting|call))?$")
def _meeting_recipe(m):
    return {"do": "meeting_notes", "what": "recipe", "name": m.group(1)}


@rule(r"^(?:draft|write) (?:a |the )?follow-?up(?: e-?mail)?(?: for| after| from)? ?(?:the |this |my )?(?:meeting|call)?$")
def _meeting_draft(m):
    return {"do": "meeting_notes", "what": "draft"}


@rule(r"^(?:e-?mail|write an? e-?mail to|send an? e-?mail to|compose an? e-?mail to|mail)\s+([a-z0-9 .@'-]+?)"
      r"(?:\s+(?:about|regarding|re)\s+(.+?))?(?:\s+(?:saying|that says|and say|telling (?:him|her|them))\s+(.+))?$")
def _compose(m):
    if not (m.group(2) or m.group(3)):
        return None
    return {"do": "compose", "to": m.group(1).strip(), "subject": (m.group(2) or "").strip(), "body": (m.group(3) or "").strip()}


@rule(r"^(?:(?:create|make|generate|raise|new|send)\s+)?(?:a\s+|an\s+)?(?:gst\s+|tax\s+)?invoice\s+.+$")
def _invoice(m):
    import invoices
    req = invoices.parse_request(m.group(0))
    return {"do": "invoice", "req": req} if req else None


@rule(r"^(?:take a note|make a note|add a note|save a note|note to self|note|write down|jot down)\s*(?:that\s+|:\s*)?(.+)$")
def _note(m):
    if re.match(r"^(?:this|it|that)$", m.group(1).strip(), re.I):
        return None
    return {"do": "note", "text": re.sub(r"^to self[,:]?\s+", "", m.group(1).strip(), flags=re.I) or m.group(1).strip()}


@rule(r"^(?:read|show|what are|open)\s+(?:me\s+)?my\s+notes$|^my notes$")
def _notes(m):
    return {"do": "read_notes"}


_TD = r"(?:to-?do|todo|task)s?"


@rule(r"^(?:add|put)\s+(.+?)\s+(?:to|on|onto)\s+(?:my\s+|the\s+)?" + _TD + r"(?:\s+list)?$")
def _todo_add1(m):
    return {"do": "todo_add", "text": m.group(1).strip()}


@rule(r"^(?:add\s+(?:to\s+)?(?:my\s+)?(?:a\s+)?" + _TD + r"(?:\s+list)?|" + _TD + r"|new " + _TD + r")\s*[:,-]?\s+(.+)$")
def _todo_add2(m):
    t = m.group(1).strip()
    return None if re.match(r"^(?:list|please)$", t, re.I) else {"do": "todo_add", "text": t}


@rule(r"^(?:(?:show|read|list|open|what(?:'s| is| are))\s+(?:me\s+)?(?:on\s+)?(?:all\s+)?)?(?:my\s+|the\s+)?" + _TD
      + r"(?:\s+list)?$|^what(?:'s| is)? (?:on )?my " + _TD + r"(?:\s+list)?\??$|^what do i (?:still )?(?:have|need) to do\??$")
def _todo_list(m):
    return {"do": "todo_list"}


@rule(r"^(?:what|anything)\s+(?:did|have)\s+i\s+(?:note|noted|write|wrote|jot|jotted|save|saved|put)(?:\s+down)?"
      r"\s+(?:about|on|regarding|re)\s+(.+?)\??$|^(?:search|find|look)(?:\s+up)?\s+(?:in\s+)?(?:my\s+)?notes?\s+(?:for|about|on)\s+(.+?)$"
      r"|^(?:search|find|look up|look for)\s+(.+?)\s+in\s+my\s+notes$|^what do my notes say about\s+(.+?)\??$")
def _note_search(m):
    q = next(g for g in m.groups() if g)
    return {"do": "note_search", "text": q.strip()}


@rule(r"^(?:i(?:'m| am|'ve| have)\s+)?(?:done with|finished with|finished|completed|complete|tick off|check off|cross off|mark)\s+(.+?)"
      r"(?:\s+(?:as\s+)?(?:done|complete|completed|finished|off))?$")
def _todo_done(m):
    q = m.group(1).strip()
    q = re.sub(r"^(?:my\s+|the\s+)?(?:todo|to-do|task)\s+", "", q, flags=re.I)
    if re.match(r"^(?:it|this|that|here)$", q, re.I) or not notes.find_open_todo(q):
        return None  # not one of the user's todos: let the model decide
    return {"do": "todo_done", "text": q}


@rule(r"^(?:use|set)\s+(?:(.+?)\s+(?:as|for)\s+my\s+notes(?:\s+folder)?|my\s+notes\s+(?:folder|vault|directory)\s+(?:to|as)\s+(.+))$")
def _notes_dir(m):
    p = (m.group(1) or m.group(2)).strip()
    return {"do": "notes_dir", "path": p} if re.match(r"^[~/.\w\\: -]+$", p) and ("/" in p or "~" in p or "\\" in p) else None


@rule(r"^undo(?:\s+(?:that|it|this|the\s+last\s+(?:thing|change|action)))?$|^(?:revert|take back|roll back)\s+(?:that|it)$")
def _(m):
    # A bare "undo" is also Ctrl+Z in an app: it is ours only when Nimbus changed something a moment ago, or when
    # the words are explicit about the last change.
    explicit = bool(re.search(r"last|revert|take back|roll back", m.group(0), re.I))
    return {"do": "undo", "scope": "last"} if explicit or journal.has_recent(30) else None


@rule(r"^(?:undo|revert|roll back)\s+(?:(?:the|my)\s+)?(?:last|previous)\s+task$|^undo\s+(?:that|the)\s+task$"
      r"|^undo\s+(?:everything|all of that|all that)(?:\s+you\s+(?:just\s+)?did)?$")
def _(m):
    return {"do": "undo", "scope": "task"}


@rule(r"^(?:what|show me what)\s+(?:did\s+you|have\s+you|you)\s+(?:just\s+)?(?:change|changed|do|did|done)\??$"
      r"|^(?:show|open)\s+(?:me\s+)?(?:the\s+|my\s+)?(?:recent\s+changes|change\s+journal|journal|undo\s+list|history of changes)$")
def _(m):
    return {"do": "journal"}


@rule(r"^(?:what(?:'s| is)\s+(?:in\s+|on\s+)?)?(?:my\s+|the\s+)?clipboard(?:\s+say)?\??$|^what did i (?:just\s+)?copy\??$")
def _clip(m):
    return {"do": "clipboard"}


@rule(r"^open\s+(?:my\s+|the\s+)?(?:last|latest|newest|most recent)\s+(?:download|downloaded file|file i downloaded)$")
def _lastdl(m):
    return {"do": "last_download"}


_CLOUD = filecmds.PROVIDER_WORDS


@rule(rf"^(?:find|open|search|search for|look for|locate|get|show)\s+(?:me\s+)?(?:the\s+|my\s+)?(?:file\s+|document\s+|doc\s+|pdf\s+)?(?:called\s+|named\s+)?(.+?)\s+(?:in|on|from|inside)\s+(?:my\s+|the\s+)?({_CLOUD})$")
def _cloud_find(m):
    return {"do": "cloud_find", "name": m.group(1), "where": m.group(2)}


@rule(rf"^(?:search|look in|look through|find in)\s+(?:my\s+|the\s+)?({_CLOUD})\s+for\s+(?:the\s+|my\s+)?(?:file\s+)?(.+)$")
def _cloud_find2(m):
    return {"do": "cloud_find", "name": m.group(2), "where": m.group(1)}


@rule(r"^(?:send|share|push|beam)\s+(.+?)\s+to\s+(?:my\s+)?(?:phone|mobile|android|cell(?:phone)?)(?:\s+(?:via|using|through|with|on|over)\s+(kde ?connect|phone ?link|telegram))?$")
def _to_phone(m):
    return {"do": "send_phone", "target": m.group(1), "how": m.group(2) or ""}


@rule(r"^(?:send|share|push|save|put)\s+(.+?)\s+(?:to|in|into|on)\s+(?:my\s+)?telegram(?:\s+saved\s+messages)?$|^(?:send|share|save|put)\s+(.+?)\s+(?:to|in|into)\s+(?:my\s+)?saved\s+messages$")
def _to_telegram(m):
    return {"do": "send_phone", "target": m.group(1) or m.group(2), "how": "telegram"}


@rule(r"^(?:show|reveal)\s+(?:me\s+)?(?:(?:my\s+|the\s+)?(?:last|latest|newest|most recent)\s+(?:download|downloaded file)|(.+?))\s+in\s+(?:its\s+|the\s+)?(?:folder|explorer|file manager|files)$")
def _reveal(m):
    return {"do": "reveal", "name": (m.group(1) or "").strip()}


@rule(r"^(?:show|list|open)\s+(?:me\s+)?(?:my\s+)?(most recent|latest|last|recent(?:ly used)?)\s+(?:files?|documents?)$|^what did i (?:just\s+)?open(?: recently)?\??$")
def _recent(m):
    return {"do": "recent", "first": bool(m.group(1) and m.group(1).lower() in ("most recent", "latest", "last"))}


@rule(r"^(?:move|send|put)\s+(?:my\s+|the\s+)?(?:last|latest|newest|most recent)\s+(?:download|downloaded file)\s+(?:to|in|into)\s+(?:the\s+)?(?:trash|recycle bin|bin)$")
def _trashdl(m):
    return {"do": "trash_download"}


@rule(r"^(?:find|open|search for|locate)\s+(?:the\s+|my\s+)?(?:file|document|pdf)\s+(?:called\s+|named\s+)?(.+)$")
def _find(m):
    return {"do": "find_file", "name": m.group(1)}


@rule(r"^(minimi[sz]e|maximi[sz]e|fullscreen|full screen)(?:\s+(?:this|the|this window|the window|it))?(?:\s+(.+?))?$")
def _win(m):
    w = m.group(1).lower().replace(" ", "").replace("ise", "ize")
    tgt = (m.group(2) or "").strip()
    if tgt.lower() in ("window", "this", "it", "app", "that", "here", "this one", "that one", "this app", "this window"):
        tgt = ""
    return {"do": "window", "what": w if w != "fullscreen" else "fullscreen", "target": tgt}


@rule(r"^(?:move|shift|send|put)\s+(?:this|that|it|here|the window|this window|that window|this app|(.+?))\s+to\s+(?:workspace|desktop)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"
      r"(\s+and\s+(?:go|switch|follow)(?:\s+(?:there|to it|with it))?)?$")
def _movews(m):
    ws = m.group(2)
    ws = str(NUM_WORDS.get(ws.lower(), ws))
    tgt = (m.group(1) or "").strip()
    return {"do": "window", "what": "movefollow" if m.group(3) and WIN else "move", "target": tgt, "ws": ws}  # winfix-r2:windows-desktops


@rule(r"^(?:go|switch|jump|take me)\s+to\s+(?:the\s+)?(?:virtual\s+)?desktop\s+(?:number\s+)?(\d+|one|two|three|four|five|six|seven|eight|nine|ten)$")
def _gotodesk(m):  # winfix-r2:windows-desktops  verified switch; other desktops fall through to the daemon's own rule
    return {"do": "window", "what": "gotodesktop", "target": "", "ws": str(NUM_WORDS.get(m.group(1).lower(), m.group(1)))} \
        if WIN else None


_SNAP_PARTS = (r"(top[\s-]*left|top[\s-]*right|bottom[\s-]*left|bottom[\s-]*right|upper[\s-]*left|upper[\s-]*right|"
               r"lower[\s-]*left|lower[\s-]*right|left|right|top|bottom|center|centre|middle|"
               r"(?:left|right)\s+(?:third|two[\s-]*thirds)|center\s+third)")


@rule(r"^(?:snap|tile|dock)\s+(?:this\s+|the\s+)?(?:window\s+|it\s+)?(?:to\s+)?(?:the\s+)?" + _SNAP_PARTS +
      r"(?:\s+(?:half|side|corner|of the screen))?$")
def _snap(m):
    if not WIN:  # window snapping is built for Windows only so far; elsewhere let the model deal with it
        return None
    return {"do": "window", "what": "snap", "target": "", "ws": m.group(1)}


@rule(r"^(?:move|put|send|snap)\s+(?:this|the)\s+window\s+to\s+the\s+" + _SNAP_PARTS + r"(?:\s+(?:half|side|corner))?(?:\s+of the screen)?$")
def _snap2(m):
    return {"do": "window", "what": "snap", "target": "", "ws": m.group(1)} if WIN else None


@rule(r"^(?:move|send|put|throw)\s+(?:this|the)\s+window\s+to\s+(?:the\s+)?(next|other|previous|prev|second|another)\s+(?:monitor|screen|display)$")
def _tomonitor(m):
    return {"do": "window", "what": "monitor", "target": "", "ws": "prev" if m.group(1).lower().startswith("prev") else "next"} \
        if WIN else None


@rule(r"^(?:restore|unmaximi[sz]e|un-maximi[sz]e)\s+(?:this|the|it)(?:\s+window)?$")
def _restorewin(m):
    return {"do": "window", "what": "restore", "target": "", "ws": ""} if WIN else None


@rule(r"^(?:pin|unpin|keep)\s+(?:this|the)\s+window(?:\s+on top)?$|^(always on top|unpin this window)$")
def _pinwin(m):
    if not WIN:
        return None
    t = m.group(0).lower()
    return {"do": "window", "what": "unpin" if "unpin" in t else "pin", "target": "", "ws": ""}


def _open_window_like(name: str) -> bool:
    """A window whose class or title contains `name` is open right now (Hyprland only; else False)."""
    if WIN or not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return False
    want = re.sub(r"[^a-z0-9]", "", name.lower())
    if len(want) < 3:
        return False
    try:
        import desktop
        for c in json.loads(sh("hyprctl", "clients", "-j") or "[]"):
            if desktop.is_own_window(c):
                continue
            if want in re.sub(r"[^a-z0-9]", "", c.get("class", "").lower()) or \
                    want in re.sub(r"[^a-z0-9]", "", c.get("title", "").lower()):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


@rule(r"^(?:switch|go|jump|flip)\s+(?:back\s+)?to\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|window))?$|"
      r"^(?:take me|bring me)\s+(?:back\s+)?to\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|window))?$|"
      r"^(?:bring up|show me|focus(?: on)?)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:app|window))$")
def _switch_window(m):
    """"go back to Claude", "switch to Spotify": focus that open window at once, no model. Only when such a window is
    open: "go to youtube" (a site) and "go to settings" fall through to the other rules."""
    name = next(g for g in m.groups() if g)
    if not _open_window_like(name):
        return None
    return {"do": "window", "what": "focus", "target": name}


@rule(r"^(?:force (?:quit|close)|kill)\s+(?:the\s+)?(.+?)(?:\s+app)?$")
def _kill(m):
    return {"do": "window", "what": "kill", "target": m.group(1)}


@rule(r"^(?:quit|close[ds]?|exit)\s+(?!this\b|that\b|the window\b|tab\b|the tab\b|it\b|window\b)(?:the\s+)?(.+?)(?:\s+app)?$")
def _closeapp(m):
    if re.search(r"\btab$", m.group(1), re.I):  # "close the GTA 6 official tab", "close the previous tab": a browser tab, not an app called that
        return None
    return {"do": "window", "what": "close", "target": m.group(1)}


@rule(r"^(.+)$")  # last: the clipboard assistant (history, paste an earlier copy, clean, plain text, privacy)
def _clipboard_assistant(m):
    return clipboard_hist.parse(m.group(1))


# ================================================================ Home Assistant
# These run before the other rules (see match) but only fire when the words name a device Home Assistant told us
# about, so "close Chrome" or "turn off wifi" still mean the desktop for everyone else.

HA_RULES: list[tuple[re.Pattern, callable]] = []


def ha_rule(pattern: str):
    def deco(fn):
        HA_RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


HA_THIS = r"(?!(?:this|that|it|these|those)\b|(?:the\s+)?(?:window|tab|app|screen|pc|computer|laptop)\b)"
HA_ALL = homeassistant.CONTROLLABLE
HA_NUM = {"light": "brightness"}


def _ha(op: str, target: str, domains=None, **kw):
    target = re.sub(r"^(?:the|my|all the|all of the|all)\s+", "", target.strip(" ?.!"), flags=re.I)
    if not target or not homeassistant.known(target, domains or HA_ALL):
        return None
    if domains and set(domains) != set(HA_ALL):
        kw["domains"] = sorted(domains)
    return {"do": "ha", "op": op, "target": target, **kw}


@ha_rule(r"^(?:connect|set ?up|link|pair|add)\s+(?:to\s+)?(?:my\s+)?home\s*assistant(?:\s+to nimbus)?$|^(?:connect|link) (?:my )?smart home$")
def _ha_setup(m):
    return {"do": "ha", "op": "setup", "stage": "url"}


@ha_rule(r"^(?:disconnect|unlink|remove|forget)\s+(?:my\s+)?home\s*assistant$")
def _ha_disconnect(m):
    return {"do": "ha", "op": "disconnect"}


@ha_rule(r"^(?:refresh|reload|rescan|find|discover|scan for|update)\s+(?:my\s+)?(?:home\s*assistant|smart home|home)\s*(?:devices|entities|things)?$"
         r"|^what (?:can you|do i) (?:control|have) (?:in|at) (?:my )?(?:home|house)\??$")
def _ha_refresh(m):
    return {"do": "ha", "op": "refresh"} if homeassistant.ready() else None


@ha_rule(r"^(?:turn|switch)\s+(on|off)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+)$")
def _ha_onoff1(m):
    return _ha(m.group(1).lower(), m.group(2))


@ha_rule(r"^(?:turn|switch)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+(on|off)$")
def _ha_onoff2(m):
    return _ha(m.group(2).lower(), m.group(1))


@ha_rule(r"^toggle\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+)$")
def _ha_toggle(m):
    return _ha("toggle", m.group(1))


@ha_rule(r"^(open|close|shut|raise|lower)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+)$")
def _ha_cover(m):
    op = {"open": "open", "raise": "open", "close": "close", "shut": "close", "lower": "close"}[m.group(1).lower()]
    return _ha(op, m.group(2), {"cover", "lock"})


@ha_rule(r"^(lock|unlock)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+)$")
def _ha_lock(m):
    return _ha(m.group(1).lower(), m.group(2), {"lock"})


SET_DOMAINS = {"light", "climate", "cover", "fan", "media_player", "humidifier"}


@ha_rule(r"^(?:set|change|put|make|turn)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+(?:to|at|up to|down to)\s+(\d+(?:\.\d+)?)\s*"
         r"(?:degrees?|°|percent|%)?\s*(?:c|f|celsius|fahrenheit)?$")
def _ha_set(m):
    v = float(m.group(2))
    r = _ha("set", m.group(1), SET_DOMAINS, value=v)
    if not r and homeassistant.ready():
        t = homeassistant.climate_target(m.group(1))
        r = {"do": "ha", "op": "set", "target": t, "value": v} if t else None
    return r


@ha_rule(r"^(?:set|change|put|switch)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+(?:to|on)\s+(cool|cooling|heat|heating|auto|dry|fan)(?:\s+mode)?$")
def _ha_mode(m):
    return _ha("set", m.group(1), {"climate"}, value=m.group(2).lower())


@ha_rule(r"^(dim|brighten)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+to\s+(\d+)\s*(?:%|percent)?$")
def _ha_dim(m):
    return _ha("set", m.group(2), {"light"}, value=float(m.group(3)))


@ha_rule(r"^(?:activate|run|start|trigger|launch|play|set|turn on|switch to|enable)\s+(?:the\s+|my\s+)?(.+?)\s+(?:scene|mode|routine)$"
         r"|^(?:activate|trigger)\s+(?:the\s+|my\s+)?(.+)$")
def _ha_scene(m):
    return _ha("on", next(x for x in m.groups() if x), {"scene", "script"})


@ha_rule(r"^(?:is|are)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+(on|off|open|closed|locked|unlocked|running|home|working)\??$")
def _ha_is(m):
    locked = m.group(2).lower() in ("locked", "unlocked")
    return _ha("ask", m.group(1), {"lock"} if locked else homeassistant.READABLE)


@ha_rule(r"^what(?:'s| is)\s+(?:the\s+|my\s+)?" + HA_THIS + r"(.+?)\s+set\s+(?:to|at)\??$|^what(?:'s| is) (?:the\s+)?(?:setting|state|status) of (?:the\s+|my\s+)?(.+?)\??$")
def _ha_set_q(m):
    return _ha("ask", next(x for x in m.groups() if x), homeassistant.READABLE)


@ha_rule(r"^what(?:'s| is)\s+(?:the\s+)?(temperature|humidity)\s+(?:in|at|of)\s+(?:the\s+|my\s+)?(.+?)\??$"
         r"|^what(?:'s| is)\s+(?:the\s+|my\s+)?(.+?)\s+(temperature|humidity)\??$"
         r"|^how\s+(?:hot|warm|cold)\s+is\s+(?:it\s+)?(?:in|at)\s+(?:the\s+|my\s+)?(.+?)\??$")
def _ha_sensor(m):
    g = m.groups()
    if g[0]:
        want, where = g[0], g[1]
    elif g[2]:
        want, where = g[3], g[2]
    else:
        want, where = "temperature", g[4]
    want, where = want.lower(), re.sub(r"^(?:the|my)\s+", "", where.strip(), flags=re.I)
    if not (homeassistant.ready() and homeassistant.cached() and homeassistant.sensor_pick(where, want)):
        return None
    return {"do": "ha", "op": "ask", "target": where, "want": want}


@ha_rule(r"^(?:which|what)\s+(lights|switches|fans|plugs|devices|lamps|speakers|blinds)\s+(?:are\s+)?(?:on|open|running)(?:\s+(?:right now|at home|in the house))?\??$"
         r"|^are\s+(?:any|all)\s+(?:of\s+)?(?:the\s+|my\s+)?(lights|fans|lamps|plugs)\s+(?:on|off)\??$"
         r"|^what(?:'s| is)\s+(?:on|running)\s+(?:in|around)\s+(?:the\s+|my\s+)?(?:house|home|apartment)\??$")
def _ha_whats_on(m):
    if not (homeassistant.ready() and homeassistant.cached()):
        return None
    return {"do": "ha", "op": "whats_on", "kind": (m.group(1) or m.group(2) or "devices").lower()}


import messaging as _messaging  # noqa: E402  (chat commands register their own spoken patterns)
_messaging.rules(rule)


# the note/todo phrases go first: "add milk to my todo list" would otherwise read as a unit conversion
_FIRST = ("_todo_add1", "_todo_add2", "_todo_list", "_note_search", "_todo_done", "_notes_dir", "_note", "_notes")
RULES.sort(key=lambda r: r[1].__name__ not in _FIRST)  # stable: the rest keep their order


# tasks and notes (Todoist, Notion, Obsidian): tried before the local notes and todos, but only once a service is set up
# (or the phrase names one). Without that, "add milk to my todo list" stays a local todo (notes.py).
def _tn_active() -> bool:
    """The user has set a task or notes service up on purpose (a token, or a vault or default in config.json)."""
    try:
        cfg = tasks_notes.config()
        return bool(tasks_notes.load_token("todoist") or tasks_notes.load_token("notion")
                    or cfg.get("obsidian_vault") or cfg.get("default"))
    except Exception:  # noqa: BLE001
        return False


def _tn_gated(fn):
    def gated(m):
        if not _tn_active() and not re.search(r"todoist|notion|obsidian", m.group(0), re.I):
            return None
        return fn(m)
    gated.__name__, gated.__module__ = fn.__name__, fn.__module__
    return gated


RULES[:0] = [(rx, _tn_gated(fn)) for rx, fn in tasks_notes.RULES]


# ---- profiles (modes): "gaming mode", "switch to focus mode", "turn off gaming mode", "what mode am I in"
PROFILE_HOOK = None   # set by the daemon: runs a profile command and returns {"say", "card"}
GATE = None           # set by the daemon: raises PermissionError when the current profile forbids an instant command


@rule(r"^(?:(?:switch|change|go|move|put me)\s+(?:in)?to\s+|turn on\s+|enter\s+|start\s+|activate\s+|use\s+)?(?:the\s+|my\s+)?([a-z][a-z0-9 _-]{1,24}?)\s+(?:mode|profile)(?:\s+on)?$")
def _profile_set(m):
    import profiles
    if m.group(1).lower().strip() == "normal":  # "normal mode" means leave the current one (handled by _profile_off)
        return None
    name = profiles.known_names().get(m.group(1).lower().strip())
    return {"do": "profile", "what": "set", "name": name} if name else None


@rule(r"^(?:turn off|exit|leave|stop|end|disable|cancel)\s+(?:the\s+|my\s+)?([a-z][a-z0-9 _-]{1,24}?)\s+(?:mode|profile)$"
      r"|^(?:back to normal|normal mode)$")
def _profile_off(m):
    import profiles
    if m.group(1) and not profiles.known_names().get(m.group(1).lower().strip()):
        return None
    return {"do": "profile", "what": "off"}


@rule(r"^(?:what|which)\s+(?:mode|profile)\s+(?:am i in|is (?:this|it|on)|are we in)$|^(?:what(?:'s| is) )?(?:the )?(?:current |my )?(?:mode|profile)$")
def _profile_status(m):
    return {"do": "profile", "what": "status"}


@rule(r"^(?:turn\s+|switch\s+)?(on|off|enable|disable)\s+(?:the\s+)?(?:auto(?:matic)?)\s+(?:modes?|profiles?)$"
      r"|^auto(?:matic)?\s+(?:modes?|profiles?)(?:\s+(on|off))?$")
def _profile_auto(m):
    g = next((x for x in m.groups() if x), "on").lower()
    return {"do": "profile", "what": "auto", "on": g in ("on", "enable")}


@rule(r"^(.+)$")
def _phone(m):  # last: phone commands (find my phone, battery, texts...), see phone_link.py
    return phone.parse(m.group(1))


@rule(r"^(.+)$")
def _widget(m):  # last in line: AI-made desktop widgets ("make me a widget that shows ...", "make it smaller")
    import widget_ai
    return widget_ai.match(m.group(1))


def _sched_match(t: str) -> dict | None:
    try:
        import scheduler  # optional: the daemon works without it
        return scheduler.match(t)
    except Exception:  # noqa: BLE001
        return None


@rule(r"^(?:clip\s+(?:that|it|this)|(?:save|make)\s+(?:that|this|a|the)\s+clip|save\s+clip)(?:\s+(?:please|now))?$")
def _clip_that(m):
    return {"do": "clip_that", "what": "save"}


@rule(r"^(?:clip|save)\s+(?:the\s+)?last\s+(\d+|a|one|half a)\s*(seconds?|secs?|minutes?|mins?)$")
def _clip_last(m):
    n = {"a": 1, "one": 1, "half a": 0.5}.get(m.group(1).lower()) or int(m.group(1))
    secs = int(n * (60 if m.group(2).lower().startswith("m") else 1))
    return {"do": "clip_that", "what": "save", "secs": max(5, min(secs, 600))} if secs else None


@rule(r"^(?:send|put|import|add)\s+(?:the\s+|my\s+)?(?:last|latest)\s+clip\s+(?:to|into|in)\s+(?:my\s+|the\s+)?premiere(?:\s+pro)?(?:\s+project)?$")
def _clip_premiere(m):
    return {"do": "clip_that", "what": "premiere"}


@rule(r"^(start|stop)\s+(?:the\s+)?clip(?:ping)?\s+(?:buffer|recorder)$|^turn\s+(on|off)\s+(?:the\s+)?clip(?:ping)?\s+(?:buffer|recorder)$")
def _clip_buffer(m):
    return {"do": "clip_that", "what": "start" if (m.group(1) or m.group(2)).lower() in ("start", "on") else "stop"}


@rule(r"^mark\s+(?:that|this)(?:\s+(?:as|:)\s*(.+))?$")
def _clip_mark(m):
    import meeting_capture
    if meeting_capture.active():
        return None  # while a meeting is recording "mark this" drops a meeting bookmark instead
    return {"do": "clip_that", "what": "marker", "label": (m.group(1) or "Marker").strip()}


@rule(r"^(?:start|begin|take|record|capture|start recording)\s+(?:recording\s+)?(?:the\s+|a\s+|my\s+|this\s+|some\s+)?(meeting|lecture|class|standup)(?:\s+(?:notes|audio|recording))?"
      r"(?:\s+(?:called|named|titled|about|for)\s+(.+))?$")
def _meeting_start(m):
    return {"do": "meeting", "what": "start", "kind": m.group(1).lower(), "title": (m.group(2) or "").strip()}


@rule(r"^record\s+(?:this\s+|the\s+|my\s+|a\s+)?(?:call|zoom call|video call|meeting call)$")
def _meeting_call(m):
    return {"do": "meeting", "what": "start", "kind": "call", "title": ""}


@rule(r"^(?:stop|end|finish|finished with|done with)\s+(?:the\s+|this\s+|my\s+)?(?:recording|(?:meeting|lecture|class|standup|call)(?:\s+(?:notes|recording))?)$"
      r"|^stop recording(?:\s+(?:the\s+|this\s+)?(?:meeting|lecture|class|call))?$")
def _meeting_stop(m):
    import meeting_capture
    return {"do": "meeting", "what": "stop"} if meeting_capture.active() else None


@rule(r"^(?:mark (?:this|that|it)|bookmark(?: this| that| it)?|mark the moment|flag (?:this|that))\b(?:\s+moment)?(?:\s*[:,-]\s*|\s+as\s+)?(.*)$")
def _meeting_mark(m):
    import meeting_capture  # only while recording: "mark this" means other things otherwise
    return {"do": "meeting", "what": "mark", "note": m.group(1).strip()} if meeting_capture.active() else None


@rule(r"^(?:are you recording|(?:meeting|recording) status|how long (?:have we|have you) been recording)\??$")
def _meeting_status(m):
    return {"do": "meeting", "what": "status"}


@rule(r"^(?:remind me|ping me|tell me|let me know|nudge me|alert me|snooze|follow[- ]?up|remind me to follow up|chase|nudge|"
      r"bring|resurface|unsnooze|wake|cancel|stop|forget|drop|remove|what|which|list|show)\b.*$")
def _followup(m):  # mail follow-ups and snooze; mail_followup decides if the sentence is really one of its own
    import mail_followup
    return mail_followup.match(m.group(0))
# ---- screen timeline (opt-in, local; see timeline.py)
@rule(r"^(?:turn on|enable|start|switch on)\s+(?:the\s+|my\s+)?(?:screen\s+(?:timeline|history|memory)|timeline)$"
      r"|^(?:start|begin)\s+(?:remembering|recording|keeping)\s+(?:my\s+|what(?:'s| is) on my\s+)?screen(?:\s+history)?$")
def _tl_on(m):
    return {"do": "timeline", "what": "enable"}


@rule(r"^(?:turn off|disable|stop|switch off)\s+(?:the\s+|my\s+)?(?:screen\s+(?:timeline|history|memory)|timeline)$"
      r"|^stop\s+(?:remembering|recording|keeping)\s+(?:my\s+)?screen(?:\s+history)?$")
def _tl_off(m):
    return {"do": "timeline", "what": "disable"}


@rule(r"^pause\s+(?:the\s+|my\s+)?(?:screen\s+)?(?:timeline|history)$|^(?:pause|stop)\s+(?:recording|capturing)\s+(?:my\s+)?screen$")
def _tl_pause(m):
    return {"do": "timeline", "what": "pause"}


@rule(r"^(?:resume|unpause|continue)\s+(?:the\s+|my\s+)?(?:screen\s+)?(?:timeline|history)$")
def _tl_resume(m):
    return {"do": "timeline", "what": "resume"}


@rule(r"^(?:screen\s+)?timeline\s+status$|^(?:is\s+)?(?:the\s+)?screen timeline\s+(?:on|running)\??$")
def _tl_status(m):
    return {"do": "timeline", "what": "status"}


@rule(r"^(?:keep|remember)\s+(?:my\s+)?(?:screen\s+)?(?:timeline|history)\s+(?:for\s+)?(\d+)\s+days?$")
def _tl_retention(m):
    return {"do": "timeline", "what": "retention", "days": int(m.group(1))}


@rule(r"^(?:never|don'?t|do not)\s+(?:capture|record|remember|save)\s+(?:my\s+)?(?:screen\s+)?(?:when\s+)?(?:in\s+)?(.+?)(?:\s+in the (?:screen )?timeline)?$")
def _tl_exclude(m):
    name = m.group(1).strip()
    return {"do": "timeline", "what": "exclude", "name": name} if len(name.split()) <= 3 else None


@rule(r"^(?:delete|clear|purge|erase|wipe|forget)\s+(?:all\s+)?(?:of\s+)?(?:the\s+|my\s+)?(?:screen\s+)?(?:timeline|screen history)$")
def _tl_purge(m):
    return {"do": "timeline", "what": "purge"}


@rule(r"^(?:search|look through|look in|check|find\s+\w+\s+in)\s+(?:the\s+|my\s+)?(?:screen\s+)?timeline(?:\s+for)?\s*(.*)$"
      r"|^(?:what was (?:that|the)|what did i see|where was (?:that|the))\s+(.+?\b(?:saw|seen|looking at|read|reading|had open|opened|on (?:my )?screen)\b.*)$"
      r"|^(?:find|show me|get me)\s+(?:that|the|a)\s+(.+?\b(?:i|we)\s+(?:saw|was (?:looking at|reading)|read|had open|opened)\b.*)$"
      r"|^what was i (?:looking at|doing|reading)\s*(.*)$")
def _tl_search(m):
    q = next((x for x in m.groups() if x is not None), "")
    return {"do": "timeline", "what": "search", "query": q}
@rule(r"^(.{4,120})$")
def _rewrite(m):  # "make this shorter", "proofread this", "undo the rewrite": the selection, rewritten in place
    import rewrite
    if re.search(r"@|\b(?:gmail|yahoo|outlook|hotmail|zoho|proton)\b|\bdot (?:com|in|org|net)\b|\bat (?:the )?rate\b|"
                 r"\b(?:e-?mail|mail|message)\s+(?:to|for)\s+(?!be\b|sound\b|read\b|look\b|feel\b|more\b|less\b|make\b|say\b|a\b|an\b|the\b)\w", m.group(1), re.I):
        return None  # "make this email to manish at gmail dot com" addresses an email: it is not a rewrite of the selection
    if rewrite.is_undo_request(m.group(1)):
        return {"do": "rewrite", "undo": True}
    q = rewrite.parse_request(m.group(1))
    return {"do": "rewrite", **q} if q else None


@rule(r"^(.{3,80})$")
def _breaks(m):  # eye/stretch/water nudges: "I drank a glass", "later", "turn off water reminders" (see breaks.py)
    import breaks
    return breaks.match(m.group(1))


# ---- statements and spending (finance.py): read-only, local
@rule(r"^(?:import|load|read|add|scan)\s+(?:my\s+|the\s+|new\s+|latest\s+)*(?:(credit card|card)\s+)?(?:([a-z][a-z ]{1,20}?)\s+)?(?:bank\s+)?(?:statements?|transactions)(?:\s+from\s+(?:my\s+)?downloads)?$")
def _fin_import(m):
    bank = (m.group(2) or "").strip()
    if bank in ("bank", "new", "latest"):
        bank = ""
    return {"do": "finance", "what": "import", "bank": bank, "card": bool(m.group(1))}


@rule(r"^((?:how much|what|how many|which|where|biggest|largest|top|show|list|total|average|my)\b.*\b(?:spend|spent|spending|expenses?|purchases?|transactions?|payments?|income|earned|earn|cost|money go)\b.*)$")
def _fin_ask(m):
    q = m.group(1)
    if re.search(r"\b(?:calories|time|battery|disk|ram|memory|cpu|storage|space)\b", q, re.I):
        return None
    return {"do": "finance", "what": "ask", "q": q}


@rule(r"^(?:log|add|record|save) (?:this|that|the) (?:expense|receipt|payment|purchase)$")
def _fin_receipt(m):
    return {"do": "finance", "what": "receipt"}


@rule(r"^(?:yes,? )?(?:log it|yes log it|log that|confirm expense)$")
def _fin_confirm(m):
    return {"do": "finance", "what": "confirm"}


@rule(r"^(?:cancel|discard|never mind|undo|remove) (?:the |that )?(?:expense|receipt)$")
def _fin_cancel(m):
    return {"do": "finance", "what": "cancel"}


@rule(r"^(?:export|save|download) (?:my )?(?:transactions|spending|expenses)(?: (?:as|to) (?:a )?csv)?$")
def _fin_export(m):
    return {"do": "finance", "what": "export"}


# ---- subscriptions and budgets (finance_insights.py)
_FIN_CATS = r"food|groceries|grocery|transport|shopping|bills|rent|entertainment|subscriptions?|health|travel|education|fuel|insurance|investments|cash|transfers"


@rule(r"^(?:(?:show|list|find|what are)\s+)?(?:(?:me\s+)?(?:all\s+)?)?(?:my|the)?\s*(?:recurring (?:charges|payments)|subscriptions)(?:\s+list)?$|^(?:how much|what) do i (?:spend|pay)(?: a month)? on subscriptions$")
def _subs_list(m):
    return {"do": "subs_list"}


@rule(r"^(?:remind me (?:before|about) (?:my )?(?:subscription )?renewals?|set (?:subscription|renewal) reminders)$")
def _subs_remind(m):
    return {"do": "subs_remind"}


@rule(r"^(?:set|make|create)\s+(?:a |my )?(" + _FIN_CATS + r")\s+budget\s+(?:of|to|at|for)\s+(?:rs\.?\s*|₹\s*)?([\d,.]+\s*(?:k|thousand|lakh|lac|l)?)(?:\s+(?:rupees|a month|per month|monthly))*$")
def _budget_set(m):
    return {"do": "budget_set", "category": m.group(1), "amount": m.group(2)}


@rule(r"^(?:how(?:'s| is| are) )?(?:my )?(?:budgets?(?: status)?|budgets? this month|how am i doing on (?:my )?budgets?)$")
def _budget_status(m):
    return {"do": "budget_status"}


@rule(r"^(?:remove|delete|clear)\s+(?:my |the )?(" + _FIN_CATS + r")\s+budget$")
def _budget_remove(m):
    return {"do": "budget_remove", "category": m.group(1)}


@rule(r"^(?:categori[sz]e|mark|tag)\s+(.+?)\s+as\s+(.+)$|^(.+?)\s+is\s+(" + _FIN_CATS + r")$")
def _category_rule(m):
    merchant, cat = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
    return {"do": "category_rule", "merchant": merchant.strip(), "category": cat.strip()}


@rule(r"^(.+?)\s+is(?:n't| not)\s+a\s+subscription$")
def _subs_dismiss(m):
    return {"do": "subs_dismiss", "merchant": m.group(1).strip()}


try:  # voice click ("show numbers", "click 12", "show grid"): its phrases go first, and answer None unless an overlay is up
    import voice_click
    RULES[0:0] = [(re.compile(p, re.I), f) for p, f in voice_click.RULES]
except ImportError:  # pragma: no cover
    voice_click = None


@rule(r"^(?:make |give me |generate )?(?:(?:the )?youtube )?(chapters|(?:\d+ )?title(?: and thumbnail)? (?:ideas|concepts))(?: and description)? (?:for|from) (?:the )?(?:video |file )?[\"']?(.+?)[\"']?$")
def _yt_meta(m):
    return {"do": "yt_meta", "what": "chapters" if m.group(1).lower() == "chapters" else "titles", "path": m.group(2)}


@rule(r"^i (?:picked|went with|chose|used) (?:the )?title (.+?)(?: (?:with|got) (\d+(?:\.\d+)?)\s*%(?: ctr)?)?$")
def _yt_pick(m):
    return {"do": "yt_pick", "title": m.group(1).strip("\"' "), "ctr": float(m.group(2)) if m.group(2) else None}


def match(text: str) -> tuple[str, dict] | None:
    if not isinstance(text, hinglish.Translated):
        text = hinglish.normalize(text) or text
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!?").strip()).replace("\u2019", "'").replace("\u2018", "'")
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    t = re.sub(r"^((?:open|launch|go to|visit)\s+.+?)\s+(?:again|now|once more)$", r"\1", t, flags=re.I)  # "open YouTube again"
    if re.match(r"^(?:(?:ok(?:ay)?|now|just)\s+)?(?:skip|jump|seek|fast\s*forward|rewind|go(?:\s+back)?)\s+(?:ahead\s+)?to\s+(?:\d+:\d\d|\d+\s*(?:s|sec|secs|seconds?|mins?|minutes?)|"
                r"(?:a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|half)\s+(?:a\s+)?(?:seconds?|minutes?))(?:\s+mark)?$", t, re.I):
        return None   # "skip to 0:20" seeks the video (nimbusd fast path); it was scheduled as a 12:20 am job (live 2026-12-21)
    glued = re.fullmatch(r"(?:Open|Visit|Launch|Go to|Goto)\s?([A-Z][A-Za-z0-9-]*\.(?:com|org|net|in|io|co|dev|app|ai|tv|me))", t)
    if glued:  # speech-to-text glues the verb to the site: "OpenGoogle.com", "OpenChess.com"
        site = glued.group(1).lower()
        return "Quicklink", {"do": "custom", "kind": "link", "name": site, "url": f"https://{site}/", "query": ""}
    if re.match(r"^(?:set|start|put)\s+(?:a|an|the|my)\b.*\btimer\b|^timer\b", t, re.I):   # a timer, never a scheduled job
        for rx, fn in RULES:                                                                  # (live: "...and call it pasta"
            if fn.__name__.startswith("_timer"):                                              #  became a job "Claude pasta")
                m2 = rx.match(t)
                if m2:
                    got = fn(m2)
                    if got:
                        return LABELS.get(got.get("do"), "Timer"), got
    sched = _sched_match(t)  # jobs: "in an hour ...", "every weekday ...", "cancel the 9 am one", "list my jobs"
    if sched:
        return LABELS["schedule"], sched
    try:  # your own sentences first, then the built-in rules, then quicklinks (sentences.py; a broken file never blocks)
        import sentences
        hit = sentences.match(t)
        if hit:
            return hit
    except Exception:  # noqa: BLE001
        sentences = None
    ip = imageprep.parse(t)
    if ip:
        return "Image", ip
    sp = schedule_prompts.match(t)  # "every weekday at 9am check my inbox", "list my schedules"
    if sp:
        return sp
    dev = devtools.match(t)  # GitHub, terminal, editor and Docker phrases come before the general rules
    if dev:
        return dev
    mm = media_cmd.match(t)  # queue, like, mood playlists, YouTube Music, Jellyfin/Plex (media_cmd.py)
    if mm:
        return mm
    if re.search(r"follow[- ]?up|repl|snooze|answer|respond|hear back", t, re.I):
        import mail_followup  # "remind me if he doesn't reply in 3 days" is a mail follow-up, not a timed reminder
        fu = mail_followup.match(t)
        if fu:
            return "Mail follow-up", fu
    rc = reminders.parse_command(t)  # reminders, alarms, snooze: repeating, app-triggered, "tomorrow", day names
    if rc:
        return LABELS.get(rc["do"], rc["do"]), rc
    extra = screenshots.match(t)
    if extra:
        return LABELS.get(extra["do"], extra["do"]), extra
    import translate  # live translation: its own grammar (translate.py)
    if (re.search(r"translat|interpret|subtitle|caption|\bsubs\b|\bsay\b", t, re.I)
            or re.search(r"\bfor\b", t, re.I) and re.search(r"\b" + translate.LANG_RX + r"\b", t, re.I)):
        tr = translate.match(t)
        if tr:
            return tr
    import pchelper  # "why is my PC slow", "free up space", "is my internet down"...: checked before the generic rules
    pc = pchelper.match(t)
    if pc:
        return pchelper.LABEL[pc["what"]], pc
    ax = accessibility.parse_command(t)  # larger text, high contrast, read aloud, speech speed
    if ax:
        return "Accessibility", {"do": "a11y", **ax}
    import webwatch  # page / price / restock watchers ("watch this price, tell me under 5000")
    ww = webwatch.parse(t)
    if ww:
        return LABELS["webwatch"], ww
    for rx, fn in HA_RULES + RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS.get(args["do"], args["do"]), args
    # Trailing rule modules run after every rule above, in order; a module that fails to load is skipped.
    for modname, label_fn in (("obs", None), ("orders", "Orders")):
        try:
            mod = __import__(modname)
            args = mod.match(t)
        except Exception:  # noqa: BLE001
            continue
        if args:
            return (mod.LABELS[args["do"]] if label_fn is None else label_fn), args
    try:
        return sentences.match_links(t) if sentences else None
    except Exception:  # noqa: BLE001
        return None


LABELS = {"exit_fullscreen": "Full screen", "schedule": "Scheduling", "schedule_prompt": "Schedule", "rem_add": "Reminder", "rem_snooze": "Snooze", "rem_list": "Reminders", "rem_cancel": "Cancel reminder",
          "say_time": "Time", "say_date": "Date", "timer": "Timer", "remind_in": "Reminder", "remind_at": "Reminder",
          "cancel_timer": "Cancel timer", "list_timers": "Timers", "weather": "Weather", "calc": "Calculating",
          "convert": "Converting", "screenshot": "Screenshot", "brightness": "Brightness", "radio": "Switching",
          "bluetooth": "Bluetooth", "audio_out": "Audio output", "audio_list": "Audio devices",
          "audio_app": "Audio output", "audio_vol": "Volume", "audio_mute": "Volume", "mic": "Microphone", "dnd": "Do not disturb",
          "night": "Night light", "game_mode": "Game mode", "lock": "Locking", "power": "Power", "settings": "Settings", "system": "System",
          "ip": "IP address", "now_playing": "Now playing", "media_extra": "Media", "note": "Note",
          "read_notes": "Notes", "todo_add": "Todo", "todo_list": "Todos", "todo_done": "Todo done",
          "note_search": "Search notes", "notes_dir": "Notes folder", "clipboard": "Clipboard", "last_download": "Last download", "find_file": "Find file",
          "window": "Window", "remember": "Remember", "forget": "Forget", "unforget": "Forget", "memory": "Memory", "mem_review": "Memory review",
          "set_place": "Home city", "agenda": "Calendar", "next_event": "Next event", "free_at": "Calendar", "add_event": "New event",
          "mail": "Mail", "compose": "New email", "demo": "Animations", "brief": "Daily brief", "focus": "Focus", "pc": "PC check", **clipboard_hist.LABELS,
          "shot_share": "Sharing screenshot", "shot_annotate": "Annotate screenshot", "shot_copy": "Copy screenshot",
          "scroll_shot": "Page screenshot", "media_svc": "Media", "cloud_find": "Cloud files", "send_phone": "Send to phone",
          "mail_reply": "Drafting reply", "confirm_pending": "Confirming", "cancel_pending": "Cancelling", "ha": "Home",
          "msg_send": "Message", "msg_read": "Reading chat", "msg_unread": "Unread messages", **devtools.LABELS,
          "unsub": "Newsletters", "undo": "Undo", "journal": "Changes", "clip_that": "Clip that", "trigger": "Trigger",
          "followup": "Mail follow-up", "invoice": "Invoice", "inbox": "Inbox",
          "meeting_ask": "Meetings", "meeting_brief": "Briefing", "meeting": "Meeting notes", "meeting_notes": "Meeting notes",
          "orders": "Orders", "palette": "Colour", "scam_check": "Checking for a scam", "timeline": "Screen timeline",
          **tasks_notes.LABELS, **phone.LABELS, "sticky": "Sticky note", "widget": "Widget", "profile": "Mode", "translate": "Translating",
          "app_volume": "App volume", "reveal": "Show file", "recent": "Recent files", "trash_download": "Trash",
          "rewrite": "Rewriting", "skill_install": "Skill pack", "skill_confirm": "Skill pack", "breaks": "Breaks", "finance": "Money",
          "subs_list": "Subscriptions", "subs_remind": "Renewal reminders", "budget_set": "Budget", "budget_status": "Budgets",
          "budget_remove": "Budget", "category_rule": "Category", "subs_dismiss": "Subscriptions", "voice_click": "Voice click",
          "webwatch": "Web watch", "yt_meta": "YouTube", "yt_pick": "Title log"}


import notifications  # noqa: E402
notifications.install(sys.modules[__name__])  # "what did I miss", quiet hours ...



# ================================================================ doing it

def voice_output(a: dict) -> str:
    """Voice output commands: read the selection aloud, stop speaking, mute or unmute spoken replies, speak faster or slower.
    All of it goes through Talkback (tts.BACKEND), the one speak path."""
    import tts
    what = a["what"]
    if what == "read":
        return tts.read_selected()
    if what == "stop":
        tts.stop()
        return "Stopped speaking"
    if what == "replies":
        tts.set_replies(bool(a["on"]))
        return "Replies will be spoken" if a["on"] else "Replies muted"
    rate = tts.adjust_speed(bool(a["up"]))
    return f"Speaking at {rate:g}x"


# Quick commands that change what Nimbus keeps. Only the user's own words may start them: the model reads pages and
# files, so a quick-command wrapper around "remember" from it would store text as if the user had said it.
USER_ONLY = frozenset({"remember", "forget", "set_place", "mem_review"})


def model_may_run(a: dict) -> bool:
    """False for a model action that wraps a user-only quick command (any nesting of quick/args)."""
    depth = 0
    while isinstance(a, dict) and depth < 8:
        if str(a.get("do", "")).strip().lower() in USER_ONLY:
            return False if depth else True   # a bare {"do":"remember"} is the model's own learned-note action
        a = a.get("args") if str(a.get("do", "")).strip().lower() == "quick" else None
        depth += 1
    return True


def run(a: dict, emit, confirm=None) -> str:
    with journal.task(LABELS.get(a.get("do"), str(a.get("do", "")))):  # changes made by this command are one journal task
        return _run(a, emit, confirm)


def _run(a: dict, emit, confirm=None) -> str:
    do = a["do"]
    if do == "schedule":  # the scheduler speaks and shows its own cards through emit
        import scheduler
        return scheduler.run_action(a, emit) or "ok"
    r: dict | str
    if GATE and do != "profile":
        GATE("quick:" + do)  # the current profile may forbid it (raises PermissionError)
    if do == "profile":
        if not PROFILE_HOOK:
            raise ValueError("modes are not running")
        r = PROFILE_HOOK(a)
        try:  # the Gaming mode and the game-mode system tweaks (quiet notifications, background apps) are one switch
            import gamemode
            if a.get("what") == "set" and a.get("name") == "gaming":
                gamemode.command(True)
            elif a.get("what") == "off" and gamemode.get().on:
                gamemode.command(False)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"game mode: {e}\n")
    elif do == "clip_that":
        import clipthat
        r = clipthat.run(a, emit)
    elif do == "say_time" and a.get("place"):
        r = world_clock(a["place"])
    elif do == "say_time":
        now = dt.datetime.now()
        r = {"say": now.strftime(tf("It's %-I:%M %p")), "card": {"type": "info", "icon": "schedule",
                                                            "title": now.strftime(tf("%-I:%M %p")),
                                                            "text": now.strftime(tf("%A, %-d %B")),
                                                            "time": now.strftime("%H:%M"), "weekday": now.strftime("%A")}}
    elif do == "trigger":
        import triggers
        r = triggers.voice_run(a)
    elif do.startswith("obs_"):
        import obs
        r = obs.run(a, emit)
    elif do == "say_date":
        now = dt.datetime.now()
        r = {"say": now.strftime(tf("%A, %-d %B %Y")), "card": {"type": "info", "icon": "calendar_today",
                                                           "title": now.strftime("%A"), "text": now.strftime(tf("%-d %B %Y"))}}
    elif do == "timer":
        secs = a.get("secs")
        if not secs:
            raise ValueError("how long?")
        t = TIMERS.add("timer", time.time() + secs, a.get("label") or "")
        r = {"say": f"Timer set for {human(secs)}", "card": Timers.card_for(t, secs)}
    elif do in ("remind_in", "remind_at"):
        if do == "remind_in":
            at = time.time() + (a.get("secs") or 0)
        else:
            when = clock_of(a["when"])
            if not when:
                raise ValueError(f"I didn't get the time '{a['when']}'")
            at = when.timestamp()
        label = re.sub(r"^(?:to|that|about)\s+", "", a["label"].strip())
        label = label[0].upper() + label[1:] if label else label
        t = TIMERS.add("reminder", at, label)
        when_s = dt.datetime.fromtimestamp(at).strftime(tf("%-I:%M %p"))
        r = {"say": f"I'll remind you at {when_s}", "card": {"type": "reminder", "id": t["id"], "label": label,
                                                             "at": at, "when": f"in {human(at - time.time())} · {when_s}"}}
    elif do == "rem_add":
        spec = a["spec"]
        if spec["trigger"]["type"] == "app" and not reminders.app_triggers_supported():
            raise ValueError("I can't see which app is in front on this desktop, so app reminders won't work here")
        rm = REMINDERS.add(spec)
        tr = rm["trigger"]
        if tr["type"] == "app":
            r = {"say": f"I'll remind you when you open {tr['app']}", "card": REMINDERS.card_for(rm)}
        else:
            when = dt.datetime.fromtimestamp(tr["at"])
            if tr.get("rep"):
                say = f"Okay, {reminders.describe_rep(tr['rep'])}"
            elif when.date() == dt.date.today():
                say = "I'll remind you at " + when.strftime(tf("%-I:%M %p"))
            else:
                say = "I'll remind you " + when.strftime(tf("%A at %-I:%M %p"))
            r = {"say": say, "card": REMINDERS.card_for(rm)}
    elif do == "rem_snooze":
        rm = REMINDERS.snooze(a.get("secs"))
        if not rm:
            r = "Nothing to snooze"
        else:
            r = {"say": f"Snoozed for {reminders.human(rm['trigger']['at'] - time.time())}", "card": REMINDERS.card_for(rm)}
    elif do == "rem_list":
        items = REMINDERS.active()
        if not items:
            if TIMERS.items:  # plain timers made before reminders existed
                return run({"do": "list_timers"}, emit)
            r = "No reminders set"
        else:
            r = {"say": "; ".join(REMINDERS.summary(x) for x in items[:6]) + (f"; and {len(items) - 6} more" if len(items) > 6 else ""),
                 "card": {"type": "info", "icon": "notifications", "title": f"{len(items)} reminder" + ("s" if len(items) != 1 else ""),
                          "text": "\n".join(REMINDERS.summary(x) for x in items[:6])}}
    elif do == "rem_cancel":
        gone = REMINDERS.cancel(a.get("which", ""), bool(a.get("all")))
        for g in gone:
            emit("card", {"type": "cancelled", "id": g["id"]})
        if gone:
            r = f"Cancelled {len(gone)}"
        else:  # maybe it was a plain timer-style reminder made before this existed
            return run({"do": "cancel_timer", "which": a.get("which", ""), "all": a.get("all")}, emit)
    elif do == "cancel_timer":
        gone = TIMERS.cancel(a.get("which", "")) if not a.get("all") else TIMERS.cancel("")
        if a.get("all"):
            while TIMERS.items:
                gone += TIMERS.cancel("")
        for g in gone:
            emit("card", {"type": "cancelled", "id": g["id"]})
        r = f"Cancelled {len(gone)}" if gone else "No timer to cancel"
    elif do == "list_timers":
        items = sorted(TIMERS.items, key=lambda t: t["at"])
        if not items and FOCUS.active:
            r = FOCUS.status()
        elif not items:
            r = "No timers running"
        else:
            r = {"say": "; ".join(f"{t['label'] or t['kind']}: {human(t['left'] if t.get('paused') else t['at'] - time.time())} left"
                                  + (" (paused)" if t.get("paused") else "") for t in items),
                 "card": Timers.card_for(items[0])}
    elif do == "focus":
        act = a.get("act", "start")
        r = {"start": lambda: FOCUS.start(a.get("secs"), a.get("label", ""), a.get("music", False)),
             "pause": FOCUS.pause, "resume": FOCUS.resume, "stop": FOCUS.stop, "status": FOCUS.status,
             "extend": lambda: FOCUS.extend(a.get("secs") or 300), "stats": lambda: {"say": FOCUS.today_line()},
             "week": FOCUS.week}[act]()
    elif do in finance_insights.DOS:
        finance_insights.ADD_REMINDER = lambda at, label: TIMERS.add("reminder", at, label)
        finance_insights.NOTIFY = notify
        r = finance_insights.run(a)
        for al in finance_insights.check_alerts() if do in ("category_rule", "budget_set") else []:
            emit("say", al["message"])
    elif do == "weather":
        r = weather(a.get("where", ""), a.get("day", ""))
    elif do == "calc":
        expr = spoken_math(a["expr"])
        val = safe_eval(expr)
        r = {"say": f"{a['expr']} = {fmt(val)}", "card": {"type": "calc", "expr": a["expr"], "result": fmt(val)}}
    elif do == "convert":
        amount = 1.0 if a["amount"] in ("a", "an", "one") else num(a["amount"])
        r = convert(amount, a["a"], a["b"])
    elif do == "screenshot":
        r = screenshot(a.get("kind", "screen"))
    elif do in ("shot_share", "shot_annotate", "shot_copy"):
        r = shot_extras(a, confirm)
    elif do == "scroll_shot":  # reaches here only when nimbusd had no browser connection to hand it to
        r = "Full-page capture needs the Nimbus browser extension; load it in Chrome first"
    elif do == "palette":
        import colorpick
        r = colorpick.run(a, emit)
    elif do == "brightness":
        journal.note_brightness_change("Changed the brightness")
        r = set_brightness(a["arg"])
    elif do == "radio":
        r = radio(a["what"], a["on"])
    elif do == "bluetooth":
        r = bt_connect(a["name"], a["on"])
    elif do == "audio_out":
        r = audio_output(a["name"])
    elif do in ("audio_list", "audio_app", "audio_vol", "audio_mute"):
        import audio_devices
        if do == "audio_list":
            r = audio_devices.card(a.get("focus", ""))
        elif do == "audio_app":
            r = audio_devices.route_app(a["app"], a["name"])
        elif do == "audio_mute":
            r = audio_devices.mute_device(a["name"], a["state"])
        elif "pct" in a:
            r = audio_devices.set_device_volume(a["name"], a["pct"])
        else:
            r = audio_devices.nudge_device_volume(a["name"], a["delta"])
    elif do == "app_volume":
        import win_audio
        r = win_audio.app_volume(a["app"], a.get("set"), a.get("change"), a.get("mute"))
    elif do == "tts":
        r = voice_output(a)
    elif do == "mic":
        r = mic_mute(a["state"])
    elif do == "breaks":
        import breaks
        r = breaks.handle(a, emit)
    elif do == "dnd":
        r = dnd(a["on"])
    elif do == "game_mode":
        import gamemode
        r = gamemode.command(a["on"])
    elif do == "night":
        r = night_light(a["on"])
    elif do == "lock":
        r = lock()
    elif do == "power":
        r = power(a["what"], emit)
    elif do == "skill_install":  # reviews the pack and waits: nothing is installed until "confirm skill install"
        import skillpacks
        r = skillpacks.voice_prepare(a["src"])
    elif do == "skill_confirm":
        import skillpacks
        r = skillpacks.voice_confirm()
    elif do == "settings":
        if a["page"] == "nimbus" and not WIN:   # the settings window in the shell (shell/SettingsApp.qml)
            emit("settings_app", {"section": ""})
            r = "Opened Nimbus settings"
        else:
            r = open_settings("settings" if a["page"] == "nimbus" else a["page"])
    elif do == "system":
        r = system_card(a.get("focus", ""), a.get("top", False))
    elif do == "pc":
        import pchelper
        r = pchelper.run(a)
    elif do == "demo":      # the orb shows every arc scene, each named in its caption (shell/arc/ArcDemo.qml)
        emit("demo", {"scene": "all"})
        r = {"say": "Here are all my animations"}
    elif do == "ip":
        r = ip_card()
    elif do == "now_playing":
        r = now_playing()
        r["card"]["keep"] = True  # r23: asked for, so the bloom player stays up (shell.qml does not dock it to the island)
    elif do == "media_extra":
        r = media_extra(a["what"], a.get("arg", 0))
    elif do in notes.DOS:
        r = notes.run(a)
    elif do == "media_svc":
        r = media_cmd.run(a)
    elif do == "sticky":
        r = stickies.run(a)
    elif do == "clipboard":
        say, text = clipboard_card()
        try:  # a copied password is not read aloud, shown on a card, written to the log or sent to the phone
            from wallet import redact as _redact
            say, text = _redact.guard_clipboard(say), _redact.guard_clipboard(text)
        except ImportError:
            pass
        r = {"say": say, "card": {"type": "info", "icon": "content_paste", "title": "Clipboard", "text": text}}
    elif do == "last_download":
        r = last_download()
    elif do == "find_file":
        r = find_file(a["name"])
    elif do == "cloud_find":
        r = filecmds.cloud_find(a, open_path)
    elif do == "send_phone":
        r = filecmds.send_phone(a, resolve=lambda t: filecmds.resolve_target(
            t, clipboard=clipboard, last_download=newest_download, local_hits=file_hits))
        if r.get("ask"):
            if confirm is None:
                raise NeedInfo(r["ask"], "confirm", r["then"])
            # The daemon's confirm decides: a plain send runs at once (only deletes ask), "More" mode shows its card.
            if not confirm(r["ask"].replace(" Say yes to send.", "")):
                r = {"say": "Okay, I won't send it"}
            else:
                r = filecmds.send_phone(r["then"], resolve=lambda t: filecmds.resolve_target(
                    t, clipboard=clipboard, last_download=newest_download, local_hits=file_hits))
    elif do == "remember":
        saved = memory.remember(a["text"])
        r = ({"say": "Got it, I'll remember that", "card": {"type": "info", "icon": "neurology", "title": "Learned",
                                                            "text": saved, "kind": "remembered"}} if saved else
             "I don't store passwords, keys or card numbers, so I skipped that one")
    elif do == "reveal":
        r = reveal_file(a.get("name", ""))
    elif do == "recent":
        r = recent_card(bool(a.get("first")))
    elif do == "trash_download":
        r = trash_last_download()
    elif do == "forget":
        gone = memory.forget(a["text"])
        r = {"say": f"Forgot {len(gone)} thing{'s' if len(gone) != 1 else ''}" if gone else "I didn't know that anyway",
             "card": {"type": "notes", "title": "Forgotten", "items": gone}} if gone else "I didn't know that anyway"
    elif do == "mem_review":
        r = memory_review_action(a)
    elif do == "memory":
        items = memory.summary()
        r = {"say": f"I know {len(items)} things about you" if items else "Nothing yet. Say \"remember that ...\"",
             "card": {"type": "notes", "title": "What I know", "items": items[:8]}}
    elif do == "unforget":
        n = memory.restore_wipe()
        r = f"Brought back {n} thing{'s' if n != 1 else ''}" if n else "There is nothing to bring back"
    elif do == "set_place":
        place = answer_slot("weather_place", a["text"])
        r = {"say": f"Home city set to {place}", "card": {"type": "info", "icon": "home_pin", "title": place,
                                                         "text": "Used for weather from now on"}}
    elif do == "brief":
        import brief
        act = a.get("act", "show")
        if act == "show":
            emit("status", "Gathering your day")
            r = brief.build()
        else:
            r = brief.configure("set_time" if act == "set_time" else act, a.get("at", ""))
    elif do == "meeting_ask":
        import meeting_archive
        r = meeting_archive.ask(a["q"])
    elif do in ("agenda", "next_event", "free_at", "mail", "meeting_brief"):
        try:
            if do == "meeting_brief":
                import meeting_archive
            r = (integrations.agenda(a["day"]) if do == "agenda" else integrations.next_event() if do == "next_event"
                 else integrations.free_at(a["day"], a["hour"], a["minute"], a.get("ampm", "")) if do == "free_at"
                 else meeting_archive.brief_next() if do == "meeting_brief" else mailcal.mail_from(a.get("from", "")) if mailcal.connected() else integrations.unread(a.get("from", "")))
        except mailcal.NotConnected as e:
            r = {"say": str(e), "card": {"type": "info", "icon": "settings", "title": "Account needs setup", "text": str(e)}}
        except integrations.NotSetUp as e:
            if e.args[0] == "calendar":
                raise NeedInfo("No calendar is connected yet, so I can't see your events. To connect Google Calendar, paste its secret iCal address here. "
                               + integrations.SETUP["calendar"][1],
                               "calendar_url", a)
            title, text = integrations.SETUP[e.args[0]]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
    elif do == "mail_reply":
        try:
            r = mailcal.draft_reply(a["to"], a["text"])
        except mailcal.NotConnected as e:
            r = {"say": str(e)}
    elif do == "confirm_pending":
        r = mailcal.confirm()
    elif do == "cancel_pending":
        r = {"say": "Cancelled, nothing was sent" if mailcal.cancel() else "Nothing was waiting"}
    elif do == "add_event" and mailcal.can_write_calendar() and (a.get("day") or a.get("at")):
        s0, _, _ = integrations.day_bounds(a.get("day") or "today")
        tm = clock_of(a["at"]) if a.get("at") else None
        r = mailcal.draft_event(a["title"][0].upper() + a["title"][1:], s0.replace(hour=tm.hour, minute=tm.minute) if tm else s0.replace(hour=9))
    elif do.startswith("dev_"):
        try:
            r = devtools.run(a, emit)
        except devtools.NeedProject:
            raise NeedInfo("Which project folder? Say its name or its path.", "dev_project", a)
        except integrations.NotSetUp:
            title, text = devtools.SETUP["github"]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
    elif do == "unsub":
        import unsub
        try:
            step = a["step"]
            r = (unsub.scan() if step == "scan" else unsub.pick_and_go(a["text"], open_path) if step == "pick"
                 else unsub.confirm(open_path) if step == "confirm" else unsub.undo_last() if step == "undo"
                 else unsub.cancel())
        except integrations.NotSetUp as e:
            title, text = integrations.SETUP[e.args[0]]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
    elif do == "add_event":
        start = None
        if a.get("day") or a.get("at"):
            s0, _, _ = integrations.day_bounds(a.get("day") or "today")
            if a.get("at"):
                tm = clock_of(a["at"])
                start = s0.replace(hour=tm.hour, minute=tm.minute) if tm else s0
            else:
                start = s0
        url = integrations.add_event_url(a["title"][0].upper() + a["title"][1:], start, all_day=bool(start and not a.get("at")))
        open_path(url)
        when = start.strftime(tf("%a %-d %b" + (" %-I:%M %p" if a.get("at") else ""))) if start else "no time yet"
        r = {"say": f"Check it and press Save: {a['title']}, {when}",
             "card": {"type": "info", "icon": "edit_calendar", "title": a["title"], "text": f"{when} · press Save in the calendar"}}
    elif do == "compose":
        to = a["to"]
        if "@" not in to:  # an address the user taught Nimbus ("Rahul's email is ...")
            for f in memory.facts():
                if to.split()[0].lower() in f.lower():
                    mm = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", f)
                    if mm:
                        to = mm.group(0)
                        break
        open_path(integrations.compose_url(to, a.get("subject", ""), a.get("body", "")))
        r = {"say": f"Email to {to} is ready; check it and press Send",
             "card": {"type": "info", "icon": "edit_note", "title": f"To {to}",
                      "text": (a.get("subject") or a.get("body") or "")[:120] + " · press Send when it looks right"}}
    elif do == "ha":
        r = ha_run(a)
    elif do in ("msg_send", "msg_read", "msg_unread"):
        import messaging   # chats: a send raises messaging.NeedsApproval until the daemon got the user's yes
        r = messaging.run({**a, "what": do[4:]}, approved=bool(a.get("approved")))
    elif do.startswith("tn_"):
        try:
            r = tasks_notes.run(do[3:], a)
        except tasks_notes.NotSetUp as e:
            title, text = tasks_notes.SETUP[e.args[0]]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
        except tasks_notes.TaskError as e:
            r = {"say": str(e), "card": {"type": "info", "icon": "error", "title": "Tasks", "text": str(e)}}
    elif do == "followup":
        import mail_followup
        try:
            r = mail_followup.run_command(a)
        except (mail_followup.NotSetUp, integrations.NotSetUp):
            title, text = integrations.SETUP["mail"]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
    elif do == "invoice":
        import invoices
        res = invoices.create_invoice(a["req"])
        copy_text(res["path"])
        r = {"say": f"Invoice {res['number']} for rupees {invoices.inr(res['total_paise'])} saved, path copied",
             "card": {"type": "info", "icon": "receipt_long", "title": f"{res['number']} · Rs. {invoices.inr(res['total_paise'])}",
                      "text": f"{res['customer']} · PDF with UPI QR saved: {res['path']}"}}
        open_path(res["path"])
    elif do == "image_prep":
        r = imageprep.run(a, emit)
    elif do == "inbox":
        try:
            r = inbox.handle(a["text"], {"add_note": add_note, "open_url": open_path})
        except integrations.NotSetUp as e:
            title, text = integrations.SETUP[e.args[0]]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
        except Exception as e:  # noqa: BLE001 - network or server trouble must not break the bar
            r = {"say": f"Mail trouble: {e}"[:160], "card": {"type": "info", "icon": "mail", "title": "Mail trouble", "text": str(e)[:200]}}
    elif do == "meeting_notes":
        import meeting_notes
        r = meeting_notes.run_action(a, emit)
    elif do == "window":
        r = window_cmd(a["what"], a.get("target", ""), a.get("ws", ""))
    elif do == "exit_fullscreen":
        r = exit_fullscreen(a.get("target", ""))
    elif do.startswith("clip_"):
        try:
            r = clipboard_hist.run(a, emit)
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            r = {"say": f"The clipboard would not take it: {e}"}
    elif do == "a11y":
        r = accessibility.apply(a, emit)
    elif do.startswith("phone_"):
        r = phone.run_args(a, clipboard)
    elif do == "widget":
        import widget_ai
        r = widget_ai.command(a, emit)  # emits its own card and speech
        return r
    elif do.startswith("notif_"):
        r = notifications.run(a, emit)
    elif do == "translate":
        import translate
        return translate.run(a, emit)  # emits its own card and answer
    elif do == "undo":
        r = undo_cmd(a.get("scope", "last"))
    elif do == "journal":
        c = journal.card()
        r = {"say": "Nothing changed lately" if not c["items"] else "Here's what I changed", "card": c}
    elif do == "custom":  # your sentences and quicklinks (sentences.py)
        import sentences
        r = sentences.perform(a, emit)
    elif do == "meeting":
        import meeting_capture
        r = meeting_capture.run(a, emit)
    elif do == "orders":
        import orders
        try:
            r = orders.run(a, emit)
        except integrations.NotSetUp:
            title, text = integrations.SETUP["mail"]
            r = {"say": title, "card": {"type": "info", "icon": "settings", "title": title, "text": text}}
    elif do == "scam_check":
        r = scamcheck.run_check(a.get("source", "auto"))

    elif do == "schedule_prompt":
        r = schedule_prompts.run(a, emit)
    elif do == "timeline":
        import timeline
        r = timeline.command(a["what"], a)
    elif do == "finance":
        import finance
        r = finance.run_quick(a, emit, lambda: screenshot("screen")["card"]["path"])
    elif do == "yt_pick":
        import yt_meta
        yt_meta.log_pick(a["title"], a.get("ctr"))
        r = {"say": "Noted. Future title ideas will lean that way"}
    elif do == "yt_meta":
        import yt_meta
        path = os.path.expanduser(a["path"])
        if not os.path.isfile(path):
            raise ValueError(f"I can't find {a['path']}")

        def job():
            try:
                res = yt_meta.run(path, a["what"], llm=yt_meta.default_llm)
                emit("card", {"type": "notes", "title": "YouTube " + a["what"], "items": res["text"].split("\n\n")[:6]})
                emit("say", ("Done and copied. " if res["copied"] else "Done. ") + "Saved next to the video, nothing was uploaded")
            except Exception as e:  # noqa: BLE001
                emit("say", f"Couldn't do that: {e}")
        threading.Thread(target=job, daemon=True).start()
        r = {"say": "Listening to the video, this takes a minute"}
    elif do == "rewrite":
        import rewrite
        return rewrite.handle(a, emit)
    elif do == "voice_click":
        r = voice_click.run(a, emit)
    elif do == "webwatch":
        import webwatch
        r = webwatch.run(a, emit)
    else:
        raise ValueError(f"unknown quick command {do}")
    if isinstance(r, str):
        r = {"say": r}
    if r.get("card"):
        emit("card", r["card"])
    if r.get("say"):
        emit("say", r["say"])
    return r.get("say") or "ok"


def ha_run(a: dict) -> dict | str:
    """Home Assistant commands. Asks (NeedInfo) for setup details, for a yes before unlocking or opening a door,
    and for which device when several fit; raises ValueError with a sentence for anything else that goes wrong."""
    ha = homeassistant
    op = a["op"]
    pick = ha.take_pick()
    if pick:   # the answer to "Which one: ..." narrows the target
        if re.search(r"\b(both|all|every|each|everything|all of them)\b", pick, re.I) and a.get("names"):
            a = dict(a, multi=a["names"])
        else:
            a = dict(a, target=f"{a.get('target', '')} {pick}".strip())
    try:
        if op == "setup":
            stage = a.get("stage", "url")
            if stage == "url":
                cur = ha.load_config().get("url", "")
                raise NeedInfo("What is the address of Home Assistant? For example http://homeassistant.local:8123"
                               + (f" (say yes to keep {cur})" if cur else ""), "ha_url", dict(a, stage="token"), cur)
            if stage == "token":
                raise NeedInfo("Paste a long-lived access token. " + ha.SETUP_HELP + " It is saved only on this PC.",
                               "ha_token", dict(a, stage="finish"))
            name = ha.test_connection()
            ents = ha.discover(force=True)
            r = ha.overview()
            r["say"] = f"Connected to {name}. " + r["say"]
            return r
        if op == "disconnect":
            if not a.get("confirmed"):
                raise NeedInfo("Remove the saved Home Assistant address and token from this PC?", "ha_confirm",
                               dict(a, confirmed=True))
            gone = ha.disconnect()
            return {"say": "Home Assistant disconnected" if gone else "Home Assistant was not connected",
                    "card": {"type": "info", "icon": "home", "title": "Disconnected", "text": "Address and token removed"}}
        if not ha.configured():
            return {"say": "Connect Home Assistant first", "card": {"type": "info", "icon": "home", "title": "Home Assistant",
                    "text": "Say \"connect Home Assistant\", then give its address and a long-lived access token"}}
        if op == "refresh":
            return ha.overview()
        if op == "whats_on":
            return ha.whats_on(a.get("kind", "devices"))
        if not ha.cached():
            ha.discover()
        if op == "ask":
            return ha.ask(a["target"], a.get("want", ""), set(a.get("domains") or ()) or None)
        doms = set(a.get("domains") or ())
        if a.get("multi"):
            parts = [ha.act(op, n, a.get("value"), bool(a.get("confirmed")), domains=doms) for n in a["multi"]]
            say = parts[0]["say"] if len(parts) == 1 else f"Done, {len(parts)} devices"
            return {"say": say, "card": {"type": "notes", "title": say, "icon": "home", "items": [p["say"] for p in parts]}}
        return ha.act(op, a["target"], a.get("value"), bool(a.get("confirmed")), domains=doms)
    except ha.Confirm as c:
        raise NeedInfo(c.question + " Say yes to confirm.", "ha_confirm", dict(a, confirmed=True)) from None
    except ha.Ambiguous as c:
        raise NeedInfo(c.question, "ha_pick", dict(a, names=c.names)) from None
    except ha.NotConfigured:
        return "Home Assistant is not connected. Say \"connect Home Assistant\""
    except ha.HAError as e:
        raise ValueError(ha.redact(str(e))) from None


def copy_text(text: str) -> None:
    """Put text on the clipboard (Windows, Wayland or X11); silently does nothing when no tool exists."""
    if WIN:
        import winsys
        winsys.clipboard_set(text)
    elif have("wl-copy"):
        subprocess.run(["wl-copy", text], timeout=3)
    elif have("xclip"):
        subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, timeout=3, encoding="utf-8")


def card_action(what: str, arg, emit) -> None:
    """Buttons on the cards."""
    if what.startswith("sketch_"):  # the camera's sketch-to-page card: Save as..., Open preview
        try:
            from camera.features import sketch_to_ui
        except Exception:  # noqa: BLE001  (the camera layer is optional)
            return
        sketch_to_ui.handle_card_action(what, arg, emit)
        return
    if what.startswith("audio_"):
        import audio_devices
        audio_devices.card_action(what, arg, emit)
        return
    if what.startswith("meeting_"):
        import meeting_capture
        meeting_capture.card_action(what, arg, emit)
    elif what.startswith("scam_"):  # the remote-access warning: End session / Not now / Tell my contact (draft only)
        scamcheck.card_action(what, arg, emit,
                              copy=lambda t: card_action("copy", t, lambda *_a: None),
                              compose=lambda to, su, body: open_path(integrations.compose_url(to, su, body)))
    elif str(what).startswith("breaks_"):  # the eye / stretch / water card's buttons: the same answers as saying "later", "skip", "I drank a glass"
        import breaks
        a = {"later": {"act": "snooze"}, "skip": {"act": "skip"}, "water": {"act": "water", "ml": None},
             "done": {"act": "done", "kind": str(arg or "stretch")}}.get(str(what)[7:])
        if a:
            r = breaks.handle({"do": "breaks", **a}, emit)
            emit("say", r if isinstance(r, str) else str(r.get("say", "")))
    elif what == "cancel_timer" and FOCUS.s and FOCUS.s["id"] == arg:
        FOCUS.stop()
        emit("say", "Focus ended")
    elif what.startswith("pc_"):
        import pchelper
        pchelper.card_action(what, arg, emit)
    elif what == "ha_all_off":
        try:
            r = homeassistant.all_off(arg if isinstance(arg, list) else [])
            emit("card", r["card"])
            emit("say", r["say"])
        except homeassistant.HAError as e:
            emit("say", homeassistant.redact(str(e)))
    elif what == "ha_toggle":
        try:
            emit("card", homeassistant.toggle_entity(str(arg)))
        except homeassistant.HAError as e:
            emit("say", homeassistant.redact(str(e)))
    elif what == "sticky":
        stickies.action(arg, emit)
    elif str(what).startswith("widget_"):
        import widget_ai
        widget_ai.card_action(what, arg, emit)
        return
    elif what in ("timer_pause", "timer_resume"):  # the timer pill's Pause / Resume
        t = (TIMERS.pause if what == "timer_pause" else TIMERS.resume)(str(arg or ""))
        if t:
            emit("card", Timers.card_for(t))
            emit("say", "Timer paused" if t.get("paused") else "Timer running")
    elif what == "mem_forget":  # the Remembered card's Forget: the one fact it showed
        gone = memory.forget(str(arg or ""))
        emit("say", f"Forgot {len(gone)} thing{'s' if len(gone) != 1 else ''}" if gone else "I didn't know that anyway")
        emit("card", {"type": "cancelled", "id": ""})
    elif what == "rem_snooze":
        rid, _, secs = str(arg or "").partition("@")        # "id" or "id@seconds" ("In an hour" is r12@3600)
        try:
            secs_f = float(secs) if secs else None
        except ValueError:
            secs_f = None
        if rid.startswith("t"):                              # a timer or an old plain reminder that rang
            t = TIMERS.snooze(rid, secs_f or 300)
            if t:
                emit("card", {"type": "cancelled", "id": rid})
                emit("card", Timers.card_for(t))
                emit("say", f"Snoozed for {human(secs_f or 300)}")
            return
        rm = REMINDERS.snooze(secs_f, rid or None)
        if rm:
            emit("card", REMINDERS.card_for(rm))
            emit("say", f"Snoozed for {reminders.human(rm['trigger']['at'] - time.time())}")
    elif what == "cancel_timer":
        if arg and str(arg).startswith("r") and REMINDERS.cancel_id(str(arg)):
            emit("card", {"type": "cancelled", "id": arg})
            return
        with TIMERS.lock:
            TIMERS.items = [t for t in TIMERS.items if t["id"] != arg]
            TIMERS.save()
        emit("card", {"type": "cancelled", "id": arg})
    elif what.startswith("watch_"):
        import webwatch
        webwatch.card_action(what, arg, emit)
    elif what == "cancel_power":
        if cancel_power():
            emit("card", {"type": "cancelled", "id": ""})
            emit("say", "Cancelled")
    elif journal.card_action(what, arg, emit):
        pass
    elif what == "cancel_lens":  # the "Waiting for a photo from your phone" card
        try:
            from camera import phone_lens  # noqa: PLC0415
            phone_lens.get_lens().cancel()
        except Exception:  # noqa: BLE001
            pass
    elif what == "copy":
        journal.note_clipboard_change(desc="Copied a note to the clipboard")
        copy_text(str(arg))
        emit("say", "Copied")
    elif what == "read_aloud":  # a card's Read aloud button: say its text through the normal voice path
        emit("say", str(arg))
    elif what == "open":
        open_path(str(arg))
    elif what == "shot_copy":
        emit("say", "Copied" if screenshots.copy_image(str(arg)) else "No clipboard tool for pictures here")
    elif what == "shot_annotate":  # arg: {"path": ..., "ops": [...]} from the card's drawing tool
        try:
            o = json.loads(arg) if isinstance(arg, str) else dict(arg)
            dest = screenshots.annotate_file(str(o["path"]), o.get("ops") or [])
            screenshots.copy_image(dest)
            emit("card", {"type": "shot", "path": dest})
            emit("say", "Saved and copied")
        except (screenshots.ShotError, ValueError, KeyError, TypeError, OSError, ImportError) as e:
            emit("say", f"Couldn't annotate: {e}")
    elif what in ("clip_delete", "clip_premiere"):
        import clipthat
        clipthat.card_action(what, arg, emit)
    elif what.startswith("timeline_"):
        import timeline
        timeline.card_action(what, arg, emit)
    elif what in ("doc_add_note", "doc_invoice"):
        from camera.features import doc_scan  # the document scanner's card buttons
        doc_scan.handle_action(what, arg, emit)
    elif what == "media_poll":
        try:
            emit_media(emit, now_playing()["card"])
        except RuntimeError:
            if _MEDIA_LAST.pop("card", None) is not None:  # said once, not on every poll
                emit("card", {"type": "cancelled", "id": "media"})
    elif what == "media" and arg == "like":  # the heart on the now-playing card
        try:
            emit("say", media_cmd.run({"op": "like"})["say"])
        except RuntimeError as e:
            emit("say", str(e))
    elif what == "media" and sys.platform == "darwin":
        try:
            mediactl.control({"previous": "previous", "next": "next", "toggle": "toggle"}[arg])
            time.sleep(0.6)
            c = now_playing()["card"]
            c["quiet"] = True
            emit("card", c)
        except RuntimeError:
            pass
    elif what == "media" and WIN:
        import winsys
        p = _win_active(_win_players())
        if p:
            winsys.media_command(p["sid"], {"previous": "previous", "next": "next", "toggle": "toggle"}[arg])
            time.sleep(0.6)
            try:
                emit_media(emit, now_playing()["card"], force=True)
            except RuntimeError:
                pass
    elif what == "media":
        p = _active_player()
        if p:
            method = {"previous": "Previous", "next": "Next", "toggle": "PlayPause"}[arg]
            sh("dbus-send", "--session", "--type=method_call", f"--dest={p}", "/org/mpris/MediaPlayer2",
               f"org.mpris.MediaPlayer2.Player.{method}")
            time.sleep(0.6)
            try:
                emit_media(emit, now_playing()["card"], force=True)
            except RuntimeError:
                pass
