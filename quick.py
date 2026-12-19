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
import integrations
import memory
import win_models
import win_store
import win_store

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:  # config (and memory) in %APPDATA%\\nimbus, state in %LOCALAPPDATA%\\nimbus\\state
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
elif sys.platform == "darwin":  # macOS groundwork: see macsys.py and docs/MACOS.md
    CONFIG_DIR = os.path.join(HOME, "Library", "Application Support", "nimbus")
    STATE = os.path.join(CONFIG_DIR, "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")
UA = {"User-Agent": "Nimbus desktop assistant"}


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
        self.lock = threading.Lock()
        self.emit = lambda ev, data: None
        try:
            self.items = [t for t in win_store.read_json(self.path, []) if t["at"] > time.time() - 60]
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
                due = [t for t in self.items if t["at"] <= now]
                if due:
                    self.items = [t for t in self.items if t["at"] > now]
                    self.save()
            for t in due:
                self.ring(t)

    def ring(self, t: dict) -> None:
        title = "Timer done" if t["kind"] == "timer" else "Reminder"
        body = t["label"] or ("Your timer is up" if t["kind"] == "timer" else "")
        notify(title, body)
        sound("alarm-clock-elapsed")
        self.emit("card", {"type": "ring", "kind": t["kind"], "label": body, "id": t["id"]})
        self.emit("say", f"{title}: {body}" if body else title)


TIMERS = Timers()


def notify(title: str, body: str = "") -> None:
    if have("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Nimbus", "-u", "critical", title, body])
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
_PLACES = os.path.join(win_store.cache_dir(), "nimbus-places.json") if WIN else \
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
    if YES.match(text) and hint:
        t = hint
    if slot == "weather_place":
        p = place_of(t)  # raises ValueError when there is no such place
        t = p["name"]
    elif slot == "calendar_url":
        t = integrations.check_calendar_url(text)
    memory.set_slot(slot, t)
    return t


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
    card = {"type": "weather", "place": p["name"], "temp": round(c["temperature_2m"]), "cond": cond, "icon": icon,
            "age_min": round(age / 60) if age >= 900 else 0,
            "feels": round(c["apparent_temperature"]), "wind": round(c["wind_speed_10m"]),
            "low": round(d["temperature_2m_min"][0]), "high": round(d["temperature_2m_max"][0]), "hours": hours}
    if day == "tomorrow":
        tc, ti = WMO.get(d["weather_code"][1], ("", "cloud"))
        card.update(title="Tomorrow", temp=round(d["temperature_2m_max"][1]), cond=tc, icon=ti,
                    low=round(d["temperature_2m_min"][1]), high=round(d["temperature_2m_max"][1]))
        say = f"Tomorrow in {p['name']}: {tc.lower()}, {card['low']} to {card['high']} degrees."
    else:
        say = f"{p['name']}: {round(c['temperature_2m'])} degrees, {cond.lower()}, feels like {card['feels']}."
    return {"say": say, "card": card}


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


def convert(amount: float, a: str, b: str) -> dict:
    ka, kb = unit_key(a), unit_key(b)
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
    else:
        for dim in UNITS.values():
            if ka in dim and kb in dim:
                y = amount * dim[ka] / dim[kb]
                sa, sb = f"{fmt(amount)} {a}", f"{fmt(round(y, 2 if y >= 1 else 4))} {b}"
                break
        else:
            raise ValueError(f"I can't convert {a} to {b}")
    return {"say": f"{sa} is {sb}", "card": {"type": "convert", "from": sa, "to": sb}}


# ================================================================ screenshots

def screenshot(kind: str = "screen") -> dict:
    folder = os.path.join(HOME, "Pictures", "Screenshots")
    if WIN:  # Pictures may live in OneDrive
        try:
            import winsys
            folder = os.path.join(winsys.known_folder("pictures"), "Screenshots")
        except Exception:  # noqa: BLE001
            pass
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("Screenshot %Y-%m-%d %H-%M-%S.png"))
    n = 2
    while os.path.exists(path):  # two in the same second must not overwrite each other
        path = os.path.join(folder, time.strftime(f"Screenshot %Y-%m-%d %H-%M-%S ({n}).png"))
        n += 1
    img = None
    if WIN:
        import winsys
        if kind == "area":  # Windows' own snipping overlay: the picture goes to the clipboard (and Pictures\\Screenshots)
            os.startfile("ms-screenclip:")  # noqa: S606
            return {"say": "Drag over the area; it is copied to the clipboard"}
        img = winsys.capture(kind)
        img.save(path)
    elif have("grim"):
        geo = None
        if kind == "window" and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            w = json.loads(sh("hyprctl", "activewindow", "-j") or "{}")
            if w.get("at"):
                geo = f"{w['at'][0]},{w['at'][1]} {w['size'][0]}x{w['size'][1]}"
        elif kind == "area" and have("slurp"):
            geo = sh("slurp", timeout=60)
            if not geo:
                return {"say": "Cancelled"}
        if kind == "screen" and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
            mon = next((m["name"] for m in json.loads(sh("hyprctl", "monitors", "-j") or "[]") if m.get("focused")), None)
            subprocess.run(["grim", *(["-o", mon] if mon else []), path], timeout=10)
        else:
            subprocess.run(["grim", *(["-g", geo] if geo else []), path], timeout=10)
    elif have("spectacle"):
        subprocess.run(["spectacle", "-b", "-n", {"window": "-a", "area": "-r"}.get(kind, "-f"), "-o", path], timeout=60)
    elif have("gnome-screenshot"):
        subprocess.run(["gnome-screenshot", *({"window": ["-w"], "area": ["-a"]}.get(kind, [])), "-f", path], timeout=60)
    elif have("scrot"):
        subprocess.run(["scrot", *({"window": ["-u"], "area": ["-s"]}.get(kind, [])), path], timeout=60)
    if not os.path.exists(path):
        raise RuntimeError("no screenshot tool worked (install grim, spectacle, gnome-screenshot or scrot)")
    if WIN:
        winsys.clipboard_set_image(img)
    elif have("wl-copy"):
        with open(path, "rb") as f:
            subprocess.Popen(["wl-copy", "-t", "image/png"], stdin=f)
    elif have("xclip"):
        subprocess.Popen(["xclip", "-selection", "clipboard", "-t", "image/png", "-i", path])
    return {"say": "Screenshot saved and copied", "card": {"type": "shot", "path": path}}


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
        return win_sysinfo.gpu_users(n) if what == "gpu" else _win_top_users(what, n)  # gpu_users: any vendor, not just NVIDIA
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
        rows.append({"label": "GPU", "icon": "developer_board", "pct": g["util"],
                     "text": f"{g['util']}%  ·  {g['used'] * 1.048576 / 1000:.1f} / {g['total'] * 1.048576 / 1000:.0f} GB"})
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
    want = re.sub(r"\b(my|the)\b", "", name.lower()).strip()
    devs = bt_devices()
    alias = {"headphones": ("headphone", "buds", "airpods", "wh-", "wf-", "headset", "earbuds", "jbl", "sony", "bose"),
             "earbuds": ("buds", "airpods", "wf-", "earbuds"), "speaker": ("speaker", "jbl", "soundlink", "boom"),
             "mouse": ("mouse", "mx"), "keyboard": ("keyboard", "keys"),
             "soundbars": ("soundbar", "ht-", "sonos", "bar"), "controllers": ("controller", "dualsense", "xbox", "gamepad", "pad"),
             "phones": ("iphone", "phone", "galaxy", "pixel")}
    keys = alias.get(want.rstrip("s") + "s", alias.get(want, ())) + (want,)
    hit = next(((mac, n) for mac, n in devs if any(k in n.lower() for k in keys)), None)
    if not hit:
        known = ", ".join(n for _, n in devs[:6]) or "none"
        raise RuntimeError(f"no paired Bluetooth device like '{name}' (paired: {known})")
    if WIN:  # Windows has no command that connects a paired device: open its Bluetooth page, the click is one tap
        os.startfile("ms-settings:bluetooth")  # noqa: S606
        return f"Opened Bluetooth settings: press {'Connect' if on else 'Disconnect'} on {hit[1]}"
    sh("bluetoothctl", "power", "on")
    out = sh("bluetoothctl", "connect" if on else "disconnect", hit[0], timeout=12)
    ok = ("successful" in out.lower()) or (not on and "Successful" in out) or "Connected: yes" in out
    if not ok and on:
        raise RuntimeError(f"{hit[1]} did not connect: {out.splitlines()[-1] if out else 'no answer'}")
    return f"{'Connected' if on else 'Disconnected'} {hit[1]}"


def audio_output(name: str) -> str:
    if WIN:
        import winsys
        sinks = winsys.audio_outputs()
    else:
        st = sh("wpctl", "status")
        sinks = re.findall(r"^\s*│?\s*\*?\s*(\d+)\.\s+(.+?)\s*\[vol", st.split("Sinks:")[1].split("Sources:")[0], re.M) \
            if "Sinks:" in st else []
    want = name.lower()
    headsets = ("headphone", "headset", "buds", "airpods", "arctis", "steelseries", "hyperx", "razer", "corsair",
                "astro", "jabra", "sennheiser", "bose", "beats", "wh-", "wf-", "nova", "cloud", "logitech g", "pro x", "usb")
    alias = {"headphones": headsets, "headphone": headsets, "headset": headsets, "earbuds": headsets,
             "speakers": ("speaker", "analog", "line", "soundbar", "ht-", "sonos", "edifier", "creative"),
             "soundbar": ("soundbar", "ht-", "sonos", "bar"), "tv": ("hdmi", "tv"),
             "hdmi": ("hdmi", "displayport"), "monitor": ("hdmi", "displayport")}
    keys = alias.get(want, ()) + (want,)
    hit = next(((i, n) for i, n in sinks if any(k in n.lower() for k in keys)), None)
    if not hit:
        raise RuntimeError(f"no audio output like '{name}' (have: {', '.join(n for _, n in sinks)})")
    if WIN:
        winsys.set_default_output(hit[0])
    else:
        sh("wpctl", "set-default", hit[0])
    return f"Audio → {hit[1]}"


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
        return winsys.open_settings(page)
    if have("caelestia"):  # Caelestia's own settings app (Nexus); its pages are one click away in its sidebar
        sh("caelestia", "shell", "nexus", "open")
        return "Opened settings" + ("" if page == "settings" else f": {page} is in the sidebar")
    for cmd in SETTINGS_PAGES.get(page, SETTINGS_PAGES["settings"]) + TERMINAL_PAGES.get(page, []):
        if have(cmd[0]):
            subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Opened {page} settings"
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
    try:  # the player on screen (Spotify / mpv / VLC in front) beats whichever one happens to be playing
        seen = VISIBLE_PLAYER() if VISIBLE_PLAYER else None
    except Exception:  # noqa: BLE001
        seen = None
    if seen in ps:
        return seen
    playing = [p for p in ps if '"Playing"' in _prop(p, "PlaybackStatus")]
    return (playing or [p for p in ps if '"Paused"' in _prop(p, "PlaybackStatus")] or ps or [None])[0]


def now_playing() -> dict:
    if WIN:
        return _win_now_playing()
    p = _active_player()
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
    os.makedirs(os.path.dirname(NOTES), exist_ok=True)
    text = " ".join(text.split())  # one line per note, so a pasted newline cannot split it
    try:
        with open(NOTES, "rb") as f:  # a file edited in Notepad may not end with a newline
            f.seek(-1, os.SEEK_END)
            lead = "" if f.read(1) in (b"\n", b"") else "\n"
    except OSError:
        lead = ""
    with open(NOTES, "a", encoding="utf-8", newline="\n") as f:
        f.write(f"{lead}- {time.strftime('%Y-%m-%d %H:%M')}  {text}\n")
    return {"say": "Noted", "card": {"type": "notes", "items": read_notes(5), "added": text}}


def read_notes(n: int = 5) -> list[str]:
    try:
        lines = [l[2:].strip() for l in win_store.read_text(NOTES).splitlines() if l.startswith("- ")]
    except OSError:
        return []
    return [re.sub(r"^\d{4}-\d\d-\d\d \d\d:\d\d\s+", "", l) for l in lines[-n:]][::-1]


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


def find_file(name: str) -> dict:
    name = name.strip().strip('"')
    hits: list[str] = []
    if WIN:
        import winsys
        hits = winsys.search_files(name)
    elif have("fd"):
        hits = sh("fd", "-i", "--max-results", "8", "-t", "f", name, HOME, timeout=8).splitlines()
    if not hits and have("locate"):
        hits = [h for h in sh("locate", "-i", "-l", "8", name, timeout=8).splitlines() if h.startswith(HOME)]
    if not hits:
        raise RuntimeError(f"no file called {name}")
    hits.sort(key=lambda p: (os.path.basename(p).lower() != name.lower(), os.sep + "." in p or "/." in p, len(p)))
    open_path(hits[0])
    return {"say": f"Opened {os.path.basename(hits[0])}",
            "card": {"type": "info", "icon": "description", "title": os.path.basename(hits[0]),
                     "text": hits[0].replace(HOME, "~")}}


def _download_dir() -> str:
    if WIN:
        import winsys
        return winsys.known_folder("downloads")
    return os.path.join(HOME, "Downloads")


def _newest_download() -> str:
    d = _download_dir()
    files = [os.path.join(d, x) for x in os.listdir(d) if not x.startswith(".") and not x.endswith((".part", ".crdownload"))]
    if not files:
        raise RuntimeError("Downloads is empty")
    return max(files, key=os.path.getmtime)


def _search_files(name: str) -> list[str]:
    name = name.strip().strip('"')
    if WIN:
        import winsys
        hits = winsys.search_files(name)
    elif have("fd"):
        hits = sh("fd", "-i", "--max-results", "8", "-t", "f", name, HOME, timeout=8).splitlines()
    else:
        hits = [h for h in sh("locate", "-i", "-l", "8", name, timeout=8).splitlines() if h.startswith(HOME)] if have("locate") else []
    hits.sort(key=lambda p: (os.path.basename(p).lower() != name.lower(), len(p)))
    return hits


def reveal_file(name: str = "") -> dict:
    """Show a file (the newest download when no name) selected in its folder."""
    import win_files
    if name:
        hits = _search_files(name)
        if not hits:
            raise RuntimeError(f"no file called {name}")
        f = hits[0]
    else:
        f = _newest_download()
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
    f = _newest_download()
    win_files.trash(f)
    return {"say": f"Moved {os.path.basename(f)} to the trash", "card": {"type": "info", "icon": "delete",
            "title": os.path.basename(f), "text": "In the trash: you can restore it"}}


def _win_window_cmd(what: str, target: str, ws: str) -> str:
    import desktop
    import win_windows
    import winsys
    if target:
        w = win_windows.find_window(target, skip_pids=desktop.own_pids())
        if not w:
            raise RuntimeError(f"no window like {target}")
        hwnd = int(w["address"])
    else:
        hwnd = winsys.top_window()  # not Nimbus' own bar, which has the focus while a command is typed
        if not hwnd:
            raise RuntimeError("no window to do that to")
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
    if what == "move":
        move = getattr(desktop, "move_window_to_workspace", None)
        if not move:
            raise RuntimeError("moving windows to another desktop is not available in this build")
        r = move(str(hwnd), int(ws))
        if r != "ok":
            raise RuntimeError(str(r).removeprefix("FAILED: "))
        return f"Moved to workspace {ws}"
    raise ValueError(what)


def window_cmd(what: str, target: str = "", ws: str = "") -> str:
    """Minimize / maximize / fullscreen / move to workspace / close / force quit, for the active or a named window."""
    if WIN:
        return _win_window_cmd(what, target, ws)
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        if what in ("close", "kill") and target:
            sh("pkill", "-f" if what == "close" else "-9f", target)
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
    if what == "minimize":
        d(f'hl.dsp.window.move({{workspace="special:minimized", follow=false{", " + win if win else ""}}})')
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
        return "Closed"
    if what == "kill":
        if sel:
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        else:
            d("hl.dsp.window.kill()")
        return "Force quit"
    raise ValueError(what)


# ================================================================ the words

ASKS = r"(?:what(?:'s|s| is)|tell me|show me|how(?:'s| is)|check|give me)?\s*(?:the\s+|my\s+)?"
RULES: list[tuple[str, callable]] = []


def rule(pattern: str):
    def deco(fn):
        RULES.append((re.compile(pattern, re.I), fn))
        return fn
    return deco


@rule(r"^(?:what(?:'s| is) the |tell me the |what )?time(?: is it)?(?: now)?$|^what time is it$|^(?:abhi\s+)?(?:kitne\s+baje\s+(?:hain?|hue)|time\s+kya\s+(?:hai|hua)|samay\s+kya\s+hai)(?:\s+abhi)?$")
def _time(m):
    return {"do": "say_time"}


@rule(r"^(?:what(?:'s| is) )?(?:the |today'?s )?(?:date|day)(?: today)?$|^what day is (?:it|today)$")
def _date(m):
    return {"do": "say_date"}


@rule(r"^(?:set|start|put)?\s*(?:a|an)?\s*" + DUR + r"\s*timer(?:\s+(?:for|called|named)\s+(.+))?$")
def _timer1(m):
    return {"do": "timer", "secs": seconds_of(m.group(1)), "label": (m.group(2) or "").strip()}


@rule(r"^(?:(?:set|start|put)\s+(?:a|an)?\s*)?timer\s+(?:for|of|to)\s+" + DUR + r"(?:\s+(?:for|called|named|to)\s+(.+))?$")
def _timer2(m):
    return {"do": "timer", "secs": seconds_of(m.group(1)), "label": (m.group(2) or "").strip()}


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
    return {"do": "convert", "amount": m.group(1), "a": m.group(2).replace("°", "").strip(), "b": m.group(3).replace("°", "").strip()}


@rule(r"^how many\s+([a-z ]+?)\s+(?:are\s+)?in\s+(?:a|an|one|([\d.]+))\s+([a-z ]+?)\??$")
def _convert2(m):
    return {"do": "convert", "amount": m.group(2) or "1", "a": m.group(3), "b": m.group(1)}


@rule(r"^(?:take|grab|capture|make)\s+(?:a\s+)?(?:screen ?shot|screen capture|snapshot)(?:\s+of\s+(?:the\s+|this\s+|an\s+|a\s+)?(window|area|region|part|selection|screen|whole screen))?$"
      r"|^screen ?shot(?:\s+(?:the|this)\s+(window|area|region|screen))?$")
def _shot(m):
    k = next((x for x in m.groups() if x), "screen").lower()
    return {"do": "screenshot", "kind": {"region": "area", "part": "area", "selection": "area", "whole screen": "screen"}.get(k, k)}


@rule(r"^(?:set\s+)?(?:the\s+)?(?:screen\s+)?brightness\s+(?:to\s+)?(\d+)\s*%?$|^(?:turn|make|set)\s+(?:the\s+)?(?:screen\s+)?brightness\s+(up|down|max|min)$"
      r"|^(brighter|dimmer|dim the screen|brighten the screen)$|^brightness\s+(up|down|max|min)$")
def _bright(m):
    g = next(x for x in m.groups() if x).lower()
    return {"do": "brightness", "arg": {"brighter": "up", "brighten the screen": "up", "dimmer": "down", "dim the screen": "down"}.get(g, g)}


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
    return {"do": "bluetooth", "name": m.group(2), "on": m.group(1).lower() == "connect"}


@rule(r"^(?:switch|change|set|move|send)\s+(?:the\s+)?(?:audio|sound|output)\s+(?:output\s+)?to\s+(?:my\s+|the\s+)?(.+)$"
      r"|^(?:play|use)\s+(?:sound|audio)\s+(?:on|through|from)\s+(?:my\s+|the\s+)?(.+)$")
def _audio(m):
    return {"do": "audio_out", "name": next(x for x in m.groups() if x)}


@rule(r"^(mute|unmute)\s+(?:my\s+|the\s+)?(?:mic|microphone)$|^(?:turn|switch)\s+(on|off)\s+(?:my\s+|the\s+)?(?:mic|microphone)$")
def _mic(m):
    g = next(x for x in m.groups() if x).lower()
    return {"do": "mic", "state": {"mute": "on", "unmute": "off", "off": "on", "on": "off"}[g]}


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


@rule(r"^(?:open\s+(?:the\s+)?)?(wi-?fi|network|bluetooth|sound|audio|display|screen|power|battery)\s+settings$|^open settings$")
def _settings(m):
    g = (m.group(1) or "settings").lower()
    return {"do": "settings", "page": {"wi-fi": "wifi", "audio": "sound", "screen": "display", "battery": "power"}.get(g, g)}


@rule(r"^(?:what(?:'s|s| is)|who(?:'s|s| is))\s+(?:eating|using|hogging|hammering|maxing(?: out)?|killing|taking)\s+(?:up\s+)?(?:all\s+)?(?:of\s+)?(?:my|the)\s+(gpu|cpu|ram|memory)\??$"
      r"|^(?:what(?:'s| is)\s+)?(?:using|eating)\s+(?:my|the)\s+(gpu|cpu|ram|memory)\??$|^top\s+(gpu|cpu|ram|memory)\s+(?:users|processes|apps)$")
def _top(m):
    return {"do": "system", "focus": next(x for x in m.groups() if x).lower(), "top": True}


@rule(r"^" + ASKS + r"(battery|cpu|ram|memory|disk|storage|disk space|system|computer|pc|gpu)(?:\s+(?:usage|status|level|left|space|stats|info|information|specs|details))?(?:\s+(?:is\s+)?(?:left|free|used))?\??$"
      r"|^how much (battery|ram|memory|disk space|storage|space) (?:is |do i have )?(?:left|free|used)?\??$|^how(?:'s| is) my (computer|pc|system) doing\??$|^(?:show(?: me)? )?(?:my )?(system|pc|computer) (?:info|information|stats|specs|details)\??$")
def _sys(m):
    f = next(x for x in m.groups() if x).lower().replace("disk space", "disk")
    return {"do": "system", "focus": "system" if f in ("pc", "computer") else f}


@rule(r"^" + ASKS + r"(?:ip|ip address)\??$")
def _ip(m):
    return {"do": "ip"}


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


@rule(r"^(?:restart|replay)\s+(?:the\s+|this\s+)?(?:song|track|video)|^(?:play (?:it|this) )?from the (?:start|beginning)$|^start (?:the |this )?(?:song|track) (?:over|again)$")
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


@rule(r"^what (?:do you know|have you learned|have you learnt|do you remember) about me\??$|^what have you (?:learned|learnt|remembered)\??$|^(?:show )?(?:your|my) memory$")
def _memory(m):
    return {"do": "memory"}


@rule(r"^(?:i live in|i(?:'m| am) (?:now )?(?:in|based in|from)|my (?:city|location|home city) is|set my (?:city|location) to)\s+([a-z .'-]+)$")
def _home(m):
    return {"do": "set_place", "text": m.group(1).strip()}



DAYWORD = r"(today|tonight|tomorrow|this week|(?:on )?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))"


@rule(r"^(?:what(?:'s| is)(?: on)? my (?:calendar|schedule|agenda)|what do i have(?: on| planned)?|what(?:'s| is) planned|"
      r"do i have (?:any |anything )?(?:meetings?|events?|plans|anything)(?: planned)?|(?:show )?my (?:calendar|schedule|agenda)|"
      r"what(?:'s| is) (?:on )?(?:the |my )?(?:calendar|schedule|agenda)(?: for)?)\s*(?:for\s+)?" + DAYWORD + r"?\??$")
def _agenda(m):
    day = (m.group(1) or "today").replace("on ", "").replace("tonight", "today")
    return {"do": "agenda", "day": day}


@rule(r"^(?:what(?:'s| is)|when(?:'s| is)) (?:my |the )?next (?:meeting|event|appointment|call|thing)(?: on my calendar)?\??$"
      r"|^what(?:'s| is) next on my (?:calendar|schedule)\??$")
def _next_event(m):
    return {"do": "next_event"}


@rule(r"^(?:add|put|schedule|create)\s+(?:an? (?:event|meeting|reminder) (?:called |for )?)?(.+?)\s+"
      r"(?:to|on|in) (?:my |the )?calendar(?:\s+(?:for\s+)?" + DAYWORD + r")?(?:\s+at\s+([\d:.]+\s*(?:am|pm)?|noon))?$"
      r"|^(?:schedule|add an event|create an event)\s+(.+?)\s+" + DAYWORD + r"(?:\s+at\s+([\d:.]+\s*(?:am|pm)?|noon))?$")
def _add_event(m):
    g = m.groups()
    title, day, at = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5])
    return {"do": "add_event", "title": title.strip(), "day": (day or "").replace("on ", ""), "at": at or ""}


@rule(r"^(?:do i have |are there |any )?(?:any )?(?:new |unread )?(?:e-?mails?|mails?|messages in my inbox)(?: from ([a-z0-9 .@'-]+?))?\??$"
      r"|^check (?:my )?(?:e-?mails?|mail|inbox)(?: for (?:mail |emails? )?from ([a-z0-9 .@'-]+))?$"
      r"|^(?:did i get|have i got) (?:any )?(?:new )?(?:e-?mails?|mail)(?: from ([a-z0-9 .@'-]+?))?\??$")
def _mail(m):
    return {"do": "mail", "from": next((x for x in m.groups() if x), "").strip()}


@rule(r"^(?:e-?mail|write an? e-?mail to|send an? e-?mail to|compose an? e-?mail to|mail)\s+([a-z0-9 .@'-]+?)"
      r"(?:\s+(?:about|regarding|re)\s+(.+?))?(?:\s+(?:saying|that says|and say|telling (?:him|her|them))\s+(.+))?$")
def _compose(m):
    if not (m.group(2) or m.group(3)):
        return None
    return {"do": "compose", "to": m.group(1).strip(), "subject": (m.group(2) or "").strip(), "body": (m.group(3) or "").strip()}

@rule(r"^(?:take a note|make a note|note|write down|jot down)\s*(?:that\s+|:\s*)?(.+)$")
def _note(m):
    if re.match(r"^(?:this|it|that)$", m.group(1).strip(), re.I):
        return None
    return {"do": "note", "text": m.group(1).strip()}


@rule(r"^(?:read|show|what are|open)\s+(?:me\s+)?my\s+notes$|^my notes$")
def _notes(m):
    return {"do": "read_notes"}


@rule(r"^(?:what(?:'s| is)\s+(?:in\s+)?)?(?:my\s+|the\s+)?clipboard(?:\s+say)?\??$|^what did i (?:just\s+)?copy\??$")
def _clip(m):
    return {"do": "clipboard"}


@rule(r"^open\s+(?:my\s+|the\s+)?(?:last|latest|newest|most recent)\s+(?:download|downloaded file|file i downloaded)$")
def _lastdl(m):
    return {"do": "last_download"}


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


@rule(r"^(?:move|shift|send|put)\s+(?:this|that|it|here|the window|this window|that window|this app|(.+?))\s+to\s+(?:workspace|desktop)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)$")
def _movews(m):
    ws = m.group(2)
    ws = str(NUM_WORDS.get(ws.lower(), ws))
    tgt = (m.group(1) or "").strip()
    return {"do": "window", "what": "move", "target": tgt, "ws": ws}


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


@rule(r"^(?:force (?:quit|close)|kill)\s+(?:the\s+)?(.+?)(?:\s+app)?$")
def _kill(m):
    return {"do": "window", "what": "kill", "target": m.group(1)}


@rule(r"^(?:quit|close[ds]?|exit)\s+(?!this\b|that\b|the window\b|tab\b|the tab\b|it\b|window\b)(?:the\s+)?(.+?)(?:\s+app)?$")
def _closeapp(m):
    return {"do": "window", "what": "close", "target": m.group(1)}


@rule(r"^(.{4,120})$")
def _rewrite(m):  # "make this shorter", "proofread this", "undo the rewrite": the selection, rewritten in place
    import rewrite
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


@rule(r"^(?:cancel|discard|never mind) (?:the |that )?(?:expense|receipt)$")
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
    t = re.sub(r"\s+", " ", text.strip().rstrip(".!").strip())
    t = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t, flags=re.I)
    t = re.sub(r"\s+please$", "", t, flags=re.I)
    import webwatch  # page / price / restock watchers ("watch this price, tell me under 5000")
    ww = webwatch.parse(t)
    if ww:
        return LABELS["webwatch"], ww
    for rx, fn in RULES:
        m = rx.match(t)
        if m:
            args = fn(m)
            if args:
                return LABELS.get(args["do"], args["do"]), args
    return None


LABELS = {"say_time": "Time", "say_date": "Date", "timer": "Timer", "remind_in": "Reminder", "remind_at": "Reminder",
          "cancel_timer": "Cancel timer", "list_timers": "Timers", "weather": "Weather", "calc": "Calculating",
          "convert": "Converting", "screenshot": "Screenshot", "brightness": "Brightness", "radio": "Switching",
          "bluetooth": "Bluetooth", "audio_out": "Audio output", "app_volume": "App volume", "mic": "Microphone", "dnd": "Do not disturb",
          "night": "Night light", "lock": "Locking", "power": "Power", "settings": "Settings", "system": "System",
          "ip": "IP address", "now_playing": "Now playing", "media_extra": "Media", "note": "Note",
          "read_notes": "Notes", "clipboard": "Clipboard", "last_download": "Last download", "find_file": "Find file", "reveal": "Show file", "recent": "Recent files",
          "trash_download": "Trash",
          "window": "Window", "remember": "Remember", "forget": "Forget", "memory": "Memory",
          "set_place": "Home city", "agenda": "Calendar", "next_event": "Next event", "add_event": "New event",
          "mail": "Mail", "compose": "New email", "rewrite": "Rewriting",
          "skill_install": "Skill pack", "skill_confirm": "Skill pack", "breaks": "Breaks", "finance": "Money",
          "subs_list": "Subscriptions", "subs_remind": "Renewal reminders",
          "budget_set": "Budget", "budget_status": "Budgets", "budget_remove": "Budget", "category_rule": "Category",
          "subs_dismiss": "Subscriptions", "voice_click": "Voice click", "webwatch": "Web watch",
          "yt_meta": "YouTube", "yt_pick": "Title log"}


# ================================================================ doing it

def run(a: dict, emit) -> str:
    do = a["do"]
    r: dict | str
    if do == "say_time":
        now = dt.datetime.now()
        r = {"say": now.strftime(tf("It's %-I:%M %p")), "card": {"type": "info", "icon": "schedule",
                                                            "title": now.strftime(tf("%-I:%M %p")),
                                                            "text": now.strftime(tf("%A, %-d %B"))}}
    elif do == "say_date":
        now = dt.datetime.now()
        r = {"say": now.strftime(tf("%A, %-d %B %Y")), "card": {"type": "info", "icon": "calendar_today",
                                                           "title": now.strftime("%A"), "text": now.strftime(tf("%-d %B %Y"))}}
    elif do == "timer":
        secs = a.get("secs")
        if not secs:
            raise ValueError("how long?")
        t = TIMERS.add("timer", time.time() + secs, a.get("label") or "")
        r = {"say": f"Timer set for {human(secs)}", "card": {"type": "timer", "id": t["id"], "label": t["label"] or "Timer",
                                                             "ends": t["at"], "total": secs}}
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
        if not items:
            r = "No timers running"
        else:
            r = {"say": "; ".join(f"{t['label'] or t['kind']}: {human(t['at'] - time.time())} left" for t in items),
                 "card": {"type": "timer", "id": items[0]["id"], "label": items[0]["label"] or "Timer",
                          "ends": items[0]["at"], "total": items[0]["at"] - items[0]["start"]}}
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
    elif do == "brightness":
        r = set_brightness(a["arg"])
    elif do == "radio":
        r = radio(a["what"], a["on"])
    elif do == "bluetooth":
        r = bt_connect(a["name"], a["on"])
    elif do == "audio_out":
        r = audio_output(a["name"])
    elif do == "app_volume":
        import win_audio
        r = win_audio.app_volume(a["app"], a.get("set"), a.get("change"), a.get("mute"))
    elif do == "mic":
        r = mic_mute(a["state"])
    elif do == "breaks":
        import breaks
        r = breaks.handle(a, emit)
    elif do == "dnd":
        r = dnd(a["on"])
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
        r = open_settings(a["page"])
    elif do == "system":
        r = system_card(a.get("focus", ""), a.get("top", False))
    elif do == "ip":
        r = ip_card()
    elif do == "now_playing":
        r = now_playing()
    elif do == "media_extra":
        r = media_extra(a["what"], a.get("arg", 0))
    elif do == "note":
        r = add_note(a["text"])
    elif do == "read_notes":
        items = read_notes(8)
        r = {"say": "; ".join(items[:3]) if items else "No notes yet",
             "card": {"type": "notes", "items": items}}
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
    elif do == "reveal":
        r = reveal_file(a.get("name", ""))
    elif do == "recent":
        r = recent_card(bool(a.get("first")))
    elif do == "trash_download":
        r = trash_last_download()
    elif do == "remember":
        saved = memory.remember(a["text"])
        r = {"say": "I can't remember passwords, card numbers or codes. Put them in the wallet instead.", "card": {
            "type": "info", "icon": "lock", "title": "Not saved", "text": "It looks like a secret."}} if not saved else {
            "say": "Got it, I'll remember that", "card": {"type": "info", "icon": "neurology", "title": "Learned",
                                                           "text": saved}}
    elif do == "forget":
        gone = memory.forget(a["text"])
        r = {"say": f"Forgot {len(gone)} thing{'s' if len(gone) != 1 else ''}" if gone else "I didn't know that anyway",
             "card": {"type": "notes", "title": "Forgotten", "items": gone}} if gone else "I didn't know that anyway"
    elif do == "memory":
        items = memory.summary()
        r = {"say": f"I know {len(items)} things about you" if items else "Nothing yet. Say \"remember that ...\"",
             "card": {"type": "notes", "title": "What I know", "items": items[-8:][::-1]}}
    elif do == "set_place":
        place = answer_slot("weather_place", a["text"])
        r = {"say": f"Home city set to {place}", "card": {"type": "info", "icon": "home_pin", "title": place,
                                                         "text": "Used for weather from now on"}}
    elif do in ("agenda", "next_event", "mail"):
        try:
            r = (integrations.agenda(a["day"]) if do == "agenda" else integrations.next_event() if do == "next_event"
                 else integrations.unread(a.get("from", "")))
        except integrations.NotSetUp as e:
            if e.args[0] == "calendar":
                raise NeedInfo("Paste your calendar's secret iCal address. " + integrations.SETUP["calendar"][1],
                               "calendar_url", a)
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
    elif do == "window":
        r = window_cmd(a["what"], a.get("target", ""), a.get("ws", ""))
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


def card_action(what: str, arg, emit) -> None:
    """Buttons on the cards."""
    if what.startswith("sketch_"):  # the camera's sketch-to-page card: Save as..., Open preview
        try:
            from camera.features import sketch_to_ui
        except Exception:  # noqa: BLE001  (the camera layer is optional)
            return
        sketch_to_ui.handle_card_action(what, arg, emit)
        return
    if what == "cancel_timer":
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
    elif what == "cancel_lens":  # the "Waiting for a photo from your phone" card
        try:
            from camera import phone_lens  # noqa: PLC0415
            phone_lens.get_lens().cancel()
        except Exception:  # noqa: BLE001
            pass
    elif what == "copy":
        text = str(arg)
        if WIN:
            import winsys
            winsys.clipboard_set(text)
        elif have("wl-copy"):
            subprocess.run(["wl-copy", text], timeout=3)
        elif have("xclip"):
            subprocess.run(["xclip", "-selection", "clipboard"], input=text, text=True, encoding="utf-8", timeout=3)
        emit("say", "Copied")
    elif what == "read_aloud":  # a card's Read aloud button: say its text through the normal voice path
        emit("say", str(arg))
    elif what == "open":
        open_path(str(arg))
    elif what in ("doc_add_note", "doc_invoice"):
        from camera.features import doc_scan  # the document scanner's card buttons
        doc_scan.handle_action(what, arg, emit)
    elif what == "media_poll":
        try:
            c = now_playing()["card"]
            c["quiet"] = True
            emit("card", c)
        except RuntimeError:
            emit("card", {"type": "cancelled", "id": "media"})
    elif what == "media" and WIN:
        import winsys
        p = _win_active(_win_players())
        if p:
            winsys.media_command(p["sid"], {"previous": "previous", "next": "next", "toggle": "toggle"}[arg])
            time.sleep(0.6)
            try:
                c = now_playing()["card"]
                c["quiet"] = True
                emit("card", c)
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
                c = now_playing()["card"]
                c["quiet"] = True
                emit("card", c)
            except RuntimeError:
                pass
