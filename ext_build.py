"""Keep the loaded Nimbus Hands extension in step with the files on disk, so the user never has to press Reload on
chrome://extensions.

The daemon hashes the extension folder it ships (everything Chrome would run, not tests or docs) into a build id
"<manifest version>+<12 hex>". It writes that id into extension/src/build.js (the module the extension imports, so the id
is baked into the code Chrome actually loaded). The extension reports that baked id in its hello. When the two differ the
daemon asks the extension to reload itself (chrome.runtime.reload(); the extension reconnects through its own loop).

It never loops: one automatic reload per (build, install) every RELOAD_EVERY seconds, and none at all when the stamp file
cannot be written (a reload would load the same old stamp again). The user's own "Reconnect browser" is not rate limited."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time

RELOAD_EVERY = 600.0
MAX_AUTO = 2   # automatic reloads per (build, install) per daemon run; Chrome loading a different folder must not reload every 10 min forever
STAMP_REL = os.path.join("src", "build.js")
_SKIP_DIRS = {"node_modules", "test", "tests", "scripts", "store", "dist", "coverage", ".git", "__pycache__"}
_SKIP_FILES = {"package.json", "package-lock.json", "nimbus-secret.json", "STORE.md", "README.md"}


def _files(root: str) -> list[str]:
    out: list[str] = []
    for dp, dns, fns in os.walk(root):
        dns[:] = sorted(d for d in dns if d not in _SKIP_DIRS and not d.startswith("."))
        for fn in sorted(fns):
            rel = os.path.relpath(os.path.join(dp, fn), root)
            if fn in _SKIP_FILES or fn.startswith(".") or fn.endswith((".md", ".map", ".pyc")):
                continue
            if rel == STAMP_REL:
                continue  # the stamp is written from the hash, so it cannot be part of it
            out.append(rel)
    return out


def manifest_version(root: str) -> str:
    try:
        with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
            return str(json.load(f).get("version") or "0")
    except (OSError, ValueError):
        return "0"


def folder_build(root: str) -> str:
    """"<manifest version>+<12 hex of the folder contents>", or "" when there is no extension folder."""
    if not root or not os.path.isfile(os.path.join(root, "manifest.json")):
        return ""
    h = hashlib.sha256()
    for rel in _files(root):
        try:
            with open(os.path.join(root, rel), "rb") as f:
                data = f.read()
        except OSError:
            continue
        h.update(rel.replace(os.sep, "/").encode() + b"\0" + hashlib.sha256(data).digest())
    return f"{manifest_version(root)}+{h.hexdigest()[:12]}"


def parse_version(v: str) -> tuple:
    """"0.4.0+ab12" or "0.4.0" -> (0, 4, 0); junk parts count as 0, so a malformed build never raises."""
    nums = []
    for p in str(v or "").split("+")[0].split("."):
        try:
            nums.append(int(p))
        except ValueError:
            nums.append(0)
    return tuple(nums)


def differs(reported: str, current: str) -> bool:
    """True when the extension that is running is not the build on disk. An extension that reports nothing (older than
    this feature) counts as different. No current build (no folder) is never a reason to reload."""
    if not current:
        return False
    return str(reported or "") != current


def stamp_text(build: str) -> str:
    return '// Written by the Nimbus daemon (ext_build.py). Do not edit; it is the build id this code reports to the daemon.\n' \
           f'export const BUILD = {json.dumps(build)};\n'


def write_stamp(root: str, build: str) -> bool:
    """Make extension/src/build.js carry `build`. True when it does afterwards, False when it could not be written."""
    path = os.path.join(root, STAMP_REL)
    want = stamp_text(build)
    try:
        with open(path, encoding="utf-8") as f:
            if f.read() == want:
                return True
    except OSError:
        pass
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(want)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


class ReloadGate:
    """At most one automatic reload per key per `every` seconds."""

    def __init__(self, every: float = RELOAD_EVERY, clock=time.time) -> None:
        self.every = every
        self.clock = clock
        self._last: dict = {}
        self._lock = threading.Lock()

    def allow(self, key) -> bool:
        """True (and the attempt is recorded) when `key` has not been reloaded within the window."""
        now = self.clock()
        with self._lock:
            last = self._last.get(key)
            if last is not None and now - last < self.every:
                return False
            self._last[key] = now
            return True

    def note(self, key) -> None:
        with self._lock:
            self._last[key] = self.clock()


class ExtSync:
    """What the bridge needs: the build on disk, and the decision to reload for a given hello."""

    def __init__(self, root: str, gate: ReloadGate | None = None) -> None:
        self.root = root
        self.gate = gate or ReloadGate()
        self._tries: dict = {}
        self._tlock = threading.Lock()

    def current(self) -> str:
        return folder_build(self.root)

    def decide(self, reported: str, install_id) -> tuple[bool, str]:
        """(reload?, why). Writes the stamp first when a reload is going to be asked for."""
        cur = self.current()
        if not differs(reported, cur):
            return False, "same build" if cur else "no extension folder"
        if not write_stamp(self.root, cur):
            return False, "stamp not writable"
        key = (cur, install_id or "")
        with self._tlock:
            if self._tries.get(key, 0) >= MAX_AUTO:
                return False, "still stale after reloads"
        if not self.gate.allow(key):
            return False, "rate limited"
        with self._tlock:
            self._tries[key] = self._tries.get(key, 0) + 1
        return True, f"loaded {reported or 'unstamped'}, on disk {cur}"

    def prepare_manual(self, install_id=None) -> str:
        """For the user's Reconnect browser: stamp the current build so the reload picks it up. Not rate limited."""
        cur = self.current()
        if cur:
            write_stamp(self.root, cur)
            self.gate.note((cur, install_id or ""))
        return cur
