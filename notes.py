"""Quick capture notes and todos, kept as plain Markdown that Obsidian opens as a vault.

Folder: config.json "notes_dir" (or $NIMBUS_NOTES_DIR), default ~/Documents/Nimbus Notes.
  Daily/YYYY-MM-DD.md  one file per day, "- 14:32 the note" lines (Obsidian daily-notes layout)
  Todos.md             "- [ ] thing ➕ 2026-12-19" / "- [x] thing ➕ 2026-12-19 ✅ 2026-12-20" (Obsidian Tasks format)
Any other .md file in the folder is searched too, so an existing vault works. Nothing is ever deleted: finishing a
todo ticks its box.

Used by quick.py: do ("note", "read_notes", "todo_add", "todo_list", "todo_done", "note_search", "notes_dir").
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
import threading
import time

HOME = os.path.expanduser("~")
WIN = sys.platform.startswith("win")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")
CONFIG = os.path.join(CONFIG_DIR, "config.json")
TODOS = "Todos.md"
MAX_FILES = 5000
MAX_BYTES = 1_000_000
_lock = threading.RLock()
_cache: dict[str, tuple[float, int, list[str]]] = {}  # path -> (mtime, size, lines)


# ---------------------------------------------------------------- where

def _documents() -> str:
    if WIN:
        try:
            import winsys
            return winsys.known_folder("documents")
        except Exception:  # noqa: BLE001
            pass
    return os.path.join(HOME, "Documents")


def legacy_file() -> str:
    return os.path.join(_documents(), "Nimbus notes.md")


def notes_dir() -> str:
    env = os.environ.get("NIMBUS_NOTES_DIR")
    if env:
        return os.path.expanduser(env)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            d = json.load(f).get("notes_dir")
        if isinstance(d, str) and d.strip():
            return os.path.expanduser(d.strip())
    except (OSError, ValueError, AttributeError):
        pass
    return os.path.join(_documents(), "Nimbus Notes")


def set_notes_dir(path: str) -> str:
    """Remember a new notes folder in config.json (read, change one key, write atomically)."""
    p = os.path.expanduser(path.strip().strip("\"'"))
    if not os.path.isabs(p):
        p = os.path.join(HOME, p)
    p = os.path.normpath(p)
    os.makedirs(p, exist_ok=True)
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            cfg = {}
    except (OSError, ValueError):
        cfg = {}
    cfg["notes_dir"] = p
    os.makedirs(CONFIG_DIR, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG)
    _cache.clear()
    return p


def _daily_path(day: dt.date | None = None) -> str:
    day = day or dt.date.today()
    return os.path.join(notes_dir(), "Daily", day.isoformat() + ".md")


def _append(path: str, text: str, header: str = "") -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", encoding="utf-8") as f:
        if new and header:
            f.write(header + "\n\n")
        f.write(text if text.endswith("\n") else text + "\n")


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text.strip())
    if text and text[0].islower() and not text.startswith("http"):
        text = text[0].upper() + text[1:]
    return text


# ---------------------------------------------------------------- notes

def add_note(text: str) -> dict:
    text = _clean(text)
    now = dt.datetime.now()
    with _lock:
        _append(_daily_path(now.date()), f"- {now:%H:%M} {text}", f"# {now:%Y-%m-%d}")
    return {"say": "Noted", "card": {"type": "notes", "items": recent(5), "added": text, "path": notes_dir()}}


_ENTRY = re.compile(r"^- (\d\d:\d\d) (.+)$")


def recent(n: int = 5) -> list[str]:
    """The latest daily-note entries, newest first, as "Today 14:32 · text"."""
    out: list[str] = []
    d = os.path.join(notes_dir(), "Daily")
    try:
        files = sorted((f for f in os.listdir(d) if re.match(r"^\d{4}-\d\d-\d\d\.md$", f)), reverse=True)
    except OSError:
        files = []
    for f in files[:14]:
        day = f[:-3]
        for line in reversed(_lines(os.path.join(d, f))):
            m = _ENTRY.match(line)
            if m:
                out.append(f"{_day_label(day)} {m.group(1)} · {m.group(2)}")
                if len(out) >= n:
                    return out
    if len(out) < n:  # the old single-file notes, if there are any
        try:
            for l in reversed(_lines(legacy_file())):
                if l.startswith("- "):
                    out.append(re.sub(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d)\s+", r"\1 \2 · ", l[2:].strip()))
                    if len(out) >= n:
                        break
        except OSError:
            pass
    return out


def _day_label(day: str) -> str:
    try:
        d = dt.date.fromisoformat(day)
    except ValueError:
        return day
    delta = (dt.date.today() - d).days
    if delta in (0, 1):
        return "Today" if delta == 0 else "Yesterday"
    return f"{d:%a} {d.day} {d:%b}"


# ---------------------------------------------------------------- todos

_TODO = re.compile(r"^(\s*)- \[( |x|X)\] (.*)$")
_META = re.compile(r"\s*(?:➕|✅|📅|⏳)\s*\d{4}-\d\d-\d\d")


def _todo_text(rest: str) -> str:
    return _META.sub("", rest).strip()


def add_todo(text: str) -> dict:
    text = _clean(text)
    with _lock:
        _append(os.path.join(notes_dir(), TODOS), f"- [ ] {text} ➕ {dt.date.today().isoformat()}", "# Todos")
    items = [("☐ " + t) for _, t, done in _read_todos() if not done]
    return {"say": f"Added to your todos: {text}",
            "card": {"type": "notes", "title": "Todo added", "icon": "checklist", "items": items[-8:][::-1],
                     "added": text, "path": notes_dir()}}


def _read_todos() -> list[tuple[int, str, bool]]:
    """(line index, text, done) for every checkbox line in Todos.md."""
    out = []
    for i, line in enumerate(_lines(os.path.join(notes_dir(), TODOS))):
        m = _TODO.match(line)
        if m:
            out.append((i, _todo_text(m.group(3)), m.group(2) != " "))
    return out


def list_todos(include_done: bool = False) -> dict:
    todos = _read_todos()
    open_ = [t for _, t, d in todos if not d]
    items = ["☐ " + t for t in open_]
    if include_done:
        items += ["☑ " + t for _, t, d in todos if d][-5:]
    say = ("You have %d open todo%s: %s" % (len(open_), "" if len(open_) == 1 else "s", "; ".join(open_[:3]))
           if open_ else "No open todos")
    return {"say": say, "card": {"type": "notes", "title": "Todos", "icon": "checklist", "items": items,
                                 "path": notes_dir()}}


_STOP = set("a an the my to of for on in at and or is are was were did do i me that this it about with from".split())


def _terms(q: str) -> list[str]:
    ts = [t for t in re.findall(r"[\w'+#.-]+", q.lower()) if t not in _STOP and len(t) > 1]
    return [re.sub(r"(?:'s|s)$", "", t) if len(t) > 3 else t for t in ts] or re.findall(r"\w+", q.lower())


def _score(text: str, terms: list[str]) -> float:
    low = text.lower()
    hit = sum(1 for t in terms if t in low)
    return hit / len(terms) if terms else 0.0


def find_open_todo(query: str) -> list[tuple[int, str]]:
    """Open todos that fit the words, best first. Empty when nothing fits well enough."""
    terms = _terms(query)
    scored = [(_score(t, terms), i, t) for i, t, d in _read_todos() if not d]
    scored = [s for s in scored if s[0] >= 0.6 or (s[0] > 0 and len(terms) == 1)]
    scored.sort(key=lambda s: (-s[0], s[1]))
    return [(i, t) for _, i, t in scored]


def complete_todo(query: str) -> dict:
    with _lock:
        hits = find_open_todo(query)
        if not hits:
            return {"say": f"No open todo matches {query}", "card": list_todos()["card"]}
        terms = _terms(query)
        top = _score(hits[0][1], terms)
        if len(hits) > 1 and _score(hits[1][1], terms) >= top:  # a tie: do not guess which one
            return {"say": "Which one? " + "; ".join(t for _, t in hits[:3]),
                    "card": {"type": "notes", "title": "Which todo?", "icon": "help",
                             "items": ["☐ " + t for _, t in hits[:6]], "path": notes_dir()}}
        idx, text = hits[0]
        path = os.path.join(notes_dir(), TODOS)
        lines = _lines(path, fresh=True)
        lines[idx] = lines[idx].replace("- [ ]", "- [x]", 1) + f" ✅ {dt.date.today().isoformat()}"
        _write(path, lines)
    left = ["☐ " + t for _, t, d in _read_todos() if not d]
    return {"say": f"Done: {text}", "card": {"type": "notes", "title": "Done: " + text, "icon": "task_alt",
                                              "items": left[:8], "path": notes_dir()}}


def _write(path: str, lines: list[str]) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp, path)
    _cache.pop(path, None)


# ---------------------------------------------------------------- search

def _lines(path: str, fresh: bool = False) -> list[str]:
    try:
        st = os.stat(path)
    except OSError:
        return []
    c = None if fresh else _cache.get(path)
    if c and c[0] == st.st_mtime and c[1] == st.st_size:
        return c[2]
    if st.st_size > MAX_BYTES:
        return []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    _cache[path] = (st.st_mtime, st.st_size, lines)
    return lines


def _md_files() -> list[str]:
    out: list[str] = []
    root = notes_dir()
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "attachments")]
        out += [os.path.join(base, f) for f in files if f.lower().endswith(".md")]
        if len(out) >= MAX_FILES:
            break
    lf = legacy_file()
    if os.path.exists(lf) and os.path.dirname(lf) != root:
        out.append(lf)
    return out[:MAX_FILES]


def search(query: str, limit: int = 8) -> list[dict]:
    """Lines across every note that fit the query, best first: {file, day, text, score}."""
    terms = _terms(query)
    if not terms:
        return []
    root = notes_dir()
    hits = []
    for path in _md_files():
        stem = os.path.basename(path)[:-3]
        is_day = bool(re.match(r"^\d{4}-\d\d-\d\d$", stem))
        try:
            mtime = os.stat(path).st_mtime
        except OSError:
            continue
        for line in _lines(path):
            if not line.strip() or line.startswith("#") and len(line) < 3:
                continue
            body = line
            s = _score(body, terms)
            if s < 0.5 and not (s > 0 and len(terms) == 1):
                continue
            hits.append({"file": path, "day": stem if is_day else stem, "line": line, "score": s, "mtime": mtime,
                         "name": os.path.relpath(path, root) if path.startswith(root) else stem})
    hits.sort(key=lambda h: (-h["score"], -h["mtime"]))
    out, seen = [], set()
    for h in hits:
        text = _show(h["line"])
        if text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({**h, "text": text})
        if len(out) >= limit:
            break
    return out


def _show(line: str) -> str:
    m = _TODO.match(line)
    if m:
        return ("☑ " if m.group(2) != " " else "☐ ") + _todo_text(m.group(3))
    m = _ENTRY.match(line.strip())
    if m:
        return m.group(2)
    return re.sub(r"^\s*(?:[-*+]\s+|\d+\.\s+)", "", line).strip()


def find_notes(query: str) -> dict:
    hits = search(query)
    if not hits:
        return {"say": f"Nothing in your notes about {query}",
                "card": {"type": "notes", "title": "No match", "icon": "search_off", "items": [], "path": notes_dir()}}
    items = []
    for h in hits:
        label = _day_label(h["day"]) if re.match(r"^\d{4}-\d\d-\d\d$", h["day"]) else h["day"]
        items.append(f"{label} · {h['text']}")
    best = hits[0]["text"]
    return {"say": f"{len(hits)} match{'es' if len(hits) != 1 else ''}. {best}" if len(hits) > 1 else best,
            "card": {"type": "notes", "title": f"Notes: {query}", "icon": "search", "items": items, "path": notes_dir()}}


# ---------------------------------------------------------------- the quick.py entry point

def run(a: dict) -> dict:
    do = a["do"]
    if do == "note":
        return add_note(a["text"])
    if do == "read_notes":
        items = recent(8)
        return {"say": "; ".join(i.split(" · ", 1)[-1] for i in items[:3]) if items else "No notes yet",
                "card": {"type": "notes", "items": items, "path": notes_dir()}}
    if do == "todo_add":
        return add_todo(a["text"])
    if do == "todo_list":
        return list_todos(bool(a.get("done")))
    if do == "todo_done":
        return complete_todo(a["text"])
    if do == "note_search":
        return find_notes(a["text"])
    if do == "notes_dir":
        p = set_notes_dir(a["path"])
        return {"say": "Notes folder set", "card": {"type": "info", "icon": "folder", "title": "Notes folder",
                                                    "text": p}}
    raise ValueError(do)


DOS = ("note", "read_notes", "todo_add", "todo_list", "todo_done", "note_search", "notes_dir")
