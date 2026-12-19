"""Verified-memory review: things the model wants to remember wait here until the user approves them.

- submit() puts a lesson or preference on a pending list (with provenance: task id and time).
- approve()/edit/reject()/delete() resolve items; only approved text is written to memory.json, so only approved
  text can reach a prompt (memory.for_model also skips any fact marked unapproved).
- Settings key "memory_auto_approve" in config.json (off by default) skips the wait.
- wipe needs two steps (request_wipe, then confirm_wipe within 60 s) because it deletes data.
Pending items live in memory_pending.json next to memory.json (chmod 600).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid

import memory

MAX_PENDING = 50
WIPE_WINDOW_S = 60
_lock = threading.Lock()
_wipe_until = 0.0


def _dir() -> str:
    return os.path.dirname(memory.PATH)


def _path() -> str:
    return os.path.join(_dir(), "memory_pending.json")


def _load() -> list[dict]:
    try:
        d = json.load(open(_path(), encoding="utf-8"))
        return [x for x in d if isinstance(x, dict) and x.get("text")] if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def _write(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", str(text)).strip().rstrip(".")
    return text[:1].upper() + text[1:] if text else ""


def auto_approve() -> bool:
    try:
        return bool(json.load(open(os.path.join(_dir(), "config.json"), encoding="utf-8")).get("memory_auto_approve"))
    except (OSError, ValueError, AttributeError):
        return False


def set_auto_approve(on: bool) -> None:
    path = os.path.join(_dir(), "config.json")
    with _lock:
        try:
            cfg = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
        cfg["memory_auto_approve"] = bool(on)
        _write(path, cfg)


def submit(text: str, task_id: str = "") -> dict:
    """Queue a learned fact. Returns {"status": "pending"|"approved"|"duplicate"|"empty", "item": ...}."""
    text = _clean(text)
    if not text:
        return {"status": "empty", "item": None}
    if auto_approve():
        memory.remember(text, "approved")
        return {"status": "approved", "item": {"text": text, "task": task_id}}
    with _lock:
        items = _load()
        if any(i["text"].lower() == text.lower() for i in items):
            return {"status": "duplicate", "item": None}
        item = {"id": uuid.uuid4().hex[:8], "text": text, "task": task_id, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        items.append(item)
        _write(_path(), items[-MAX_PENDING:])
    return {"status": "pending", "item": item}


def pending() -> list[dict]:
    return _load()


def _find(items: list[dict], ref) -> int:
    """Index of an item by 1-based position, id, or 'last'/None (newest). -1 if none."""
    if not items:
        return -1
    if ref in (None, "", "last", "latest"):
        return len(items) - 1
    s = str(ref)
    for n, i in enumerate(items):
        if i["id"] == s:
            return n
    return int(s) - 1 if s.isdigit() and 1 <= int(s) <= len(items) else -1


def approve(ref=None, edited: str = "") -> str:
    """Approve an item (optionally with corrected text) and save it to memory. Returns the saved text, or ''."""
    with _lock:
        items = _load()
        n = _find(items, ref)
        if n < 0:
            return ""
        text = _clean(edited) or items[n]["text"]
        items.pop(n)
        _write(_path(), items)
    return memory.remember(text, "approved")


def approve_all() -> list[str]:
    with _lock:
        items = _load()
        _write(_path(), [])
    return [memory.remember(i["text"], "approved") for i in items]


def reject(ref=None) -> str:
    """Drop a pending item without remembering it. Returns its text, or ''."""
    with _lock:
        items = _load()
        n = _find(items, ref)
        if n < 0:
            return ""
        gone = items.pop(n)
        _write(_path(), items)
    return gone["text"]


delete = reject  # per-item delete of a pending item


def request_wipe() -> int:
    """Start a wipe; returns how many pending items it would remove. Call confirm_wipe() within a minute."""
    global _wipe_until
    _wipe_until = time.time() + WIPE_WINDOW_S
    return len(_load())


def confirm_wipe() -> int:
    """Remove every pending item, but only right after request_wipe(). Returns the count, or -1 if not requested."""
    global _wipe_until
    if time.time() > _wipe_until:
        return -1
    _wipe_until = 0.0
    with _lock:
        n = len(_load())
        _write(_path(), [])
    return n


def export(path: str = "") -> str:
    """Write pending and approved memory to a JSON file (default next to memory.json). Returns the path."""
    d = memory._load()
    data = {"exported": time.strftime("%Y-%m-%d %H:%M:%S"), "pending": _load(),
            "approved": [{"text": f["text"], "at": f.get("at", ""), "source": f.get("source", "")} for f in d["facts"]]}
    path = path or os.path.join(_dir(), "memory_export.json")
    _write(path, data)
    return path


def card(item: dict) -> dict:
    return {"type": "info", "icon": "neurology", "title": f"Remember: {item['text']}?",
            "text": "Say \"approve memory\", \"reject memory\" or \"edit memory to ...\""}
