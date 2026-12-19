"""Windows app index and launch helpers: the counterpart of Linux .desktop files.

Sources, merged into one list of Entry(name, kind, target):
  * Start Menu .lnk shortcuts (all users + current user), kind "lnk", target = the .lnk path
  * Get-StartApps (classic and Store/UWP apps), kind "aumid", target = the AppUserModelID
Both launch through `start "" "..."`; an AUMID goes through the shell:AppsFolder namespace.
Pure Python apart from one PowerShell call, so the matching logic is testable on any OS.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import threading
import time
from typing import NamedTuple

TTL = 600.0  # seconds a built index stays fresh; installs are rare, a stale 10 minutes is fine


class Entry(NamedTuple):
    name: str    # lowercase display name
    kind: str    # "lnk" | "aumid"
    target: str


_cache: dict = {"at": 0.0, "entries": []}
_lock = threading.Lock()

# Start Menu clutter that is never what somebody asks to open.
_JUNK = re.compile(r"\b(uninstall|uninstaller|readme|release notes|license|documentation|help|website|manual)\b")


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower().replace("-", " ").replace("_", " ")).strip()


def safe_target(t: str) -> bool:
    """A target that can sit inside start "" "..." without breaking out of the quotes or expanding %VARS%."""
    return bool(t) and not re.search(r'["%\r\n\x00]', t)


def lnk_entries(roots: list[str]) -> list[Entry]:
    out = []
    for r in roots:
        for d, _dirs, files in os.walk(r):
            for f in files:
                if f.lower().endswith(".lnk"):
                    name = f[:-4].lower()
                    if not _JUNK.search(name):
                        out.append(Entry(name, "lnk", os.path.join(d, f)))
    return out


def parse_start_apps(text: str) -> list[Entry]:
    """Output of `Get-StartApps | ConvertTo-Json` (one object or a list)."""
    try:
        data = json.loads(text) if text.strip() else []
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for d in data:
        name, aid = str(d.get("Name") or "").strip().lower(), str(d.get("AppID") or "").strip()
        if name and aid and not _JUNK.search(name):
            out.append(Entry(name, "aumid", aid))
    return out


def _start_apps() -> list[Entry]:
    import winsys
    try:
        r = winsys.ps("Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress", timeout=20)
    except Exception:  # noqa: BLE001  (powershell missing or slow: the .lnk index still works)
        return []
    return parse_start_apps(r.stdout) if r.returncode == 0 else []


def _roots() -> list[str]:
    return [os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
            os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs")]


def merge(lnks: list[Entry], uwp: list[Entry]) -> list[Entry]:
    """Store apps first (an AUMID is the stable handle); a .lnk with the same name adds nothing."""
    seen, out = set(), []
    for e in uwp + lnks:
        if e.name not in seen:
            seen.add(e.name)
            out.append(e)
    return out


def index(force: bool = False) -> list[Entry]:
    with _lock:
        if not force and _cache["entries"] and time.time() - _cache["at"] < TTL:
            return _cache["entries"]
    # winfix-r3:misc  build outside the lock (Get-StartApps can take 20 s); swap the result in
    entries = merge(lnk_entries(_roots()), _start_apps())
    with _lock:
        _cache.update(at=time.time(), entries=entries)
    return entries


_ALIASES = {"obs": "obs studio", "vscode": "visual studio code", "vs code": "visual studio code"}


def match(want: str, entries: list[Entry]) -> Entry | None:
    """Best entry for what the user said. Exact > word-start (shortest) > substring > all words > close spelling."""
    w = norm(want)
    if not w or not entries:
        return None
    w = _ALIASES.get(w, w)  # winfix-r2:apps-keys  "obs" is OBS Studio, never Obsidian
    toks = w.split()
    best: tuple[float, Entry] | None = None
    for e in entries:
        n = norm(e.name)
        if n == w:
            s = 100.0
        elif re.search(rf"\b{re.escape(w)}\b", n):  # a whole word of the name ("obs" in "obs studio")
            s = 90 - len(n) * 0.1
        elif len(w) >= 4 and re.search(rf"\b{re.escape(w)}", n):  # starts a word: shorter names (nearer the exact one) win
            s = 80 - len(n) * 0.1
        elif w in n:
            s = 60 - len(n) * 0.1
        elif all(t in n for t in toks):
            s = 50 - len(n) * 0.1
        else:
            r = difflib.SequenceMatcher(None, w, n).ratio()
            s = r * 40 if r >= 0.8 else 0
        if s and (best is None or s > best[0]):
            best = (s, e)
    return best[1] if best else None


def launch_command(e: Entry) -> str:
    if not safe_target(e.target):
        raise ValueError(f"unsafe app target for {e.name!r}")
    if e.kind == "aumid":
        return f'start "" "shell:AppsFolder\\{e.target}"'
    return f'start "" "{e.target}"'


def find(want: str) -> Entry | None:
    return match(want, index())
