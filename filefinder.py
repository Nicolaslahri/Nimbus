"""File finder and Downloads tidy-up.

"find the pdf I downloaded yesterday", "open my last screenshot", "where is the invoice from Amazon",
"clean up my Downloads".

Finding uses a small on-disk index of the user's folders (name, time, size). Rebuilding is incremental: a folder
whose modified time has not changed keeps its cached listing, so a refresh is one stat() per folder.

Tidying only ever PROPOSES a plan. Nothing moves until the user confirms, files are never overwritten, nothing is
deleted (duplicates and old installers go to the Trash, which can be undone), and every run is journaled so
"undo the cleanup" can put things back.

Pure logic lives here (parse, search, plan); the daemon calls run() with its confirm function.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import win_store

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
else:
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")
INDEX_FILE = os.path.join(STATE, "files-index.json")
UNDO_FILE = os.path.join(STATE, "tidy-undo.json")

MAX_DEPTH = 6
MAX_FILES = 300_000
SKIP_DIRS = {"node_modules", "__pycache__", "site-packages", ".git", "venv", ".venv", "target", "build", "dist",
             "Cache", "cache", "CachedData", "GPUCache"}
PARTIAL = (".part", ".crdownload", ".download", ".tmp", ".opdownload", ".aria2")
HOT_AGE = 120          # seconds: folders the user is likely to just have written to are refreshed on every query
COLD_AGE = 900         # other folders refresh in the background after this long

IMG = {"png", "jpg", "jpeg", "gif", "webp", "bmp", "heic", "svg", "avif", "tif", "tiff"}
VID = {"mp4", "mkv", "mov", "webm", "avi", "m4v", "wmv"}
AUD = {"mp3", "flac", "wav", "ogg", "m4a", "opus", "aac"}
DOC = {"pdf", "doc", "docx", "odt", "txt", "rtf", "md", "epub", "mobi"}
SHEET = {"xls", "xlsx", "ods", "csv"}
SLIDE = {"ppt", "pptx", "odp", "key"}
ARCH = {"zip", "rar", "7z", "tar", "gz", "tgz", "xz", "bz2", "zst"}
INST = {"exe", "msi", "deb", "rpm", "appimage", "dmg", "pkg", "apk"}

# kind word -> (extensions, extra name test or None)
KINDS: dict[str, tuple[set[str], str | None]] = {
    "pdf": ({"pdf"}, None), "pdfs": ({"pdf"}, None),
    "screenshot": (IMG, "screenshot"), "screenshots": (IMG, "screenshot"),
    "image": (IMG, None), "images": (IMG, None), "picture": (IMG, None), "pictures": (IMG, None),
    "photo": (IMG, None), "photos": (IMG, None), "pic": (IMG, None), "pics": (IMG, None),
    "video": (VID, None), "videos": (VID, None), "movie": (VID, None), "clip": (VID, None), "clips": (VID, None),
    "recording": (VID | AUD, None), "recordings": (VID | AUD, None),
    "song": (AUD, None), "songs": (AUD, None), "audio": (AUD, None),
    "document": (DOC, None), "documents": (DOC, None), "doc": (DOC, None), "docs": (DOC, None),
    "spreadsheet": (SHEET, None), "spreadsheets": (SHEET, None), "excel": (SHEET, None), "csv": ({"csv"}, None),
    "presentation": (SLIDE, None), "presentations": (SLIDE, None), "slides": (SLIDE, None),
    "zip": (ARCH, None), "zips": (ARCH, None), "archive": (ARCH, None), "archives": (ARCH, None),
    "installer": (INST, None), "installers": (INST, None), "ebook": ({"epub", "mobi", "pdf"}, None),
}
# words that name a kind of paper without being a file type: the match is on the file name instead
DOC_WORDS = {"invoice", "invoices", "receipt", "receipts", "statement", "statements", "contract", "contracts",
             "resume", "cv", "ticket", "tickets", "report", "reports", "bill", "bills", "payslip", "payslips",
             "boarding", "passport", "certificate", "manual", "form", "forms", "scan", "scans", "letter", "offer"}
FOLDER_WORDS = {"downloads": "Downloads", "download": "Downloads", "documents": "Documents", "desktop": "Desktop",
                "pictures": "Pictures", "videos": "Videos", "music": "Music", "screenshots": "Pictures"}
STOP = set("""the my a an me of i that this to in at on for from with called named file files folder where is was are
were what whats show find open locate get pull up bring list search look reveal last latest newest recent recently
most saved downloaded download made it one please can you could would just only all any some there here and or
which had have has been did do does""".split())

# ---------------------------------------------------------------- the index

_lock = threading.Lock()
_index: dict = {"dirs": {}, "t": {}}      # dirs: path -> {"m": dir mtime, "d": [subdirs], "f": [[name, t, size], ...]}
_loaded = False
_bg: threading.Thread | None = None


def roots() -> list[str]:
    """Folders worth searching, in order of how likely a file is in them."""
    names = ["Downloads", "Desktop", "Documents", "Pictures", "Videos", "Music"]
    out: list[str] = []
    for n in names:
        p = os.path.join(HOME, n)
        if WIN:
            try:
                import winsys
                p = winsys.known_folder(n.lower())
            except Exception:  # noqa: BLE001
                pass
        elif not os.path.isdir(p):
            try:
                got = subprocess.run(["xdg-user-dir", n.upper()], capture_output=True, text=True, timeout=2, encoding="utf-8").stdout.strip()
                if got and got != HOME:
                    p = got
            except Exception:  # noqa: BLE001
                pass
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def _file_time(st: os.stat_result) -> float:
    # Windows keeps a creation time that catches files copied in with an old modified time; on Linux ctime also moves
    # on chmod/rsync, so the modified time (which browsers set to the download time) is the honest one there
    return max(st.st_mtime, st.st_ctime) if WIN else st.st_mtime


def _scan_dir(path: str, depth: int, old: dict, budget: list[int], fresh: dict, stats: dict) -> None:
    try:
        dm = os.stat(path).st_mtime
    except OSError:
        return
    prev = old.get(path)
    if prev and prev["m"] == dm:
        entry = prev
        stats["reused"] += 1
    else:
        files, subs = [], []
        try:
            with os.scandir(path) as it:
                for e in it:
                    if e.name.startswith("."):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in SKIP_DIRS:
                                subs.append(e.name)
                        elif e.is_file(follow_symlinks=False) and not e.name.lower().endswith(PARTIAL):
                            st = e.stat(follow_symlinks=False)
                            files.append([e.name, _file_time(st), st.st_size])
                    except OSError:
                        continue
        except OSError:
            return
        entry = {"m": dm, "d": subs, "f": files}
        stats["scanned"] += 1
    fresh[path] = entry
    budget[0] -= len(entry["f"])
    if depth < MAX_DEPTH and budget[0] > 0:
        for s in entry["d"]:
            _scan_dir(os.path.join(path, s), depth + 1, old, budget, fresh, stats)


def refresh(only: list[str] | None = None) -> dict:
    """Bring the index up to date. only: just these roots (the rest keep their cached listings)."""
    global _index
    with _lock:  # snapshot only: the scan itself runs unlocked so a query never waits on a big background scan
        old = _index["dirs"]
        t = dict(_index["t"])
    targets = only or roots()
    fresh: dict = {}
    stats = {"scanned": 0, "reused": 0}
    budget = [MAX_FILES]
    for r in targets:
        _scan_dir(r, 0, old, budget, fresh, stats)
    now = time.time()
    for r in targets:
        t[r] = now
    with _lock:
        if only:  # keep the other roots as they are now
            keep = {p: v for p, v in _index["dirs"].items() if not any(p == r or p.startswith(r + os.sep) for r in targets)}
            keep.update(fresh)
            fresh = keep
        _index = {"dirs": fresh, "t": {**_index["t"], **t} if only else t}
        _save()
    return stats


def _save() -> None:
    try:
        os.makedirs(STATE, exist_ok=True)
        tmp = INDEX_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_index, f, separators=(",", ":"))
        os.replace(tmp, INDEX_FILE)
    except OSError:
        pass


def _load() -> None:
    global _index, _loaded
    _loaded = True
    try:
        with open(INDEX_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and "dirs" in d and "t" in d:
            _index = d
    except (OSError, ValueError):
        pass


def ensure(hot: list[str] | None = None) -> None:
    """Make the index usable now: load the cache, refresh hot folders synchronously, stale ones in the background."""
    global _bg
    if not _loaded:
        _load()
    rs = roots()
    now = time.time()
    if not _index["dirs"]:  # first ever use: the hot folder now, the rest in the background (waited on a little)
        first = [r for r in rs if os.path.basename(r.rstrip("/\\")).lower() in ("downloads", "desktop")] or rs[:1]
        refresh(first)
        _bg = threading.Thread(target=refresh, daemon=True)
        _bg.start()
        _bg.join(4)
        return
    known = _index["t"]
    new = [r for r in rs if r not in known]
    if new:
        refresh(new)
    hot = [r for r in (hot if hot is not None else rs[:1]) if r in rs]
    stale_hot = [r for r in hot if now - known.get(r, 0) > HOT_AGE]
    if stale_hot:
        refresh(stale_hot)
    if any(now - known.get(r, 0) > COLD_AGE for r in rs) and not (_bg and _bg.is_alive()):
        _bg = threading.Thread(target=refresh, daemon=True)
        _bg.start()


def _all_files(under: list[str] | None = None):
    with _lock:
        dirs = _index["dirs"]
        for d, e in dirs.items():
            if under and not any(d == u or d.startswith(u + os.sep) for u in under):
                continue
            for name, t, size in e["f"]:
                yield os.path.join(d, name), t, size


# ---------------------------------------------------------------- understanding the request

class Query:
    def __init__(self) -> None:
        self.kind: str | None = None
        self.exts: set[str] | None = None
        self.name_test: str | None = None
        self.words: list[str] = []
        self.since: float | None = None
        self.until: float | None = None
        self.count = 8
        self.newest_first = True
        self.folders: list[str] = []
        self.verb = "find"          # find | open | reveal
        self.recency = False         # "last", "latest", "most recent"

    def __repr__(self) -> str:  # for tests and logs
        return (f"Query(kind={self.kind}, words={self.words}, since={self.since}, until={self.until}, "
                f"count={self.count}, folders={self.folders}, verb={self.verb})")


def _midnight(d: dt.datetime) -> dt.datetime:
    return d.replace(hour=0, minute=0, second=0, microsecond=0)


WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
NUMS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
        "nine": 9, "ten": 10, "couple": 2, "few": 3}


def parse_time(text: str, now: dt.datetime | None = None) -> tuple[float | None, float | None, str]:
    """Pull a time phrase out of text. Returns (since, until, text with the phrase removed)."""
    now = now or dt.datetime.now()
    today = _midnight(now)
    ts = lambda d: d.timestamp()  # noqa: E731
    low = text
    rules: list[tuple[str, callable]] = [
        (r"\b(?:the\s+)?day before yesterday\b", lambda m: (ts(today - dt.timedelta(days=2)), ts(today - dt.timedelta(days=1)))),
        (r"\byesterday(?:\s+(morning|afternoon|evening|night))?\b", lambda m: (ts(today - dt.timedelta(days=1)), ts(today))),
        (r"\b(?:this morning)\b", lambda m: (ts(today), ts(today.replace(hour=12)))),
        (r"\b(?:today|earlier today)\b", lambda m: (ts(today), None)),
        (r"\blast night\b", lambda m: (ts(today - dt.timedelta(hours=6)), ts(today + dt.timedelta(hours=4)))),
        (r"\b(?:this|the past|over the past)\s+week\b|\bthis week\b",
         lambda m: (ts(today - dt.timedelta(days=today.weekday())), None)),
        (r"\blast week\b", lambda m: (ts(today - dt.timedelta(days=today.weekday() + 7)),
                                      ts(today - dt.timedelta(days=today.weekday())))),
        (r"\bthis month\b", lambda m: (ts(today.replace(day=1)), None)),
        (r"\blast month\b", lambda m: (ts((today.replace(day=1) - dt.timedelta(days=1)).replace(day=1)), ts(today.replace(day=1)))),
        (r"\b(?:in\s+)?the\s+(?:last|past)\s+(\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|few|couple(?: of)?)\s+"
         r"(minute|hour|day|week|month)s?\b|\b(?:in\s+)?(?:last|past)\s+(\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|few)\s+(minute|hour|day|week|month)s?\b",
         None),
        (r"\b(?:last|past)\s+(hour|day)\b", None),
        (r"\b(\d+|an?|one|two|three|four|five|six|seven|eight|nine|ten|couple of|few)\s+(day|week|month)s?\s+ago\b", None),
        (r"\b(?:on\s+)?(?:last\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", None),
    ]
    for rx, fn in rules:
        m = re.search(rx, low)
        if not m:
            continue
        if fn:
            since, until = fn(m)
        else:
            g = [x for x in m.groups() if x]
            unit_s = {"minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400}
            if g and g[0] in WEEKDAYS:
                want = WEEKDAYS.index(g[0])
                back = (today.weekday() - want) % 7 or 7
                d0 = today - dt.timedelta(days=back)
                since, until = ts(d0), ts(d0 + dt.timedelta(days=1))
            elif "ago" in m.group(0):
                n = NUMS.get(g[0].replace(" of", ""), None) or int(g[0])
                span = unit_s[g[1]]
                since = ts(_midnight(dt.datetime.fromtimestamp(now.timestamp() - n * span)))
                until = since + max(span, 86400)
            elif len(g) == 1:  # "last hour" / "last day"
                since, until = now.timestamp() - unit_s[g[0]], None
            else:
                n = NUMS.get(g[0].replace(" of", ""), None) or int(g[0])
                since, until = now.timestamp() - n * unit_s[g[1]], None
        return since, until, (low[:m.start()] + " " + low[m.end():]).strip()
    return None, None, text


def parse(text: str, now: dt.datetime | None = None) -> Query | None:
    """Understand a find/open request about files. None if this is not one (so the caller carries on)."""
    low = re.sub(r"\s+", " ", text.lower().strip().rstrip(".!?").strip())
    low = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", low)
    low = re.sub(r"\s+please$", "", low)
    if re.match(r"^(?:open|show|go to|reveal)\s+(?:me\s+)?(?:my\s+|the\s+)?(?:downloads|documents|desktop|pictures|videos|music|screenshots)(?:\s+folder)?$", low):
        return None  # that is "open a folder": the instant-command path does it
    m = re.match(r"^(find|open|show|reveal|locate|get|pull up|bring up|list|search for|look for|look up|"
                 r"where(?:'s| is| are| was)|what(?:'s| is| are| were)|which|what (?:did i|have i) (?:download|save)(?:ed)?)\s+(?:me\s+)?(.*)$", low + " ")
    q = Query()
    if m:
        verb, rest = m.group(1), m.group(2)
        if verb.startswith("what did") or verb.startswith("what have"):
            rest = "downloaded " + rest
        elif re.match(r"what|which", verb) and not re.search(r"\b(?:download|recent|today|yesterday|latest|newest|last|week|month|ago)\w*\b", rest):
            return None  # "what is a pdf": a question, not a search
        q.verb = "open" if verb in ("open", "pull up", "bring up") else "reveal" if verb == "reveal" else "find"
        if verb == "show" and not re.search(r"\b(?:list|all|files|downloads|recent)\b", rest):
            q.verb = "open"
    elif re.match(r"^(?:my\s+)?(?:recent|latest|new)\s+(?:downloads?|files?|screenshots?)$", low) or \
            re.match(r"^(?:recent|latest)\s+(?:downloads?|files?)$", low):
        rest, q.verb = low, "find"
    else:
        return None
    if re.search(r"\b(?:in|with)\s+(?:the\s+|my\s+)?(?:folder|file manager|files app|explorer|dolphin|nautilus)\b|\bits (?:folder|location)\b", rest):
        q.verb = "reveal"
        rest = re.sub(r"\b(?:in|with)\s+(?:the\s+|my\s+)?(?:folder|file manager|files app|explorer|dolphin|nautilus)\b|\bits (?:folder|location)\b", " ", rest)
    if re.search(r"\b(?:file manager|files app|explorer|dolphin|nautilus|thunar)\b", rest):
        return None
    # a request that is about the web, an app or a window is somebody else's
    if re.search(r"\b(?:youtube|google|spotify|website|online|web|tab|window|app|application|email|e-mail|mail|chat|message|"
                 r"on (?:the )?(?:web|internet)|in (?:premiere|chrome|firefox|discord|whatsapp))\b", rest):
        return None
    if re.match(r"^(?:that|this|it|these|those|the selected(?: one| file)?|the one i(?: just)? (?:opened|clicked))(?: file| one| ones| files)?$", rest.strip()):
        return None  # points at the screen ("open that file"): not a search
    if re.match(r"^(?:the\s+|my\s+)?(?:files|file|file explorer|file browser)(?:\s+(?:app|application))?$", rest.strip()):
        return None  # "open files" opens the Files app
    since, until, rest = parse_time(rest, now)
    q.since, q.until = since, until
    # folders
    for m2 in re.finditer(r"\b(?:in|from|on|under|inside)\s+(?:my\s+|the\s+)?(downloads|documents|desktop|pictures|videos|music)(?:\s+folder)?\b", rest):
        q.folders.append(FOLDER_WORDS[m2.group(1)])
    rest = re.sub(r"\b(?:in|from|on|under|inside)\s+(?:my\s+|the\s+)?(?:downloads|documents|desktop|pictures|videos|music)(?:\s+folder)?\b", " ", rest)
    downloaded = bool(re.search(r"\bdownload(?:ed|s)?\b", rest))
    if downloaded and not q.folders:
        q.folders = ["Downloads"]
    q.recency = bool(re.search(r"\b(?:last|latest|newest|most recent|recent|recently)\b", rest))
    singular_recency = bool(re.search(r"\b(?:last|latest|newest|most recent)\b", rest)) and not re.search(r"\b(?:last|latest|newest|most recent)\s+\d+", rest)
    n = re.search(r"\b(?:last|latest|newest|most recent)\s+(\d+|two|three|four|five|six|seven|eight|nine|ten)\b", rest)
    if n:
        q.count = int(n.group(1)) if n.group(1).isdigit() else NUMS[n.group(1)]
        singular_recency = False
    tokens = re.findall(r"[\w'+&.-]+", rest)
    has_nounish = False
    kept: list[str] = []
    for tok in tokens:
        tl = tok.strip(".'")
        if tl in KINDS and q.kind is None:
            q.kind = tl
            q.exts, q.name_test = KINDS[tl]
            has_nounish = True
            continue
        if tl in ("file", "files", "folder", "folders", "document", "documents") or downloaded and tl.startswith("download"):
            has_nounish = True
            continue
        if tl in DOC_WORDS:
            has_nounish = True
            kept.append(tl)
            continue
        if tl in STOP or tl.isdigit() and n:
            continue
        kept.append(tl)
    if not (has_nounish or downloaded or q.recency and not kept):
        return None
    # plain "find X" with only a name and no file-ish noun is for the other rules (apps, sites)
    if q.kind is None and not (downloaded or any(w in DOC_WORDS for w in kept) or re.search(r"\bfiles?\b", rest)):
        return None
    q.words = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in kept if len(w) > 1]
    if singular_recency and q.kind and not re.search(r"\b" + re.escape(q.kind) + r"s\b", rest):
        q.count = 1
    if singular_recency and q.kind is None and re.search(r"\b(?:file|download)\b(?!s)", rest):
        q.count = 1
    if not n and (re.search(r"\b(?:all|every|list)\b", rest) or q.kind and q.kind.endswith("s") and q.kind not in ("slides", "docs")):
        q.count = 8
    return q


# ---------------------------------------------------------------- searching

def _norm(name: str) -> str:
    return re.sub(r"[_\-.()\[\]]+", " ", name.lower())


def search(q: Query, limit: int | None = None) -> list[dict]:
    want = {f.lower() for f in (q.folders or ["Downloads"])} | {"downloads", "desktop"}
    ensure([r for r in roots() if os.path.basename(r.rstrip("/\\")).lower() in want])
    under = None
    if q.folders:
        under = [r for r in roots() if os.path.basename(r.rstrip("/\\")) in q.folders or
                 os.path.basename(r.rstrip("/\\")).lower() in [f.lower() for f in q.folders]]
        if not under:
            under = [os.path.join(HOME, f) for f in q.folders]
    shots_dirs = ("screenshot", "screen shot", "screencast")
    for attempt in (0, 1):  # second pass also looks in folder names
        hits = []
        for path, t, size in _all_files(under):
            if q.since is not None and t < q.since:
                continue
            if q.until is not None and t >= q.until:
                continue
            name = os.path.basename(path)
            ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
            if q.exts is not None and ext not in q.exts:
                continue
            nn = _norm(name)
            if q.name_test and q.name_test not in nn and not any(s in path.lower() for s in shots_dirs):
                continue
            hay = nn if attempt == 0 else _norm(path)
            if not all(w in hay for w in q.words):
                continue
            hits.append({"path": path, "t": t, "size": size})
        if hits or not q.words or attempt:
            break
    hits.sort(key=lambda h: -h["t"])
    return hits[: (limit or q.count)]


def ago(t: float, now: float | None = None) -> str:
    now = now or time.time()
    d = max(0, now - t)
    if d < 90:
        return "just now"
    if d < 3600:
        return f"{int(d // 60)} min ago"
    n = dt.datetime.fromtimestamp(now)
    then = dt.datetime.fromtimestamp(t)
    days = (_midnight(n) - _midnight(then)).days
    clock = then.strftime("%H:%M")
    if days <= 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    if days < 7:
        return then.strftime("%A ") + clock
    return then.strftime(win_store.tf("%-d %b %Y") if not WIN else "%d %b %Y")


def pretty_path(p: str) -> str:
    return p.replace(HOME, "~", 1) if p.startswith(HOME) else p


def size_text(n: float) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return ""


# ---------------------------------------------------------------- open / reveal

def open_path(path: str) -> None:
    if WIN:
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reveal(path: str) -> None:
    """Show the file selected in the file manager (its folder if that is not possible)."""
    if WIN:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        return
    uri = "file://" + urllib.parse.quote(path)
    try:
        r = subprocess.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                            "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                            f"array:string:{uri}", "string:"], capture_output=True, timeout=4)
        if r.returncode == 0:
            return
    except (OSError, subprocess.SubprocessError):
        pass
    open_path(os.path.dirname(path))


# ---------------------------------------------------------------- tidy: plan

CATEGORY = [("Documents", DOC), ("Spreadsheets", SHEET), ("Presentations", SLIDE), ("Images", IMG), ("Videos", VID),
            ("Audio", AUD), ("Archives", ARCH), ("Installers", INST)]
COPY_SUFFIX = re.compile(r"(?:\s\(\d+\)|[ _-]copy(?:\s\d+)?)(?=\.[^.]+$|$)", re.I)


def category_of(name: str) -> str | None:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    for folder, exts in CATEGORY:
        if ext in exts:
            return folder
    return None


def _file_hash(path: str) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _free_name(dirpath: str, name: str, taken: set[str]) -> str:
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    cand, i = name, 2
    while os.path.exists(os.path.join(dirpath, cand)) or os.path.join(dirpath, cand) in taken:
        cand = f"{stem} ({i}){dot}{ext}"
        i += 1
    return cand


def plan_tidy(folder: str, now: float | None = None, installer_days: int = 30, settle: int = 600) -> dict:
    """Work out what tidying `folder` would do. Reads only (hashes duplicates); changes nothing.

    Returns {"folder", "moves": [(src, dst)], "trash": [(path, reason)], "left": n, "bytes_trash": n}.
    Only loose files directly in the folder are considered. Hidden files, partial downloads and anything touched in
    the last `settle` seconds are left alone.
    """
    now = now or time.time()
    loose: list[tuple[str, str, float, int]] = []
    try:
        with os.scandir(folder) as it:
            for e in it:
                if e.name.startswith(".") or not e.is_file(follow_symlinks=False) or e.name.lower().endswith(PARTIAL):
                    continue
                st = e.stat(follow_symlinks=False)
                if now - st.st_mtime < settle:
                    continue
                loose.append((e.path, e.name, st.st_mtime, st.st_size))
    except OSError as err:
        raise RuntimeError(f"can't read {pretty_path(folder)}: {err.strerror or err}") from err
    trash: list[tuple[str, str]] = []
    gone: set[str] = set()
    by_size: dict[int, list] = {}
    for item in loose:
        if item[3] > 0:
            by_size.setdefault(item[3], []).append(item)
    for group in by_size.values():
        if len(group) < 2:
            continue
        by_hash: dict[str, list] = {}
        for item in group:
            h = _file_hash(item[0])
            if h:
                by_hash.setdefault(h, []).append(item)
        for same in by_hash.values():
            if len(same) < 2:
                continue
            same.sort(key=lambda i: (bool(COPY_SUFFIX.search(i[1])), i[2], len(i[1])))
            keeper = same[0]
            for dup in same[1:]:
                trash.append((dup[0], f"same as {keeper[1]}"))
                gone.add(dup[0])
    for path, name, mtime, size in loose:
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if path not in gone and ext in INST and now - mtime > installer_days * 86400:
            trash.append((path, f"installer, {int((now - mtime) // 86400)} days old"))
            gone.add(path)
    moves: list[tuple[str, str]] = []
    taken: set[str] = set()
    left = 0
    for path, name, mtime, size in loose:
        if path in gone:
            continue
        cat = category_of(name)
        if not cat:
            left += 1
            continue
        dest_dir = os.path.join(folder, cat)
        new = _free_name(dest_dir, name, taken)
        dst = os.path.join(dest_dir, new)
        taken.add(dst)
        moves.append((path, dst))
    sizes = {p: s for p, _n, _m, s in loose}
    return {"folder": folder, "moves": moves, "trash": trash, "left": left,
            "bytes_trash": sum(sizes.get(p, 0) for p, _ in trash)}


def describe(plan: dict) -> tuple[str, list[str]]:
    """The confirmation text for the moves part of a plan."""
    name = os.path.basename(plan["folder"].rstrip("/\\")) or "folder"
    counts: dict[str, int] = {}
    for _s, d in plan["moves"]:
        c = os.path.basename(os.path.dirname(d))
        counts[c] = counts.get(c, 0) + 1
    parts = ", ".join(f"{c} {n}" for c, n in sorted(counts.items(), key=lambda kv: -kv[1]))
    head = f"Tidy {name}: move {len(plan['moves'])} files into folders ({parts}). Nothing is deleted."
    details = [f"{os.path.basename(s)}  →  {os.path.basename(os.path.dirname(d))}/" for s, d in plan["moves"][:6]]
    if len(plan["moves"]) > 6:
        details.append(f"…and {len(plan['moves']) - 6} more")
    return head, details


def describe_trash(plan: dict) -> tuple[str, list[str]]:
    n = len(plan["trash"])
    head = (f"Move {n} file{'s' if n != 1 else ''} to the Trash ({size_text(plan['bytes_trash'])}): "
            "duplicates and old installers. You can restore them from the Trash.")
    return head, [f"{os.path.basename(p)}  ({why})" for p, why in plan["trash"][:6]] + \
        ([f"…and {n - 6} more"] if n > 6 else [])


# ---------------------------------------------------------------- tidy: do

def _trash_dir() -> str:
    return os.path.join(os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "Trash")


def to_trash(path: str) -> str | None:
    """Send a file to the Trash (never a delete). Returns where it went on Linux so it can be restored."""
    if WIN:
        ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile("
              "$args[0], 'OnlyErrorDialogs', 'SendToRecycleBin')")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps, path], capture_output=True, timeout=30)
        if r.returncode != 0:
            raise OSError("could not use the Recycle Bin")
        return None
    base = _trash_dir()
    files, info = os.path.join(base, "files"), os.path.join(base, "info")
    os.makedirs(files, exist_ok=True)
    os.makedirs(info, exist_ok=True)
    name = os.path.basename(path)
    stem, dot, ext = name.rpartition(".") if "." in name.lstrip(".") else (name, "", "")
    cand, i = name, 2
    while os.path.exists(os.path.join(files, cand)) or os.path.exists(os.path.join(info, cand + ".trashinfo")):
        cand = f"{stem} {i}{dot}{ext}"
        i += 1
    when = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    with open(os.path.join(info, cand + ".trashinfo"), "w", encoding="utf-8") as f:
        f.write(f"[Trash Info]\nPath={urllib.parse.quote(path)}\nDeletionDate={when}\n")
    dest = os.path.join(files, cand)
    shutil.move(path, dest)
    return dest


def apply_moves(moves: list[tuple[str, str]]) -> list[tuple[str, str]]:
    done: list[tuple[str, str]] = []
    for src, dst in moves:
        if not os.path.isfile(src) or os.path.exists(dst):
            continue  # changed since the plan was made: leave it
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.move(src, dst)
        done.append((src, dst))
    return done


def apply_trash(items: list[tuple[str, str]]) -> list[tuple[str, str | None]]:
    done: list[tuple[str, str | None]] = []
    for path, _why in items:
        if not os.path.isfile(path):
            continue
        done.append((path, to_trash(path)))
    return done


def _journal(moved: list, trashed: list, folder: str) -> None:
    try:
        os.makedirs(STATE, exist_ok=True)
        with open(UNDO_FILE, "w", encoding="utf-8") as f:
            json.dump({"folder": folder, "when": time.time(), "moved": moved, "trashed": trashed}, f)
    except OSError:
        pass


def undo_last() -> tuple[int, int]:
    """Reverse the last tidy: moved files go back, trashed files come out of the Trash. Returns (moved, restored)."""
    try:
        with open(UNDO_FILE, encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        raise RuntimeError("nothing to undo") from None
    back = restored = 0
    for src, dst in j.get("moved", []):
        if os.path.isfile(dst) and not os.path.exists(src):
            shutil.move(dst, src)
            back += 1
            try:
                os.rmdir(os.path.dirname(dst))  # a folder the tidy made and that is now empty
            except OSError:
                pass
    for orig, where in j.get("trashed", []):
        if where and os.path.isfile(where) and not os.path.exists(orig):
            shutil.move(where, orig)
            try:
                os.remove(os.path.join(os.path.dirname(os.path.dirname(where)), "info", os.path.basename(where) + ".trashinfo"))
            except OSError:
                pass
            restored += 1
    try:
        os.remove(UNDO_FILE)
    except OSError:
        pass
    return back, restored


# ---------------------------------------------------------------- what the daemon calls

LAST: list[str] = []      # paths of the last list shown, for "open the second one"
LAST_AT = 0.0             # when it was shown: an old list is stale, and "open the second one" then means the screen
LAST_TTL = 600


def match(text: str) -> tuple[str, dict] | None:
    """fast_path hook: (label, action) or None. The action is run by run()."""
    low = re.sub(r"\s+", " ", text.lower().strip().rstrip(".!?").strip())
    low = re.sub(r"^(?:hey\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", low)
    m = re.match(r"^(?:clean\s*up|clean|tidy(?:\s+up)?|organi[sz]e|sort(?:\s+out)?|declutter|sort out)\s+(?:up\s+)?(?:my\s+|the\s+)?"
                 r"(downloads|desktop|documents)(?:\s+folder)?$", low)
    if m:
        return "Tidying " + m.group(1).capitalize(), {"do": "files", "op": "tidy", "folder": m.group(1).capitalize()}
    if re.match(r"^undo\s+(?:the\s+|my\s+|that\s+)?(?:last\s+)?(?:clean\s*up|tidy(?:ing)?|organi[sz]ing|sort(?:ing)?)(?:\s+of\s+\w+)?$", low):
        return "Undoing the cleanup", {"do": "files", "op": "undo"}
    m = re.match(r"^(?:open|show|reveal)\s+(?:me\s+)?(?:the\s+)?(first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|\d)(?:\s+(?:one|file|result)|(?:st|nd|rd|th))?"
                 r"(?:\s+(?:one|file|result))?$|^open\s+(?:result|number|file)\s+(\d)$", low)
    if m and LAST and time.time() - LAST_AT < LAST_TTL:
        w = (m.group(1) or m.group(2))
        n = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5}.get(w) or int(w)
        return "Opening file", {"do": "files", "op": "nth", "n": n, "reveal": low.startswith("reveal")}
    q = parse(text)
    if q:
        return ("Opening file" if q.verb == "open" else "Finding files"), {"do": "files", "op": "find", "text": text}
    return None


def _card_items(hits: list[dict]) -> list[str]:
    now = time.time()
    return [f"{os.path.basename(h['path'])}\n{pretty_path(os.path.dirname(h['path']))} · {ago(h['t'], now)} · {size_text(h['size'])}"
            for h in hits]


def _card_files(hits: list[dict]) -> list[dict]:
    """The same hits as data, for the bloom's Files beat: name, size (text and bytes, for the bar), folder, full path."""
    return [{"text": os.path.basename(h["path"]), "size": size_text(h["size"]), "bytes": int(h["size"]),
             "folder": os.path.dirname(h["path"]), "path": h["path"]} for h in hits]


def run(a: dict, emit, confirm) -> str:
    """Do a files action. confirm(summary) -> bool is the daemon's ask-the-user flow."""
    global LAST, LAST_AT
    op = a.get("op")
    if op == "find":
        q = parse(a["text"])
        if q is None:
            raise RuntimeError("I couldn't tell which file you mean")
        hits = search(q)
        if not hits and q.words and q.verb != "reveal":
            hits = _fallback_name_search(q)
        if not hits:
            what = " ".join(q.words) or (q.kind or "file")
            say = f"I couldn't find a {what}" + (" in that time" if q.since else "")
            emit("card", {"type": "info", "icon": "search_off", "title": "No files found", "text": say})
            emit("say", say)
            return say
        LAST = [h["path"] for h in hits]
        LAST_AT = time.time()
        if q.verb in ("open", "reveal") and (len(hits) == 1 or q.count == 1):
            top = hits[0]
            (reveal if q.verb == "reveal" else open_path)(top["path"])
            base = os.path.basename(top["path"])
            say = ("Showing " if q.verb == "reveal" else "Opened ") + base
            emit("card", {"type": "info", "icon": "description", "title": base,
                          "text": f"{pretty_path(os.path.dirname(top['path']))} · {ago(top['t'])}"})
            emit("say", say)
            return say
        say = (f"Found {hits[0] and os.path.basename(hits[0]['path'])}" if len(hits) == 1 else
               f"Found {len(hits)} files. Newest is {os.path.basename(hits[0]['path'])}. Say open the first one to open it")
        emit("card", {"type": "notes", "icon": "folder_open", "title": "Files", "items": _card_items(hits),
                      "kind": "files", "files": _card_files(hits)})
        emit("say", say)
        return say
    if op == "nth":
        if not LAST or not 1 <= a["n"] <= len(LAST):
            raise RuntimeError("no list to pick from")
        p = LAST[a["n"] - 1]
        (reveal if a.get("reveal") else open_path)(p)
        say = ("Showing " if a.get("reveal") else "Opened ") + os.path.basename(p)
        emit("say", say)
        return say
    if op == "tidy":
        return _tidy(a, emit, confirm)
    if op == "undo":
        back, restored = undo_last()
        say = f"Put {back} files back" + (f" and restored {restored} from the Trash" if restored else "")
        emit("card", {"type": "info", "icon": "undo", "title": "Cleanup undone", "text": say})
        emit("say", say)
        _invalidate()
        return say
    raise RuntimeError(f"unknown files action {op!r}")


def _fallback_name_search(q: Query) -> list[dict]:
    """Nothing in the indexed folders: look anywhere under home by file name (what 'find the file called X' always did)."""
    if WIN or not shutil.which("fd") or not q.words:
        return []
    try:
        out = subprocess.run(["fd", "-i", "--max-results", "8", "-t", "f", ".*".join(q.words), HOME],
                             capture_output=True, text=True, timeout=8, encoding="utf-8").stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []
    hits = []
    for p in out:
        try:
            st = os.stat(p)
        except OSError:
            continue
        hits.append({"path": p, "t": _file_time(st), "size": st.st_size})
    hits.sort(key=lambda h: -h["t"])
    return hits


def _invalidate() -> None:
    with _lock:
        _index["t"] = {}


def _tidy(a: dict, emit, confirm) -> str:
    folder = next((r for r in roots() if os.path.basename(r.rstrip("/\\")).lower() == str(a.get("folder", "")).lower()), None)
    if not folder:
        raise RuntimeError(f"I can't find your {a.get('folder')} folder")
    plan = plan_tidy(folder)
    name = os.path.basename(folder)
    if not plan["moves"] and not plan["trash"]:
        say = f"{name} is already tidy"
        emit("card", {"type": "info", "icon": "done_all", "title": "Nothing to tidy", "text": say})
        emit("say", say)
        return say
    moved: list = []
    trashed: list = []
    said: list[str] = []
    if plan["moves"]:
        head, details = describe(plan)
        if confirm(head + "\n" + "\n".join(details)):
            moved = apply_moves(plan["moves"])
            said.append(f"moved {len(moved)} files into folders")
        else:
            said.append("left the files where they are")
    if plan["trash"]:
        head, details = describe_trash(plan)
        if confirm(head + "\n" + "\n".join(details)):
            trashed = apply_trash(plan["trash"])
            said.append(f"sent {len(trashed)} to the Trash")
        else:
            said.append("kept the duplicates and installers")
    if moved or trashed:
        _journal(moved, trashed, folder)
        _invalidate()
    say = f"{name}: " + ", ".join(said) + (". Say undo the cleanup to put it back" if moved or trashed else "")
    emit("card", {"type": "info", "icon": "cleaning_services", "title": f"{name} tidied" if moved or trashed else "Nothing changed",
                  "text": say})
    emit("say", say)
    return say
