"""Opt-in screen timeline: a private, local, searchable memory of what was on your screen.

Off by default. When switched on, every N seconds (default 30) Nimbus looks at the screen. If it changed since the last
look (a small perceptual hash), it reads the text on it (OCR), and stores the window title, app, text and a small
thumbnail in a SQLite FTS5 database under ~/.local/share/nimbus/timeline (Windows: %LOCALAPPDATA%\\nimbus\\timeline).
Searching is plain language ("that recipe I saw yesterday") and runs entirely on this PC: nothing in here is ever sent
to a model. Only if you pick a result and ask Nimbus about it does that one result's text leave this module.

Privacy rules, all enforced in code and covered by tests:
  * off until you say "turn on screen timeline"
  * windows matching the exclusion list (password managers, banks, private/incognito windows, plus your own entries)
    are never captured, and never even read: the check happens before the screenshot is taken
  * pause / resume from voice or `python3 timeline.py toggle` (bind that to a key); paused means no captures at all
  * retention of 7 or 30 days (default 7); older rows and thumbnails are deleted automatically
  * the database, thumbnails and settings are private to your user (files 0600, folders 0700)

OS access goes through small adapters (screen grab, active window, OCR) so tests run without a screen. Linux uses
grim and Hyprland/sway through desktop.py; Windows uses PIL ImageGrab through desktop.py; OCR uses the `tesseract`
program when installed (without it only titles are searchable, and Nimbus says so). macOS has no adapters yet: the
timeline simply reports that it is not available there.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import threading
import time
import shutil
import subprocess
import tempfile

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "timeline")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    DATA_DIR = os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "nimbus", "timeline")

SETTINGS_NAME = "timeline.json"
DB_NAME = "timeline.db"
RETENTION_CHOICES = (7, 30)
DEFAULT_INTERVAL = 30
MIN_INTERVAL = 5
MAX_TEXT = 20000          # characters of OCR text kept per capture
HASH_SIDE = 16            # the screen is shrunk to HASH_SIDE x HASH_SIDE grey before comparing
HASH_BITS_CHANGED = 6     # this many of 256 bits must differ before it counts as "changed"

# Never captured, never read. Matched case-insensitively as substrings of the app name and of the window title.
DEFAULT_EXCLUDE_APPS = [
    "keepass", "keepassxc", "bitwarden", "1password", "lastpass", "dashlane", "enpass", "proton pass", "protonpass",
    "nordpass", "roboform", "keeper", "gnome-keyring", "seahorse", "kwalletmanager", "authy", "authenticator",
]
DEFAULT_EXCLUDE_TITLES = [
    "incognito", "private browsing", "private window", "inprivate", "private - ", "(private)",
    "password", "passkey", "vault", "sign in", "log in", "login", "2fa", "one-time code", "verification code",
    "internet banking", "online banking", "net banking", "netbanking", "bank", "paypal", "wise.com", "revolut",
    "credit card", "card number", "checkout", "payment",
]

# ---------------------------------------------------------------- settings


def _private_dir(path: str) -> str:
    os.makedirs(path, mode=0o700, exist_ok=True)
    if not WIN:
        os.chmod(path, 0o700)
    return path


def _private_file(path: str) -> None:
    if not WIN and os.path.exists(path):
        os.chmod(path, 0o600)


DEFAULTS = {
    "enabled": False, "paused": False, "interval": DEFAULT_INTERVAL, "retention_days": 7,
    "exclude_apps": [], "exclude_titles": [], "defaults_on": True,
}


def settings_path(config_dir: str | None = None) -> str:
    return os.path.join(config_dir or CONFIG_DIR, SETTINGS_NAME)


def load_settings(config_dir: str | None = None) -> dict:
    try:
        with open(settings_path(config_dir), encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        raw = {}
    s = {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}
    s["interval"] = max(MIN_INTERVAL, int(s["interval"] or DEFAULT_INTERVAL))
    s["retention_days"] = int(s["retention_days"]) if int(s["retention_days"] or 0) in RETENTION_CHOICES else 7
    s["exclude_apps"] = [str(x) for x in s["exclude_apps"]]
    s["exclude_titles"] = [str(x) for x in s["exclude_titles"]]
    return s


def save_settings(s: dict, config_dir: str | None = None) -> None:
    path = settings_path(config_dir)
    _private_dir(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".timeline-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        _private_file(tmp)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    _private_file(path)


# ---------------------------------------------------------------- exclusions

def is_excluded(app: str, title: str, settings: dict | None = None) -> bool:
    """True when a window must not be captured. Unknown windows (no app and no title) are also skipped: if we cannot
    tell what is on screen we cannot tell it is safe."""
    s = settings or DEFAULTS
    app_l, title_l = (app or "").lower(), (title or "").lower()
    if not app_l and not title_l:
        return True
    apps = list(s.get("exclude_apps", []))
    titles = list(s.get("exclude_titles", []))
    if s.get("defaults_on", True):
        apps += DEFAULT_EXCLUDE_APPS
        titles += DEFAULT_EXCLUDE_TITLES
    return any(a.lower() in app_l for a in apps if a) or any(t.lower() in title_l for t in titles if t)


# ---------------------------------------------------------------- image hash

def image_hash(img) -> int:
    """A 256-bit average hash of a PIL image: robust to clock ticks and cursor blinks, sensitive to real changes."""
    g = img.convert("L").resize((HASH_SIDE, HASH_SIDE))
    px = list(g.getdata())
    avg = sum(px) / len(px)
    h = 0
    for p in px:
        h = (h << 1) | (1 if p >= avg else 0)
    return h


def changed(prev: int | None, cur: int) -> bool:
    return prev is None or bin(prev ^ cur).count("1") >= HASH_BITS_CHANGED


# ---------------------------------------------------------------- adapters (OS access)

def available() -> tuple[bool, str]:
    if MAC:
        return False, "The screen timeline is not available on macOS yet"
    return True, ""


def grab_screen():
    """The whole screen as a PIL RGB image, or None when it cannot be captured."""
    if WIN:
        from PIL import ImageGrab
        return ImageGrab.grab(all_screens=False).convert("RGB")
    import io
    from PIL import Image
    raw = subprocess.run(["grim", "-t", "ppm", "-"], capture_output=True, check=True, timeout=10).stdout
    return Image.open(io.BytesIO(raw)).convert("RGB")


def active_window() -> tuple[str, str]:
    """(app, title) of the focused window, or ("", "") when unknown."""
    try:
        import desktop
        w = desktop.active_window()
    except Exception:  # noqa: BLE001
        return "", ""
    if not w:
        return "", ""
    return str(w.get("class") or w.get("app") or ""), str(w.get("title") or "")


_NO_OCR_WARNED = False


def ocr(img) -> str | None:
    """The text on a PIL image via the tesseract program, "" when there is none, None when OCR is not installed."""
    exe = shutil.which("tesseract")
    if not exe:
        return None
    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        img.save(tmp)
        out = subprocess.run([exe, tmp, "stdout", "--psm", "3"], capture_output=True, text=True, timeout=45, encoding="utf-8")
        return re.sub(r"[ \t]+", " ", out.stdout).strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ---------------------------------------------------------------- the store

class Timeline:
    """The SQLite FTS5 store plus the capture logic. `data_dir`/`config_dir` are injectable for tests."""

    def __init__(self, data_dir: str | None = None, config_dir: str | None = None, clock=time.time,
                 grab=None, window=None, reader=None) -> None:
        self.data_dir = data_dir or DATA_DIR
        self.config_dir = config_dir
        self.clock = clock
        self.grab = grab or grab_screen
        self.window = window or active_window
        self.reader = reader or ocr
        self.lock = threading.RLock()
        self.last_hash: int | None = None
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.thumbs = os.path.join(self.data_dir, "thumbs")
        _private_dir(self.data_dir)
        _private_dir(self.thumbs)
        self.db_path = os.path.join(self.data_dir, DB_NAME)
        self._init_db()

    # -- database
    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    @contextlib.contextmanager
    def _db(self):
        c = self._connect()
        try:
            with c:
                yield c
        finally:
            c.close()

    def _init_db(self) -> None:
        # Create the file private before SQLite does, so there is never a moment it is world-readable.
        if not os.path.exists(self.db_path):
            fd = os.open(self.db_path, os.O_CREAT | os.O_WRONLY, 0o600)
            os.close(fd)
        with self.lock, self._db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS frames (id INTEGER PRIMARY KEY, ts REAL NOT NULL, app TEXT, "
                      "title TEXT, text TEXT, thumb TEXT)")
            c.execute("CREATE INDEX IF NOT EXISTS frames_ts ON frames (ts)")
            c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS frames_fts USING fts5(title, app, text, "
                      "content='frames', content_rowid='id', tokenize='porter unicode61')")
            c.executescript(
                "CREATE TRIGGER IF NOT EXISTS frames_ai AFTER INSERT ON frames BEGIN "
                "INSERT INTO frames_fts(rowid, title, app, text) VALUES (new.id, new.title, new.app, new.text); END;"
                "CREATE TRIGGER IF NOT EXISTS frames_ad AFTER DELETE ON frames BEGIN "
                "INSERT INTO frames_fts(frames_fts, rowid, title, app, text) VALUES ('delete', old.id, old.title, old.app, old.text); END;")
        for suffix in ("", "-wal", "-shm", "-journal"):
            _private_file(self.db_path + suffix)

    def _lock_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            _private_file(self.db_path + suffix)

    # -- settings shortcuts
    def settings(self) -> dict:
        return load_settings(self.config_dir)

    def update_settings(self, **kw) -> dict:
        s = self.settings()
        s.update(kw)
        save_settings(s, self.config_dir)
        return load_settings(self.config_dir)

    # -- capture
    def capture_once(self) -> str:
        """One tick. Returns what happened: "off", "paused", "excluded", "unchanged", "stored", "failed"."""
        s = self.settings()
        if not s["enabled"]:
            return "off"
        if s["paused"]:
            return "paused"
        app, title = self.window()
        if is_excluded(app, title, s):  # decided before the screen is even grabbed
            self.last_hash = None
            return "excluded"
        try:
            img = self.grab()
        except Exception:  # noqa: BLE001
            return "failed"
        if img is None:
            return "failed"
        # The window can change while we grab: look again, so a password manager that took focus is not stored.
        app2, title2 = self.window()
        if is_excluded(app2, title2, s):
            self.last_hash = None
            return "excluded"
        h = image_hash(img)
        if not changed(self.last_hash, h):
            return "unchanged"
        self.last_hash = h
        text = self.reader(img)
        text = (text or "")[:MAX_TEXT]
        self.add(app2 or app, title2 or title, text, img)
        return "stored"

    def add(self, app: str, title: str, text: str, img=None, ts: float | None = None) -> int:
        ts = ts if ts is not None else self.clock()
        with self.lock, self._db() as c:
            cur = c.execute("INSERT INTO frames (ts, app, title, text, thumb) VALUES (?,?,?,?,'')",
                            (ts, app or "", title or "", text or ""))
            fid = cur.lastrowid
            if img is not None:
                path = os.path.join(self.thumbs, f"{fid}.jpg")
                t = img.copy()
                t.thumbnail((360, 225))
                fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as f:
                    t.convert("RGB").save(f, "JPEG", quality=70)
                _private_file(path)
                c.execute("UPDATE frames SET thumb=? WHERE id=?", (path, fid))
        self._lock_files()
        return fid

    # -- retention
    def prune(self, now: float | None = None) -> int:
        """Delete everything older than the retention period (rows and thumbnails). Returns how many captures went."""
        days = self.settings()["retention_days"]
        cutoff = (now if now is not None else self.clock()) - days * 86400
        with self.lock, self._db() as c:
            rows = c.execute("SELECT id, thumb FROM frames WHERE ts < ?", (cutoff,)).fetchall()
            c.execute("DELETE FROM frames WHERE ts < ?", (cutoff,))
        for r in rows:
            self._rm(r["thumb"])
        self._sweep_orphans()
        return len(rows)

    def delete_ids(self, ids) -> int:
        """Delete only these captures (rows and thumbnails). Unknown ids are ignored. Returns how many went."""
        want: list[int] = []
        for i in ids or []:
            try:
                want.append(int(i))
            except (TypeError, ValueError):
                continue
        if not want:
            return 0
        marks = ",".join("?" * len(want))
        with self.lock, self._db() as c:
            rows = c.execute(f"SELECT id, thumb FROM frames WHERE id IN ({marks})", want).fetchall()
            c.execute(f"DELETE FROM frames WHERE id IN ({marks})", want)
        for r in rows:
            self._rm(r["thumb"])
        return len(rows)

    def count_ids(self, ids) -> int:
        """How many of these captures still exist."""
        want = []
        for i in ids or []:
            try:
                want.append(int(i))
            except (TypeError, ValueError):
                continue
        if not want:
            return 0
        marks = ",".join("?" * len(want))
        with self.lock, self._db() as c:
            return c.execute(f"SELECT COUNT(*) FROM frames WHERE id IN ({marks})", want).fetchone()[0]

    def purge(self) -> int:
        """Delete every capture. Returns the count that went."""
        with self.lock, self._db() as c:
            n = c.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
            c.execute("DELETE FROM frames")
            c.execute("INSERT INTO frames_fts(frames_fts) VALUES ('rebuild')")
        for name in os.listdir(self.thumbs):
            self._rm(os.path.join(self.thumbs, name))
        with self.lock:
            c = self._connect()
            try:
                c.execute("VACUUM")
            finally:
                c.close()
        self.last_hash = None
        self._lock_files()
        return n

    def _rm(self, path: str | None) -> None:
        if path and os.path.dirname(os.path.abspath(path)) == os.path.abspath(self.thumbs):
            try:
                os.unlink(path)
            except OSError:
                pass

    def _sweep_orphans(self) -> None:
        with self.lock, self._db() as c:
            keep = {r[0] for r in c.execute("SELECT thumb FROM frames")}
        for name in os.listdir(self.thumbs):
            p = os.path.join(self.thumbs, name)
            if p not in keep:
                self._rm(p)

    def count(self) -> int:
        with self.lock, self._db() as c:
            return c.execute("SELECT COUNT(*) FROM frames").fetchone()[0]

    def disk_bytes(self) -> int:
        total = 0
        for root, _, files in os.walk(self.data_dir):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
        return total

    # -- search
    def search(self, query: str, since: float | None = None, until: float | None = None, limit: int = 8) -> list[dict]:
        """Matches best first. With no words, the newest captures inside the time window."""
        terms = fts_terms(query)
        where, args = [], []
        if since is not None:
            where.append("f.ts >= ?")
            args.append(since)
        if until is not None:
            where.append("f.ts < ?")
            args.append(until)
        with self.lock, self._db() as c:
            if terms:
                sql = ("SELECT f.* FROM frames_fts JOIN frames f ON f.id = frames_fts.rowid WHERE frames_fts MATCH ?"
                       + "".join(" AND " + w for w in where) + " ORDER BY bm25(frames_fts, 6.0, 2.0, 1.0), f.ts DESC LIMIT ?")
                rows = c.execute(sql, [terms, *args, limit]).fetchall()
            else:
                sql = "SELECT f.* FROM frames f" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY f.ts DESC LIMIT ?"
                rows = c.execute(sql, [*args, limit]).fetchall()
        return [self._result(r, query) for r in rows]

    def _result(self, r: sqlite3.Row, query: str) -> dict:
        return {"id": r["id"], "ts": r["ts"], "app": r["app"], "title": r["title"], "thumb": r["thumb"],
                "snippet": snippet(r["text"], query), "text": r["text"]}

    # -- background loop
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="timeline")
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()

    def _loop(self) -> None:
        last_prune = 0.0
        while not self.stop_event.is_set():
            s = self.settings()
            try:
                if s["enabled"] and not s["paused"]:
                    self.capture_once()
                if self.clock() - last_prune > 3600:
                    self.prune()
                    last_prune = self.clock()
            except Exception:  # noqa: BLE001  the timeline must never take Nimbus down
                pass
            self.stop_event.wait(s["interval"])


# ---------------------------------------------------------------- query language

STOP = {"a", "an", "the", "that", "this", "those", "these", "i", "me", "my", "we", "was", "were", "is", "are", "saw",
        "seen", "see", "looking", "looked", "at", "on", "in", "of", "to", "for", "about", "with", "and", "or", "it",
        "what", "which", "where", "when", "then", "there", "some", "something", "one", "screen", "timeline", "find",
        "search", "show", "look", "through", "earlier", "ago", "last", "yesterday", "today", "morning", "afternoon",
        "evening", "night", "week", "month", "day", "days", "hours", "hour", "minutes", "minute", "recently", "before",
        "read", "reading", "had", "have", "open", "opened", "page", "up", "back", "from", "by", "did", "do", "be",
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "tonight", "now", "just"}


def fts_terms(query: str) -> str:
    """A safe FTS5 MATCH string for the words of a plain-language query: content words OR-ed, each a prefix match."""
    words = [w for w in re.findall(r"[\w]+", (query or "").lower()) if w not in STOP and len(w) > 1 and not w.isdigit()]
    seen, out = set(), []
    for w in words:
        if w not in seen:
            seen.add(w)
            out.append('"' + w.replace('"', '""') + '"*')
    return " OR ".join(out)


def snippet(text: str, query: str, width: int = 140) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    low = text.lower()
    for w in re.findall(r"\w+", (query or "").lower()):
        if w in STOP or len(w) < 2:
            continue
        i = low.find(w)
        if i >= 0:
            a = max(0, i - width // 3)
            return ("…" if a else "") + text[a:a + width] + ("…" if a + width < len(text) else "")
    return text[:width] + ("…" if len(text) > width else "")


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def parse_when(text: str, now: dt.datetime | None = None) -> tuple[float | None, float | None, str]:
    """(since, until, label) from phrases like yesterday, this morning, last week, 3 days ago, on tuesday.
    (None, None, "") when the text names no time."""
    now = now or dt.datetime.now()
    t = (text or "").lower()
    sod = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def span(a: dt.datetime, b: dt.datetime, label: str):
        return a.timestamp(), b.timestamp(), label

    day = dt.timedelta(days=1)
    part = {"morning": (5, 12), "afternoon": (12, 17), "evening": (17, 22), "night": (20, 24)}
    m = re.search(r"\b(yesterday|this|today|last|tonight)\s*(morning|afternoon|evening|night)?\b", t)
    if "yesterday" in t:
        base = sod - day
        pm = re.search(r"yesterday\s+(morning|afternoon|evening|night)", t)
        if pm:
            a, b = part[pm.group(1)]
            return span(base.replace(hour=a), base.replace(hour=0) + dt.timedelta(hours=b), f"yesterday {pm.group(1)}")
        return span(base, sod, "yesterday")
    if re.search(r"\blast night\b", t):
        return span((sod - day).replace(hour=20), sod + dt.timedelta(hours=5), "last night")
    if m and m.group(2) and m.group(1) in ("this", "today", "tonight"):
        a, b = part[m.group(2)]
        return span(sod.replace(hour=a), sod + dt.timedelta(hours=b), f"this {m.group(2)}")
    if re.search(r"\b(today|earlier today)\b", t):
        return span(sod, now + dt.timedelta(minutes=1), "today")
    if re.search(r"\blast week\b", t):
        return span(sod - dt.timedelta(days=sod.weekday() + 7), sod - dt.timedelta(days=sod.weekday()), "last week")
    if re.search(r"\bthis week\b", t):
        return span(sod - dt.timedelta(days=sod.weekday()), now + dt.timedelta(minutes=1), "this week")
    if re.search(r"\blast month\b", t):
        return span(sod - dt.timedelta(days=30), now + dt.timedelta(minutes=1), "the last month")
    ago = re.search(r"\b(\d+|a|an|one|two|three|four|five|six|seven)\s+(minute|hour|day|week)s?\s+ago\b", t)
    if ago:
        n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}.get(ago.group(1)) \
            or int(ago.group(1))
        unit = ago.group(2)
        delta = {"minute": dt.timedelta(minutes=n), "hour": dt.timedelta(hours=n), "day": dt.timedelta(days=n),
                 "week": dt.timedelta(weeks=n)}[unit]
        centre = now - delta
        pad = {"minute": dt.timedelta(minutes=5), "hour": dt.timedelta(minutes=45), "day": dt.timedelta(hours=12),
               "week": dt.timedelta(days=3)}[unit]
        return span(centre - pad, centre + pad, f"{n} {unit}{'s' if n != 1 else ''} ago")
    wd = re.search(r"\b(?:on|last)?\s*(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", t)
    if wd:
        back = (now.weekday() - WEEKDAYS.index(wd.group(1))) % 7 or 7
        d0 = sod - dt.timedelta(days=back)
        return span(d0, d0 + day, wd.group(1).capitalize())
    if re.search(r"\b(just now|a moment ago|recently|earlier)\b", t):
        return span(now - dt.timedelta(hours=3), now + dt.timedelta(minutes=1), "the last few hours")
    return None, None, ""


# ---------------------------------------------------------------- voice / quick-command layer

_INSTANCE: Timeline | None = None
_INSTANCE_LOCK = threading.Lock()


def instance() -> Timeline:
    global _INSTANCE
    with _INSTANCE_LOCK:
        if _INSTANCE is None:
            _INSTANCE = Timeline()
        return _INSTANCE


def when_text(ts: float) -> str:
    d = dt.datetime.fromtimestamp(ts)
    today = dt.datetime.now().date()
    clock = d.strftime("%I:%M %p").lstrip("0")
    if d.date() == today:
        return f"today {clock}"
    if d.date() == today - dt.timedelta(days=1):
        return f"yesterday {clock}"
    return d.strftime("%a %d %b ") + clock


def status_text(tl: Timeline) -> str:
    s = tl.settings()
    ok, why = available()
    if not ok:
        return why
    if not s["enabled"]:
        return "Screen timeline is off"
    state = "paused" if s["paused"] else "on"
    ocr_note = "" if shutil.which("tesseract") else " (install tesseract to search text, for now only titles)"
    return (f"Screen timeline is {state}: every {s['interval']}s, kept {s['retention_days']} days, "
            f"{tl.count()} captures{ocr_note}")


def info_card(title: str, text: str, icon: str = "history") -> dict:
    return {"say": text, "card": {"type": "info", "icon": icon, "title": title, "text": text}}


def command(what: str, a: dict, tl: Timeline | None = None) -> dict:
    """Run a spoken timeline command; returns the quick-command result {"say", "card"}."""
    tl = tl or instance()
    ok, why = available()
    if not ok:
        return info_card("Screen timeline", why)
    if what == "enable":
        tl.update_settings(enabled=True, paused=False)
        tl.start()
        extra = "" if shutil.which("tesseract") else " Install tesseract so I can read the text on screen."
        s = tl.settings()
        return info_card("Screen timeline on",
                         f"I will look at your screen every {s['interval']} seconds when it changes, keep it on this PC for "
                         f"{s['retention_days']} days, and skip password managers, banks and private windows.{extra}")
    if what == "disable":
        tl.update_settings(enabled=False)
        tl.stop()
        return info_card("Screen timeline off", f"Stopped. Your {tl.count()} saved captures are still here until you purge them.")
    if what == "pause":
        tl.update_settings(paused=True)
        return info_card("Screen timeline paused", "Paused. Nothing is captured until you resume.", "pause_circle")
    if what == "resume":
        s = tl.update_settings(paused=False)
        if not s["enabled"]:
            return info_card("Screen timeline", "It is switched off. Say \"turn on screen timeline\" first.")
        return info_card("Screen timeline resumed", "Capturing again.", "play_circle")
    if what == "status":
        return info_card("Screen timeline", status_text(tl))
    if what == "retention":
        days = 30 if int(a.get("days", 7)) >= 30 else 7
        tl.update_settings(retention_days=days)
        n = tl.prune()
        return info_card("Screen timeline", f"Keeping {days} days." + (f" Deleted {n} older captures." if n else ""))
    if what == "exclude":
        name = (a.get("name") or "").strip()
        if not name:
            return info_card("Screen timeline", "Which app or window should I skip?")
        s = tl.settings()
        s["exclude_titles"] = sorted(set(s["exclude_titles"] + [name]))
        s["exclude_apps"] = sorted(set(s["exclude_apps"] + [name]))
        save_settings(s, tl.config_dir)
        return info_card("Screen timeline", f"I will never capture anything with \"{name}\" in the app or window title.")
    if what == "purge":  # deleting is confirm-first: the card asks, its button does the deleting
        n = tl.count()
        if not n:
            return info_card("Screen timeline", "Nothing saved, nothing to delete.")
        return {"say": f"Delete all {n} saved captures? Press delete to confirm.",
                "card": {"type": "timeline_confirm", "count": n,
                         "text": f"This permanently deletes {n} captures and their thumbnails. It cannot be undone."}}
    if what == "search":
        return search_card(tl, a.get("query", ""))
    raise ValueError(f"unknown timeline command {what}")


def search_card(tl: Timeline, query: str, now: dt.datetime | None = None) -> dict:
    s = tl.settings()
    if not s["enabled"] and not tl.count():
        return info_card("Screen timeline", "It is off, so there is nothing to search. Say \"turn on screen timeline\".")
    since, until, label = parse_when(query, now)
    res = tl.search(query, since, until, limit=6)
    if not res:
        return info_card("Screen timeline", "I found nothing on your screen matching that" + (f" for {label}." if label else "."), "search_off")
    items = [{"id": r["id"], "thumb": r["thumb"], "title": r["title"] or r["app"], "app": r["app"],
              "when": when_text(r["ts"]), "snippet": r["snippet"]} for r in res]
    say = f"Found {len(items)} match{'es' if len(items) != 1 else ''}" + (f" from {label}" if label else "")
    return {"say": say, "card": {"type": "timeline", "query": query, "label": label, "items": items}}


def card_action(what: str, arg, emit, tl: Timeline | None = None) -> bool:
    """Buttons on the timeline cards. Returns True when the action was one of ours."""
    tl = tl or instance()
    if what == "timeline_ask_delete":     # the card's "Delete 3": ask once, then timeline_purge with the same ids deletes only those
        ids = arg if isinstance(arg, list) else []
        n = tl.count_ids(ids)
        if not n:
            emit("card", info_card("Screen timeline", "Those moments are already gone.")["card"])
            return True
        emit("card", {"type": "timeline_confirm", "count": n, "ids": [int(i) for i in ids if str(i).lstrip("-").isdigit()],
                      "text": "They leave the timeline for good."})
        return True
    if what == "timeline_purge" and isinstance(arg, list):      # only the moments that were picked
        n = tl.delete_ids(arg)
        emit("card", {"type": "info", "icon": "delete", "title": "Moments deleted", "text": f"Deleted {n} {'moment' if n == 1 else 'moments'}."})
        emit("say", f"Deleted {n} {'moment' if n == 1 else 'moments'}")
        return True
    if what == "timeline_purge":
        n = tl.purge()
        emit("card", {"type": "info", "icon": "delete", "title": "Timeline deleted", "text": f"Deleted {n} captures."})
        emit("say", f"Deleted {n} captures")
        return True
    if what == "timeline_jump":
        emit("say", jump(arg))
        return True
    if what == "timeline_open":
        path = thumb_for(tl, arg)
        if path:
            import quick
            quick.open_path(path)
        return True
    if what == "timeline_copy":
        row = get(tl, arg)
        if row:
            import quick
            quick.card_action("copy", row["text"][:4000], emit)
        return True
    return False


def get(tl: Timeline, fid) -> dict | None:
    try:
        fid = int(fid)
    except (TypeError, ValueError):
        return None
    with tl.lock, tl._db() as c:
        r = c.execute("SELECT * FROM frames WHERE id=?", (fid,)).fetchone()
    return dict(r) if r else None


def thumb_for(tl: Timeline, fid) -> str:
    r = get(tl, fid)
    p = (r or {}).get("thumb") or ""
    return p if p and os.path.dirname(os.path.abspath(p)) == os.path.abspath(tl.thumbs) and os.path.exists(p) else ""


def jump(fid, tl: Timeline | None = None) -> str:
    """Bring the window of a past capture to the front when it is still open."""
    tl = tl or instance()
    r = get(tl, fid)
    if not r:
        return "That capture is gone"
    try:
        import desktop
        wins = desktop.list_windows()
    except Exception:  # noqa: BLE001
        return "I cannot list windows here"
    app = (r["app"] or "").lower()
    title = (r["title"] or "").lower()
    best = None
    for w in wins:
        wa = str(w.get("class") or w.get("app") or "").lower()
        wt = str(w.get("title") or "").lower()
        score = (2 if title and wt == title else 0) + (1 if app and wa == app else 0)
        if score and (best is None or score > best[0]):
            best = (score, w)
    if not best:
        return f"{r['title'] or r['app'] or 'That window'} is not open any more; open the thumbnail instead"
    desktop.focus_window(best[1]["address"])
    return "Switched to it"


def selftest_cli(argv: list[str]) -> int:
    """`python3 timeline.py status|pause|resume|toggle|on|off|purge` for key bindings and scripts."""
    tl = instance()
    cmd = argv[0] if argv else "status"
    if cmd == "toggle":
        cmd = "resume" if tl.settings()["paused"] else "pause"
    names = {"on": "enable", "off": "disable"}
    if cmd == "purge":
        print("Use the confirm card in Nimbus, or: python3 timeline.py purge --yes" if "--yes" not in argv else f"deleted {tl.purge()}")
        return 0
    print(command(names.get(cmd, cmd), {}, tl)["say"])
    return 0


if __name__ == "__main__":
    raise SystemExit(selftest_cli(sys.argv[1:]))
