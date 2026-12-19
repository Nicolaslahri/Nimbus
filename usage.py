"""Token and cost meter: what each task, day and month cost, per provider.

Every model call reports its token counts here (Claude CLI stream-json `usage`, OpenAI-style `usage` from the API
brains). Cost is an estimate from a small price table (per million tokens, overridable in config.json under
"usage": {"prices": {"model-prefix": [in, out, cache_read, cache_write]}}). Local and LAN models count as free;
a model with no known price counts tokens but no cost and is flagged "unpriced".

Events are appended to usage.jsonl (one JSON object per call) in the Nimbus config folder, chmod 600. Budgets live
next to it in usage-budget.json. Nothing here blocks or spends anything: crossing a budget only raises an alert.
"""
from __future__ import annotations

import ipaddress
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

WIN = sys.platform.startswith("win")
KEEP_DAYS = 400
WARN_PCT = 80

# USD per million tokens: input, output, cache read, cache write. Estimates; the user can override in config.json.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus": (5.0, 25.0, 0.5, 6.25),
    "claude-sonnet": (3.0, 15.0, 0.3, 3.75),
    "claude-haiku": (1.0, 5.0, 0.1, 1.25),
    "gpt-5": (1.25, 10.0, 0.125, 1.25),
    "gpt-4o": (2.5, 10.0, 1.25, 2.5),
    "gemini": (1.25, 10.0, 0.31, 1.25),
    "deepseek": (0.28, 0.42, 0.028, 0.28),
}


def data_dir() -> str:
    """The Nimbus config folder: %APPDATA%\\nimbus on Windows, $XDG_CONFIG_HOME/nimbus elsewhere (macOS included)."""
    override = os.environ.get("NIMBUS_USAGE_DIR")
    if override:
        return override
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def is_local_url(url: str) -> bool:
    """True for localhost, loopback, private LAN addresses and .local / .home names: a model we run ourselves."""
    try:
        host = (urlparse(url if "//" in url else "//" + url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".home", ".lan", ".internal")):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host  # a bare hostname on the LAN
    return ip.is_loopback or ip.is_private or ip.is_link_local


def price_for(model: str, overrides: dict | None = None) -> tuple[float, float, float, float] | None:
    """Longest matching model-name prefix (OpenRouter-style "vendor/" prefixes ignored), or None when unknown."""
    name = (model or "").lower().split("/")[-1]
    table = {k.lower(): tuple(v) for k, v in PRICES.items()}
    for k, v in (overrides.items() if isinstance(overrides, dict) else ()):
        try:
            vals = [float(x) for x in v]
            table[k.lower()] = tuple((vals + [0.0, 0.0, 0.0, 0.0])[:4])
        except (TypeError, ValueError):
            continue
    best = None
    for k in table:
        if name.startswith(k) and (best is None or len(k) > len(best)):
            best = k
    return table[best] if best else None


def estimate_cost(model: str, tin: int, tout: int, cache_read: int = 0, cache_write: int = 0,
                  overrides: dict | None = None, free: bool = False) -> tuple[float, bool]:
    """(USD, priced). Free models are priced at zero."""
    if free:
        return 0.0, True
    p = price_for(model, overrides)
    if p is None:
        return 0.0, False
    return (tin * p[0] + tout * p[1] + cache_read * p[2] + cache_write * p[3]) / 1_000_000, True


def from_claude_result(o: dict) -> dict:
    """Token counts from a Claude CLI stream-json `result` message."""
    u = o.get("usage") or {}
    return {"tin": int(u.get("input_tokens") or 0), "tout": int(u.get("output_tokens") or 0),
            "cache_read": int(u.get("cache_read_input_tokens") or 0),
            "cache_write": int(u.get("cache_creation_input_tokens") or 0)}


def from_openai_usage(u: dict | None) -> dict | None:
    """Token counts from an OpenAI-style `usage` object (also Anthropic-style names), or None when absent."""
    if not isinstance(u, dict) or not u:
        return None
    tin = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
    tout = int(u.get("completion_tokens") or u.get("output_tokens") or 0)
    cached = int(((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or u.get("cache_read_input_tokens") or 0)
    if not (tin or tout):
        return None
    return {"tin": max(0, tin - cached), "tout": tout, "cache_read": cached, "cache_write": 0}


def rough_tokens(messages: list) -> int:
    """About 4 characters a token over the text of chat messages; images are not counted."""
    n = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            n += len(c)
        elif isinstance(c, list):
            n += sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
    return n // 4


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _write_private(path: str, text: str) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(tmp, 0o600)  # a no-op for the owner-only profile on Windows
    except OSError:
        pass
    os.replace(tmp, path)


class Tracker:
    def __init__(self, folder: str | None = None, clock=time.time) -> None:
        self.dir = folder or data_dir()
        self.events_path = os.path.join(self.dir, "usage.jsonl")
        self.budget_path = os.path.join(self.dir, "usage-budget.json")
        self.clock = clock
        self.lock = threading.RLock()
        self.events: list[dict] = []
        self.task_id = ""
        self.overrides: dict = {}
        self.on_change = None   # callable(summary)
        self.on_alert = None    # callable(message)
        self.budget = {"daily_usd": 0.0, "monthly_usd": 0.0, "alerted": []}
        self._load()

    # ---- storage
    def _load(self) -> None:
        cutoff = self.clock() - KEEP_DAYS * 86400
        kept, dropped = [], 0
        try:
            with open(self.events_path, encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                        float(e["ts"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    if e["ts"] >= cutoff:
                        kept.append(e)
                    else:
                        dropped += 1
        except OSError:
            pass
        self.events = kept
        if dropped:
            try:
                _write_private(self.events_path, "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in kept))
            except OSError:
                pass
        try:
            with open(self.budget_path, encoding="utf-8") as f:
                b = json.load(f)
            for k in ("daily_usd", "monthly_usd"):
                self.budget[k] = max(0.0, float(b.get(k) or 0))
            self.budget["alerted"] = [str(x) for x in b.get("alerted", [])][-40:]
        except (OSError, ValueError, TypeError):
            pass

    def _append(self, e: dict) -> None:
        try:
            os.makedirs(self.dir, exist_ok=True)
            new = not os.path.exists(self.events_path)
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
            if new:
                try:
                    os.chmod(self.events_path, 0o600)
                except OSError:
                    pass
        except OSError:
            pass  # a read-only profile must never break a task

    def _save_budget(self) -> None:
        try:
            os.makedirs(self.dir, exist_ok=True)
            _write_private(self.budget_path, json.dumps(self.budget, indent=1))
        except OSError:
            pass

    # ---- recording
    def set_task(self, task_id: str) -> None:
        self.task_id = task_id

    def record(self, provider: str, model: str, tokens: dict | None, free: bool = False,
               reported_cost: float | None = None) -> dict | None:
        """Add one model call. `tokens` has tin/tout/cache_read/cache_write; None or all zero records nothing."""
        if not tokens or not any(tokens.get(k) for k in ("tin", "tout", "cache_read", "cache_write")):
            return None
        tin, tout = int(tokens.get("tin", 0)), int(tokens.get("tout", 0))
        cr, cw = int(tokens.get("cache_read", 0)), int(tokens.get("cache_write", 0))
        cost, priced = estimate_cost(model, tin, tout, cr, cw, self.overrides, free)
        if not priced and reported_cost is not None:
            cost, priced = float(reported_cost), True
        e = {"ts": self.clock(), "task": self.task_id, "provider": provider or "unknown", "model": model,
             "tin": tin, "tout": tout, "cr": cr, "cw": cw, "cost": round(cost, 6), "free": bool(free),
             "priced": priced}
        with self.lock:
            self.events.append(e)
            self._append(e)
            alerts = self._check_budget()
            summary = self.summary() if self.on_change else None
        if self.on_change:
            try:
                self.on_change(summary)
            except Exception:  # noqa: BLE001
                pass
        for msg in alerts:
            if self.on_alert:
                try:
                    self.on_alert(msg)
                except Exception:  # noqa: BLE001
                    pass
        return e

    # ---- budgets
    def set_budget(self, daily: float | None = None, monthly: float | None = None) -> dict:
        def clean(v: float) -> float:
            return v if 0.0 < v < 1e9 else 0.0  # negative, NaN and infinite mean "off"

        with self.lock:
            before = (self.budget["daily_usd"], self.budget["monthly_usd"])
            if daily is not None:
                self.budget["daily_usd"] = clean(float(daily))
            if monthly is not None:
                self.budget["monthly_usd"] = clean(float(monthly))
            if (self.budget["daily_usd"], self.budget["monthly_usd"]) != before:
                self.budget["alerted"] = []  # a new limit starts fresh; re-saving the same one must not repeat alerts
                self._save_budget()
        return {"daily_usd": self.budget["daily_usd"], "monthly_usd": self.budget["monthly_usd"]}

    def _check_budget(self) -> list[str]:
        now = self.clock()
        day_key, month_key = _day(now), _day(now)[:7]
        msgs = []
        for kind, limit, key, spent in (("daily", self.budget["daily_usd"], day_key, self._cost_since(day_key)),
                                         ("monthly", self.budget["monthly_usd"], month_key, self._cost_since(month_key))):
            if limit <= 0:
                continue
            for level, frac, text in (("over", 1.0, "over"), ("warn", WARN_PCT / 100, "at %d%% of" % WARN_PCT)):
                tag = f"{kind}:{key}:{level}"
                if spent >= limit * frac and tag not in self.budget["alerted"]:
                    self.budget["alerted"] = (self.budget["alerted"] + [tag])[-40:]
                    if level == "over":  # no separate warning once it is over
                        self.budget["alerted"] = list(dict.fromkeys(self.budget["alerted"] + [f"{kind}:{key}:warn"]))
                    msgs.append(f"Nimbus usage: {kind} spend ${spent:.2f} is {text} the ${limit:.2f} budget")
                    break
        if msgs:
            self._save_budget()
        return msgs

    def _cost_since(self, prefix: str) -> float:
        return sum(e["cost"] for e in self.events if _day(e["ts"]).startswith(prefix))

    # ---- reporting
    @staticmethod
    def _add(acc: dict, e: dict) -> None:
        acc["tokens"] += e["tin"] + e["tout"] + e.get("cr", 0) + e.get("cw", 0)
        acc["cost"] += e["cost"]
        acc["calls"] += 1
        if not e.get("priced", True):
            acc["unpriced"] += 1

    @staticmethod
    def _zero() -> dict:
        return {"tokens": 0, "cost": 0.0, "calls": 0, "unpriced": 0}

    def summary(self, days: int = 14) -> dict:
        now = self.clock()
        today, month = _day(now), _day(now)[:7]
        t, d, m = self._zero(), self._zero(), self._zero()
        providers: dict[str, dict] = {}
        series = {(datetime.fromtimestamp(now) - timedelta(days=i)).strftime("%Y-%m-%d"): self._zero()
                  for i in range(days - 1, -1, -1)}
        for e in self.events:
            day = _day(e["ts"])
            if self.task_id and e.get("task") == self.task_id:
                self._add(t, e)
            if day == today:
                self._add(d, e)
            if day.startswith(month):
                self._add(m, e)
                p = providers.setdefault(e["provider"], self._zero())
                self._add(p, e)
            if day in series:
                self._add(series[day], e)
        for acc in (t, d, m, *providers.values(), *series.values()):
            acc["cost"] = round(acc["cost"], 4)
        return {"task": t, "today": d, "month": m,
                "providers": [{"name": k, **v} for k, v in sorted(providers.items(), key=lambda kv: -kv[1]["cost"])],
                "days": [{"date": k, **v} for k, v in series.items()],
                "budget": {"daily": self.budget["daily_usd"], "monthly": self.budget["monthly_usd"]},
                "label": self.label(d)}

    def label(self, today: dict | None = None) -> str:
        """The short text for the bar chip."""
        d = today or self.summary()["today"]
        if d["unpriced"] and not d["cost"]:
            return fmt_tokens(d["tokens"])
        return fmt_cost(d["cost"]) if d["tokens"] else "$0"


def fmt_cost(c: float) -> str:
    return f"${c:.2f}" if c >= 0.01 or c == 0 else "<$0.01"


def fmt_tokens(n: int) -> str:
    return f"{n / 1_000_000:.1f}M" if n >= 1_000_000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


_TRACKER: Tracker | None = None
_TLOCK = threading.Lock()


def tracker() -> Tracker:
    global _TRACKER
    with _TLOCK:
        if _TRACKER is None:
            _TRACKER = Tracker()
        return _TRACKER


def note(provider: str, model: str, tokens: dict | None, free: bool = False, reported_cost: float | None = None) -> None:
    """Record a call; never raises, so a metering slip cannot break a task."""
    try:
        tracker().record(provider, model, tokens, free, reported_cost)
    except Exception:  # noqa: BLE001
        pass
