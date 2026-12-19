"""Quick actions palette: the search behind the bar's Spotlight-style box (Ctrl+K).

search(query) returns up to LIMIT items, best first, mixed from six sources:
  command   the instant commands (quick.py), plus what you typed if quick.py understands it as it is
  widget    cards that show something (timers, now playing, weather, system...)
  app       installed apps (Linux .desktop files, Windows Start Menu shortcuts, macOS .app bundles)
  file      recent files and the top of your Documents/Downloads/Desktop/Pictures/Videos/Music folders
  routine   named routines saved in routines.json in the Nimbus config folder
  recent    what you ran from the palette lately

Every item is a small JSON object {id, kind, title, sub, icon, text}. The bar only ever sends back an `id`; the
daemon looks it up in the results it sent last, so the bar cannot make the daemon open an arbitrary path or run
an arbitrary command. Apps, files and routines run here (run_item); the other kinds are plain requests that the
bar sends through its normal path, so consent, dry-run and "asks before deleting" behave as always.

Everything that differs between operating systems sits in the small adapters at the top (apps, recent files,
opening things). Nothing here needs a GUI, a network or a model.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    STATE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.join(HOME, "AppData", "Local"), "nimbus", "state")
elif MAC:
    CONFIG_DIR = os.path.join(HOME, "Library", "Application Support", "nimbus")
    STATE = os.path.join(HOME, "Library", "Application Support", "nimbus", "state")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
    STATE = os.path.join(os.environ.get("XDG_STATE_HOME", os.path.join(HOME, ".local", "state")), "nimbus")

LIMIT = 7
KIND_WEIGHT = {"command": 60, "routine": 55, "widget": 40, "app": 30, "recent": 20, "file": 0, "ask": -10_000}
KIND_LABEL = {"command": "Command", "widget": "Widget", "app": "App", "file": "File", "routine": "Routine",
              "recent": "Recent", "ask": "Ask", "fill": "Command"}


# ================================================================ fuzzy matching

def _score_token(tok: str, text: str, words: list[str]) -> float | None:
    """How well one query word matches a lowercase text, or None."""
    if tok == text:
        return 1000.0
    if text.startswith(tok):
        return 800.0 - len(text) * 0.5
    for i, w in enumerate(words):
        if w.startswith(tok):
            return 600.0 - i * 20 - len(text) * 0.3
    pos = text.find(tok)
    if pos >= 0:
        return 400.0 - pos * 4 - len(text) * 0.3
    if len(tok) < 2:
        return None
    # letters in order ("ffx" finds "firefox"), tighter is better
    i, first, last = 0, -1, -1
    for j, ch in enumerate(text):
        if i < len(tok) and ch == tok[i]:
            if first < 0:
                first = j
            last = j
            i += 1
    if i < len(tok):
        return None
    span = last - first + 1
    if span > len(tok) * 3:
        return None
    return 200.0 - (span - len(tok)) * 8 - first * 2


def fuzzy(query: str, *texts: str) -> float | None:
    """Score of a query against a name and optional keywords, None if any query word fails to match.
    The first text is the title; the rest (keywords) count a bit less."""
    toks = query.lower().split()
    if not toks:
        return 0.0
    total = 0.0
    for tok in toks:
        best = None
        for n, text in enumerate(texts):
            low = text.lower()
            s = _score_token(tok, low, re.findall(r"[a-z0-9]+", low))
            if s is not None:
                s -= 60 * (n > 0)
                if best is None or s > best:
                    best = s
        if best is None:
            return None
        total += best
    return total / len(toks)


# ================================================================ the catalog of instant commands

# (title, request, icon, keywords, kind). A request ending in a space is only started ("fill"): the bar types it
# into the box and you finish it. Every other request must be understood by quick.match (tests check this).
CATALOG: list[tuple[str, str, str, str, str]] = [
    ("Time", "what time is it", "schedule", "clock now", "widget"),
    ("Date", "what's the date", "calendar_today", "today day", "widget"),
    ("Weather", "what's the weather", "partly_cloudy_day", "forecast rain temperature", "widget"),
    ("System stats", "system stats", "memory", "cpu ram gpu battery usage", "widget"),
    ("Now playing", "what's playing", "graphic_eq", "music song track media", "widget"),
    ("Timers", "show my timers", "timer", "countdown alarms", "widget"),
    ("Notes", "read my notes", "sticky_note_2", "memo", "widget"),
    ("Clipboard", "what's in my clipboard", "content_paste", "paste copied", "widget"),
    ("IP address", "what's my ip", "language", "network", "widget"),
    ("Last download", "open my last download", "download", "latest file", "widget"),
    ("Calendar today", "what's on my calendar today", "event", "agenda schedule meetings", "widget"),
    ("Next event", "what's my next event", "event_upcoming", "calendar meeting", "widget"),
    ("Unread mail", "check my mail", "mail", "email inbox", "widget"),
    ("Screenshot", "take a screenshot", "screenshot_monitor", "capture screen print", "command"),
    ("Pause or play", "pause", "play_pause", "music media toggle", "command"),
    ("Next track", "next song", "skip_next", "music media skip", "command"),
    ("Previous track", "previous song", "skip_previous", "music media back", "command"),
    ("Volume up", "volume up", "volume_up", "louder sound audio", "command"),
    ("Volume down", "volume down", "volume_down", "quieter sound audio", "command"),
    ("Mute", "mute", "volume_off", "silence sound audio", "command"),
    ("Mute microphone", "mute the mic", "mic_off", "microphone", "command"),
    ("Brightness up", "brightness up", "brightness_high", "screen display", "command"),
    ("Brightness down", "brightness down", "brightness_low", "screen display dim", "command"),
    ("Do not disturb on", "turn on do not disturb", "do_not_disturb_on", "dnd focus notifications quiet", "command"),
    ("Do not disturb off", "turn off do not disturb", "notifications_active", "dnd notifications", "command"),
    ("Night light on", "turn on night light", "bedtime", "blue light warm", "command"),
    ("Night light off", "turn off night light", "light_mode", "blue light warm", "command"),
    ("Wi-Fi off", "turn off wifi", "wifi_off", "wireless network airplane", "command"),
    ("Wi-Fi on", "turn on wifi", "wifi", "wireless network", "command"),
    ("Bluetooth off", "turn off bluetooth", "bluetooth_disabled", "wireless", "command"),
    ("Bluetooth on", "turn on bluetooth", "bluetooth", "wireless", "command"),
    ("Lock screen", "lock the screen", "lock", "secure away", "command"),
    ("Close window", "close this window", "close", "quit exit", "command"),
    ("Maximize window", "maximize this window", "fullscreen", "full screen big", "command"),
    ("Settings", "open settings", "settings", "preferences control panel", "command"),
    ("Set a timer…", "set a timer for ", "timer", "countdown minutes", "fill"),
    ("Remind me…", "remind me in 30 minutes to ", "notifications", "reminder alarm", "fill"),
    ("Remember…", "remember that ", "bookmark", "memory note save", "fill"),
    ("Calculate…", "what is ", "calculate", "math sum", "fill"),
    ("Convert…", "convert 10 km to miles", "straighten", "units currency", "command"),
    ("Open…", "open ", "open_in_new", "launch start app website folder", "fill"),
    ("Search YouTube…", "search youtube for ", "smart_display", "video watch", "fill"),
    ("Play…", "play ", "play_circle", "music spotify song", "fill"),
]

# Things that must never run without the user's say-so stay out of routines (they run from the bar instead).
ROUTINE_REFUSES = {"power", "forget", "compose", "cancel_timer", "add_event"}

# Programs and scripts are never opened from the file list: a file in Downloads must not run just because you picked it.
RUNNABLE = {".exe", ".com", ".scr", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi",
            ".msp", ".jar", ".hta", ".reg", ".cpl", ".sh", ".bash", ".run", ".desktop", ".appimage", ".command", ".pif"}


def is_runnable(path: str) -> bool:
    name = os.path.basename(path).lower()
    if name.endswith(".lnk"):      # a Recent shortcut: it points at a document you already opened
        return False
    return os.path.splitext(name)[1] in RUNNABLE


def _item(id_: str, kind: str, title: str, sub: str = "", icon: str = "bolt", text: str = "", **extra) -> dict:
    d = {"id": id_, "kind": kind, "title": title, "sub": sub, "icon": icon, "text": text,
         "label": KIND_LABEL.get(kind, kind.title())}
    d.update(extra)
    return d


# ================================================================ OS adapters

def _desktop_names(txt: str) -> tuple[str, str] | None:
    main = txt.split("\n[", 1)[0]
    if re.search(r"^(?:NoDisplay|Hidden)=true", main, re.M):
        return None
    if not re.search(r"^Type=Application", main, re.M):
        return None
    name = re.search(r"^Name=(.+)$", main, re.M)
    if not name:
        return None
    gen = re.search(r"^GenericName=(.+)$", main, re.M)
    kw = re.search(r"^Keywords=(.+)$", main, re.M)
    return name.group(1).strip(), " ".join(x for x in (gen and gen.group(1), kw and kw.group(1).replace(";", " ")) if x)


def apps_linux() -> list[dict]:
    dirs = [os.path.join(HOME, ".local/share/applications")] + [
        os.path.join(d, "applications") for d in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":")]
    seen: set[str] = set()
    out = []
    for d in dirs:
        try:
            files = sorted(os.listdir(d))
        except OSError:
            continue
        for f in files:
            if not f.endswith(".desktop") or f in seen:
                continue
            seen.add(f)
            try:
                with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                    got = _desktop_names(fh.read())
            except OSError:
                continue
            if got:
                out.append({"name": got[0], "keywords": got[1], "target": f[:-8]})
    return out


def apps_windows(roots: list[str] | None = None) -> list[dict]:
    """Start Menu shortcuts: what the Start menu itself would list."""
    if roots is None:
        roots = [os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "Microsoft", "Windows", "Start Menu", "Programs"),
                 os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"),
                              "Microsoft", "Windows", "Start Menu", "Programs")]
    seen: set[str] = set()
    out = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                stem, ext = os.path.splitext(f)
                if ext.lower() not in (".lnk", ".url", ".appref-ms") or re.search(r"uninstall|readme|release notes|help\b", stem, re.I):
                    continue
                if stem.lower() in seen:
                    continue
                seen.add(stem.lower())
                out.append({"name": stem, "keywords": "", "target": os.path.join(dirpath, f)})
    return out


def apps_macos(roots: list[str] | None = None) -> list[dict]:
    roots = roots or ["/Applications", "/System/Applications", os.path.join(HOME, "Applications")]
    out, seen = [], set()
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for n in names:
            if n.endswith(".app") and n not in seen:
                seen.add(n)
                out.append({"name": n[:-4], "keywords": "", "target": os.path.join(root, n)})
    return out


def list_apps() -> list[dict]:
    return apps_windows() if WIN else apps_macos() if MAC else apps_linux()


def launch_app(target: str) -> None:
    if WIN:
        os.startfile(target)  # noqa: S606  (a Start Menu shortcut path taken from our own index)
    elif MAC:
        subprocess.Popen(["open", "-a", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    elif shutil.which("gtk-launch"):
        subprocess.Popen(["gtk-launch", target], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["gio", "launch", target + ".desktop"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_file(path: str) -> None:
    if WIN:
        os.startfile(path)  # noqa: S606
    elif MAC:
        subprocess.Popen(["open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", path], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def recent_files_linux(path: str | None = None, limit: int = 40) -> list[str]:
    path = path or os.path.join(HOME, ".local", "share", "recently-used.xbel")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            txt = fh.read()
    except OSError:
        return []
    out = []
    for href in re.findall(r'<bookmark href="file://([^"]+)"', txt)[::-1]:  # the file lists oldest first
        p = urllib.parse.unquote(href)
        if os.path.isfile(p) and p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


def recent_files_windows(folder: str | None = None, limit: int = 40) -> list[str]:
    """The shortcuts Windows keeps of files you opened. We list and open the shortcut itself (startfile follows it)."""
    folder = folder or os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"),
                                    "Microsoft", "Windows", "Recent")
    try:
        entries = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".lnk")]
    except OSError:
        return []
    entries.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0, reverse=True)
    return entries[:limit]


def recent_files() -> list[str]:
    return recent_files_windows() if WIN else [] if MAC else recent_files_linux()


def user_folders() -> list[str]:
    names = ("Documents", "Downloads", "Desktop", "Pictures", "Videos", "Movies", "Music")
    return [p for p in (os.path.join(HOME, n) for n in names) if os.path.isdir(p)]


def scan_folders(roots: list[str], depth: int = 2, cap: int = 4000) -> list[str]:
    out: list[str] = []
    for root in roots:
        base = root.rstrip("/\\").count(os.sep)
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
            if dirpath.rstrip("/\\").count(os.sep) - base >= depth:
                dirs[:] = []
            for f in files:
                if not f.startswith("."):
                    out.append(os.path.join(dirpath, f))
                    if len(out) >= cap:
                        return out
    return out


# ================================================================ what the palette remembers

class Store:
    """What you ran lately and how often: palette.json in the state folder (private to you)."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or os.path.join(STATE, "palette.json")
        self.lock = threading.Lock()
        self.data = {"recent": [], "uses": {}}
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            if isinstance(d, dict):
                self.data["recent"] = [r for r in d.get("recent", []) if isinstance(r, dict) and r.get("text")][-30:]
                self.data["uses"] = {k: v for k, v in (d.get("uses") or {}).items() if isinstance(v, list) and len(v) == 2}
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh)
            os.replace(tmp, self.path)
            if not WIN:
                os.chmod(self.path, 0o600)
        except OSError:
            pass

    def record(self, item: dict, now: float | None = None) -> None:
        now = now or time.time()
        with self.lock:
            n = self.data["uses"].get(item["id"], [0, 0])[0] + 1
            self.data["uses"][item["id"]] = [n, now]
            if len(self.data["uses"]) > 400:  # keep the most recently used
                keep = sorted(self.data["uses"].items(), key=lambda kv: kv[1][1], reverse=True)[:300]
                self.data["uses"] = dict(keep)
            if item.get("text") and item["kind"] in ("command", "widget", "recent", "ask", "fill"):
                rec = [r for r in self.data["recent"] if r["text"] != item["text"]]
                rec.append({"text": item["text"], "title": item["title"], "icon": item.get("icon", "history"), "at": now})
                self.data["recent"] = rec[-30:]
            self.save()

    def bonus(self, id_: str, now: float | None = None) -> float:
        n, last = self.data["uses"].get(id_, [0, 0])
        if not n:
            return 0.0
        age_days = max(0.0, ((now or time.time()) - last) / 86400)
        return min(n, 8) * 12 + max(0.0, 40 - age_days * 4)

    def recents(self) -> list[dict]:
        return list(reversed(self.data["recent"]))


# ================================================================ routines

def load_routines(path: str | None = None) -> list[dict]:
    """Saved routines: {"routines": [{"name": "Morning", "steps": ["open spotify", "volume 30"]}]} in routines.json."""
    path = path or os.path.join(CONFIG_DIR, "routines.json")
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return []
    rows = d.get("routines") if isinstance(d, dict) else d
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and str(r.get("name", "")).strip() and isinstance(r.get("steps"), list):
            steps = [str(s).strip() for s in r["steps"] if str(s).strip()]
            if steps:
                out.append({"name": str(r["name"]).strip()[:60], "steps": steps[:20]})
    return out


# ================================================================ the index and the search

class Palette:
    def __init__(self, store: Store | None = None, *, apps=None, files=None, recent=None, routines=None,
                 now=None, match=None) -> None:
        self.store = store or Store()
        self._apps, self._files, self._recent, self._routines = apps, files, recent, routines
        self._match = match
        self._now = now or time.time
        self._cache: dict[str, tuple[float, list]] = {}
        self._busy: set[str] = set()
        self.last: dict[str, dict] = {}  # id -> item of the last search: all the bar can ask to run

    # -- cached, never blocking: the first search after start may not have apps or files yet
    def _cached(self, key: str, ttl: float, build) -> list:
        got = self._cache.get(key)
        stale = not got or self._now() - got[0] > ttl
        if stale and key not in self._busy:
            self._busy.add(key)

            def go():
                try:
                    self._cache[key] = (self._now(), build())
                except Exception:  # noqa: BLE001
                    self._cache[key] = (self._now(), got[1] if got else [])
                finally:
                    self._busy.discard(key)
            threading.Thread(target=go, daemon=True).start()
        return got[1] if got else []

    def warm(self, wait: float = 0) -> None:
        self.apps(); self.files()
        end = time.time() + wait
        while self._busy and time.time() < end:
            time.sleep(0.01)

    def apps(self) -> list[dict]:
        return self._cached("apps", 600, self._apps or list_apps)

    def files(self) -> list[dict]:
        def build():
            seen, out = set(), []
            for p in (self._recent or recent_files)():
                if p not in seen:
                    seen.add(p); out.append({"path": p, "recent": True})
            for p in (self._files or (lambda: scan_folders(user_folders())))():
                if p not in seen:
                    seen.add(p); out.append({"path": p, "recent": False})
            return out
        return self._cached("files", 180, build)

    def routines(self) -> list[dict]:
        return (self._routines or load_routines)()

    def _quick_match(self, text: str):
        if self._match:
            return self._match(text)
        try:
            import quick
            return quick.match(text)
        except Exception:  # noqa: BLE001
            return None

    # -- candidates
    def _candidates(self, query: str) -> list[dict]:
        items = []
        for title, text, icon, kw, kind in CATALOG:
            if kind == "fill":
                items.append(_item("cmd:" + text, "fill", title, text.strip(), icon, text, kw=kw))
            else:
                items.append(_item("cmd:" + text, kind, title, text, icon, text, kw=kw))
        for a in self.apps():
            items.append(_item("app:" + a["target"], "app", a["name"], "Open app", "apps", "", kw=a.get("keywords", ""),
                               target=a["target"]))
        for r in self.routines():
            items.append(_item("routine:" + r["name"].lower(), "routine", r["name"], f"{len(r['steps'])} steps · " +
                               ", ".join(r["steps"])[:60], "playlist_play", "", kw="routine", steps=r["steps"]))
        for rec in self.store.recents():
            items.append(_item("recent:" + rec["text"], "recent", rec["title"] if rec["title"] != rec["text"] else rec["text"],
                               rec["text"] if rec["title"] != rec["text"] else "Recent request", "history", rec["text"],
                               at=rec["at"]))
        if query.strip():  # files only when searching: an empty box would list a random folder
            for f in self.files():
                p = f["path"]
                if is_runnable(p):
                    continue
                name = os.path.basename(p)
                if f["recent"] and name.lower().endswith(".lnk"):
                    name = name[:-4]
                items.append(_item("file:" + p, "file", name, _shorten(os.path.dirname(p)), "description", "",
                                   path=p, recentFile=f["recent"]))
        return items

    def search(self, query: str, limit: int = LIMIT) -> list[dict]:
        q = query.strip()
        now = self._now()
        out: list[dict] = []
        if not q:
            # nothing typed: what you did lately, then your routines and the commands you use most
            seen = set()
            for rec in self.store.recents()[:4]:
                seen.add(rec["text"])
                out.append(_item("recent:" + rec["text"], "recent", rec["title"], rec["text"] if rec["title"] != rec["text"] else "Recent request",
                                 "history", rec["text"]))
            for r in self.routines()[:2]:
                out.append(_item("routine:" + r["name"].lower(), "routine", r["name"], f"{len(r['steps'])} steps", "playlist_play", "",
                                 steps=r["steps"]))
            defaults = ["what time is it", "what's the weather", "take a screenshot", "system stats", "what's playing", "open "]
            by_text = {c[1]: c for c in CATALOG}
            used = sorted((c for c in CATALOG if c[4] != "fill"), key=lambda c: -self.store.bonus("cmd:" + c[1], now))
            order = [by_text[t] for t in defaults if t in by_text]
            order = [c for c in used if self.store.bonus("cmd:" + c[1], now) > 0] + order
            for title, text, icon, kw, kind in order:
                if text in seen or any(o["id"] == "cmd:" + text for o in out):
                    continue
                out.append(_item("cmd:" + text, "fill" if kind == "fill" else kind, title, text.strip(), icon, text))
            out = out[:limit]
        else:
            scored = []
            for it in self._candidates(q):
                s = fuzzy(q, it["title"], it.get("kw", ""), it["sub"] if it["kind"] == "recent" else "")
                if s is None:
                    continue
                s += KIND_WEIGHT.get(it["kind"], 0) + self.store.bonus(it["id"], now)
                if it["kind"] == "file" and it.get("recentFile"):
                    s += 25
                if it["kind"] == "recent":  # a recent request that is also a catalog command shows once
                    if any(c[1] == it["text"] for c in CATALOG):
                        continue
                scored.append((s, it))
            scored.sort(key=lambda p: (-p[0], p[1]["title"].lower()))
            seen_ids: set[str] = set()
            for s, it in scored:
                if it["id"] in seen_ids:
                    continue
                seen_ids.add(it["id"])
                out.append(it)
            out = out[: max(0, limit - 2)]
            m = self._quick_match(q)
            same = any(it["text"] and (it["text"] == q or (self._quick_match(it["text"]) or (0, 1))[1] == m[1])
                       for it in out) if m else True
            if m and not same:  # what you typed is itself an instant command: first
                out.insert(0, _item("cmd:" + q, "command", m[0], q, "bolt", q, typed=True))
            out = out[: limit - 1]
            out.append(_item("ask:" + q, "ask", "Ask Nimbus", q, "auto_awesome", q))
        self.last = {it["id"]: it for it in out}
        return [{k: v for k, v in it.items() if k not in ("target", "path", "steps", "kw", "recentFile", "typed", "at")} for it in out]

    # -- doing it
    def run_item(self, id_: str, emit) -> bool:
        """Run an app, file or routine from the last results. Text kinds (commands, asks) are sent by the bar."""
        it = self.last.get(id_)
        if not it:
            return False
        self.store.record(it, self._now())
        kind = it["kind"]
        if kind == "app":
            apps = {a["target"] for a in self.apps()}
            if it["target"] not in apps:
                return False
            launch_app(it["target"])
            emit("say", f"Opening {it['title']}")
        elif kind == "file":
            if is_runnable(it["path"]):
                emit("say", "Nimbus does not run programs from the file list")
                return False
            if not os.path.exists(it["path"]):
                emit("say", "That file is gone")
                return False
            open_file(it["path"])
            emit("say", f"Opening {it['title']}")
        elif kind == "routine":
            self.run_routine(it, emit)
        return True

    def run_routine(self, r: dict, emit) -> None:
        """Run a routine's steps with the instant commands. A step that needs the assistant, or that sends, deletes
        or powers off, stops the routine: those run from the bar, where Nimbus asks first."""
        import quick
        done = 0
        for step in r["steps"]:
            m = self._quick_match(step)
            if not m:
                emit("say", f"Stopped at “{step}”: it needs the assistant. Ask it from the bar.")
                return
            if m[1]["do"] in ROUTINE_REFUSES:
                emit("say", f"Stopped at “{step}”: run that one from the bar so it can ask you first.")
                return
            try:
                quick.run(m[1], emit)
            except Exception as e:  # noqa: BLE001  (a step failed: say which)
                emit("say", f"Stopped at “{step}”: {str(e)[:80] or 'it failed'}")
                return
            done += 1
        emit("say", f"{r.get('name') or r.get('title')}: {done} steps done")


def _shorten(p: str) -> str:
    return "~" + p[len(HOME):] if p.startswith(HOME) else p


# ================================================================ daemon hooks

PALETTE: Palette | None = None


def instance() -> Palette:
    global PALETTE
    if PALETTE is None:
        PALETTE = Palette()
        PALETTE.warm()
    return PALETTE


def on_query(o: dict) -> dict:
    """{"cmd":"palette","q":"fire","seq":3} -> the data of a "palette" event."""
    q = str(o.get("q", ""))[:200]
    return {"seq": o.get("seq", 0), "q": q, "items": instance().search(q)}


def on_run(o: dict, emit) -> None:
    """{"cmd":"palette_run","id":"app:firefox"}: record it, and do it if it is an app, file or routine."""
    p = instance()
    id_ = str(o.get("id", ""))
    if not p.run_item(id_, emit) and id_ not in p.last:
        emit("say", "That result is out of date")
