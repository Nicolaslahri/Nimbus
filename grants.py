"""Folder grants, capability toggles and the activity log.

What Nimbus may touch, and a record of what it did:

* An allowlist of folders (default Documents, Downloads, Desktop) its file work may read and write, plus a working
  folder per task. Anything outside asks first: allow once, or always. System folders are readable.
* Permanent deletes always ask, whatever the grants say. `trash()` is the safe way to remove a file.
* Per-capability switches: files, browser, mail, shell, screen.
* An append-only activity log of every file read or written and every app driven. Each line carries a hash of the
  line before it, so a changed or removed line shows up in `verify()`. `export()` writes it out for the user.

Paths are normalised before any comparison (`~`, `$VARS`, `..`, symlinks), so a link inside Documents that points at
~/.ssh does not count as Documents. The module only decides and records; nimbusd.py calls `enforce()` before an
action runs. Linux and Windows are handled; macOS gets the Linux behaviour with its own Trash folder.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")

CAPABILITIES = ("files", "browser", "mail", "shell", "screen")
GENESIS = "0" * 16


def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")


# ================================================================ path normalisation

def norm(path: str, base: str | None = None) -> str:
    """One canonical spelling of a path: `~` and variables expanded, made absolute, `..` and symlinks resolved
    (also for a file that does not exist yet: its nearest existing parent is resolved), case folded on Windows."""
    p = os.path.expandvars(os.path.expanduser(str(path).strip().strip("\"'")))
    if not os.path.isabs(p):
        p = os.path.join(base or HOME, p)
    p = os.path.realpath(os.path.normpath(p))
    return os.path.normcase(p) if WIN else p


def inside(path: str, root: str) -> bool:
    """True when `path` is `root` or below it. Both are normalised first; comparison is by whole path parts, so
    /home/me/Documents-old is not inside /home/me/Documents."""
    p, r = norm(path), norm(root)
    if p == r:
        return True
    try:
        return os.path.commonpath([p, r]) == r
    except ValueError:  # different drives on Windows
        return False


def _user_dir(name: str, fallback: str) -> str:
    if not WIN and not MAC:
        try:
            out = subprocess.run(["xdg-user-dir", name], capture_output=True, text=True, timeout=2, encoding="utf-8").stdout.strip()
            out = out.rstrip("/\\")
            if out and os.path.abspath(out) != HOME:  # xdg-user-dir answers $HOME when the folder is not set up
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    return os.path.join(HOME, fallback)


def default_folders() -> list[str]:
    return [_user_dir("DOCUMENTS", "Documents"), _user_dir("DOWNLOAD", "Downloads"), _user_dir("DESKTOP", "Desktop")]


def _system_read_roots() -> list[str]:
    """Places a command may read without asking: programs, system files and temp. Never writable."""
    if WIN:
        return [os.environ.get(k, "") for k in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]
    return ["/usr", "/bin", "/sbin", "/lib", "/lib64", "/opt", "/proc", "/sys", "/dev/null", "/dev/stdin",
            "/dev/stdout", "/dev/stderr", "/etc/os-release", "/etc/hostname", "/etc/lsb-release"]


def _temp_roots() -> list[str]:
    roots = {tempfile.gettempdir()}
    if not WIN:
        roots.update(["/tmp", "/var/tmp"])
    return sorted(roots)


# ================================================================ asking the model's commands what they touch

_PATH_TOKEN = re.compile(r"""^(?:~(?:[/\\]|$)|\.{1,2}(?:[/\\]|$)|/|\\\\|[A-Za-z]:[/\\]|\$\{?HOME\}?|\$env:|%[A-Za-z_]+%)""")
_WRITE_WORDS = re.compile(r"(?<![\w-])(?:rm|rmdir|mv|cp|mkdir|touch|tee|truncate|dd|ln|chmod|chown|install|rsync|"
                          r"sed\s+-[a-z]*i|trash|gio\s+trash|del|erase|move|copy|ren|rename|md|mkdir|"
                          r"remove-item|move-item|copy-item|set-content|add-content|out-file|new-item|rename-item|"
                          r"set-itemproperty|clear-content|ri|mi|ci|sc|ac)(?![\w-])", re.I)
_REDIRECT = re.compile(r"(?:^|[^<>\d&|])\d?>{1,2}\s*[^&\s]|\bout-file\b", re.I)
_DELETE = re.compile(r"(?<![\w-])(?:rm|rmdir|unlink|shred|srm|del|erase|rd|remove-item|ri|"
                     r"find\b[^;|&]*-delete|git\s+clean|dd\b[^;|&]*of=/dev)(?![\w-])", re.I)
_TRASHES = re.compile(r"(?<![\w-])(?:gio\s+trash|trash-put|trash|kioclient\d?\s+move\s+\S+\s+trash:/)(?![\w-])", re.I)


def paths_in(command: str, base: str | None = None) -> list[str]:
    """Normalised paths a shell or PowerShell command line names. Not a parser: it reads the words that look like a
    path (`/x`, `~/x`, `../x`, `C:\\x`, `$HOME/x`, `%USERPROFILE%\\x`). Bare names resolve against `base`."""
    try:
        words = shlex.split(command, posix=not WIN)
    except ValueError:
        words = command.split()
    out: list[str] = []
    for w in words:
        for part in re.split(r"[=;|&<>]", w):  # --to=/x, a>/x, cat x|tee /y
            part = part.strip("\"'(),")
            if part and _PATH_TOKEN.match(part):
                p = norm(re.sub(r"^\$env:(\w+)", r"%\1%", part), base)
                if p not in out:
                    out.append(p)
    return out


def command_mode(command: str) -> str:
    """"write" if a command line looks like it changes files, else "read"."""
    return "write" if _WRITE_WORDS.search(command) or _REDIRECT.search(command) else "read"


def is_permanent_delete(command: str) -> bool:
    """True when a command removes files for good (rm, del, Remove-Item, find -delete...). Moving to the trash is not."""
    if _TRASHES.search(command) and not re.search(r"(?<![\w-])(?:rm|del|shred|rd|remove-item)(?![\w-])", command, re.I):
        return False
    return bool(_DELETE.search(command))


# ================================================================ trash (OS adapters)

def trash(path: str) -> str:
    """Move a file or folder to the OS trash instead of deleting it. Returns where it went, or raises OSError."""
    p = norm(path)
    if not os.path.lexists(p):
        raise FileNotFoundError(p)
    if WIN:
        ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; $p=$args[0]; "
              "if (Test-Path -LiteralPath $p -PathType Container) "
              "{[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteDirectory($p,'OnlyErrorDialogs','SendToRecycleBin')} "
              "else {[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($p,'OnlyErrorDialogs','SendToRecycleBin')}")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps, p], capture_output=True, text=True, timeout=30, encoding="utf-8")
        if r.returncode:
            raise OSError(r.stderr.strip() or "could not move to the Recycle Bin")
        return "Recycle Bin"
    if shutil.which("gio") and not MAC:
        r = subprocess.run(["gio", "trash", p], capture_output=True, text=True, timeout=30, encoding="utf-8")
        if r.returncode == 0:
            return "Trash"
    return _trash_freedesktop(p)


def _trash_freedesktop(p: str) -> str:
    """The FreeDesktop trash spec in the home trash (or ~/.Trash on macOS), for when `gio` is missing."""
    base = os.path.join(HOME, ".Trash") if MAC else os.path.join(
        os.environ.get("XDG_DATA_HOME", os.path.join(HOME, ".local", "share")), "Trash")
    files, info = os.path.join(base, "files"), os.path.join(base, "info")
    os.makedirs(files, exist_ok=True)
    os.makedirs(info, exist_ok=True)
    name, n = os.path.basename(p) or "item", 0
    dest = os.path.join(files, name)
    while os.path.lexists(dest):
        n += 1
        dest = os.path.join(files, f"{name}.{n}")
    shutil.move(p, dest)
    if not MAC:
        with open(os.path.join(info, os.path.basename(dest) + ".trashinfo"), "w", encoding="utf-8") as f:
            f.write("[Trash Info]\nPath=" + urllib.parse.quote(p) + "\nDeletionDate=" + time.strftime("%Y-%m-%dT%H:%M:%S") + "\n")
    return dest


# ================================================================ the activity log

def _clean(s: object) -> str:
    return re.sub(r"[\t\r\n]+", " ", str(s)).strip()[:300]


def _link(prev: str, body: str) -> str:
    return hashlib.sha256((prev + "\t" + body).encode("utf-8")).hexdigest()[:16]


class ActivityLog:
    """Append-only, one line per event: `time <TAB> kind <TAB> detail <TAB> hash`. The hash covers the line and the
    hash before it. Plain text, readable in any editor; `verify()` finds any line that was changed, added or cut out
    of the middle. (Cutting off the end cannot be seen: no chain can show that without a copy kept elsewhere.)"""

    def __init__(self, path: str) -> None:
        self.path = path
        self.lock = threading.Lock()

    def _last(self) -> str:
        try:
            with open(self.path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - 2048))
                lines = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return GENESIS
        for line in reversed(lines):
            parts = line.split("\t")
            if len(parts) == 4 and not line.startswith("#"):
                return parts[3]
        return GENESIS

    def add(self, kind: str, detail: str, when: float | None = None) -> str:
        ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when if when is not None else time.time()))
        body = f"{ts}\t{_clean(kind)}\t{_clean(detail)}"
        with self.lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            new = not os.path.exists(self.path)
            h = _link(self._last(), body)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(body + "\t" + h + "\n")
            if new and not WIN:
                os.chmod(self.path, 0o600)
        return h

    def entries(self) -> list[tuple[str, str, str, str]]:
        out = []
        try:
            for line in open(self.path, encoding="utf-8"):
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 4 and not line.startswith("#"):
                    out.append((parts[0], parts[1], parts[2], parts[3]))
        except OSError:
            pass
        return out

    def verify(self) -> tuple[bool, int, int]:
        """(intact, lines checked, first bad line number or 0)."""
        prev, n = GENESIS, 0
        try:
            lines = open(self.path, encoding="utf-8").read().splitlines()
        except OSError:
            return True, 0, 0
        for i, line in enumerate(lines, 1):
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) != 4 or parts[3] != _link(prev, "\t".join(parts[:3])):
                return False, n, i
            prev, n = parts[3], n + 1
        return True, n, 0

    def tail(self, count: int = 8) -> list[dict]:
        return [{"time": t, "kind": k, "detail": d} for t, k, d, _ in self.entries()[-count:]]

    def export(self, dest: str) -> str:
        """Write a readable copy with a header saying whether the chain is intact. Returns the path written."""
        ok, n, bad = self.verify()
        header = ["# Nimbus activity log",
                  f"# exported {time.strftime('%Y-%m-%d %H:%M:%S')}",
                  f"# {n} events; chain " + ("intact" if ok else f"BROKEN at line {bad}: it was edited after it was written"),
                  "# columns: time, what, detail, chain hash (covers the line and the hash before it)", ""]
        dest = norm(dest)
        if os.path.isdir(dest):
            dest = os.path.join(dest, "nimbus-activity-" + time.strftime("%Y%m%d-%H%M%S") + ".txt")
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        body = open(self.path, encoding="utf-8").read() if os.path.exists(self.path) else ""
        with open(dest, "w", encoding="utf-8") as f:
            f.write("\n".join(header) + body)
        return dest


# ================================================================ the grants

@dataclass
class Decision:
    allow: bool           # may go ahead without asking
    ask: bool = False     # allowed only if the user says yes
    reason: str = ""
    path: str = ""
    mode: str = "read"


@dataclass
class Grants:
    dir: str = field(default_factory=config_dir)
    folders: list[str] = field(default_factory=list)       # the allowlist, normalised
    always: list[str] = field(default_factory=list)        # folders the user said "always allow" to
    capabilities: dict = field(default_factory=lambda: {c: True for c in CAPABILITIES})

    def __post_init__(self) -> None:
        self.path = os.path.join(self.dir, "grants.json")
        self.log = ActivityLog(os.path.join(self.dir, "activity.log"))
        self.lock = threading.Lock()
        self.load()

    # ---- storage
    def load(self) -> None:
        data: dict = {}
        try:
            data = json.load(open(self.path, encoding="utf-8"))
        except (OSError, ValueError):
            pass
        folders = data.get("folders") if isinstance(data.get("folders"), list) else default_folders()
        self.folders = [norm(f) for f in folders if isinstance(f, str) and f.strip()]
        self.always = [norm(f) for f in data.get("always", []) if isinstance(f, str) and f.strip()]
        caps = data.get("capabilities") if isinstance(data.get("capabilities"), dict) else {}
        self.capabilities = {c: caps.get(c, True) is not False for c in CAPABILITIES}

    def save(self) -> None:
        os.makedirs(self.dir, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"folders": self.folders, "always": self.always, "capabilities": self.capabilities}, f, indent=2)
        os.replace(tmp, self.path)
        if not WIN:
            os.chmod(self.path, 0o600)

    # ---- changing them
    def add_folder(self, path: str, always: bool = False) -> str:
        p = norm(path)
        target = self.always if always else self.folders
        with self.lock:
            if p not in target:
                target.append(p)
            self.save()
        self.log.add("grant", ("always allowed " if always else "allowed folder ") + p)
        return p

    def remove_folder(self, path: str) -> bool:
        p = norm(path)
        with self.lock:
            had = p in self.folders or p in self.always
            self.folders = [f for f in self.folders if f != p]
            self.always = [f for f in self.always if f != p]
            self.save()
        if had:
            self.log.add("grant", "removed folder " + p)
        return had

    def set_capability(self, name: str, on: bool) -> bool:
        if name not in CAPABILITIES:
            return False
        with self.lock:
            self.capabilities[name] = bool(on)
            self.save()
        self.log.add("toggle", f"{name} {'on' if on else 'off'}")
        return True

    def can(self, capability: str) -> bool:
        return self.capabilities.get(capability, True)

    # ---- deciding
    def protected(self, p: str) -> bool:
        """Nimbus's own settings and log: never written by a task, so grants and the audit trail cannot be edited by it."""
        return inside(p, self.dir)

    def check(self, path: str, mode: str = "read", working: str | None = None) -> Decision:
        """May Nimbus `mode` ("read" or "write") this path? `working` is the task's working folder, if any."""
        p = norm(path)
        if not self.can("files"):
            return Decision(False, False, "File access is switched off", p, mode)
        if mode == "write" and self.protected(p):
            return Decision(False, False, "Nimbus's own settings and activity log are off limits", p, mode)
        roots = self.folders + self.always + ([norm(working)] if working else []) + _temp_roots()
        if any(inside(p, r) for r in roots):
            return Decision(True, False, "inside an allowed folder", p, mode)
        if mode == "read" and any(inside(p, r) for r in _system_read_roots() if r):
            return Decision(True, False, "system file", p, mode)
        return Decision(False, True, "outside your allowed folders", p, mode)

    def state(self, working: str = "") -> dict:
        ok, n, bad = self.log.verify()
        return {"folders": self.folders, "always": self.always, "capabilities": self.capabilities,
                "working": working, "log": {"events": n, "intact": ok, "bad_line": bad, "path": self.log.path,
                                            "recent": self.log.tail(6)}}


# ================================================================ the hook nimbusd.py calls

# which capability an action needs; actions not listed (waits, volume, media...) need none
CAP_OF = {
    "run": "shell",
    "web_go": "browser", "web_click": "browser", "web_click_selector": "browser", "web_type": "browser",
    "web_scroll": "browser", "web_tab": "browser", "web_back": "browser", "web_media": "browser", "video": "browser",
    "discord": "mail", "whatsapp": "mail", "open_chat": "mail",
    "click": "screen", "type": "screen", "key": "screen", "scroll": "screen", "drag": "screen", "stroke": "screen",
    "wheel": "screen", "type_in": "screen", "move": "screen", "hover": "screen",
    "edit_video": "files", "premiere": "files", "premiere_cmd": "files", "premiere_skill": "files",
}
APP_ACTIONS = {"open", "focus", "type_in", "discord", "whatsapp", "open_chat", "premiere", "premiere_cmd",
               "premiere_skill", "premiere_quick", "edit_video", "spotify", "web_go", "workspace"}
LABEL = {"files": "file access", "browser": "the browser", "mail": "messaging and mail", "shell": "shell commands",
         "screen": "screen control"}


def _files_in(a: dict, base: str) -> list[tuple[str, str]]:
    """(path, mode) pairs an action names, other than shell commands."""
    out: list[tuple[str, str]] = []
    do = a.get("do")
    if do == "open":
        t = str(a.get("target", ""))
        if t and not re.match(r"^[a-z][a-z0-9+.-]*://", t, re.I) and (_PATH_TOKEN.match(t) or os.path.exists(norm(t, base))):
            out.append((norm(t, base), "read"))
    if do == "edit_video" and a.get("file"):
        out.append((norm(str(a["file"]), base), "read"))
        if a.get("out"):
            out.append((norm(str(a["out"]), base), "write"))
    return out


def classify(g: Grants, a: dict, working: str | None = None) -> dict:
    """What an action needs, without prompting or logging: {cap, off, checks, delete, ask}. `ask` lists the Decisions
    that need a yes; `off` is the name of a switched-off capability."""
    do = str(a.get("do", ""))
    base = working or HOME
    cap = CAP_OF.get(do)
    res = {"cap": cap, "off": None, "checks": [], "delete": False, "ask": [], "command": ""}
    if cap and not g.can(cap):
        res["off"] = cap
        return res
    if do == "run":
        cmd = str(a.get("cmd", ""))
        res["command"] = cmd
        res["delete"] = is_permanent_delete(cmd)
        mode = command_mode(cmd)
        res["checks"] = [(p, mode) for p in paths_in(cmd, base)]
    else:
        res["checks"] = _files_in(a, base)
        if res["checks"] and not g.can("files"):
            res["off"] = "files"
            return res
    for p, mode in res["checks"]:
        d = g.check(p, mode, working)
        if not d.allow:
            res["ask"].append(d)
    return res


def enforce(task, a: dict) -> str | None:
    """Called before an action runs. Returns None to go ahead, or a "FAILED: ..." line for the model when the action
    is blocked or the user said no. Asks the user (allow once / always) for anything outside the allowed folders,
    and always for a permanent delete. Everything that goes ahead is written to the activity log."""
    g: Grants | None = getattr(getattr(task, "d", None), "grants", None)
    if g is None:
        return None
    working = getattr(task, "working", None)
    info = classify(g, a, working)
    do = str(a.get("do", ""))
    dry = bool(getattr(task, "dry", False))
    label = _clean(getattr(task, "label", lambda x: do)(a))

    if info["off"]:
        if not dry:
            g.log.add("blocked", f"{label} ({LABEL[info['off']]} is switched off)")
        return f"FAILED: {LABEL[info['off']]} is switched off in Nimbus's folder and access settings. Tell the user; do not try another way."

    for d in info["ask"]:
        if not d.ask:  # switched off or protected: no amount of asking changes that
            if not dry:
                g.log.add("blocked", f"{d.mode} {d.path}: {d.reason}")
            return f"FAILED: {d.reason}: {d.path}. Do not try to get around it."
    asks = info["ask"]
    if info["delete"]:
        if dry:
            return "would ask you first (permanently deletes)"
        msg = f"Permanently delete? This cannot be undone and skips the trash.\n{info['command'][:300]}\nA safer way: move it to the trash."
        if not task.confirm(msg):
            g.log.add("blocked", "permanent delete declined: " + _clean(info["command"]))
            return "FAILED: the user said no to a permanent delete. Move files to the trash instead (gio trash FILE)."
        g.log.add("delete", _clean(info["command"]))
    if asks:
        if dry:
            return "would ask you first (outside your allowed folders)"
        top = asks[0]
        more = f" (and {len(asks) - 1} more)" if len(asks) > 1 else ""
        folder = top.path if os.path.isdir(top.path) else os.path.dirname(top.path)
        verb = "write to" if top.mode == "write" else "read"
        ok = task.confirm(f"Nimbus wants to {verb} {top.path}{more}, outside your allowed folders.\nAllow once, or always allow {folder}?",
                          always=folder)
        if not ok:
            g.log.add("blocked", f"{top.mode} {top.path}: you said no")
            return f"FAILED: the user did not allow access to {top.path}. Do not try again or go around it."
        if getattr(task, "last_always", False):
            g.add_folder(folder, always=True)
        else:
            g.log.add("grant", f"allowed once: {top.mode} {top.path}")
    if dry:
        return None
    for p, mode in info["checks"]:
        g.log.add("write" if mode == "write" else "read", p)
    if do == "run":
        g.log.add("run", _clean(info["command"]))
    elif do in APP_ACTIONS:
        g.log.add("app", label)
    return None


_DIR_IN_TEXT = re.compile(r"""(?:^|\s)(~[/\\]\S*|/[\w.\-]+(?:/[\w.\- ]+)*|[A-Za-z]:\\[^\s"']+)""")


def working_from_text(text: str) -> str | None:
    """A task's working folder: the first existing folder the request names ("tidy up ~/Downloads/old")."""
    for m in _DIR_IN_TEXT.finditer(text or ""):
        p = norm(m.group(1).rstrip(".,;:!?"))
        if os.path.isdir(p):
            return p
    return None


# ---- the commands: "show folder access", "export the activity log"

_SHOW = re.compile(r"^(?:show|open|what(?:'s| is| are))?\s*(?:me\s+)?(?:my\s+|the\s+)?(?:folder (?:access|grants|permissions)|"
                   r"(?:what )?(?:folders|files) (?:can you|nimbus can) (?:access|touch|see)|access (?:settings|grants))\??$", re.I)
_EXPORT = re.compile(r"^(?:export|save|download|give me)\s+(?:me\s+)?(?:my\s+|the\s+)?(?:nimbus\s+)?(?:activity|audit)\s*(?:log|history)"
                     r"(?:\s+(?:to|in|into)\s+(?P<to>\S.*))?$", re.I)


def match(text: str) -> tuple[str, dict] | None:
    """Instant commands for this module: (label, action) or None."""
    t = re.sub(r"^(?:(?:hey|ok|okay)\s+)?nimbus[, ]+", "", text.strip(), flags=re.I).rstrip(".!? ")
    m = _EXPORT.match(t)
    if m:
        return "Exporting the activity log", {"do": "grants", "op": "export", "to": (m.group("to") or "").strip()}
    if _SHOW.match(t):
        return "Folder access", {"do": "grants", "op": "show"}
    return None


def run_op(g: Grants, a: dict, working: str = "") -> tuple[str, dict | None]:
    """Do a `grants` action. Returns (what to say, a card to show or None)."""
    op = a.get("op")
    if op == "export":
        dest = a.get("to") or os.path.join(default_folders()[0], "nimbus-activity-" + time.strftime("%Y%m%d-%H%M%S") + ".txt")
        d = g.check(dest, "write")
        if not d.allow:
            return f"Not exported: {d.path} is outside your allowed folders. Pick one inside them.", None
        out = g.log.export(dest)
        g.log.add("export", out)
        return f"Activity log saved to {out}", {"type": "info", "icon": "history", "title": "Activity log exported", "text": out}
    st = g.state(working)
    off = [LABEL[c] for c, on in st["capabilities"].items() if not on]
    text = ", ".join(os.path.basename(f.rstrip("/\\")) or f for f in st["folders"] + st["always"]) or "no folders"
    if off:
        text += ". Off: " + ", ".join(off)
    return "Allowed: " + text, {"type": "grants", **st}
