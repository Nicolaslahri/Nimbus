"""Home Assistant for Nimbus: "turn off the bedroom light", "set the AC to 24", "is the front door locked".

Setup is one time and in plain words: the address of Home Assistant and a long-lived access token (Home Assistant:
your profile > Security > Long-lived access tokens). Both live in homeassistant.json inside the Nimbus config folder
(~/.config/nimbus, %APPDATA%\\nimbus on Windows), readable only by the user. The token is never put in config.json,
memory.json, logs or cards.

Everything here is plain HTTP to Home Assistant's REST API, so it behaves the same on Linux, Windows and macOS. The
entity list is cached in memory and on disk so the instant-command rules can decide in microseconds whether a phrase is
about the home, without touching the network.

Anything that could let somebody in (unlocking, opening a garage door or gate) is never done without the user saying
yes first: run() raises Confirm and the caller asks.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request

import safehttp  # noqa: E402,F401  (installs the rule that a redirect never carries a token to another site)

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
elif sys.platform == "darwin":
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE_DIR = os.path.join(HOME, "Library", "Application Support", "nimbus", "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE_DIR = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

UA = "Nimbus desktop assistant"
CACHE_TTL = 600          # seconds before the entity list is fetched again
TIMEOUT = 8
def _urlopen(*a, **k):  # tests replace this; urllib.request loads on first use (lazyboot keeps start-up light)
    return urllib.request.urlopen(*a, **k)
_lock = threading.Lock()
_cache: dict = {"at": 0.0, "entities": None}
_pick: dict = {"text": ""}

SETUP_HELP = ("In Home Assistant open your profile, Security, Long-lived access tokens, and create one for Nimbus.")


class HAError(Exception):
    """Something Home Assistant said or did; the message is fit to show the user."""


class NotConfigured(HAError):
    pass


class Confirm(Exception):
    """The command needs a yes from the user first (it opens something to the outside)."""

    def __init__(self, question: str) -> None:
        super().__init__(question)
        self.question = question


class Ambiguous(Exception):
    """Several devices fit equally well; the user picks by name."""

    def __init__(self, question: str, names: list[str]) -> None:
        super().__init__(question)
        self.question, self.names = question, names


# ================================================================ config (url + token, private file)

def _cfg_path() -> str:
    return os.path.join(CONFIG_DIR, "homeassistant.json")


def _cache_path() -> str:
    return os.path.join(STATE_DIR, "homeassistant-entities.json")


def normalize_url(text: str) -> str:
    """"homeassistant.local" / "192.168.0.5:8123" / "http://x:8123/" -> "http://host:8123" (raises ValueError)."""
    u = text.strip().strip("<>\"' ").rstrip("/")
    if not u:
        raise ValueError("I need the address of Home Assistant, like http://homeassistant.local:8123")
    if "://" not in u:
        u = "http://" + u
    m = re.match(r"^(https?)://([^/\s:@]+)(?::(\d{1,5}))?(/[^\s]*)?$", u, re.I)
    if not m:
        raise ValueError("that does not look like an address. Try http://homeassistant.local:8123")
    scheme, host, port, path = m.group(1).lower(), m.group(2), m.group(3), (m.group(4) or "")
    if not port and scheme == "http":
        port = "8123"
    path = re.sub(r"/api/?$", "", path).rstrip("/")  # people paste the API address
    return f"{scheme}://{host}" + (f":{port}" if port else "") + path


def check_token(text: str) -> str:
    t = text.strip().strip("\"' ")
    if t.lower().startswith("bearer "):
        t = t[7:].strip()
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]{20,}", t):
        raise ValueError("that does not look like a long-lived access token (a long string of letters and numbers)")
    return t


def _write_private(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # born private, no window of readability
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)   # %APPDATA% is per-user on Windows, so that is the equivalent of chmod 600


def load_config() -> dict:
    try:
        with open(_cfg_path(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def save_config(url: str | None = None, token: str | None = None) -> None:
    d = load_config()
    if url is not None:
        d["url"] = normalize_url(url)
    if token is not None:
        d["token"] = check_token(token)
    _write_private(_cfg_path(), json.dumps(d, indent=2))
    _cache.update(at=0.0, entities=None)
    _ready.update(at=0.0, v=False)


def configured() -> bool:
    d = load_config()
    return bool(d.get("url") and d.get("token"))


def has_url() -> bool:
    return bool(load_config().get("url"))


def disconnect() -> bool:
    gone = False
    for p in (_cfg_path(), _cache_path()):
        try:
            os.remove(p)
            gone = True
        except OSError:
            pass
    _cache.update(at=0.0, entities=None)
    _ready.update(at=0.0, v=False)
    return gone


def redact(text: str) -> str:
    """Never let the token leave in an error message."""
    tok = load_config().get("token")
    return text.replace(tok, "***") if tok else text


# ================================================================ HTTP

def _request(method: str, path: str, body=None, timeout: float = TIMEOUT):
    cfg = load_config()
    if not (cfg.get("url") and cfg.get("token")):
        raise NotConfigured("Home Assistant is not connected yet")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(cfg["url"] + path, data=data, method=method, headers={
        "Authorization": "Bearer " + cfg["token"], "Content-Type": "application/json", "User-Agent": UA})
    try:
        with _urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise HAError("Home Assistant rejected the access token. Make a new one and say \"connect Home Assistant\"") from None
        if e.code == 404:
            raise HAError("Home Assistant does not know that (404)") from None
        raise HAError(f"Home Assistant answered with an error ({e.code})") from None
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        raise HAError(redact(f"I can't reach Home Assistant at {cfg['url']}")) from None
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def test_connection() -> str:
    """Returns Home Assistant's own name for the user's home; raises HAError."""
    r = _request("GET", "/api/config")
    return str((r or {}).get("location_name") or "Home Assistant") if isinstance(r, dict) else "Home Assistant"


# ================================================================ discovery

CONTROLLABLE = {"light", "switch", "fan", "cover", "climate", "lock", "media_player", "scene", "script", "input_boolean",
                "automation", "vacuum", "humidifier", "water_heater", "siren"}
READABLE = CONTROLLABLE | {"sensor", "binary_sensor", "weather", "person", "device_tracker", "alarm_control_panel",
                           "input_number", "input_select", "sun", "camera", "button"}
KEEP_ATTRS = ("unit_of_measurement", "device_class", "brightness", "temperature", "current_temperature", "hvac_action",
              "hvac_modes", "min_temp", "max_temp", "current_position", "percentage", "volume_level", "humidity",
              "current_humidity", "preset_mode", "media_title", "target_temp_step", "supported_features")
AREA_TEMPLATE = ("{% set ns = namespace(r={}) %}{% for s in states %}{% set a = area_name(s.entity_id) %}"
                 "{% if a %}{% set ns.r = dict(ns.r, **{s.entity_id: a}) %}{% endif %}{% endfor %}{{ ns.r | tojson }}")


def _entity(s: dict, areas: dict) -> dict | None:
    eid = str(s.get("entity_id", ""))
    if not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", eid):
        return None
    domain = eid.split(".")[0]
    if domain not in READABLE:
        return None
    a = s.get("attributes") or {}
    name = str(a.get("friendly_name") or eid.split(".")[1].replace("_", " ").title())
    return {"id": eid, "domain": domain, "name": name, "state": str(s.get("state", "")),
            "area": areas.get(eid, ""), "attrs": {k: a[k] for k in KEEP_ATTRS if k in a}}


def discover(force: bool = False) -> list[dict]:
    """Every entity Nimbus can talk about, with its room when Home Assistant knows it."""
    with _lock:
        fresh = _cache["entities"] is not None and time.time() - _cache["at"] < CACHE_TTL
        if fresh and not force:
            return _cache["entities"]
    states = _request("GET", "/api/states")
    if not isinstance(states, list):
        raise HAError("Home Assistant gave an answer I did not understand")
    areas: dict = {}
    try:   # rooms are a bonus: older versions or restricted tokens just have none
        r = _request("POST", "/api/template", {"template": AREA_TEMPLATE})
        areas = json.loads(r) if isinstance(r, str) else (r or {})
        if not isinstance(areas, dict):
            areas = {}
    except (HAError, ValueError):
        areas = {}
    ents = [e for e in (_entity(s, areas) for s in states if isinstance(s, dict)) if e]
    with _lock:
        _cache.update(at=time.time(), entities=ents)
        _ready.update(at=time.time(), v=True)
    try:
        _write_private(_cache_path(), json.dumps({"at": time.time(), "entities": ents}))
    except OSError:
        pass
    return ents


def cached() -> list[dict]:
    """Entities known without any network call (memory, then disk). Empty when never discovered."""
    with _lock:
        if _cache["entities"] is not None:
            return _cache["entities"]
    try:
        with open(_cache_path(), encoding="utf-8") as f:
            d = json.load(f)
        ents = d.get("entities") or []
        with _lock:
            _cache.update(at=float(d.get("at") or 0), entities=ents)
        return ents
    except (OSError, ValueError, AttributeError):
        return []


def entities() -> list[dict]:
    """Fresh enough entities; falls back to the stale list when Home Assistant cannot be reached."""
    if _cache["entities"] is None:
        cached()
    try:
        return discover()
    except HAError:
        if _cache["entities"]:
            return _cache["entities"]
        raise


_ready = {"at": 0.0, "v": False}


def ready() -> bool:
    """configured(), remembered for a few seconds: the instant-command rules call this on every phrase."""
    now = time.time()
    if now - _ready["at"] > 5:
        _ready.update(at=now, v=configured())
    return _ready["v"]


def known(text: str, domains: set[str] | None = None) -> bool:
    """Is `text` the name of a device Nimbus already knows? Never touches the network."""
    if not ready():
        return False
    if not cached():
        warm()     # first use since install: learn the home for next time, let the AI take this one
        return False
    return bool(find(text, domains))


def climate_target(text: str) -> str:
    """"set the temperature to 22" with one thermostat in the house: that thermostat."""
    if not re.search(r"\b(temperature|temp|heating|cooling|heat|thermostat)\b", text.lower()):
        return ""
    cl = [e for e in cached() if e["domain"] == "climate"]
    return cl[0]["name"] if len(cl) == 1 else ""


_warming = threading.Event()


def warm() -> None:
    """Refresh the entity list in the background (never blocks a command)."""
    if _warming.is_set() or not configured():
        return
    _warming.set()

    def go():
        try:
            discover()
        except Exception:  # noqa: BLE001
            pass
        finally:
            _warming.clear()
    threading.Thread(target=go, daemon=True).start()


# ================================================================ fuzzy matching

DOMAIN_WORDS = {
    "light": "light", "lights": "light", "lamp": "light", "lamps": "light", "bulb": "light", "bulbs": "light",
    "lighting": "light", "switch": "switch", "plug": "switch", "outlet": "switch", "socket": "switch",
    "fan": "fan", "fans": "fan", "blind": "cover", "blinds": "cover", "shade": "cover", "shades": "cover",
    "curtain": "cover", "curtains": "cover", "shutter": "cover", "shutters": "cover", "garage": "cover",
    "ac": "climate", "aircon": "climate", "thermostat": "climate", "heater": "climate", "heating": "climate",
    "radiator": "climate", "hvac": "climate", "tv": "media_player", "television": "media_player",
    "speaker": "media_player", "speakers": "media_player", "lock": "lock", "scene": "scene", "vacuum": "vacuum",
    "hoover": "vacuum", "humidifier": "humidifier", "automation": "automation", "script": "script",
}
PLURAL_DOMAIN = {"lights", "lamps", "bulbs", "blinds", "shades", "curtains", "shutters", "fans", "plugs", "speakers"}
SYNONYM = {"air": "ac", "conditioner": "ac", "conditioning": "ac", "aircon": "ac", "livingroom": "living",
           "lounge": "living", "bedroom": "bedroom", "bed": "bedroom", "master": "master", "restroom": "bathroom",
           "toilet": "bathroom", "wc": "bathroom", "tv": "tv", "television": "tv"}
STOP = {"the", "a", "an", "my", "in", "of", "to", "please", "all", "every", "on", "off", "is", "are", "at", "for",
        "up", "down", "room", "and", "some", "that", "this", "set", "turn", "switch"}


def _stem(w: str) -> str:
    if len(w) > 3 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower().replace("'s", "")):
        w = SYNONYM.get(w, w)
        if w not in STOP:
            out.append(_stem(w))
    return out


KIND_STEMS = {_stem(w) for w in DOMAIN_WORDS} | {"conditioner", "conditioning", "air"}


def split_query(text: str) -> tuple[list[str], set[str], bool]:
    """(words, domain hints, plural). "bedroom lights" -> (["bedroom", "light"], {"light"}, True). Words that only name a
    kind of device ("light", "ac") are soft in score(): they help a name that has them but never hurt one that does not."""
    words, hints, plural = [], set(), False
    for w in re.findall(r"[a-z0-9]+", text.lower().replace("'s", "")):
        if w in DOMAIN_WORDS:
            hints.add(DOMAIN_WORDS[w])
            plural = plural or w in PLURAL_DOMAIN
        if w in ("air", "conditioner", "conditioning"):
            hints.add("climate")
        if w in STOP:
            continue
        words.append(_stem(SYNONYM.get(w, w)))
    return words, hints, plural


def _word_score(q: str, pool: list[str]) -> float:
    best = 0.0
    for p in pool:
        if q == p:
            return 1.0
        if len(q) >= 3 and (p.startswith(q) or q.startswith(p)) and min(len(p), len(q)) >= 3:
            best = max(best, 0.85)
        else:
            r = difflib.SequenceMatcher(None, q, p).ratio()
            if r >= 0.78:
                best = max(best, r * 0.9)
    return best


def score(query_words: list[str], hints: set[str], e: dict) -> float:
    name_t = tokens(e["name"]) + tokens(e["id"].split(".")[1].replace("_", " "))
    area_t = tokens(e["area"]) if e.get("area") else []
    pool = list(dict.fromkeys(name_t + area_t))
    named = [q for q in query_words if q not in KIND_STEMS]
    soft = [q for q in query_words if q in KIND_STEMS]
    if named:
        s = sum(_word_score(q, pool) for q in named) / len(named)
        extra = len([t for t in set(tokens(e["name"])) if t not in query_words and t not in KIND_STEMS])
        s -= 0.03 * extra          # "Bedroom Light" beats "Bedroom Light Strip Left" for "bedroom"
    else:
        s = 0.5 if (soft or hints) else 0.0
    if soft and any(_word_score(q, pool) >= 0.85 for q in soft):
        s += 0.2                   # the name itself says "light", "AC"...
    if hints:
        s += 0.25 if e["domain"] in hints else -0.45
    return s


def _rank(words: list[str], hints: set[str], domains: set[str] | None, limit: int = 5,
          threshold: float = 0.6) -> list[tuple[float, dict]]:
    pool = [e for e in cached() if (not domains or e["domain"] in domains)]
    ranked = sorted(((score(words, hints, e), e) for e in pool), key=lambda x: (-x[0], x[1]["name"]))
    return [(s, e) for s, e in ranked[:limit] if s >= threshold]


def find(text: str, domains: set[str] | None = None, limit: int = 5, threshold: float = 0.6) -> list[tuple[float, dict]]:
    """Best entities for what the user said, best first. `domains` restricts the kind."""
    words, hints, _ = split_query(text)
    if not words and not hints:
        return []
    return _rank(words, hints, domains, limit, threshold)


def resolve(text: str, domains: set[str] | None = None, everyone: bool = False) -> list[dict]:
    """The device(s) meant: one, or all of a kind for a plural ("the bedroom lights"). Raises Ambiguous / HAError."""
    words, hints, plural = split_query(text)
    if not words and not hints:
        raise HAError("Which device?")
    if plural and hints:
        ents = [e for e in cached() if e["domain"] in hints and (not domains or e["domain"] in domains)]
        named = [w for w in words if w not in KIND_STEMS]
        if named:
            ents = [e for e in ents if score(named, set(), e) >= 0.5]
        soft_hit = [e for e in ents if any(_word_score(w, tokens(e["name"])) >= 0.85 for w in words if w in KIND_STEMS)]
        if "cover" in hints:      # "the blinds" never means the garage door
            ents = [e for e in (soft_hit or ents) if soft_hit or not sensitive_cover(e)]
        if ents:
            return ents
    ranked = _rank(words, hints, domains)
    if not ranked:
        raise HAError(f"I couldn't find \"{text.strip()}\" in Home Assistant")
    best_s, best = ranked[0]
    close = [e for s, e in ranked if s >= best_s - 0.05]
    if everyone:
        return close
    named = {w for w in words if w not in KIND_STEMS}
    exact = [e for e in close if named and {t for t in tokens(e["name"]) if t not in KIND_STEMS} == named]
    if len(exact) == 1:
        return exact
    if len(close) > 1 and len({e["name"] for e in close}) > 1:
        names = [e["name"] for e in close][:4]
        raise Ambiguous("Which one: " + ", ".join(names[:-1]) + " or " + names[-1] + "?", names)
    return [best]


def take_pick() -> str:
    p, _pick["text"] = _pick["text"], ""
    return p


def set_pick(text: str) -> str:
    _pick["text"] = text.strip(" .!?,")[:80]
    return _pick["text"]


# ================================================================ reading state

def _num(x):
    try:
        v = float(x)
        return int(v) if v == int(v) else round(v, 1)
    except (TypeError, ValueError):
        return None


BINARY = {"door": ("open", "closed"), "window": ("open", "closed"), "garage_door": ("open", "closed"),
          "opening": ("open", "closed"), "motion": ("motion detected", "clear"), "occupancy": ("occupied", "empty"),
          "presence": ("someone home", "nobody home"), "smoke": ("smoke detected", "clear"),
          "moisture": ("wet", "dry"), "battery": ("low", "ok"), "connectivity": ("connected", "offline"),
          "lock": ("unlocked", "locked"), "plug": ("plugged in", "unplugged"), "power": ("on", "off")}


def describe(e: dict) -> str:
    """One short phrase for how a device is right now."""
    st, a, d = e["state"], e.get("attrs") or {}, e["domain"]
    if st in ("unavailable", "unknown"):
        return st
    if d == "light":
        b = _num(a.get("brightness"))
        return "on" + (f", {round(b / 2.55)}%" if st == "on" and b is not None else "") if st == "on" else "off"
    if d == "climate":
        cur, tgt = _num(a.get("current_temperature")), _num(a.get("temperature"))
        bits = [st if st != "off" else "off"]
        if st != "off" and tgt is not None:
            bits.append(f"set to {tgt}°")
        if cur is not None:
            bits.append(f"now {cur}°")
        return ", ".join(bits)
    if d == "cover":
        pos = _num(a.get("current_position"))
        return st + (f" {pos}%" if pos is not None and st == "open" and pos < 100 else "")
    if d == "fan":
        pct = _num(a.get("percentage"))
        return "on" + (f", {pct}%" if pct is not None and st == "on" else "") if st == "on" else "off"
    if d == "media_player" and st in ("playing", "paused") and a.get("media_title"):
        return f"{st}: {a['media_title']}"
    if d == "binary_sensor":
        pair = BINARY.get(str(a.get("device_class")))
        if pair:
            return pair[0] if st == "on" else pair[1]
    if d in ("sensor", "input_number", "weather") or a.get("unit_of_measurement"):
        n = _num(st)
        unit = a.get("unit_of_measurement") or ""
        return (f"{n}{'' if unit in ('°C', '°F', '%') else ' '}{unit}" if n is not None else st).strip()
    return st


def is_on(e: dict) -> bool | None:
    st = e["state"]
    if st in ("on", "open", "opening", "unlocked", "playing", "heat", "cool", "heat_cool", "auto", "dry", "fan_only",
              "cleaning", "armed_home", "armed_away"):
        return True
    if st in ("off", "closed", "closing", "locked", "paused", "idle", "standby", "docked"):
        return False
    return None


def icon_for(e: dict) -> str:
    d, a = e["domain"], e.get("attrs") or {}
    on = is_on(e)
    return {"light": "lightbulb", "switch": "power", "fan": "mode_fan", "cover": "blinds",
            "climate": "thermostat", "lock": "lock_open" if e["state"] == "unlocked" else "lock",
            "media_player": "tv", "scene": "palette", "script": "play_circle", "automation": "automation",
            "vacuum": "cleaning_services", "humidifier": "humidity_percentage", "input_boolean": "toggle_on",
            "siren": "notifications_active", "weather": "partly_cloudy_day", "person": "person",
            "water_heater": "water_heater"}.get(d, {"temperature": "thermostat", "humidity": "humidity_percentage",
                                                   "battery": "battery_full", "power": "bolt", "energy": "bolt",
                                                   "door": "sensor_door", "window": "sensor_window",
                                                   "motion": "motion_sensor_active"}.get(str(a.get("device_class")), "home"))


def fresh(e: dict) -> dict:
    """The device with its state read right now."""
    s = _request("GET", "/api/states/" + e["id"])
    if isinstance(s, dict) and s.get("entity_id") == e["id"]:
        a = s.get("attributes") or {}
        e = dict(e, state=str(s.get("state", e["state"])), attrs={k: a[k] for k in KEEP_ATTRS if k in a})
    return e


def card_for(e: dict, say: str = "") -> dict:
    toggle = e["domain"] in ("light", "switch", "fan", "input_boolean", "humidifier", "cover", "lock", "climate",
                             "media_player", "siren") and e["state"] not in ("unavailable", "unknown")
    sub = " · ".join(x for x in (e["area"], describe(e)) if x)
    return {"type": "home", "icon": icon_for(e), "title": e["name"], "text": sub, "entity": e["id"],
            "state": describe(e), "on": is_on(e), "toggle": toggle}


def level(e: dict) -> float | None:
    """How full a device is, 0 to 1, for the bar on the home card: brightness, fan speed, cover position, where the thermostat sits
    between its limits. 0 when it is off; None for a device with no level (a switch only is on or off)."""
    a, d = e.get("attrs") or {}, e["domain"]
    if is_on(e) is False or e["state"] in ("off", "unavailable", "unknown"):
        return 0.0
    if d == "light" and _num(a.get("brightness")) is not None:
        return max(0.0, min(1.0, float(a["brightness"]) / 255))
    if d == "fan" and _num(a.get("percentage")) is not None:
        return max(0.0, min(1.0, float(a["percentage"]) / 100))
    if d == "cover" and _num(a.get("current_position")) is not None:
        return max(0.0, min(1.0, float(a["current_position"]) / 100))
    if d == "climate":
        t, lo, hi = _num(a.get("temperature")), _num(a.get("min_temp")), _num(a.get("max_temp"))
        if t is not None and lo is not None and hi is not None and hi > lo:
            return max(0.0, min(1.0, (t - lo) / (hi - lo)))
    return 1.0 if is_on(e) else None


def device_row(e: dict) -> dict:
    return {"id": e["id"], "name": e["name"], "state": describe(e), "on": is_on(e), "level": level(e), "area": e.get("area") or ""}


# What "Everything off" may switch off by itself. Locks, covers (doors, garages, blinds), scenes and scripts are left alone:
# turning those "off" is not the plain "stop using power" the button promises.
ALL_OFF_DOMAINS = {"light", "switch", "fan", "media_player", "input_boolean", "humidifier", "siren"}


def list_card(title: str, ents: list[dict], icon: str = "home") -> dict:
    """A list of devices. `items` is the plain text list; `devices` carries what the orb draws (a row each, with a level bar) and
    `all_off` the ids that "Everything off" would switch off."""
    return {"type": "notes", "title": title, "icon": icon,
            "items": [f"{e['name']} · {describe(e)}" + (f" · {e['area']}" if e["area"] else "") for e in ents[:30]],
            "devices": [device_row(e) for e in ents[:30]],
            "all_off": [e["id"] for e in ents[:30] if e["domain"] in ALL_OFF_DOMAINS and is_on(e)]}


def all_off(entity_ids) -> dict:
    """The "Everything off" button: switch off the lights, switches, fans and players among these ids that are on. Returns {"say","card"}."""
    ids = [str(i) for i in (entity_ids or []) if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", str(i))]
    pool = {e["id"]: e for e in cached()}
    done = []
    for i in ids:
        e = pool.get(i)
        if not e or e["domain"] not in ALL_OFF_DOMAINS:
            continue
        e = fresh(e)
        if not is_on(e):
            continue
        svc = _service(e, "off")
        if not svc:
            continue
        _request("POST", f"/api/services/{svc[0]}/{svc[1]}", svc[2])
        done.append(e)
    _cache["at"] = 0.0
    if not done:
        return {"say": "Nothing was on", "card": {"type": "info", "icon": "home", "title": "Nothing to turn off", "text": "Everything is already off"}}
    say = f"Turned off {len(done)} device{'s' if len(done) != 1 else ''}"
    return {"say": say, "card": {"type": "info", "icon": "home", "title": say, "text": ", ".join(e["name"] for e in done[:6])}}


# ================================================================ doing things

SENSITIVE_COVERS = {"garage", "gate", "door"}


def _service(e: dict, op: str, value=None) -> tuple[str, str, dict] | None:
    """(domain, service, data) for an operation on one device, or None when it does not apply."""
    d, a = e["domain"], e.get("attrs") or {}
    sid = {"entity_id": e["id"]}
    if op == "set":
        v = _num(value)
        if d == "light" and v is not None:
            return "light", "turn_on", {**sid, "brightness_pct": max(1, min(100, int(v)))}
        if d == "climate":
            if v is not None:
                lo, hi = _num(a.get("min_temp")), _num(a.get("max_temp"))
                if (lo is not None and v < lo) or (hi is not None and v > hi):
                    raise HAError(f"{e['name']} only goes from {lo} to {hi}")
                return "climate", "set_temperature", {**sid, "temperature": v}
            if isinstance(value, str):
                mode = {"cool": "cool", "cooling": "cool", "heat": "heat", "heating": "heat", "auto": "auto",
                        "dry": "dry", "fan": "fan_only", "off": "off"}.get(value.lower())
                if mode:
                    modes = a.get("hvac_modes")
                    if modes and mode not in modes:
                        raise HAError(f"{e['name']} has no {value} mode")
                    return "climate", "set_hvac_mode", {**sid, "hvac_mode": mode}
        if d == "cover" and v is not None:
            return "cover", "set_cover_position", {**sid, "position": max(0, min(100, int(v)))}
        if d == "fan" and v is not None:
            return "fan", "set_percentage", {**sid, "percentage": max(0, min(100, int(v)))}
        if d == "media_player" and v is not None:
            return "media_player", "volume_set", {**sid, "volume_level": max(0, min(100, int(v))) / 100}
        if d == "humidifier" and v is not None:
            return "humidifier", "set_humidity", {**sid, "humidity": max(0, min(100, int(v)))}
        return None
    if d == "cover":
        svc = {"open": "open_cover", "on": "open_cover", "close": "close_cover", "off": "close_cover",
               "toggle": "toggle"}.get(op)
        return ("cover", svc, sid) if svc else None
    if d == "lock":
        svc = {"lock": "lock", "off": "lock", "close": "lock", "unlock": "unlock", "on": "unlock",
               "open": "unlock", "toggle": "lock"}.get(op)
        return ("lock", svc, sid) if svc else None
    if d == "scene":
        return "scene", "turn_on", sid
    if d == "script":
        return "script", "turn_on" if op != "off" else "turn_off", sid
    if d == "vacuum":
        return "vacuum", {"on": "start", "off": "return_to_base", "toggle": "start"}.get(op, "start"), sid
    if d in ("light", "switch", "fan", "climate", "media_player", "input_boolean", "automation", "humidifier",
             "water_heater", "siren"):
        if op in ("on", "off", "toggle"):
            return d, {"on": "turn_on", "off": "turn_off", "toggle": "toggle"}[op], sid
    return None


def sensitive_cover(e: dict) -> bool:
    return (e.get("attrs") or {}).get("device_class") in ("garage", "gate", "door") or bool(
        SENSITIVE_COVERS & set(tokens(e["name"])))


def needs_confirm(e: dict, op: str, value=None) -> str:
    """The question to ask first, or "" when the action is harmless."""
    d, a = e["domain"], e.get("attrs") or {}
    if d == "lock" and op in ("unlock", "on", "open"):
        return f"Unlock {e['name']}?"
    if d == "cover" and sensitive_cover(e) and (op in ("open", "on", "toggle") or (op == "set" and value not in (None, 0))):
        return f"Open {e['name']}?"
    if d in ("switch", "input_boolean", "script", "automation", "siren") and op in ("on", "toggle", "open") \
            and {"garage", "gate"} & set(tokens(e["name"])):   # many garage and gate openers are plain switches
        return f"Switch on {e['name']}?"
    return ""


def act(op: str, target: str, value=None, confirmed: bool = False, everyone: bool = False,
        domains: set[str] | None = None) -> dict:
    """Do `op` (on, off, toggle, open, close, lock, unlock, set) to what `target` names. Returns {"say", "card"}."""
    ents = resolve(target, (set(domains) & CONTROLLABLE) if domains else CONTROLLABLE, everyone)
    if not confirmed:
        for e in ents:
            q = needs_confirm(e, op, value)
            if q:
                raise Confirm(q)
    done, skipped = [], []
    for e in ents:
        svc = _service(e, op, value)
        if not svc:
            skipped.append(e)
            continue
        _request("POST", f"/api/services/{svc[0]}/{svc[1]}", svc[2])
        done.append(e)
    if not done:
        what = {"set": "set that on", "toggle": "toggle"}.get(op, op)
        raise HAError(f"I can't {what} {skipped[0]['name']}")
    _cache["at"] = 0.0      # the next discover sees the new states
    if len(done) == 1:
        e = done[0]
        try:
            e = fresh(e)
        except HAError:
            pass
        say = _said(op, e, value)
        return {"say": say, "card": card_for(e)}
    names = f"{len(done)} {done[0]['domain'].replace('_', ' ')}s" if len({e['domain'] for e in done}) == 1 else f"{len(done)} devices"
    say = {"on": f"Turned on {names}", "off": f"Turned off {names}", "toggle": f"Toggled {names}",
           "open": f"Opened {names}", "close": f"Closed {names}", "lock": f"Locked {names}",
           "set": f"Set {names}"}.get(op, f"Done, {names}")
    return {"say": say, "card": list_card(say, done)}


def _said(op: str, e: dict, value) -> str:
    n = e["name"]
    if e["domain"] == "scene":
        return f"Activated {n}"
    if e["domain"] == "script":
        return f"Ran {n}"
    if op == "set":
        if e["domain"] == "climate":
            return f"{n} set to {_num(value)}°" if _num(value) is not None else f"{n} set to {value}"
        if e["domain"] in ("light", "cover", "fan", "humidifier", "media_player"):
            return f"{n} set to {_num(value)}%"
    return {"on": f"{n} is on", "off": f"{n} is off", "open": f"{n} is opening", "close": f"{n} is closing",
            "lock": f"{n} is locked", "unlock": f"{n} is unlocked", "toggle": f"Toggled {n}"}.get(op, f"Done: {n}")


def toggle_entity(entity_id: str) -> dict:
    """The card button: flip one device and return its new card."""
    if not re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", str(entity_id)):
        raise HAError("not a device")
    e = next((x for x in cached() if x["id"] == entity_id), None)
    if not e:
        raise HAError("I don't know that device any more")
    e = fresh(e)
    on = is_on(e)
    op = "off" if on else "on"
    if e["domain"] == "lock":
        op = "unlock" if e["state"] == "locked" else "lock"
    if e["domain"] == "cover":
        op = "close" if on else "open"
    if needs_confirm(e, op):
        raise HAError(f"Ask me to {op} {e['name']} and I will check with you first")
    svc = _service(e, op)
    if not svc:
        raise HAError(f"I can't switch {e['name']}")
    _request("POST", f"/api/services/{svc[0]}/{svc[1]}", svc[2])
    time.sleep(0.4)
    return card_for(fresh(e))


SENSOR_CLASSES = ("temperature", "humidity", "battery", "power", "energy")


def sensor_pick(target: str, want: str) -> dict | None:
    """The sensor (or thermostat, for temperature) in `target`'s room that reads `want`."""
    pool = [e for e in cached() if (e["domain"] in ("sensor", "climate") and (
        e["attrs"].get("device_class") == want or (want == "temperature" and e["domain"] == "climate")))]
    words, _, _ = split_query(target)
    ranked = sorted(((score(words, set(), e) if words else 0.5, e) for e in pool), key=lambda x: -x[0])
    return next((e for s, e in ranked if s >= 0.5), None)


def ask(target: str, want: str = "", domains: set[str] | None = None) -> dict:
    """A state question: "is the bedroom light on", "what's the living room temperature". `want` narrows the kind
    ("temperature", "humidity")."""
    if want in SENSOR_CLASSES:
        hit = sensor_pick(target, want)
        if not hit:
            raise HAError(f"I found no {want} sensor for {target.strip() or 'the house'}")
        e = fresh(hit)
        if e["domain"] == "climate":
            cur = _num(e["attrs"].get("current_temperature"))
            say = f"{e['name']} reads {cur}°" if cur is not None else f"{e['name']} is {describe(e)}"
        else:
            say = f"{e['name']} is {describe(e)}"
        return {"say": say, "card": card_for(e)}
    r = resolve(target, (domains or set()) & READABLE or READABLE)
    if len(r) > 1:
        return {"say": ", ".join(f"{e['name']} {describe(e)}" for e in r[:3]), "card": list_card("Home", r)}
    e = fresh(r[0])
    return {"say": f"{e['name']} is {describe(e)}", "card": card_for(e)}


def whats_on(kind: str) -> dict:
    """"which lights are on" / "what's on in the house"."""
    hints = {DOMAIN_WORDS[kind]} if kind in DOMAIN_WORDS else {"light", "switch", "fan", "media_player", "climate"}
    ents = discover(force=True)
    on = [e for e in ents if e["domain"] in hints and is_on(e) and e["domain"] in CONTROLLABLE and e["domain"] != "scene"]
    label = kind if kind in DOMAIN_WORDS else "devices"
    if not on:
        return {"say": f"No {label} are on", "card": {"type": "info", "icon": "home", "title": f"No {label} on",
                                                       "text": "Everything is off"}}
    return {"say": f"{len(on)} {label} on: " + ", ".join(e["name"] for e in on[:4]) + ("..." if len(on) > 4 else ""),
            "card": list_card(f"{len(on)} on", on, "lightbulb")}


def overview() -> dict:
    ents = discover(force=True)
    by: dict = {}
    for e in ents:
        by[e["domain"]] = by.get(e["domain"], 0) + 1
    rooms = sorted({e["area"] for e in ents if e["area"]})
    ctl = sum(n for d, n in by.items() if d in CONTROLLABLE)
    items = [f"{n} {d.replace('_', ' ')}{'s' if n != 1 else ''}" for d, n in sorted(by.items(), key=lambda x: -x[1])
             if d in CONTROLLABLE][:8]
    if rooms:
        items.append("Rooms: " + ", ".join(rooms[:8]))
    return {"say": f"Found {ctl} devices you can control" + (f" in {len(rooms)} rooms" if rooms else ""),
            "card": {"type": "notes", "title": "Home Assistant", "icon": "home", "items": items or ["Nothing found yet"]}}
