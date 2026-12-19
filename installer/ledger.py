"""installed.json: what Nimbus installed, so "undo" and "uninstall obs" can reverse it."""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time

_lock = threading.Lock()


def config_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "nimbus")


def default_path() -> str:
    return os.path.join(config_dir(), "installed.json")


def make_undo(kind: str, name: str, os_name: str, remove_argv: list[list[str]], *, elevate: bool = False,
              note: str = "", title: str = "") -> dict:
    """The dict a backend returns in Outcome.undo (the shape of types.UndoRecord, plus a display title)."""
    d = {"kind": kind, "name": name, "os": os_name, "remove_argv": remove_argv, "elevate": elevate,
         "installed_at": time.time(), "note": note}
    if title:
        d["title"] = title
    return d


class Ledger:
    def __init__(self, path: str | None = None):
        self.path = path or default_path()

    def _read(self) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write(self, rows: list[dict]) -> None:
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)
        os.replace(tmp, self.path)

    def add(self, rec: dict) -> None:
        with _lock:
            rows = [r for r in self._read() if not (r.get("kind") == rec.get("kind") and r.get("name") == rec.get("name"))]
            rows.append(rec)
            self._write(rows)

    def all(self) -> list[dict]:
        return self._read()

    def last(self) -> dict | None:
        rows = self._read()
        return rows[-1] if rows else None

    def remove(self, rec: dict) -> None:
        with _lock:
            self._write([r for r in self._read()
                         if not (r.get("kind") == rec.get("kind") and r.get("name") == rec.get("name"))])

    def find(self, text: str) -> dict | None:
        """The newest record whose name or title is mentioned in `text` (or that mentions the text)."""
        t = _norm(text)
        if not t:
            return None
        for r in reversed(self._read()):
            for key in (r.get("title"), r.get("name")):
                n = _norm(str(key or ""))
                if n and (n in t or t in n):
                    return r
        return None


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
