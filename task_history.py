"""Task history: what Nimbus was asked and what it did, kept on this PC so it can be searched, repeated and exported.

Stored in history.db (SQLite) next to config.json (%APPDATA%\\nimbus on Windows, ~/.config/nimbus elsewhere), readable
only by the user. Everything goes through redact() first, so keys, tokens, passwords and card numbers never land on
disk. Two settings live in config.json:

  history_privacy  "full" (default: requests, steps and what Nimbus said), "requests" (only what was asked and how
                   it ended) or "off" (nothing is recorded; what exists is kept until it is cleared)
  history_days     keep this many days, 0 = forever (default 90); older runs are removed on start and daily

The daemon feeds it with begin() / observe() / finish(); intercept() understands "repeat that" and "what did you do
at 3pm". No dependency on nimbusd: tests drive it directly.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time

WIN = sys.platform.startswith("win")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")), "nimbus")
DB_PATH = os.path.join(CONFIG_DIR, "history.db")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

PRIVACY = ("full", "requests", "off")
DEFAULT_DAYS = 90
RETENTION = (7, 30, 90, 0)
MAX_TEXT = 600       # one request / reply / step label, characters
MAX_STEPS = 200      # per run
_lock = threading.RLock()
_conn: sqlite3.Connection | None = None
_conn_path = ""
_run: dict | None = None      # the run being recorded: {id, n, said, off}
_cfg_cache: tuple[float, dict] = (-1.0, {})
_last_prune = 0.0

# ---------------------------------------------------------------- secrets

_SECRET_WORD = r"(?:api[ _-]?key|secret|token|passwd|password|passphrase|pin|pwd|credential|client[_-]?secret|bearer)"
_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S), "***"),
    (re.compile(r"(?i)\b(authorization\s*[:=]\s*)(?:bearer|basic)?\s*[^\s\"',}]+"), r"\1***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}"), "bearer ***"),
    (re.compile(r"\b(?:sk|pk|rk|xox[abprs]|ghp|gho|ghu|ghs|github_pat|glpat|AKIA|ASIA|AIza|ya29|hf|gsk|nvapi)[-_]?[A-Za-z0-9_\-.]{12,}"), "***"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "***"),  # JWT
    (re.compile(r"(?i)\b(" + _SECRET_WORD + r"\b\s*(?:is|are|was|=|:)\s*[\"']?)([^\s\"',}]+)"), r"\1***"),
    (re.compile(r"(?i)\b(my\s+" + _SECRET_WORD + r"\s+(?:is\s+)?)([^\s\"',}]+)"), r"\1***"),
    (re.compile(r"(?i)\b(" + _SECRET_WORD + r"\b[\"']?\s*[:=]\s*[\"']?)([^\s\"',}]+)"), r"\1***"),
    (re.compile(r"(?i)([?&](?:key|token|secret|password|api_key|access_token|auth)=)[^&\s]+"), r"\1***"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "***"),                     # card-like numbers
    (re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"), "***"),                    # long opaque strings
]


def redact(text) -> str:
    """The text with secrets blanked out ("password is hunter2" -> "password is ***")."""
    s = str(text if text is not None else "")
    for rx, rep in _PATTERNS:
        s = rx.sub(rep, s)
    return s


def clean(text, limit: int = MAX_TEXT) -> str:
    s = redact(re.sub(r"\s+", " ", str(text or "")).strip())
    return s if len(s) <= limit else s[: limit - 1] + "…"


# ---------------------------------------------------------------- settings

def read_config() -> dict:
    """config.json, re-read only when it changed on disk."""
    global _cfg_cache
    try:
        mt = os.path.getmtime(CONFIG_PATH)
    except OSError:
        return {}
    if mt != _cfg_cache[0]:
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                _cfg_cache = (mt, json.load(f))
        except (OSError, ValueError):
            _cfg_cache = (mt, {})
    return _cfg_cache[1] if isinstance(_cfg_cache[1], dict) else {}


def settings(cfg: dict | None = None) -> dict:
    c = cfg if cfg is not None else read_config()
    p = str(c.get("history_privacy", "full")).lower()
    try:
        days = int(c.get("history_days", DEFAULT_DAYS))
    except (TypeError, ValueError):
        days = DEFAULT_DAYS
    return {"privacy": p if p in PRIVACY else "full", "days": max(0, days)}


def valid_setting(privacy=None, days=None) -> dict:
    """Checked values from the settings page: {key: value} for config.json, bad input dropped."""
    out = {}
    if privacy in PRIVACY:
        out["history_privacy"] = privacy
    try:
        if days is not None and int(days) >= 0:
            out["history_days"] = int(days)
    except (TypeError, ValueError):
        pass
    return out


# ---------------------------------------------------------------- database

def _db() -> sqlite3.Connection:
    global _conn, _conn_path
    with _lock:
        if _conn is not None and _conn_path == DB_PATH:
            return _conn
        if _conn is not None:
            try:
                _conn.close()
            except sqlite3.Error:
                pass
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
        fresh = not os.path.exists(DB_PATH)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=5)
        _conn_path = DB_PATH
        if fresh:
            try:
                open(DB_PATH, "a", encoding="utf-8").close()
                os.chmod(DB_PATH, 0o600)  # no-op on Windows, where the profile folder is already private
            except OSError:
                pass
        _conn.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, started REAL NOT NULL, ended REAL,
                request TEXT NOT NULL, mode TEXT, result TEXT, said TEXT, redacted INTEGER DEFAULT 0, source TEXT);
            CREATE TABLE IF NOT EXISTS steps(
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                n INTEGER, ts REAL, sid TEXT, label TEXT, ok INTEGER, error TEXT);
            CREATE INDEX IF NOT EXISTS runs_started ON runs(started);
            CREATE INDEX IF NOT EXISTS steps_run ON steps(run_id);
        """)
        _conn.execute("PRAGMA foreign_keys=ON")
        try:  # observe() commits per step from the daemon's emit(): WAL keeps that to one cheap append instead of a full sync
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            pass
        _conn.commit()
        return _conn


def close() -> None:
    global _conn, _run
    with _lock:
        if _conn is not None:
            try:
                _conn.close()
            except sqlite3.Error:
                pass
        _conn, _run = None, None


# ---------------------------------------------------------------- recording

def begin(text: str, mode: str = "drive", source: str = "", cfg: dict | None = None) -> int | None:
    """A run starts. Returns its id, or None when history is off."""
    global _run
    st = settings(cfg)
    with _lock:
        _run = None
        if st["privacy"] == "off":
            return None
        try:
            req = clean(text)
            hit = req != re.sub(r"\s+", " ", str(text or "")).strip()[:MAX_TEXT]
            db = _db()
            cur = db.execute("INSERT INTO runs(started, request, mode, source, redacted) VALUES(?,?,?,?,?)",
                             (time.time(), req, mode or "", source or "", int(hit)))
            db.commit()
            _run = {"id": cur.lastrowid, "n": 0, "said": "", "hit": hit, "full": st["privacy"] == "full"}
            _maybe_prune(st)
            return _run["id"]
        except sqlite3.Error:
            _run = None
            return None


def observe(ev: str, data) -> None:
    """Called for every event the daemon emits; keeps the ones that belong to the run in progress."""
    run = _run
    if run is None:
        return
    if not run["full"]:
        if ev == "exit" and isinstance(data, dict) and data.get("ok") is False:
            run["fail"] = clean(data.get("error", ""), 120)
        return
    try:
        with _lock:
            if _run is None:
                return
            db = _db()
            if ev == "step" and isinstance(data, dict) and _run["n"] < MAX_STEPS:
                _run["n"] += 1
                label = clean(data.get("label", ""), 200)
                if _run["hit"] and re.match(r"(?i)type\b", label):  # the request carried a secret: what gets typed may be it
                    label = re.sub(r"[“\"].*$", "“***”", label)
                db.execute("INSERT INTO steps(run_id, n, ts, sid, label) VALUES(?,?,?,?,?)",
                           (_run["id"], _run["n"], time.time(), str(data.get("id", "")), label))
                db.commit()
            elif ev == "result" and isinstance(data, dict):
                db.execute("UPDATE steps SET ok=?, error=? WHERE run_id=? AND sid=?",
                           (int(bool(data.get("ok"))), clean(data.get("error", ""), 300) or None, _run["id"], str(data.get("id", ""))))
                db.commit()
            elif ev == "say" and isinstance(data, str):
                _run["said"] = clean(data)
            elif ev == "exit" and isinstance(data, dict) and data.get("ok") is False:
                _run["fail"] = clean(data.get("error", ""), 120)
    except sqlite3.Error:
        pass


def finish(result: str = "done", said: str = "") -> None:
    global _run
    with _lock:
        run, _run = _run, None
        if run is None:
            return
        try:
            db = _db()
            keep = run["said"] if run["full"] else ""
            if run.get("fail") and result in ("done", ""):
                result = "failed: " + run["fail"]
            if run["full"] and said:
                keep = clean(said)
            db.execute("UPDATE runs SET ended=?, result=?, said=? WHERE id=?",
                       (time.time(), clean(result, 80) or "done", keep, run["id"]))
            db.commit()
        except sqlite3.Error:
            pass


def _maybe_prune(st: dict) -> None:
    global _last_prune
    if time.time() - _last_prune > 86400:
        _last_prune = time.time()
        prune(st["days"])


def prune(days: int | None = None) -> int:
    """Remove runs older than the retention; returns how many went."""
    if days is None:
        days = settings()["days"]
    if not days:
        return 0
    try:
        with _lock:
            db = _db()
            cutoff = time.time() - days * 86400
            n = db.execute("DELETE FROM runs WHERE started < ?", (cutoff,)).rowcount
            db.execute("DELETE FROM steps WHERE run_id NOT IN (SELECT id FROM runs)")
            db.commit()
            return n
    except sqlite3.Error:
        return 0


def clear() -> int:
    """Delete everything (the page asks the user first). Returns how many runs went."""
    try:
        with _lock:
            db = _db()
            n = db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            db.execute("DELETE FROM steps")
            db.execute("DELETE FROM runs")
            db.commit()
            try:
                db.execute("VACUUM")
            except sqlite3.Error:
                pass
            return n
    except sqlite3.Error:
        return 0


# ---------------------------------------------------------------- reading

def _rows(sql: str, args=()) -> list[dict]:
    with _lock:
        cur = _db().execute(sql, args)
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def runs(q: str = "", since: float | None = None, until: float | None = None, limit: int = 50, offset: int = 0) -> list[dict]:
    """Newest first. q matches the request, what Nimbus said and the step labels."""
    where, args = [], []
    q = (q or "").strip()
    if q:
        for w in q.split()[:6]:
            where.append("(request LIKE ? ESCAPE '\\' OR said LIKE ? ESCAPE '\\' OR id IN "
                         "(SELECT run_id FROM steps WHERE label LIKE ? ESCAPE '\\'))")
            args += [_like(w)] * 3
    if since is not None:
        where.append("started >= ?"); args.append(since)
    if until is not None:
        where.append("started <= ?"); args.append(until)
    sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY started DESC, id DESC LIMIT ? OFFSET ?"
    try:
        return _rows(sql, (*args, max(1, min(int(limit), 500)), max(0, int(offset))))
    except sqlite3.Error:
        return []


def steps(run_id: int) -> list[dict]:
    try:
        return _rows("SELECT n, ts, label, ok, error FROM steps WHERE run_id=? ORDER BY n", (run_id,))
    except sqlite3.Error:
        return []


def get(run_id: int) -> dict | None:
    r = _rows("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r:
        return None
    r[0]["steps"] = steps(run_id)
    return r[0]


def count() -> int:
    try:
        return _rows("SELECT COUNT(*) AS n FROM runs")[0]["n"]
    except sqlite3.Error:
        return 0


def for_bar(q: str = "", limit: int = 40, cfg: dict | None = None) -> dict:
    """What the history page shows: a trimmed list plus the settings."""
    items = []
    for r in runs(q, limit=limit):
        items.append({"id": r["id"], "at": r["started"], "when": when_text(r["started"]), "request": r["request"],
                      "result": r["result"] or "…", "said": r["said"] or "", "mode": r["mode"] or "",
                      "steps": [s["label"] for s in steps(r["id"])][:8]})
    return {"items": items, "q": q, "total": count(), **settings(cfg)}


# ---------------------------------------------------------------- time

def when_text(ts: float, now: float | None = None) -> str:
    now = now or time.time()
    t, n = time.localtime(ts), time.localtime(now)
    clock = time.strftime("%I:%M %p", t).lstrip("0").lower()
    if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday):
        return clock
    y = time.localtime(now - 86400)
    if (t.tm_year, t.tm_yday) == (y.tm_year, y.tm_yday):
        return "yesterday " + clock
    return time.strftime("%b %d ", t).replace(" 0", " ") + clock


def _midnight(ts: float) -> float:
    t = time.localtime(ts)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


_NUMS = {"an": 1, "a": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}


def parse_when(text: str, now: float | None = None) -> tuple[float, float, str] | None:
    """A time range from words: "at 3pm", "yesterday", "this morning", "an hour ago", "at 15:30".
    Returns (start, end, label) or None when the text names no time."""
    now = now or time.time()
    low = text.lower()
    today = _midnight(now)
    m = re.search(r"\b(\d+|an?|one|two|three|four|five|ten|fifteen|twenty|thirty)\s+(minute|min|hour|hr)s?\s+ago\b", low)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUMS[m.group(1)]
        sec = n * (60 if m.group(2).startswith("min") else 3600)
        pad = max(300, sec * 0.25)
        return now - sec - pad, now - sec + pad, m.group(0)
    if "last night" in low:
        return today - 6 * 3600, today + 4 * 3600, "last night"
    parts = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 22), "night": (20, 24)}
    pm = re.search(r"\b(?:(yesterday|this|today)\s+)?(morning|afternoon|evening|night)\b", low)
    day = today - 86400 if "yesterday" in low else today
    clock_ok = None
    for c in re.finditer(r"\b(?:at|around|about|near)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?", low):
        clock_ok = c
        break
    if clock_ok is None:
        c = re.search(r"\b(\d{1,2})(?::(\d{2}))\s*(am|pm)?\b|\b(\d{1,2})\s*(am|pm)\b", low)
        if c:
            clock_ok = c
    if clock_ok:
        g = clock_ok.groups()
        if len(g) == 5:   # the fallback pattern
            h, mi, ap = (g[0] or g[3]), g[1], (g[2] or g[4])
        else:
            h, mi, ap = g
        h, mi = int(h), int(mi or 0)
        ap = (ap or "").replace(".", "")
        if not (0 <= h <= 24 and 0 <= mi < 60):
            return None
        if ap == "pm" and h < 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        cands = [h] if (ap or h > 12 or h == 0) else [h, (h + 12) % 24]
        best = None
        for hh in cands:
            for d in (0, 1):
                t = today - d * 86400 + hh * 3600 + mi * 60
                if "yesterday" in low:
                    t = today - 86400 + hh * 3600 + mi * 60
                if t <= now + 60 and (best is None or t > best):
                    best = t
        if best is None:
            return None
        span = 1800 if mi == 0 else 900
        label = time.strftime("%I:%M %p", time.localtime(best)).lstrip("0").lower()
        return best - span, best + span, "around " + label
    if pm:
        a, b = parts[pm.group(2)]
        if pm.group(2) == "night" and now < today + 5 * 3600:
            return today - 4 * 3600, today + 5 * 3600, "last night"
        return day + a * 3600, min(day + b * 3600, now), (pm.group(1) + " " if pm.group(1) == "yesterday" else "this ") + pm.group(2)
    if "yesterday" in low:
        return today - 86400, today, "yesterday"
    if re.search(r"\b(today|so far|earlier|just now|recently)\b", low):
        return (now - 1800, now, "just now") if re.search(r"just now|recently", low) else (today, now, "today")
    if re.search(r"\blast week\b", low):
        return now - 7 * 86400, now, "this past week"
    return None


# ---------------------------------------------------------------- voice and typed requests

_P = r"^\W*(?:(?:hey |ok |okay )?nimbus\b[\s,]*)?(?:please |can you |could you )?"
REPEAT = re.compile(_P + r"(?:repeat (?:that|it|the last (?:one|task|command|request|thing))|"
                    r"(?:do|run|try) (?:that|it|the last (?:one|task|command|request|thing)) (?:one more time|once more|again)|"
                    r"again|same again|one more time|do the same(?: thing)? again)\W*$", re.I)
RECALL = re.compile(_P + r"(?:what (?:did|have) you (?:do|done|been doing)|what (?:was|were) (?:the last|your last|you doing)|"
                    r"what('s| is| was) (?:in )?(?:my |the )?(?:task |nimbus )?history|"
                    r"show (?:me )?(?:my |the )?(?:task |nimbus )?history|open (?:my |the )?(?:task |nimbus )?history|"
                    r"(?:what|which) (?:tasks|things|commands) did i (?:ask|give)|what did i (?:ask|tell) you)\b(.*)$", re.I)
SEARCH = re.compile(_P + r"(?:search|find|look up|look for) (?:(?:in |through )?(?:my |the )?(?:task |nimbus )?history )?(?:for )?(.+?) (?:in|from) (?:my |the )?(?:task |nimbus )?history\W*$|"
                    + _P + r"(?:search|find) (?:my |the )?(?:task |nimbus )?history for (.+?)\W*$|"
                    + _P + r"when did you (.+?)\W*\??$", re.I)
CLEAR = re.compile(_P + r"(?:clear|delete|erase|wipe) (?:my |the |all )?(?:task |nimbus )?history\W*$", re.I)
SENSITIVE = re.compile(r"\b(send|message|text|email|mail|reply|whatsapp|discord|post|tweet|share|delete|remove|erase|wipe|"
                       r"buy|purchase|order|pay|transfer|checkout|subscribe)\b|discord →|whatsapp →", re.I)


def summary(rows: list[dict], label: str = "") -> str:
    """One spoken-sized paragraph: when, what was asked, how it ended."""
    if not rows:
        return f"I did nothing {label}." if label else "No history yet."
    rows = sorted(rows, key=lambda r: r["started"])
    bits = []
    for r in rows[-5:]:
        res = (r.get("result") or "").lower()
        tail = "" if res in ("", "done") else f" ({res})"
        bits.append(f"{when_text(r['started'])}: {r['request']}{tail}")
    extra = len(rows) - 5
    head = f"{len(rows)} task{'s' if len(rows) != 1 else ''}" + (f" {label}" if label else "") + ". "
    return head + "; ".join(bits) + (f"; and {extra} earlier" if extra > 0 else "") + "."


def last_repeatable(cfg: dict | None = None) -> dict | None:
    """The most recent finished run that can be run again as written."""
    for r in runs(limit=20):
        if r.get("ended") and "***" not in r["request"]:
            return r
    return None


def intercept(text: str, now: float | None = None, cfg: dict | None = None) -> dict | None:
    """Understand the history requests. Returns None for anything else, else one of
       {"kind": "repeat", "text": <request to run again>, "sensitive": bool}
       {"kind": "say", "say": str, "open": bool}"""
    t = (text or "").strip()
    if not t or len(t) > 160:
        return None
    off = settings(cfg)["privacy"] == "off"
    if REPEAT.match(t):
        if off:
            return {"kind": "say", "say": "History is off, so I can't repeat that. Turn it on in settings, History."}
        r = last_repeatable(cfg)
        if r is None:
            return {"kind": "say", "say": "I have nothing to repeat yet."}
        sens = bool(SENSITIVE.search(r["request"])) or any(SENSITIVE.search(s["label"] or "") for s in steps(r["id"]))
        return {"kind": "repeat", "text": r["request"], "sensitive": sens}
    if CLEAR.match(t):
        return {"kind": "say", "say": "Open settings, History, and use Clear history. I ask there before deleting.", "open": True}
    m = SEARCH.match(t)
    if m:
        q = next(g for g in m.groups() if g).strip()
        if off:
            return {"kind": "say", "say": "History is off, so I have nothing to search."}
        rows = runs(q, limit=5)
        return {"kind": "say", "open": True, "query": q,
                "say": summary(rows, f"matching “{q}”") if rows else f"Nothing in history matches “{q}”."}
    m = RECALL.match(t)
    if m:
        if off:
            return {"kind": "say", "say": "History is off, so I don't keep a record. Turn it on in settings, History."}
        rest = m.groups()[-1] or ""
        w = parse_when(rest, now) if rest.strip() else None
        if re.search(r"history", t, re.I) and not rest.strip():
            return {"kind": "say", "open": True, "say": "Here is your history."}
        if w:
            rows = runs(since=w[0], until=w[1], limit=50)
            return {"kind": "say", "open": True, "say": summary(rows, w[2])}
        rows = runs(limit=3)
        return {"kind": "say", "open": True, "say": summary(rows, "most recently")}
    return None


# ---------------------------------------------------------------- export

def export_text(fmt: str = "json", q: str = "") -> str:
    """The whole history (or a search) as json, csv or markdown, already redacted when it was stored."""
    rows = runs(q, limit=500)
    full = [{**r, "steps": steps(r["id"])} for r in rows]
    iso = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""  # noqa: E731
    if fmt == "csv":
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["started", "request", "result", "said", "steps"])
        for r in full:
            w.writerow([iso(r["started"]), _csv_safe(r["request"]), r["result"] or "", _csv_safe(r["said"] or ""),
                        _csv_safe(" | ".join(s["label"] for s in r["steps"]))])
        return out.getvalue()
    if fmt in ("md", "markdown"):
        lines = ["# Nimbus task history", ""]
        for r in full:
            lines.append(f"## {iso(r['started'])}: {r['request']}")
            lines.append(f"Result: {r['result'] or 'unfinished'}" + (f". Nimbus said: {r['said']}" if r["said"] else ""))
            for s in r["steps"]:
                lines.append(f"- {s['label']}" + ("" if s["ok"] in (None, 1) else f" (failed: {s['error'] or 'error'})"))
            lines.append("")
        return "\n".join(lines)
    return json.dumps([{"started": iso(r["started"]), "ended": iso(r["ended"]), "request": r["request"], "mode": r["mode"],
                        "result": r["result"], "said": r["said"],
                        "steps": [{"label": s["label"], "ok": None if s["ok"] is None else bool(s["ok"]), "error": s["error"]}
                                  for s in r["steps"]]} for r in full], indent=1, ensure_ascii=False)


def _csv_safe(s: str) -> str:
    """A cell that starts with = + - @ would run as a formula in a spreadsheet."""
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


def export_file(fmt: str = "json", q: str = "", folder: str | None = None) -> str:
    """Write the export into Downloads (or folder) and return its path."""
    fmt = fmt if fmt in ("json", "csv", "md") else "json"
    folder = folder or os.path.join(os.path.expanduser("~"), "Downloads")
    if not os.path.isdir(folder):
        folder = os.path.expanduser("~")
    path = os.path.join(folder, time.strftime("nimbus-history-%Y%m%d-%H%M%S.") + fmt)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(export_text(fmt, q))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path
