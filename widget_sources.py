"""Data sources for Nimbus widgets: what a widget can bind to.

Each source is a small function that returns a plain dict. All the OS-specific parts live behind the adapters at the
top (cpu, memory, battery, disk, ...), so the same widget works on Linux and Windows, and on macOS as far as psutil
reaches. Nothing here blocks for long: a source that fails returns {"ok": False, "error": "..."} and the widget keeps
showing its last good values.

Sources: clock, system, media, timers, calendar, notes, http_json (see docs/widgets.md for the fields of each).
"""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

WIN = sys.platform.startswith("win")
HOME = os.path.expanduser("~")
UA = {"User-Agent": "Nimbus desktop assistant (widget)"}
MAX_BODY = 512 * 1024
SOURCE_TYPES = ("clock", "system", "media", "timers", "calendar", "notes", "http_json")
# default seconds between samples, and the least a spec may ask for
EVERY = {"clock": (1, 1), "system": (2, 1), "media": (2, 1), "timers": (1, 1), "calendar": (300, 30),
         "notes": (30, 2), "http_json": (60, 10)}


class NeedsApproval(Exception):
    """An http_json source wants a private (LAN or localhost) address: the user has to say yes once."""

    def __init__(self, host: str, secret: bool = False) -> None:
        super().__init__(host)
        self.host = host
        self.secret = secret  # the request would carry one of the user's stored secrets


# ================================================================ OS adapters (each degrades to None)

_cpu_prev: tuple[float, float] | None = None
_cpu_lock = threading.Lock()


def cpu_percent() -> int | None:
    global _cpu_prev
    try:
        import psutil
        return round(psutil.cpu_percent(interval=None))
    except Exception:  # noqa: BLE001
        pass
    try:
        v = list(map(int, open("/proc/stat", encoding="utf-8").readline().split()[1:]))
    except (OSError, ValueError):
        return None
    total, idle = float(sum(v)), float(v[3] + v[4])
    with _cpu_lock:
        prev, _cpu_prev = _cpu_prev, (total, idle)
    if not prev or total <= prev[0]:
        return None
    return round(100 * (1 - (idle - prev[1]) / (total - prev[0])))


def memory() -> tuple[float, float] | None:
    """(used_bytes, total_bytes)."""
    try:
        import psutil
        m = psutil.virtual_memory()
        return float(m.total - m.available), float(m.total)
    except Exception:  # noqa: BLE001
        pass
    try:
        mem = dict(re.findall(r"^(\w+):\s+(\d+)", open("/proc/meminfo", encoding="utf-8").read(), re.M))
        tot, av = int(mem["MemTotal"]) * 1024, int(mem["MemAvailable"]) * 1024
        return float(tot - av), float(tot)
    except (OSError, KeyError, ValueError):
        return None


def disk(path: str = HOME) -> tuple[float, float] | None:
    """(used_bytes, total_bytes) of the disk holding `path`."""
    try:
        du = shutil.disk_usage(path)
        return float(du.used), float(du.total)
    except OSError:
        return None


def battery() -> dict | None:
    try:
        import psutil
        b = psutil.sensors_battery()
        if b is not None:
            return {"pct": round(b.percent), "charging": bool(b.power_plugged)}
    except Exception:  # noqa: BLE001
        pass
    base = "/sys/class/power_supply"
    try:
        for d in sorted(os.listdir(base)):
            if d.startswith("BAT"):
                rd = lambda k: open(os.path.join(base, d, k), encoding="utf-8").read().strip()  # noqa: E731
                return {"pct": int(rd("capacity")), "charging": rd("status") in ("Charging", "Full")}
    except (OSError, ValueError):
        pass
    return None


def gpu() -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    import subprocess
    try:
        out = subprocess.run([exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3,
                             creationflags=0x08000000 if WIN else 0, encoding="utf-8").stdout
        name, util, used, total = [x.strip() for x in out.splitlines()[0].split(",")]
        return {"name": name.replace("NVIDIA GeForce ", ""), "util": int(util), "used_mb": int(used), "total_mb": int(total)}
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


# ================================================================ sources

def clock(params: dict, _ctx: "Context") -> dict:
    now = time.time()
    tz = params.get("tz")
    if tz:
        try:
            from zoneinfo import ZoneInfo
            d = dt.datetime.fromtimestamp(now, ZoneInfo(str(tz)))
        except Exception:  # noqa: BLE001  (no tz database on Windows without tzdata, or a bad name)
            d = dt.datetime.fromtimestamp(now)
    else:
        d = dt.datetime.fromtimestamp(now)
    h12 = (d.hour % 12) or 12
    return {"ok": True, "ts": now, "hour": d.hour, "minute": d.minute, "second": d.second,
            "time": f"{d.hour:02d}:{d.minute:02d}", "time12": f"{h12}:{d.minute:02d}", "ampm": "AM" if d.hour < 12 else "PM",
            "seconds": f"{d.second:02d}", "weekday": d.strftime("%A"), "weekday_short": d.strftime("%a"),
            "month": d.strftime("%B"), "month_short": d.strftime("%b"), "day": d.day, "year": d.year,
            "date": f"{d.strftime('%a')} {d.day} {d.strftime('%b')}", "iso": d.strftime("%Y-%m-%d")}


def system(_params: dict, _ctx: "Context") -> dict:
    out: dict = {"ok": True}
    c = cpu_percent()
    if c is not None:
        out["cpu"] = c
    m = memory()
    if m:
        out.update(ram=round(100 * m[0] / m[1]) if m[1] else 0, ram_used_gb=round(m[0] / 2**30, 1),
                   ram_total_gb=round(m[1] / 2**30, 1))
    d = disk()
    if d:
        out.update(disk=round(100 * d[0] / d[1]) if d[1] else 0, disk_free_gb=round((d[1] - d[0]) / 2**30))
    b = battery()
    if b:
        out.update(battery=b["pct"], charging=b["charging"], has_battery=True)
    else:
        out["has_battery"] = False
    g = gpu()
    if g:
        out.update(gpu=g["util"], gpu_name=g["name"], gpu_mem=round(100 * g["used_mb"] / g["total_mb"]) if g["total_mb"] else 0,
                   gpu_used_gb=round(g["used_mb"] / 1024, 1), gpu_total_gb=round(g["total_mb"] / 1024))
    return out


def media(_params: dict, ctx: "Context") -> dict:
    try:
        card = ctx.now_playing()["card"]
    except Exception:  # noqa: BLE001  (nothing is playing, or the player went away)
        return {"ok": True, "active": False, "playing": False, "title": "", "artist": "", "art": "", "pos": 0, "len": 0,
                "progress": 0}
    ln = float(card.get("len") or 0)
    pos = float(card.get("pos") or 0)
    return {"ok": True, "active": True, "playing": bool(card.get("playing")), "title": card.get("title") or "",
            "artist": card.get("artist") or "", "art": card.get("art") or "", "pos": pos, "len": ln,
            "progress": round(pos / ln, 4) if ln else 0, "player": card.get("player") or ""}


def timers(_params: dict, ctx: "Context") -> dict:
    now = time.time()
    items = []
    for t in sorted(ctx.timer_items(), key=lambda t: t.get("at", 0)):
        total = max(1.0, float(t.get("at", now)) - float(t.get("start", now)))
        left = max(0.0, float(t.get("at", now)) - now)
        items.append({"id": t.get("id", ""), "kind": t.get("kind", "timer"), "label": t.get("label") or t.get("kind", "timer").title(),
                      "at": t.get("at"), "remaining": round(left), "total": round(total),
                      "progress": round(1 - left / total, 4)})
    return {"ok": True, "items": items, "count": len(items), "next": items[0] if items else {},
            "next_remaining": items[0]["remaining"] if items else 0}


def calendar(params: dict, ctx: "Context") -> dict:
    days = max(1, min(int(params.get("days", 1) or 1), 31))
    limit = max(1, min(int(params.get("limit", 5) or 5), 20))
    start = dt.datetime.now()
    try:
        evs = ctx.calendar_events(start.replace(hour=0, minute=0, second=0, microsecond=0), start + dt.timedelta(days=days))
    except Exception as e:  # noqa: BLE001
        if e.__class__.__name__ == "NotSetUp":
            return {"ok": False, "configured": False, "error": "Calendar is not set up yet: say \"set up my calendar\"",
                    "items": [], "count": 0}
        raise
    now = dt.datetime.now()
    items = []
    for e in evs:
        if e["end"] < now and not e["all_day"]:
            continue
        s = e["start"]
        items.append({"title": e["title"], "start": s.timestamp(), "end": e["end"].timestamp(), "all_day": e["all_day"],
                      "where": e.get("where", ""), "today": s.date() == now.date(),
                      "when": "All day" if e["all_day"] else f"{(s.hour % 12) or 12}:{s.minute:02d} {'AM' if s.hour < 12 else 'PM'}"})
    items = items[:limit]
    return {"ok": True, "configured": True, "items": items, "count": len(items), "next": items[0] if items else {}}


def notes(params: dict, ctx: "Context") -> dict:
    limit = max(1, min(int(params.get("limit", 5) or 5), 30))
    items = list(ctx.read_notes(limit))
    return {"ok": True, "items": items, "count": len(items), "latest": items[0] if items else ""}


# ---------------------------------------------------------------- http_json

def _private(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return True
    return False


def check_url(url: str, approved: set[str]) -> None:
    """http(s) only; a private address (LAN, localhost, link-local) only for hosts the user approved."""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("only http(s) addresses are allowed")
    if u.username or u.password:
        raise ValueError("put credentials in a header (\"${secret:NAME}\"), not in the address")
    if _private(u.hostname) and u.hostname.lower() not in approved:
        raise NeedsApproval(u.hostname.lower())


_REDIRECTS = None


def _make_redirects():
    """The redirect handler class, built on first use: urllib.request loads lazily at start-up (lazyboot)."""
    global _REDIRECTS
    if _REDIRECTS is None:
        class _Redirects(urllib.request.HTTPRedirectHandler):
            def __init__(self, approved: set[str]) -> None:
                self.approved = approved

            def redirect_request(self, req, fp, code, msg, headers, newurl):
                check_url(newurl, self.approved)
                new = super().redirect_request(req, fp, code, msg, headers, newurl)
                if new is not None and urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
                    for h in (new.headers, new.unredirected_hdrs):  # never carry a token (or cookie) over to another host
                        for k in list(h):
                            if k.lower() != "user-agent":
                                del h[k]
                return new
        _REDIRECTS = _Redirects
    return _REDIRECTS


def __getattr__(name):  # src._Redirects keeps working for callers and tests
    if name == "_Redirects":
        return _make_redirects()
    raise AttributeError(name)


def fetch(url: str, *, method: str = "GET", headers: dict | None = None, body: bytes | None = None,
          timeout: float = 8, approved: set[str] | None = None, opener=None, has_secret: bool = False) -> bytes:
    approved = approved or set()
    check_url(url, approved)
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if has_secret and host not in approved:  # a stored secret only goes to a host the user said yes to
        raise NeedsApproval(host, secret=True)
    req = urllib.request.Request(url, data=body, method=method, headers={**UA, **(headers or {})})
    op = opener or urllib.request.build_opener(_make_redirects()(approved))
    with op.open(req, timeout=min(float(timeout), 15)) as r:
        data = r.read(MAX_BODY + 1)
    if len(data) > MAX_BODY:
        raise ValueError("the response is larger than 512 KB")
    return data


def pick_path(doc, path: str):
    cur = doc
    for p in re.findall(r"[^.\[\]]+", path):
        if isinstance(cur, dict):
            cur = cur.get(p)
        elif isinstance(cur, list):
            try:
                cur = cur[int(p)]
            except (ValueError, IndexError):
                return None
        else:
            return None
        if cur is None:
            return None
    return cur


def uses_secret(headers) -> bool:
    return any("${secret:" in str(v) for v in (headers or {}).values()) if isinstance(headers, dict) else False


def http_json(params: dict, ctx: "Context") -> dict:
    raw = fetch(str(params["url"]), headers=ctx.headers(params.get("headers") or {}), timeout=float(params.get("timeout", 8)),
                approved=ctx.approved_hosts, opener=ctx.opener, has_secret=uses_secret(params.get("headers")))
    doc = json.loads(raw.decode("utf-8", "replace"))
    out: dict = {"ok": True, "json": doc, "fetched": time.time()}
    for name, path in (params.get("pick") or {}).items():
        if name not in ("ok", "json", "fetched", "error"):
            out[name] = pick_path(doc, str(path))
    return out


# ================================================================ context + dispatch

class Context:
    """What the sources need from the rest of Nimbus. Tests give it fakes; the daemon gives it quick/integrations."""

    def __init__(self, *, now_playing=None, timer_items=None, calendar_events=None, read_notes=None,
                 secrets=None, secret_names=None, approved_hosts=None, opener=None) -> None:
        self._now_playing, self._timer_items = now_playing, timer_items
        self._calendar_events, self._read_notes = calendar_events, read_notes
        self.secrets = secrets or (lambda name: None)
        self.secret_names = secret_names or (lambda: [])
        self.approved_hosts: set[str] = approved_hosts if approved_hosts is not None else set()
        self.opener = opener

    def now_playing(self) -> dict:
        if self._now_playing:
            return self._now_playing()
        import quick
        return quick.now_playing()

    def timer_items(self) -> list[dict]:
        if self._timer_items:
            return self._timer_items()
        import quick
        with quick.TIMERS.lock:
            return list(quick.TIMERS.items)

    def calendar_events(self, start, end) -> list[dict]:
        if self._calendar_events:
            return self._calendar_events(start, end)
        import integrations
        return integrations.events(start, end)

    def read_notes(self, n: int) -> list[str]:
        if self._read_notes:
            return self._read_notes(n)
        import quick
        return quick.read_notes(n)

    def headers(self, raw: dict) -> dict:
        """Header values may hold ${secret:NAME}; a missing secret fails the fetch instead of sending a blank."""
        out = {}
        for k, v in raw.items():
            def sub(m):
                val = self.secrets(m.group(1))
                if val is None:
                    raise ValueError(f"secret {m.group(1)!r} is not set")
                return val
            out[str(k)] = re.sub(r"\$\{secret:([A-Za-z0-9_.-]{1,40})\}", sub, str(v))
        return out


SOURCES = {"clock": clock, "system": system, "media": media, "timers": timers, "calendar": calendar, "notes": notes,
           "http_json": http_json}


def sample(stype: str, params: dict, ctx: Context) -> dict:
    """One sample of a source. Errors are returned as data ({"ok": False, "error": ...}) except NeedsApproval."""
    fn = SOURCES.get(stype)
    if not fn:
        return {"ok": False, "error": f"unknown source type {stype!r}"}
    try:
        return fn(params, ctx)
    except NeedsApproval:
        raise
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}"}
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
        return {"ok": False, "error": _scrub(str(e) or e.__class__.__name__, ctx)}
    except Exception as e:  # noqa: BLE001  (one broken source must never take the daemon down)
        return {"ok": False, "error": _scrub(f"{e.__class__.__name__}: {e}", ctx)}


def _scrub(text: str, ctx: Context) -> str:
    """Never let a secret value reach an event or a log line through an error message."""
    try:
        for name in ctx.secret_names():
            v = ctx.secrets(name)
            if v and len(v) >= 4:
                text = text.replace(v, "***")
    except Exception:  # noqa: BLE001
        pass
    return text[:200]
