"""AI widget generator: "make me a widget that shows the Bitcoin price".

The model writes a widget *spec* (JSON). This module validates it against a strict schema, fills in the values from
Nimbus's own data sources, hands a ready-to-draw payload to the card, and keeps placed widgets on disk.

Safety, in one place:
  * The spec can only name data sources from SOURCES. Each one has fixed parameters and (for the network ones) a
    fixed host. The model never supplies a URL, except `http_json` for a host the user listed in
    `widget_hosts` in config.json. There is no file, shell or process access of any kind.
  * Optional QML (`qml`) is parsed against an allow-list by widget_qml.py before it is ever given to Qt.
  * Everything the model wrote is data: text is drawn as plain text, never as markup.
  * Placing, editing and removing a widget are asked of the user (preview card, Remove button); nothing is
    placed or deleted silently.

OS-specific parts (config folder, private file permissions) sit behind `_private_write` and quick.CONFIG_DIR, which
already follows %APPDATA% on Windows.
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from typing import Callable

import widget_qml

WIN = sys.platform.startswith("win")
UA = {"User-Agent": "Nimbus desktop assistant"}
MAX_SOURCES, MAX_BLOCKS, MAX_TEXT, MAX_BODY = 8, 24, 400, 1_000_000
SIZES = {"small": 210, "medium": 310, "large": 460}
SIZE_ORDER = ["small", "medium", "large"]
CORNERS = ["top-left", "top-right", "bottom-left", "bottom-right", "center"]
PALETTE = {"cyan": "#83e4fa", "violet": "#bdaaff", "blue": "#7cb4ff", "green": "#9debd0", "orange": "#ffca82",
           "red": "#ff899c", "pink": "#f5add9", "yellow": "#ffd84d", "white": "#f5f5ff", "gray": "#b0b4ce",
           "purple": "#bdaaff", "teal": "#7fe3d2"}
BLOCK_TYPES = {"text", "value", "list", "countdown", "pomodoro", "progress", "spark", "divider"}
TEXT_SIZES = {"small": 12, "body": 15, "title": 20, "big": 34}
BUILTIN_HOSTS = {"api.coingecko.com", "api.github.com", "api.frankfurter.app", "hacker-news.firebaseio.com",
                 "api.open-meteo.com"}


class SpecError(ValueError):
    """The spec is not acceptable. `.problems` lists every reason, for the model to fix or to tell the user."""

    def __init__(self, problems):
        self.problems = list(problems) if not isinstance(problems, str) else [problems]
        super().__init__("; ".join(self.problems))


# ================================================================ files (Linux and Windows)

def config_dir() -> str:
    try:
        import quick
        return quick.CONFIG_DIR
    except Exception:  # noqa: BLE001
        if WIN:
            return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming"), "nimbus")
        return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "nimbus")


def widgets_dir() -> str:
    return os.path.join(config_dir(), "ai-widgets")


def _private_write(path: str, text: str) -> None:
    """Write atomically with owner-only permissions. On Windows the user profile folder is already private to the
    user, and chmod only toggles the read-only bit, so it is skipped there."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    if not WIN:
        try:
            os.chmod(d, 0o700)
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".w-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _load(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_secret(name: str) -> str:
    """A token the user saved in the config folder (for example `github-token`). Never part of a spec."""
    try:
        with open(os.path.join(config_dir(), name), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def _extra_hosts() -> set[str]:
    try:
        cfg = _load(os.path.join(config_dir(), "config.json"))
        return {str(h).lower() for h in cfg.get("widget_hosts", []) if re.fullmatch(r"[a-z0-9.-]{3,80}", str(h).lower())}
    except (OSError, ValueError, AttributeError):
        return set()


# ================================================================ network (the only way a widget reaches out)

def _no_redirect_opener():
    """An opener that follows no redirects. Built on first use: urllib.request loads lazily at start-up (lazyboot)."""
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    return urllib.request.build_opener(_NoRedirect)


def host_allowed(host: str) -> bool:
    host = (host or "").lower()
    return host in BUILTIN_HOSTS or host in _extra_hosts()


def _public_address(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return bool(infos)


def fetch_json(url: str, headers: dict | None = None, timeout: float = 8):
    """GET JSON from an allow-listed https host. Tests replace this function; nothing else opens a socket."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or not host_allowed(u.hostname or "") or u.username or u.password:
        raise SpecError(f"the host {u.hostname!r} is not one Nimbus widgets may call")
    if not _public_address(u.hostname):
        raise SpecError("that address is not a public one")
    opener = _no_redirect_opener()
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with opener.open(req, timeout=timeout) as r:
        body = r.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise SpecError("the answer was too large")
    return json.loads(body.decode("utf-8"))


# ================================================================ data sources

def _dig(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, list) and part.isdigit():
            obj = obj[int(part)] if int(part) < len(obj) else None
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
        if obj is None:
            return None
    return obj


def _src_clock(p, ctx):
    n = dt.datetime.fromtimestamp(ctx["now"])
    return {"time": n.strftime("%H:%M"), "time12": n.strftime("%I:%M %p").lstrip("0"), "seconds": n.strftime("%H:%M:%S"),
            "date": n.strftime("%a %d %b"), "weekday": n.strftime("%A"), "month": n.strftime("%B"),
            "day": n.day, "year": n.year, "epoch": ctx["now"]}


def _parse_when(text: str) -> dt.datetime:
    t = text.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(t, fmt)
        except ValueError:
            pass
    raise SpecError(f"{text!r} is not a date; use YYYY-MM-DD or YYYY-MM-DDTHH:MM")


def _src_until(p, ctx):
    target = _parse_when(p["target"]).timestamp()
    left = target - ctx["now"]
    a = abs(left)
    days, rem = int(a // 86400), a % 86400
    text = (f"{days}d {int(rem // 3600)}h" if days else f"{int(rem // 3600)}h {int(rem % 3600 // 60)}m")
    return {"days": days if left >= 0 else -days, "hours": int(rem // 3600), "minutes": int(rem % 3600 // 60),
            "done": left <= 0, "text": ("" if left >= 0 else "ended ") + text, "target": target}


def _src_crypto(p, ctx):
    coin, cur = p["coin"], p["currency"]
    q = urllib.parse.urlencode({"ids": coin, "vs_currencies": cur, "include_24hr_change": "true"})
    r = fetch_json("https://api.coingecko.com/api/v3/simple/price?" + q)
    row = r.get(coin) or {}
    if cur not in row:
        raise RuntimeError(f"no price for {coin}")
    out = {"price": row[cur], "change": round(row.get(f"{cur}_24h_change") or 0, 2), "currency": cur.upper(), "coin": coin}
    if p.get("history"):
        h = fetch_json(f"https://api.coingecko.com/api/v3/coins/{coin}/market_chart?"
                       + urllib.parse.urlencode({"vs_currency": cur, "days": 1}))
        pts = [x[1] for x in (h.get("prices") or []) if len(x) > 1]
        step = max(1, len(pts) // 24)
        out["history"] = [round(v, 2) for v in pts[::step]][-24:]
    return out


def _src_github_prs(p, ctx):
    qual = {"author": "author", "review": "review-requested", "assigned": "assignee"}[p["role"]]
    q = f"is:pr is:{p['state']} {qual}:{p['user']}"
    headers = {"Accept": "application/vnd.github+json"}
    tok = _read_secret("github-token")
    if tok:
        headers["Authorization"] = "Bearer " + tok  # only ever sent to api.github.com (fetch_json host check)
    r = fetch_json("https://api.github.com/search/issues?" + urllib.parse.urlencode({"q": q, "per_page": p["max"],
                                                                                    "sort": "updated"}), headers)
    items = [{"title": i.get("title", ""), "repo": (i.get("repository_url") or "").rsplit("/", 1)[-1],
              "number": i.get("number"), "sub": f"{(i.get('repository_url') or '').rsplit('/', 1)[-1]} #{i.get('number')}"}
             for i in r.get("items", [])]
    return {"count": r.get("total_count", len(items)), "items": items}


def _src_weather(p, ctx):
    import quick
    c = quick.weather(p.get("place", ""))["card"]
    return {"temp": c["temp"], "cond": c["cond"], "feels": c["feels"], "wind": c["wind"], "low": c["low"],
            "high": c["high"], "place": c["place"], "icon": c["icon"]}


def _src_system(p, ctx):
    import quick
    out = {"cpu": quick.cpu_percent()}
    try:
        if WIN:
            import winsys
            used, total = winsys.memory()
            out["ram"] = round(100 * used / total) if total else 0
        else:
            mem = dict(re.findall(r"^(\w+):\s+(\d+)", open("/proc/meminfo", encoding="utf-8").read(), re.M))
            out["ram"] = round(100 * (1 - int(mem["MemAvailable"]) / int(mem["MemTotal"])))
    except Exception:  # noqa: BLE001
        out["ram"] = 0
    return out


def _src_fx(p, ctx):
    r = fetch_json("https://api.frankfurter.app/latest?" + urllib.parse.urlencode({"from": p["base"], "to": p["to"]}))
    return {"rate": (r.get("rates") or {}).get(p["to"]), "base": p["base"], "to": p["to"], "date": r.get("date", "")}


def _src_hn(p, ctx):
    ids = fetch_json("https://hacker-news.firebaseio.com/v0/topstories.json")[:p["max"]]
    items = []
    for i in ids:
        it = fetch_json(f"https://hacker-news.firebaseio.com/v0/item/{int(i)}.json") or {}
        items.append({"title": it.get("title", ""), "sub": f"{it.get('score', 0)} points"})
    return {"items": items}


def _src_http_json(p, ctx):
    r = fetch_json(p["url"])
    return {k: _dig(r, path) for k, path in p["fields"].items()}


def _src_now_playing(p, ctx):
    import quick
    c = quick.now_playing()["card"]
    return {"title": c.get("title", ""), "artist": c.get("artist", "")}


def _src_pomodoro(p, ctx):
    return ctx["pomodoro"](p)


def _int(lo, hi, default):
    return lambda v: default if v is None else _clamp_int(v, lo, hi)


def _clamp_int(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SpecError(f"{v!r} is not a number")
    return max(lo, min(hi, int(v)))


def _word(rx, default=None, upper=False, lower=False):
    def f(v):
        if v is None or v == "":
            if default is None:
                raise SpecError("a required value is missing")
            return default
        s = str(v).strip()
        s = s.upper() if upper else s.lower() if lower else s
        if not re.fullmatch(rx, s):
            raise SpecError(f"{s[:40]!r} is not allowed here")
        return s
    return f


def _choice(options, default):
    def f(v):
        if v is None:
            return default
        if v not in options:
            raise SpecError(f"{v!r} is not one of {sorted(options)}")
        return v
    return f


def _target(v):
    if not v:
        raise SpecError("target date is missing")
    _parse_when(str(v))
    return str(v).strip()


def _http_url(v):
    u = urllib.parse.urlsplit(str(v))
    if u.scheme != "https" or not u.hostname:
        raise SpecError("http_json needs an https:// URL")
    if not host_allowed(u.hostname):
        raise SpecError(f"{u.hostname} is not allowed yet; the user must add it to widget_hosts in config.json")
    return str(v)[:500]


def _fields(v):
    if not isinstance(v, dict) or not v or len(v) > 8:
        raise SpecError("fields must map up to 8 names to paths")
    out = {}
    for k, path in v.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,20}", str(k)) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", str(path)):
            raise SpecError(f"bad field {k!r}")
        out[str(k)] = str(path)
    return out


SOURCES: dict[str, dict] = {
    "clock": {"fn": _src_clock, "params": {}, "net": False, "ttl": 0,
              "doc": "time, time12, seconds, date, weekday, month, day, year"},
    "until": {"fn": _src_until, "params": {"target": _target}, "net": False, "ttl": 0,
              "doc": "days, hours, minutes, text, done (time left to a date)"},
    "crypto": {"fn": _src_crypto, "net": True, "ttl": 60,
               "params": {"coin": _word(r"[a-z0-9-]{1,40}", lower=True), "currency": _word(r"[a-z]{3,5}", "usd", lower=True),
                          "history": lambda v: bool(v)},
               "doc": "price, change (24h %), currency, history (list, when history is true). coin = CoinGecko id"},
    "github_prs": {"fn": _src_github_prs, "net": True, "ttl": 120,
                   "params": {"user": _word(r"[A-Za-z0-9-]{1,39}"), "role": _choice({"author", "review", "assigned"}, "author"),
                              "state": _choice({"open", "closed", "merged"}, "open"), "max": _int(1, 10, 5)},
                   "doc": "count, items[title, sub, repo, number]"},
    "weather": {"fn": _src_weather, "params": {"place": _word(r"[\w ,.'-]{0,60}", "")}, "net": True, "ttl": 600,
                "doc": "temp, cond, feels, wind, low, high, place"},
    "system": {"fn": _src_system, "params": {}, "net": False, "ttl": 2, "doc": "cpu (percent), ram (percent)"},
    "fx": {"fn": _src_fx, "net": True, "ttl": 1800,
           "params": {"base": _word(r"[A-Za-z]{3}", upper=True), "to": _word(r"[A-Za-z]{3}", upper=True)},
           "doc": "rate, base, to, date"},
    "hn": {"fn": _src_hn, "params": {"max": _int(1, 8, 5)}, "net": True, "ttl": 300, "doc": "items[title, sub]"},
    "now_playing": {"fn": _src_now_playing, "params": {}, "net": False, "ttl": 3, "doc": "title, artist"},
    "pomodoro": {"fn": _src_pomodoro, "net": False, "ttl": 0,
                 "params": {"work": _int(1, 120, 25), "short": _int(1, 60, 5), "long": _int(1, 90, 15), "cycles": _int(2, 8, 4)},
                 "doc": "phase, running, ends, remaining, total, round"},
    "http_json": {"fn": _src_http_json, "net": True, "ttl": 120, "params": {"url": _http_url, "fields": _fields},
                  "doc": "the named fields, for a host the user listed in widget_hosts"},
}

# ================================================================ spec validation

TEMPLATE = re.compile(r"\{([a-z][a-z0-9_]*(?:\.[A-Za-z0-9_]+)*)(?:\|([A-Za-z0-9_:%.$€£¥ -]+))?\}")
SLUG = re.compile(r"[^a-z0-9]+")


def _text(v, field, limit=MAX_TEXT) -> str:
    if v is None:
        return ""
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise SpecError(f"{field} must be text")
    s = str(v)
    if len(s) > limit:
        raise SpecError(f"{field} is longer than {limit} characters")
    return re.sub(r"[\x00-\x08\x0b-\x1f]", "", s)


def color_of(v) -> str:
    v = str(v or "cyan").strip().lower()
    if v in PALETTE:
        return PALETTE[v]
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v
    raise SpecError(f"accent {v!r} is not a colour name or #rrggbb")


def _refs(s: str) -> list[str]:
    return [m.group(1).split(".")[0] for m in TEMPLATE.finditer(s)]


def _check_template(s, sources, field, problems):
    for name in _refs(s):
        if name not in sources:
            problems.append(f"{field} uses {{{name}}} but there is no source called {name!r}")
    bad = re.search(r"\{[^}]*\}", TEMPLATE.sub("", s))
    if bad:
        problems.append(field + " has a placeholder I could not read: " + bad.group(0)[:30])


def validate(spec, *, keep_id: str | None = None) -> dict:
    """Return the cleaned spec or raise SpecError listing every problem. Unknown keys are dropped, numbers clamped."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec)
        except ValueError as e:
            raise SpecError(f"not JSON: {e}")
    if not isinstance(spec, dict):
        raise SpecError("the spec must be a JSON object")
    problems: list[str] = []
    out: dict = {"v": 1}

    def guard(fn, *a):
        try:
            return fn(*a)
        except SpecError as e:
            problems.extend(e.problems)
        except (TypeError, ValueError, KeyError) as e:
            problems.append(str(e))
        return None

    out["title"] = guard(_text, spec.get("title") or "Widget", "title", 60) or "Widget"
    icon = str(spec.get("icon") or "widgets")
    out["icon"] = icon if re.fullmatch(r"[a-z0-9_]{1,40}", icon) else "widgets"
    size = spec.get("size", "medium")
    if size not in SIZES:
        problems.append(f"size must be one of {list(SIZES)}")
        size = "medium"
    out["size"] = size
    out["accent"] = guard(color_of, spec.get("accent")) or PALETTE["cyan"]
    scale = spec.get("scale", 1)
    out["scale"] = round(max(0.6, min(1.6, float(scale))), 2) if isinstance(scale, (int, float)) and not isinstance(scale, bool) else 1.0
    refresh = spec.get("refresh", 60)
    out["refresh"] = max(15, min(86400, int(refresh))) if isinstance(refresh, (int, float)) and not isinstance(refresh, bool) else 60
    place = spec.get("place") if isinstance(spec.get("place"), dict) else {}
    corner = place.get("corner", "top-right")
    out["place"] = {"corner": corner if corner in CORNERS else "top-right"}
    if corner not in CORNERS:
        problems.append(f"place.corner must be one of {CORNERS}")

    # sources
    srcs_in = spec.get("sources") or {}
    sources: dict = {}
    if not isinstance(srcs_in, dict) or len(srcs_in) > MAX_SOURCES:
        problems.append(f"sources must be an object with at most {MAX_SOURCES} entries")
        srcs_in = {}
    for name, conf in srcs_in.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,20}", str(name)):
            problems.append(f"source name {name!r} must be lowercase letters, digits and _")
            continue
        if not isinstance(conf, dict) or conf.get("type") not in SOURCES:
            problems.append(f"source {name}: type must be one of {sorted(SOURCES)}")
            continue
        defn, clean = SOURCES[conf["type"]], {"type": conf["type"]}
        for pname, checker in defn["params"].items():
            try:
                clean[pname] = checker(conf.get(pname))
            except SpecError as e:
                problems.append(f"source {name}.{pname}: {e}")
        extra = set(conf) - set(defn["params"]) - {"type"}
        if extra:
            problems.append(f"source {name}: unknown setting {sorted(extra)[0]!r}")
        sources[name] = clean
    out["sources"] = sources

    # blocks
    blocks_in = spec.get("blocks") or []
    if not isinstance(blocks_in, list) or len(blocks_in) > MAX_BLOCKS:
        problems.append(f"blocks must be a list of at most {MAX_BLOCKS}")
        blocks_in = []
    blocks = []
    for n, b in enumerate(blocks_in):
        tag = f"blocks[{n}]"
        if not isinstance(b, dict) or b.get("type") not in BLOCK_TYPES:
            problems.append(f"{tag}: type must be one of {sorted(BLOCK_TYPES)}")
            continue
        blocks.append(_clean_block(b, tag, sources, problems))
    out["blocks"] = [b for b in blocks if b]
    if "qml" in spec and spec["qml"] not in (None, ""):
        try:
            out["qml"] = widget_qml.check(spec["qml"])
        except widget_qml.QmlRejected as e:
            problems.append(f"qml: {e}")
    if not out["blocks"] and not out.get("qml"):
        problems.append("the widget needs at least one block or some qml")
    if problems:
        raise SpecError(problems)
    sid = keep_id or str(spec.get("id") or "")
    sid = SLUG.sub("-", sid.lower()).strip("-")[:40] or SLUG.sub("-", out["title"].lower()).strip("-")[:40] or "widget"
    out["id"] = sid
    return out


def _clean_block(b: dict, tag: str, sources: dict, problems: list) -> dict | None:
    t = b["type"]
    c: dict = {"type": t}

    def txt(key, limit=MAX_TEXT, required=False):
        try:
            s = _text(b.get(key), f"{tag}.{key}", limit)
        except SpecError as e:
            problems.extend(e.problems)
            return ""
        if required and not s:
            problems.append(f"{tag}.{key} is required")
        _check_template(s, sources, f"{tag}.{key}", problems)
        return s

    if t == "text":
        c.update(text=txt("text", required=True), size=b.get("size", "body") if b.get("size", "body") in TEXT_SIZES else "body",
                 bold=bool(b.get("bold")), align=b.get("align", "left") if b.get("align") in ("left", "center", "right") else "left")
        if c["align"] == "left" and b.get("align") not in (None, "left"):
            problems.append(f"{tag}.align must be left, center or right")
    elif t == "value":
        c.update(label=txt("label", 60), value=txt("value", required=True), sub=txt("sub", 120), trend=txt("trend", 60))
    elif t == "list":
        src, _, path = str(b.get("from", "")).partition(".")
        if src not in sources or not re.fullmatch(r"[A-Za-z0-9_]+", path or "x"):
            problems.append(f"{tag}.from must be like 'prs.items' naming one of the sources")
        c.update({"from": f"{src}.{path or 'items'}", "max": _clamp_int(b.get("max", 5), 1, 10), "empty": txt("empty", 80)})
    elif t == "countdown":
        try:
            c.update(target=_target(b.get("target")), label=_text(b.get("label"), f"{tag}.label", 60),
                     start=_target(b["start"]) if b.get("start") else "")
        except SpecError as e:
            problems.extend(f"{tag}: {p}" for p in e.problems)
    elif t == "pomodoro":
        pm = [n for n, s in sources.items() if s["type"] == "pomodoro"]
        if not pm:
            problems.append(f"{tag}: a pomodoro block needs a source of type pomodoro")
        c.update(source=b.get("source") if b.get("source") in pm else (pm[0] if pm else ""))
    elif t == "progress":
        c.update(label=txt("label", 60), value=txt("value", 60, required=True), text=txt("text", 80),
                 max=float(b["max"]) if isinstance(b.get("max"), (int, float)) and not isinstance(b.get("max"), bool) and b["max"] > 0 else 100.0)
    elif t == "spark":
        src, _, path = str(b.get("from", "")).partition(".")
        if src not in sources or not path:
            problems.append(f"{tag}.from must be like 'btc.history'")
        c.update({"from": f"{src}.{path}", "label": txt("label", 60)})
    return c


# ================================================================ resolving values

def _fmt(value, spec: str | None) -> str:
    if value is None:
        return "–"
    if not spec:
        if isinstance(value, float):
            return f"{value:,.2f}".rstrip("0").rstrip(".") if abs(value) < 1e6 else f"{value:,.0f}"
        return str(value)
    name, _, arg = spec.partition(":")
    try:
        v = float(value) if name in ("currency", "number", "int", "pct", "signed", "round", "compact") else value
        if name == "currency":
            sym = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥", "INR": "₹"}.get(arg.upper(), arg.upper() + " " if arg else "$")
            return f"{sym}{v:,.2f}" if abs(v) < 1000 else f"{sym}{v:,.0f}"
        if name == "number":
            return f"{v:,.{int(arg or 2)}f}"
        if name == "int":
            return f"{v:,.0f}"
        if name == "round":
            return f"{v:.{int(arg or 0)}f}"
        if name == "pct":
            return f"{v:.{int(arg or 1)}f}%"
        if name == "signed":
            return f"{v:+.{int(arg or 2)}f}"
        if name == "compact":
            for lim, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
                if abs(v) >= lim:
                    return f"{v / lim:.1f}{suf}"
            return f"{v:.0f}"
        if name == "upper":
            return str(value).upper()
        if name == "lower":
            return str(value).lower()
        if name == "title":
            return str(value).title()
    except (TypeError, ValueError):
        return str(value)
    return str(value)


def render_template(s: str, values: dict) -> str:
    def sub(m):
        return _fmt(_dig(values, m.group(1)), m.group(2))
    return TEMPLATE.sub(sub, s)


def _number_of(s: str, values: dict):
    m = TEMPLATE.fullmatch(s.strip())
    v = _dig(values, m.group(1)) if m else None
    try:
        return float(v if m else s)
    except (TypeError, ValueError):
        return None


class Engine:
    """Fetches source values (cached per source settings) and turns specs into card payloads."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self.clock = clock
        self.cache: dict[str, tuple[float, object]] = {}
        self.lock = threading.Lock()
        self.pomo: dict[str, dict] = {}

    # -- pomodoro state machine (survives restarts through the widgets folder)
    def _pomo_path(self, wid):
        return os.path.join(widgets_dir(), f"{wid}.state.json")

    def pomodoro(self, wid: str, conf: dict) -> dict:
        st = self.pomo.get(wid)
        if st is None:
            try:
                st = _load(self._pomo_path(wid))
            except (OSError, ValueError):
                st = {"phase": "work", "running": False, "ends": 0.0, "left": conf["work"] * 60.0, "round": 1}
            self.pomo[wid] = st
        now = self.clock()
        while st["running"] and now >= st["ends"]:  # phases that finished while nobody was looking
            self._next_phase(st, conf, st["ends"])
        total = self._phase_len(st, conf)
        rem = max(0.0, st["ends"] - now) if st["running"] else st["left"]
        return {"phase": st["phase"], "running": st["running"], "ends": st["ends"] if st["running"] else 0,
                "remaining": round(rem), "total": total, "round": st["round"], "cycles": conf["cycles"],
                "label": {"work": "Focus", "short": "Short break", "long": "Long break"}[st["phase"]]}

    @staticmethod
    def _phase_len(st, conf) -> float:
        return conf[st["phase"]] * 60.0

    def _next_phase(self, st, conf, at):
        if st["phase"] == "work":
            st["phase"] = "long" if st["round"] % conf["cycles"] == 0 else "short"
        else:
            st["round"] = 1 if st["phase"] == "long" else st["round"] + 1
            st["phase"] = "work"
        st["ends"] = at + self._phase_len(st, conf)
        st["left"] = self._phase_len(st, conf)

    def pomodoro_op(self, wid: str, conf: dict, op: str) -> None:
        self.pomodoro(wid, conf)
        st, now = self.pomo[wid], self.clock()
        if op == "toggle":
            if st["running"]:
                st.update(running=False, left=max(0.0, st["ends"] - now))
            else:
                st.update(running=True, ends=now + st["left"])
        elif op == "reset":
            self.pomo[wid] = {"phase": "work", "running": False, "ends": 0.0, "left": conf["work"] * 60.0, "round": 1}
        elif op == "skip":
            self._next_phase(st, conf, now)
            st["running"] = False
        else:
            raise SpecError(f"unknown pomodoro action {op!r}")
        try:
            _private_write(self._pomo_path(wid), json.dumps(self.pomo[wid]))
        except OSError:
            pass

    # -- sources
    def values(self, spec: dict) -> tuple[dict, dict]:
        """({source: values}, {source: error text})."""
        vals, errs = {}, {}
        now = self.clock()
        ctx = {"now": now, "pomodoro": lambda conf: self.pomodoro(spec["id"], conf)}
        for name, conf in spec["sources"].items():
            defn = SOURCES[conf["type"]]
            key = json.dumps(conf, sort_keys=True)
            with self.lock:
                hit = self.cache.get(key)
            if hit and defn["ttl"] and now - hit[0] < defn["ttl"]:
                vals[name] = hit[1]
                continue
            try:
                v = defn["fn"](conf, ctx)
                vals[name] = v
                if defn["ttl"]:
                    with self.lock:
                        self.cache[key] = (now, v)
            except Exception as e:  # noqa: BLE001
                if hit:  # a stale value beats a blank widget
                    vals[name] = hit[1]
                errs[name] = (str(e) or e.__class__.__name__)[:100]
        return vals, errs

    def payload(self, spec: dict, mode: str = "placed") -> dict:
        """What the card draws: only plain strings, numbers and lists. The QML never sees a source or a URL."""
        vals, errs = self.values(spec)
        now = self.clock()
        blocks = []
        for b in spec["blocks"]:
            t, o = b["type"], {"type": b["type"]}
            if t == "text":
                o.update(text=render_template(b["text"], vals), size=TEXT_SIZES[b["size"]], bold=b["bold"], align=b["align"])
            elif t == "value":
                trend = _number_of(b["trend"], vals) if b["trend"] else None
                o.update(label=render_template(b["label"], vals), value=render_template(b["value"], vals), sub=render_template(b["sub"], vals),
                         trend=0 if trend is None else (1 if trend > 0 else -1 if trend < 0 else 0))
            elif t == "list":
                src, _, path = b["from"].partition(".")
                rows = _dig(vals.get(src, {}), path) or []
                o["rows"] = [{"title": str(r.get("title", ""))[:120], "sub": str(r.get("sub", ""))[:80]}
                             for r in rows[:b["max"]] if isinstance(r, dict)]
                o["empty"] = render_template(b["empty"], vals) or "Nothing to show"
            elif t == "countdown":
                end = _parse_when(b["target"]).timestamp()
                start = _parse_when(b["start"]).timestamp() if b["start"] else min(now, end) - 1
                o.update(label=b["label"], until=end, start=start)
            elif t == "pomodoro":
                o.update(vals.get(b["source"], {}))
                o["source"] = b["source"]
            elif t == "progress":
                v = _number_of(b["value"], vals)
                o.update(label=render_template(b["label"], vals), text=render_template(b["text"], vals),
                         fraction=0 if v is None else max(0.0, min(1.0, v / b["max"])))
            elif t == "spark":
                src, _, path = b["from"].partition(".")
                pts = [float(x) for x in (_dig(vals.get(src, {}), path) or []) if isinstance(x, (int, float))][:48]
                lo, hi = (min(pts), max(pts)) if pts else (0, 1)
                o.update(label=render_template(b["label"], vals), points=[0.5 if hi == lo else (p - lo) / (hi - lo) for p in pts])
            blocks.append(o)
        out = {"id": spec["id"], "title": spec["title"], "icon": spec["icon"], "accent": spec["accent"], "size": spec["size"],
               "width": round(SIZES[spec["size"]] * spec["scale"]), "scale": spec["scale"], "refresh": spec["refresh"],
               "corner": spec["place"]["corner"], "blocks": blocks, "mode": mode, "error": "; ".join(errs.values())}
        if spec.get("qml"):
            out["data"] = _plain(vals)
            out["qml"] = widget_qml.host_source(spec["qml"], out["data"], now)
        return out


def _plain(v):
    """Values safe to hand to QML: JSON types only."""
    return json.loads(json.dumps(v, default=str))


ENGINE = Engine()

# ================================================================ store

class Store:
    """Placed widgets, one JSON file each in <config>/widgets/. Drafts (not yet placed) live only in memory."""

    def __init__(self, dir_fn: Callable[[], str] = widgets_dir):
        self.dir_fn = dir_fn
        self.draft: dict | None = None
        self.draft_at = 0.0
        self.last: str = ""        # id of the widget the next "make it smaller" refers to
        self.lock = threading.Lock()

    def _path(self, wid: str) -> str:
        return os.path.join(self.dir_fn(), wid + ".json")

    def list(self) -> list[dict]:
        out = []
        try:
            names = sorted(f for f in os.listdir(self.dir_fn()) if f.endswith(".json") and not f.endswith(".state.json"))
        except OSError:
            return []
        for f in names:
            try:
                out.append(validate(_load(os.path.join(self.dir_fn(), f)), keep_id=f[:-5]))
            except (OSError, ValueError, SpecError):
                continue  # a hand-damaged file never stops the others from showing
        return out

    def get(self, ref: str) -> dict | None:
        ref = SLUG.sub("-", ref.lower()).strip("-")
        items = self.list()
        for s in items:
            if s["id"] == ref:
                return s
        for s in items:
            if ref and (ref in s["id"] or ref in SLUG.sub("-", s["title"].lower())):
                return s
        return None

    def save(self, spec: dict) -> dict:
        spec = validate(spec, keep_id=spec.get("id"))
        _private_write(self._path(spec["id"]), json.dumps(spec, indent=1, ensure_ascii=False))
        self.last = spec["id"]
        return spec

    def unique_id(self, base: str) -> str:
        existing = {s["id"] for s in self.list()}
        wid, n = base, 2
        while wid in existing:
            wid, n = f"{base}-{n}", n + 1
        return wid

    def remove(self, wid: str) -> bool:
        for p in (self._path(wid), os.path.join(self.dir_fn(), wid + ".state.json")):
            try:
                os.unlink(p)
            except OSError:
                if p.endswith(f"{wid}.json"):
                    return False
        ENGINE.pomo.pop(wid, None)
        return True


STORE = Store()

# ================================================================ the model

LLM: Callable[[dict], dict] | None = None   # set by nimbusd: takes a JSON-able note, returns a parsed JSON object

PROMPT = """You design small desktop widgets for Nimbus. Reply with ONE JSON object: {"spec": {...}, "say": "one short \
sentence for the user"}. If the request cannot be done with the allowed sources, reply {"spec": null, "say": "why, and \
what you can do instead"}.

SPEC
{"title": str, "icon": a Material Symbols name (e.g. currency_bitcoin, timer, school, merge, thermostat, memory, trending_up),
 "size": "small"|"medium"|"large", "accent": "cyan|violet|blue|green|orange|red|pink|yellow" or "#rrggbb", "scale": 0.6-1.6,
 "refresh": seconds (15-86400, how often values reload), "place": {"corner": "top-left|top-right|bottom-left|bottom-right|center"},
 "sources": {"<name>": {"type": ..., settings}}, "blocks": [...], "qml": optional}

SOURCES (the ONLY way to get data; never write URLs, never write code to fetch anything)
@SOURCES@

BLOCKS (placeholders look like {source.field} or {source.field|format}; formats: currency:USD, number:2, int, round:1,
pct:1, signed:2, compact, upper, lower, title)
 {"type":"text","text":"...","size":"small|body|title|big","bold":bool,"align":"left|center|right"}
 {"type":"value","label":"Bitcoin","value":"{btc.price|currency:USD}","sub":"{btc.change|signed:2}% today","trend":"{btc.change}"}
 {"type":"list","from":"prs.items","max":5,"empty":"No open PRs"}
 {"type":"countdown","label":"Exam","target":"2027-01-15T09:00","start":"optional start date for the bar"}
 {"type":"pomodoro"}  (needs a source of type pomodoro)
 {"type":"progress","label":"CPU","value":"{sys.cpu}","max":100,"text":"{sys.cpu|round:0}%"}
 {"type":"spark","from":"btc.history","label":"24h"}  {"type":"divider"}

Use blocks first. Add "qml" only when blocks cannot show it. QML rules: one root `Item`, children only from Rectangle, Text, \
Row, Column, Grid, Flow, RowLayout, ColumnLayout, Repeater, Gradient, GradientStop; no imports, no signal handlers, no \
functions, no Qt.* except colour helpers; read only `values` (source values, e.g. values.btc.price), `now` (seconds), \
`ui` (ui.ink, ui.dim, ui.cyan, ui.violet, ui.danger). Today is @TODAY@."""

EDIT_PROMPT = PROMPT + """

You are EDITING this widget. Return the complete changed spec, changing only what the user asked. Current spec:
@SPEC@"""


def source_docs() -> str:
    lines = []
    for name, d in SOURCES.items():
        params = ", ".join(sorted(d["params"])) or "no settings"
        lines.append(f' - {name} ({params}): {d["doc"]}')
    return "\n".join(lines)


def _system_prompt(edit_spec=None) -> str:
    base = EDIT_PROMPT if edit_spec else PROMPT
    return (base.replace("@SOURCES@", source_docs()).replace("@TODAY@", dt.date.today().isoformat())
            .replace("@SPEC@", json.dumps(edit_spec) if edit_spec else ""))


def extract_json(text) -> dict:
    """The first JSON object in a model reply, even inside a ```json fence or after chatter."""
    if isinstance(text, dict):
        return text
    s = str(text)
    s = re.sub(r"```(?:json)?", "", s)
    start = s.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                esc = (ch == "\\") and not esc
                if ch == '"' and not esc:
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(s[start:i + 1])
                    except ValueError:
                        break
        start = s.find("{", start + 1)
    raise SpecError("the model did not return JSON")


def ask_model(request: str, edit_spec=None, problems=None) -> dict:
    if LLM is None:
        raise SpecError("no AI is connected to build widgets with")
    note = {"system": _system_prompt(edit_spec), "request": request}
    if problems:
        note["fix_these_problems"] = problems
    return extract_json(LLM(note))


def generate(request: str, edit_spec: dict | None = None, tries: int = 2) -> tuple[dict, str]:
    """Ask the model for a spec, validate it, and give it one chance to fix what the validator found."""
    problems = None
    last: Exception | None = None
    for _ in range(tries):
        reply = ask_model(request, edit_spec, problems)
        if reply.get("spec") is None and "spec" in reply:
            raise SpecError(str(reply.get("say") or "that can't be built with the data Nimbus can reach"))
        raw = reply.get("spec", reply)
        try:
            spec = validate(raw, keep_id=(edit_spec or {}).get("id"))
            return spec, str(reply.get("say") or f"Here's your {spec['title']} widget")[:200]
        except SpecError as e:
            last, problems = e, e.problems
    raise SpecError(last.problems if last else "no spec")  # type: ignore[union-attr]


# ================================================================ voice edits without the model

COLOR_WORDS = {w: c for w, c in PALETTE.items()}
COLOR_WORDS.update({"grey": PALETTE["gray"], "light blue": PALETTE["cyan"], "gold": PALETTE["yellow"]})
SIZE_UP = re.compile(r"\b(bigger|larger|enlarge|expand|grow|increase)\b", re.I)
SIZE_DOWN = re.compile(r"\b(smaller|shrink|compact|reduce|tiny|little)\b", re.I)
SIZE_NAMED = re.compile(r"\b(small|medium|large)\b(?: size)?", re.I)


def _step(size: str, d: int) -> str:
    return SIZE_ORDER[max(0, min(2, SIZE_ORDER.index(size) + d))]


def quick_edit(spec: dict, text: str) -> tuple[dict, list[str]] | None:
    """Simple voice edits done on the PC: smaller/bigger, a colour, where it sits, refresh rate, a new title.
    Returns None when the sentence asks for something else (then the model gets it)."""
    t = " ".join(text.lower().split())
    new, done, rest = json.loads(json.dumps(spec)), [], t
    m = re.search(r"\b(?:rename (?:it |the widget )?(?:to|as)|call it|title (?:it )?)\s+[\"“']?(.+?)[\"”']?$", text.strip(), re.I)
    if m:
        new["title"] = m.group(1).strip()[:60]
        return new, [f"renamed to {new['title']}"]
    if SIZE_UP.search(t):
        if new["size"] == "large":
            new["scale"] = min(1.6, round(new["scale"] + 0.2, 2))
        else:
            new["size"] = _step(new["size"], 1)
        done.append("bigger")
        rest = SIZE_UP.sub("", rest)
    elif SIZE_DOWN.search(t):
        if new["size"] == "small":
            new["scale"] = max(0.6, round(new["scale"] - 0.2, 2))
        else:
            new["size"] = _step(new["size"], -1)
        done.append("smaller")
        rest = SIZE_DOWN.sub("", rest)
    else:
        m = SIZE_NAMED.search(t)
        if m and re.search(r"\b(make|set|resize|change)\b", t):
            new["size"], done = m.group(1), done + [m.group(1)]
            rest = SIZE_NAMED.sub("", rest)
    for word in sorted(COLOR_WORDS, key=len, reverse=True):
        if re.search(rf"\b{word}\b", t) and not re.search(rf"{word}\s+(?:widget|one)\b", t):
            new["accent"] = COLOR_WORDS[word]
            done.append(word)
            rest = re.sub(rf"\b{word}\b", "", rest)
            break
    m = re.search(r"\b(top|bottom)[ -](left|right)\b|\b(center|middle)\b", t)
    if m and re.search(r"\b(move|put|place|pin|corner|to the|in the|at the)\b", t):
        new["place"] = {"corner": f"{m.group(1)}-{m.group(2)}" if m.group(1) else "center"}
        done.append(new["place"]["corner"].replace("-", " "))
        rest = rest.replace(m.group(0), "")
    m = re.search(r"\b(?:every|each)\s+(\d+)\s*(second|sec|minute|min|hour)s?\b", t)
    if m:
        n = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)[0]]
        new["refresh"] = max(15, min(86400, n))
        done.append(f"refresh every {m.group(1)} {m.group(2)}")
        rest = rest.replace(m.group(0), "")
    leftovers = re.sub(r"\b(make|it|the|widget|that|this|and|a|bit|little|more|please|then|also|to|be|set|turn|change|its|colou?r|"
                       r"size|move|put|place|pin|corner|in|at|on|update|every|refresh|looks?|one)\b|[,.!]", " ", rest).split()
    if not done or leftovers:
        return None
    return new, done


# ================================================================ commands (called from quick.py)

RECENT_SECS = 900


def recent() -> str:
    """Id of the widget that "make it smaller" would refer to: the draft or last placed one, if touched recently."""
    if time.time() - STORE.draft_at > RECENT_SECS:
        return ""
    return STORE.draft["id"] if STORE.draft else STORE.last


def card_for(items: list[dict], mode: str, say: str = "") -> dict:
    return {"type": "widget", "mode": mode, "say": say, "items": [ENGINE.payload(s, mode) for s in items],
            "id": items[0]["id"] if len(items) == 1 else "widgets"}


def command(a: dict, emit: Callable) -> str:
    """The handler for quick.run's {"do": "widget", "op": ...}. Raises ValueError for things worth telling the user."""
    op = a.get("op")
    try:
        if op == "new":
            emit("status", "Designing your widget…")
            spec, say = generate(a["text"])
            spec["id"] = STORE.unique_id(spec["id"])
            STORE.draft, STORE.draft_at, STORE.last = spec, time.time(), spec["id"]
            emit("card", card_for([spec], "preview"))
            emit("say", say + ". Say place it, or tell me what to change.")
            return say
        if op == "edit":
            target, ref = _edit_target(a.get("ref", ""))
            fast = quick_edit(target, a["text"])
            if fast:
                spec, done = fast
                say = "Done: " + ", ".join(done)
            else:
                spec, say = generate(a["text"], edit_spec=target)
            spec = _store_change(spec, ref)
            emit("card", card_for([spec], "preview" if STORE.draft and STORE.draft["id"] == spec["id"] else "placed"))
            emit("say", say)
            return say
        if op == "place":
            if not STORE.draft:
                raise ValueError("There's no new widget waiting to be placed")
            spec = STORE.save(STORE.draft)
            corner = a.get("corner")
            if corner in CORNERS:
                spec["place"] = {"corner": corner}
                spec = STORE.save(spec)
            STORE.draft, STORE.draft_at = None, time.time()
            emit("card", card_for([spec], "placed"))
            emit("say", f"Placed in the {spec['place']['corner'].replace('-', ' ')}")
            return "placed"
        if op == "discard":
            STORE.draft = None
            emit("card", {"type": "cancelled", "id": ""})
            emit("say", "Dropped the draft")
            return "discarded"
        if op == "show":
            items = STORE.list()
            STORE.draft_at = time.time()
            if not items:
                raise ValueError("You have no widgets yet. Say make me a widget that shows something.")
            emit("card", card_for(items, "placed"))
            return f"{len(items)} widget{'s' * (len(items) != 1)}"
        if op == "remove":
            s = STORE.get(a.get("ref", "")) or (STORE.draft if STORE.draft and not a.get("ref") else None)
            if not s:
                raise ValueError("I couldn't find that widget")
            emit("card", {**card_for([s], "confirm_remove"), "say": f"Remove the {s['title']} widget?"})
            emit("say", f"Remove the {s['title']} widget? Press Remove to confirm.")
            return "asked"
    except SpecError as e:
        raise ValueError("I couldn't build that widget: " + "; ".join(e.problems[:3]))
    raise ValueError(f"unknown widget command {op}")


def _edit_target(ref: str) -> tuple[dict, str]:
    if STORE.draft and (not ref or ref in STORE.draft["id"] or ref.lower() in STORE.draft["title"].lower()):
        return STORE.draft, ""
    s = STORE.get(ref) if ref else (STORE.get(STORE.last) if STORE.last else None)
    if not s:
        raise ValueError("Which widget? Say its name, like make the bitcoin widget smaller.")
    return s, s["id"]


def _store_change(spec: dict, ref: str) -> dict:
    spec = validate(spec, keep_id=spec["id"])
    if ref:
        STORE.save(spec)
        STORE.last = spec["id"]
    else:
        STORE.draft = spec
    STORE.draft_at = time.time()
    return spec


def card_action(what: str, arg, emit: Callable) -> bool:
    """Buttons on the widget card. Returns True when handled."""
    if not what.startswith("widget_"):
        return False
    arg = arg if isinstance(arg, dict) else {"id": str(arg or "")}
    wid = str(arg.get("id", ""))
    try:
        if what == "widget_place":
            command({"op": "place"}, emit)
        elif what == "widget_discard":
            command({"op": "discard"}, emit)
        elif what == "widget_remove":
            command({"op": "remove", "ref": wid}, emit)
        elif what == "widget_remove_yes":  # the user pressed Remove on the confirm card
            if STORE.remove(wid):
                emit("card", {"type": "cancelled", "id": wid})
                emit("say", "Widget removed")
        elif what == "widget_poll":
            s = STORE.draft if STORE.draft and STORE.draft["id"] == wid else STORE.get(wid)
            if s:
                emit("card", card_for([s], str(arg.get("mode", "placed"))))
        elif what == "widget_pomodoro":
            s = STORE.draft if STORE.draft and STORE.draft["id"] == wid else STORE.get(wid)
            if s:
                conf = next(c for c in s["sources"].values() if c["type"] == "pomodoro")
                ENGINE.pomodoro_op(s["id"], conf, str(arg.get("op", "toggle")))
                emit("card", card_for([s], str(arg.get("mode", "placed"))))
        else:
            return False
    except (ValueError, StopIteration) as e:
        emit("say", str(e) or "That widget has no timer")
    return True


# ================================================================ rules for quick.py

NEW_RX = re.compile(r"^(?:(?:make|create|build|generate|design|add|give|get|show|i want|i need)\s+(?:me\s+)?(?:a|an|another|new|some)\b.*\bwidget\b"
                    r"|(?:make|create|build|generate|design)\s+(?:me\s+)?widget\b)", re.I)
EDIT_RX = re.compile(r"^(?:make|set|turn|change|move|put|place|pin|resize|shrink|enlarge|rename|call|refresh|update)\b(.*)$", re.I)
NAMED_EDIT = re.compile(r"^(?:make|set|turn|change|move|put|resize|shrink|enlarge|rename|call)\s+(?:the\s+|my\s+)?(.+?)\s+widget\s+(.+)$", re.I)
PLACE_RX = re.compile(r"^(?:place|keep|pin|save|put)\s+(?:it|that|this|the widget)(?:\s+(?:in|at|on|to)\s+(?:the\s+)?(top|bottom)[ -](left|right|center)(?:\s+corner)?)?$|"
                      r"^(?:looks good|that'?s good|keep it|place it)$", re.I)
SHOW_RX = re.compile(r"^(?:show|open|list|bring up)\s+(?:me\s+)?(?:all\s+)?my\s+widgets?$|^(?:what|which)\s+widgets\b.*$", re.I)
REMOVE_RX = re.compile(r"^(?:remove|delete|get rid of)\s+(?:the\s+|my\s+)?(?:(.+?)\s+)?widget$|^(?:remove|delete)\s+(?:the\s+)?widget\s+(.+)$", re.I)
DISCARD_RX = re.compile(r"^(?:discard|cancel|drop|forget|scrap)\s+(?:it|that|the widget|the draft|this)$", re.I)


def match(t: str) -> dict | None:
    """Turn a sentence into a widget command, or None. Only fires on sentences that really are about widgets, or on
    short edit phrases while a widget was just shown ("make it smaller and blue")."""
    t = t.strip()
    if SHOW_RX.match(t):
        return {"do": "widget", "op": "show"}
    m = REMOVE_RX.match(t)
    if m:
        return {"do": "widget", "op": "remove", "ref": (m.group(1) or m.group(2) or "").strip()}
    live = recent()
    if live and DISCARD_RX.match(t) and STORE.draft:
        return {"do": "widget", "op": "discard"}
    if live and STORE.draft and PLACE_RX.match(t):
        m = PLACE_RX.match(t)
        corner = f"{m.group(1).lower()}-{m.group(2).lower()}" if m.group(1) else None
        return {"do": "widget", "op": "place", "corner": "center" if corner and corner.endswith("center") else corner}
    if NEW_RX.match(t):
        return {"do": "widget", "op": "new", "text": t}
    m = NAMED_EDIT.match(t)
    if m:
        return {"do": "widget", "op": "edit", "ref": m.group(1).strip(), "text": t}
    if live and EDIT_RX.match(t) and len(t.split()) <= 14:
        # "set a timer", "call mum", "turn off wifi" are not about the widget just shown: it must be referred to
        # ("make it smaller", "change that to blue") or be an edit that is done locally ("make it bigger")
        target = STORE.draft or STORE.get(live)
        if re.search(r"\b(it|that|this|widget)\b", t, re.I) or (target and quick_edit(target, t)):
            return {"do": "widget", "op": "edit", "ref": "", "text": t}
    return None
