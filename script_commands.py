"""Drop-in script commands.

Put a bash, python, node or PowerShell file in ``~/.config/nimbus/scripts`` (``%APPDATA%\\nimbus\\scripts`` on Windows)
with a comment header and it becomes an instant phrase ("run backup notes") and a tool the AI can call. No restart:
the folder is re-read whenever a command is matched.

Header (any comment style: ``#``, ``//``, ``--``, ``::``, ``REM``, or a PowerShell ``<# #>`` block)::

    #!/usr/bin/env bash
    # @nimbus.title Backup notes
    # @nimbus.description Copy my notes folder to the backup drive
    # @nimbus.aliases backup my notes, notes backup
    # @nimbus.argument1 {"name": "dest", "placeholder": "Destination", "optional": true}
    # @nimbus.mode instant          (instant | ai-tool | confirm)
    # @nimbus.output toast          (toast | card | silent | clipboard)
    # @nimbus.timeout 20            (seconds, default 30, at most 600)
    # @nimbus.confirm true          (ask before every run)

Raycast script-command headers (``@raycast.title``, ``@raycast.mode``, ``@raycast.argument1``,
``@raycast.needsConfirmation``...) are read too, so existing Raycast scripts work unchanged.

Modes: ``instant`` is a voice/typed phrase and an AI tool, ``ai-tool`` is an AI tool only (no phrase), ``confirm`` is
both but always asks first. Arguments reach the script as argv and as ``NIMBUS_ARG_<NAME>`` environment variables.

Command line (Linux and Windows)::

    python3 nimbusd.py scripts new NAME [--lang bash|python|node|powershell]
    python3 nimbusd.py scripts list | path | run NAME [ARG...]
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")
if WIN:
    CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
else:
    CONFIG_DIR = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")

DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 600.0
MAX_OUTPUT = 64 * 1024
HEADER_LINES = 80
HEADER_BYTES = 16 * 1024
MAX_SOURCE = 128 * 1024
EXTENSIONS = {".sh": "bash", ".bash": "bash", ".py": "python", ".js": "node", ".mjs": "node", ".cjs": "node",
              ".ps1": "powershell"}
LANG_EXT = {"bash": ".sh", "python": ".py", "node": ".js", "powershell": ".ps1"}
MODES = ("instant", "ai-tool", "confirm")
OUTPUTS = ("toast", "card", "silent", "clipboard")
RAYCAST_OUTPUT = {"fullOutput": "card", "compact": "toast", "inline": "toast", "silent": "silent"}
PLATFORM_NAMES = {"win": "windows", "win32": "windows", "darwin": "macos", "mac": "macos", "osx": "macos"}
TRUE = ("true", "yes", "1", "on")


def scripts_dir() -> str:
    return os.environ.get("NIMBUS_SCRIPTS_DIR") or os.path.join(CONFIG_DIR, "scripts")


class ScriptError(Exception):
    """Something the user should hear: a bad argument, an unsupported script, a refused install."""


# ================================================================ header parsing

@dataclass
class Arg:
    name: str
    placeholder: str = ""
    optional: bool = False
    secure: bool = False


@dataclass
class Script:
    path: str
    id: str
    title: str
    description: str = ""
    aliases: list[str] = field(default_factory=list)
    args: list[Arg] = field(default_factory=list)
    mode: str = "instant"
    output: str = "toast"
    timeout: float = DEFAULT_TIMEOUT
    confirm: bool = False
    platforms: list[str] = field(default_factory=list)
    cwd: str = ""
    raycast: bool = False

    @property
    def needs_confirm(self) -> bool:
        return self.confirm or self.mode == "confirm"

    @property
    def phrase(self) -> bool:
        """Spoken or typed phrases run it. Secret arguments cannot be said out loud, so those scripts are off the mic."""
        return self.mode in ("instant", "confirm") and not any(a.secure for a in self.args)

    @property
    def tool(self) -> bool:
        """The AI may call it. It cannot supply a secret, so a script that takes one is not offered."""
        return not any(a.secure for a in self.args)

    def runs_here(self, platform: str | None = None) -> bool:
        if not self.platforms:
            return True
        return (platform or current_platform()) in self.platforms


def current_platform() -> str:
    return "windows" if WIN else "macos" if MAC else "linux"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


_COMMENT = re.compile(r"^\s*(?:#|//|--|::|;|\*|/\*+|<#|REM\b|rem\b)+\s?")
_KEY = re.compile(r"^@(nimbus|raycast)\.([A-Za-z][A-Za-z0-9_]*)\s*(.*?)\s*(?:#>|\*/)?\s*$")


def _header_pairs(source: str) -> list[tuple[str, str, str]]:
    """(namespace, key, value) for each ``@nimbus.x`` / ``@raycast.x`` line in the comment header."""
    out: list[tuple[str, str, str]] = []
    for i, raw in enumerate(source.lstrip("\ufeff").splitlines()[:HEADER_LINES]):
        line = raw.rstrip()
        if i == 0 and line.startswith("#!"):
            continue
        m = _KEY.match(_COMMENT.sub("", line, count=1).strip())
        if m:
            out.append((m.group(1), m.group(2), m.group(3).strip()))
    return out


def _bool(v: str) -> bool:
    return v.strip().lower() in TRUE


def _aliases(v: str) -> list[str]:
    v = v.strip()
    if v.startswith("["):
        try:
            return [str(x).strip() for x in json.loads(v) if str(x).strip()]
        except (ValueError, TypeError):
            pass
    return [p.strip().strip("\"'") for p in re.split(r"[,;|]", v) if p.strip().strip("\"'")]


def _arg(key: str, v: str) -> Arg:
    n = re.sub(r"\D", "", key)
    default = f"arg{n}"
    obj: dict = {}
    v = v.strip()
    if v.startswith("{"):
        try:
            obj = json.loads(v)
        except ValueError as e:
            raise ScriptError(f"{key}: not valid JSON ({e.msg})") from e
        if not isinstance(obj, dict):
            raise ScriptError(f"{key}: expected a JSON object")
    elif v:
        obj = {"name": v}
    ph = str(obj.get("placeholder") or "")
    name = slug(str(obj.get("name") or ph)).replace("-", "_") or default
    secure = bool(obj.get("secure")) or str(obj.get("type", "")).lower() == "password"
    return Arg(name=name, placeholder=ph or name.replace("_", " "), optional=bool(obj.get("optional")), secure=secure)


def parse_header(source: str, path: str = "") -> Script | None:
    """Read a script's header. ``None`` when it has no ``@nimbus.`` / ``@raycast.`` lines at all (not a command)."""
    pairs = _header_pairs(source)
    if not pairs:
        return None
    nim: dict[str, str] = {}
    ray: dict[str, str] = {}
    for ns, k, v in pairs:
        (nim if ns == "nimbus" else ray).setdefault(k.lower(), v)
    keys = {**ray, **nim}  # Nimbus's own key wins when both are present
    stem = os.path.splitext(os.path.basename(path))[0] if path else ""
    title = keys.get("title") or stem.replace("-", " ").replace("_", " ").strip().capitalize()
    if not title:
        raise ScriptError("no title")
    s = Script(path=path, id=slug(stem or title) or slug(title), title=title, description=keys.get("description", ""))
    s.raycast = bool(ray) and not nim
    s.aliases = _aliases(keys.get("aliases", "")) if "aliases" in keys else []
    # arguments: argument1..N (Raycast) or arg1..N, in number order
    numbered = sorted(((int(re.sub(r"\D", "", k)), k) for k in keys if re.fullmatch(r"arg(?:ument)?\d+", k)))
    seen: set[str] = set()
    for _, k in numbered:
        a = _arg(k, keys[k])
        if a.name in seen:
            a.name = f"{a.name}{len(seen) + 1}"
        seen.add(a.name)
        s.args.append(a)
    # Raycast "mode" is about presentation; Nimbus "mode" is about how it is triggered
    if "mode" in nim:
        m = nim["mode"].strip().lower().replace("_", "-")
        if m == "aitool":
            m = "ai-tool"
        if m in MODES:
            s.mode = m
        elif nim["mode"] in RAYCAST_OUTPUT:
            s.output = RAYCAST_OUTPUT[nim["mode"]]
        else:
            raise ScriptError(f"mode must be one of {', '.join(MODES)} (got {nim['mode']!r})")
    if "mode" in ray and "output" not in nim and "mode" not in nim:
        s.output = RAYCAST_OUTPUT.get(ray["mode"], "toast")
    if "output" in nim:
        o = nim["output"].strip().lower()
        if o not in OUTPUTS:
            raise ScriptError(f"output must be one of {', '.join(OUTPUTS)} (got {nim['output']!r})")
        s.output = o
    s.confirm = _bool(keys.get("confirm", "")) or _bool(keys.get("needsconfirmation", ""))
    if "timeout" in keys:
        try:
            s.timeout = min(MAX_TIMEOUT, max(1.0, float(keys["timeout"])))
        except ValueError as e:
            raise ScriptError(f"timeout must be a number of seconds (got {keys['timeout']!r})") from e
    s.platforms = [PLATFORM_NAMES.get(p.lower(), p.lower()) for p in re.split(r"[,\s]+", keys.get("platform", "")) if p]
    s.cwd = os.path.expanduser(keys.get("currentdirectorypath", "")) if keys.get("currentdirectorypath") else ""
    return s


def load_script(path: str) -> Script | None:
    """Parse one file. ``None`` if it is not a script command; ``ScriptError`` if it is one with a broken header."""
    ext = os.path.splitext(path)[1].lower()
    if ext not in EXTENSIONS and ext:
        return None
    with open(path, "rb") as f:
        head = f.read(HEADER_BYTES).decode("utf-8", "replace")
    return parse_header(head, path)


# ================================================================ the folder, re-read on demand

class Registry:
    """Scripts in one folder. ``refresh`` re-reads only files that changed (mtime and size), so calling it before each
    match is cheap and a dropped, edited or deleted script takes effect at once."""

    def __init__(self, folder: str | None = None) -> None:
        self.folder = folder
        self.lock = threading.Lock()
        self._cache: dict[str, tuple[tuple[int, int], Script | None, str]] = {}
        self.errors: dict[str, str] = {}

    @property
    def dir(self) -> str:
        return self.folder or scripts_dir()

    def refresh(self) -> list[Script]:
        with self.lock:
            try:
                names = sorted(os.listdir(self.dir))
            except OSError:
                self._cache.clear()
                self.errors = {}
                return []
            live: set[str] = set()
            for n in names:
                p = os.path.join(self.dir, n)
                if n.startswith((".", "_")) or n.endswith("~"):
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if not os.path.isfile(p):
                    continue
                live.add(p)
                key = (st.st_mtime_ns, st.st_size)
                hit = self._cache.get(p)
                if hit and hit[0] == key:
                    continue
                try:
                    self._cache[p] = (key, load_script(p), "")
                except ScriptError as e:
                    self._cache[p] = (key, None, str(e))
                except OSError as e:
                    self._cache[p] = (key, None, str(e))
            for p in [p for p in self._cache if p not in live]:
                del self._cache[p]
            self.errors = {os.path.basename(p): e for p, (_, _, e) in self._cache.items() if e}
            out: list[Script] = []
            taken: set[str] = set()
            for p in sorted(self._cache):
                s = self._cache[p][1]
                if s and s.runs_here():
                    if s.id in taken:  # two files with one name: the first (alphabetical) keeps it
                        continue
                    taken.add(s.id)
                    out.append(s)
            return out

    def get(self, name: str) -> Script | None:
        key = slug(name)
        for s in self.refresh():
            if s.id == key or slug(s.title) == key:
                return s
        return None


REGISTRY = Registry()


# ================================================================ phrases

_RUN = r"(?:(?:please\s+)?(?:run|start|launch|execute|trigger|do|use)\s+)?(?:(?:the|my)\s+)?(?:script\s+)?"


def _norm(text: str) -> str:
    t = re.sub(r"\s+", " ", text.strip())
    t = re.sub(r"^(?:(?:hey|ok|okay)\s+)?(?:nimbus[, ]+)?(?:please\s+|can you\s+|could you\s+|would you\s+)?", "", t,
               flags=re.I)
    return re.sub(r"\s+please$", "", t.strip().rstrip(".!?").strip(), flags=re.I)


def phrases_of(s: Script) -> list[str]:
    out = []
    for p in [s.title, *s.aliases, s.id.replace("-", " ")]:
        p = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", p.lower())).strip()
        if p and p not in out:
            out.append(p)
    return sorted(out, key=len, reverse=True)  # the longest phrase first: "backup notes" before "backup"


def split_args(s: Script, rest: str) -> list[str]:
    rest = rest.strip().strip("\"'")
    if not s.args or not rest:
        return []
    if len(s.args) == 1:
        return [rest]
    try:
        parts = shlex.split(rest)
    except ValueError:
        parts = rest.split()
    n = len(s.args)
    if len(parts) <= n:
        return parts
    return parts[:n - 1] + [" ".join(parts[n - 1:])]


def match(text: str, registry: Registry | None = None) -> tuple[str, dict] | None:
    """A spoken or typed phrase that names a script: ``("Backup notes", {"do": "script", "name": ..., "args": [...]})``.
    A script with no arguments needs the whole sentence to be its phrase, so it never hijacks longer requests."""
    reg = registry or REGISTRY
    scripts = [s for s in reg.refresh() if s.phrase]
    if not scripts:
        return None
    t = _norm(text)
    low = re.sub(r"[^\w\s]", " ", t.lower())
    low = re.sub(r"\s+", " ", low).strip()
    best: tuple[int, Script, str] | None = None
    low_noscript = re.sub(r"\s+script$", "", low)  # "run backup notes script"
    for s in scripts:
        for ph in phrases_of(s):
            m = re.match(rf"^{_RUN}{re.escape(ph)}(?:\s+(.+))?$", low)
            rest = (m.group(1) or "") if m else ""
            if m and rest and not s.args and low_noscript != low:
                m = re.match(rf"^{_RUN}{re.escape(ph)}$", low_noscript)
                rest = ""
            if not m or (rest and not s.args):
                continue
            if rest:  # keep the user's own casing and punctuation for the argument
                orig = re.search(rf"{re.escape(ph.split()[-1])}\W+(.+)$", t, re.I)
                rest = orig.group(1) if orig else rest
            if best is None or len(ph) > best[0]:
                best = (len(ph), s, rest)
    if not best:
        return None
    _, s, rest = best
    return s.title, {"do": "script", "name": s.id, "args": split_args(s, rest)}


_LIST = re.compile(r"^(?:list|show|what are)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+)?(?:script(?:s| commands)|custom commands)$", re.I)
_NEW = re.compile(r"^(?:make|create|write|build|add|generate)\s+(?:me\s+)?(?:a|an|a new|new)\s+(?:nimbus\s+)?script\s+"
                  r"(?:that|to|which|for|called)\s+(.+)$", re.I)


def match_meta(text: str) -> tuple[str, dict] | None:
    """"list my scripts" and "make a script that ...": handled whether or not any script exists yet."""
    t = _norm(text)
    if _LIST.match(t):
        return "Scripts", {"do": "script_list"}
    m = _NEW.match(t)
    if m:
        return "Writing a script", {"do": "script_new", "request": m.group(1).strip()}
    return None


# ================================================================ running

@dataclass
class Result:
    ok: bool
    code: int | None
    out: str = ""
    err: str = ""
    timed_out: bool = False
    seconds: float = 0.0
    note: str = ""


def _which_bash() -> str | None:
    if not WIN:
        return shutil.which("bash") or shutil.which("sh")
    for p in (os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe"),
              os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "usr", "bin", "bash.exe")):
        if os.path.isfile(p):
            return p
    found = shutil.which("bash")
    # C:\Windows\System32\bash.exe is the WSL launcher, which would see none of the user's Windows paths
    return found if found and "system32" not in found.lower() else None


def interpreter_for(path: str, windows: bool | None = None) -> list[str]:
    """argv prefix that runs this file on this OS. Raises ``ScriptError`` saying what to install when it cannot."""
    win = WIN if windows is None else windows
    ext = os.path.splitext(path)[1].lower()
    lang = EXTENSIONS.get(ext)
    if lang == "bash":
        b = _which_bash()
        if not b:
            raise ScriptError("this is a bash script and bash is not installed" + (" (install Git for Windows)" if win else ""))
        return [b]
    if lang == "python":
        return [sys.executable or ("python" if win else "python3")]
    if lang == "node":
        n = shutil.which("node")
        if not n:
            raise ScriptError("this is a node script and node is not installed")
        return [n]
    if lang == "powershell":
        p = shutil.which("pwsh") or (shutil.which("powershell") if win else None)
        if not p:
            raise ScriptError("this is a PowerShell script and PowerShell is not installed")
        return [p, "-NoProfile", "-NonInteractive"] + (["-ExecutionPolicy", "Bypass"] if win else []) + ["-File"]
    if not win and os.access(path, os.X_OK):  # no extension: its own #! line decides
        return []
    raise ScriptError("don't know how to run this file: give it .sh, .py, .js or .ps1 (or a #! line and chmod +x)")


def _kill(p: subprocess.Popen) -> None:
    try:
        if WIN:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=5)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        try:
            p.kill()
        except OSError:
            pass


def _clip(b: bytes) -> str:
    s = b[:MAX_OUTPUT].decode("utf-8", "replace")
    return s + "\n[output cut]" if len(b) > MAX_OUTPUT else s


def run_script(s: Script, args: list[str] | None = None, timeout: float | None = None, popen=subprocess.Popen) -> Result:
    """Run it, wait at most ``timeout`` seconds (killing the whole process tree after that) and return what it printed."""
    args = [str(a) for a in (args or [])]
    prefix = interpreter_for(s.path)
    env = dict(os.environ)
    env["NIMBUS"] = "1"
    env["NIMBUS_SCRIPT"] = s.id
    for a, v in zip(s.args, args):
        env["NIMBUS_ARG_" + re.sub(r"\W", "_", a.name).upper()] = v
    cwd = s.cwd if s.cwd and os.path.isdir(s.cwd) else os.path.dirname(s.path)
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "env": env, "cwd": cwd}
    if WIN:
        kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    else:
        kw["start_new_session"] = True
    limit = min(MAX_TIMEOUT, timeout if timeout else s.timeout)
    t0 = time.time()
    try:
        p = popen([*prefix, s.path, *args], **kw)
    except OSError as e:
        return Result(False, None, err=str(e), seconds=time.time() - t0, note=f"could not start: {e}")
    try:
        out, err = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        _kill(p)
        try:
            out, err = p.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            out, err = b"", b""
        return Result(False, None, _clip(out or b""), _clip(err or b""), True, time.time() - t0,
                      f"stopped after {limit:g} s")
    return Result(p.returncode == 0, p.returncode, _clip(out or b"").strip(), _clip(err or b"").strip(), False,
                  time.time() - t0)


def bind_args(s: Script, args) -> list[str]:
    """Turn what the phrase matcher or the AI gave (a list, or a dict by argument name) into argv. Missing required
    arguments are an error the user can read."""
    if isinstance(args, dict):
        vals = [args.get(a.name, args.get(a.placeholder)) for a in s.args]
        while vals and vals[-1] is None:
            vals.pop()
        vals = ["" if v is None else str(v) for v in vals]
    else:
        vals = [str(v) for v in (args or [])]
    if len(vals) > len(s.args):
        if s.args:
            vals = vals[:len(s.args) - 1] + [" ".join(vals[len(s.args) - 1:])]
        else:
            vals = []
    for i, a in enumerate(s.args):
        if not a.optional and (i >= len(vals) or not vals[i].strip()):
            raise ScriptError(f"{s.title} needs {a.placeholder or a.name}")
    return vals


# ================================================================ showing the result

def copy_to_clipboard(text: str) -> bool:
    """OS adapters: Windows clipboard, Wayland, X11, macOS. False when none is available."""
    try:
        if WIN:
            import winsys
            winsys.clipboard_set(text)
            return True
        for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"], ["pbcopy"]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, input=text, text=True, timeout=3, check=False, encoding="utf-8", errors="replace")
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def present(s: Script, r: Result, emit, clip=copy_to_clipboard) -> str:
    """Show the outcome the way the header asked (toast = a spoken line, card, silent, clipboard). A failure is always
    shown, whatever the output mode. Returns the line the model/user hears."""
    if not r.ok:
        why = r.note or f"it exited with code {r.code}"
        detail = (r.err or r.out).strip()
        line = f"{s.title} failed: {why}"
        emit("card", {"type": "info", "icon": "error", "title": f"{s.title} failed",
                      "text": (why + ("\n" + detail[:600] if detail else ""))})
        emit("say", line)
        return line
    out = r.out.strip()
    first = next((ln.strip() for ln in out.splitlines() if ln.strip()), "")
    if s.output == "silent":
        return "done"
    if s.output == "clipboard":
        ok = clip(out)
        line = f"{s.title}: copied the output" if ok and out else (f"{s.title}: nothing to copy" if ok else
                                                               f"{s.title}: no clipboard tool found")
        emit("say", line)
        return line
    if s.output == "card":
        emit("card", {"type": "info", "icon": "terminal", "title": s.title, "text": out[:1500] or "Done"})
        emit("say", first[:160] if first else f"{s.title} done")
        return out[:1500] or "done"
    line = first[:200] if first else f"{s.title} done"
    emit("say", line)
    return line


def execute(name: str, args, emit, confirm=None, registry: Registry | None = None, clip=copy_to_clipboard) -> str:
    """The whole path for a phrase or an AI tool call: find, check arguments, ask when the script says so, run, show.
    ``confirm(summary) -> bool`` is the product's confirm card."""
    reg = registry or REGISTRY
    s = reg.get(str(name))
    if not s:
        raise ScriptError(f"no script called {name}")
    vals = bind_args(s, args)
    if s.needs_confirm:
        shown = ", ".join(vals)
        summary = f"Run script: {s.title}" + (f" ({shown})" if shown else "") + (f"\n{s.description}" if s.description else "")
        if confirm is None or not confirm(summary):
            raise PermissionError("you said no")
    emit("status", f"Running {s.title}…")
    r = run_script(s, vals)
    return present(s, r, emit, clip)


def catalog(registry: Registry | None = None) -> list[dict]:
    """What the AI is told it can call: ``{"do":"script","name":ID,"args":{...}}``."""
    out = []
    for s in (registry or REGISTRY).refresh():
        if not s.tool:
            continue
        out.append({"name": s.id, "does": s.description or s.title,
                    "args": {a.name: ("optional " if a.optional else "") + (a.placeholder or a.name) for a in s.args},
                    **({"asks_user_first": True} if s.needs_confirm else {})})
    return out


def list_card(registry: Registry | None = None) -> tuple[str, dict]:
    reg = registry or REGISTRY
    scripts = reg.refresh()
    if not scripts and not reg.errors:
        text = f"No scripts yet. Drop one in {reg.dir}, or say \"make a script that ...\"."
    else:
        lines = [f"{s.title}" + (f"  ({s.mode})" if s.mode != "instant" else "") for s in scripts]
        lines += [f"{n}: {e}" for n, e in reg.errors.items()]
        text = "\n".join(lines[:14])
    return f"{len(scripts)} script{'s' if len(scripts) != 1 else ''}", {
        "type": "info", "icon": "terminal", "title": "Scripts", "text": text}


# ================================================================ writing new ones

TEMPLATES = {
    "bash": "#!/usr/bin/env bash\n# @nimbus.title {title}\n# @nimbus.description {desc}\n# @nimbus.aliases {alias}\n"
            "# @nimbus.mode instant\n# @nimbus.output toast\n\necho \"Hello from {title}\"\n",
    "python": "#!/usr/bin/env python3\n# @nimbus.title {title}\n# @nimbus.description {desc}\n# @nimbus.aliases {alias}\n"
              "# @nimbus.mode instant\n# @nimbus.output toast\n\nprint(\"Hello from {title}\")\n",
    "node": "#!/usr/bin/env node\n// @nimbus.title {title}\n// @nimbus.description {desc}\n// @nimbus.aliases {alias}\n"
            "// @nimbus.mode instant\n// @nimbus.output toast\n\nconsole.log(\"Hello from {title}\");\n",
    "powershell": "# @nimbus.title {title}\n# @nimbus.description {desc}\n# @nimbus.aliases {alias}\n"
                  "# @nimbus.mode instant\n# @nimbus.output toast\n\nWrite-Output \"Hello from {title}\"\n",
}


def safe_filename(name: str, lang: str = "bash") -> str:
    """A plain file name inside the scripts folder: no path parts, a known extension."""
    base = os.path.basename(str(name).replace("\\", "/")).strip()
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    if ext not in EXTENSIONS:
        stem, ext = base, LANG_EXT.get(lang, ".sh")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")[:60]
    if not stem:
        raise ScriptError("that script needs a name")
    return stem + ext


def _unique(folder: str, filename: str) -> str:
    stem, ext = os.path.splitext(filename)
    n, cand = 1, filename
    while os.path.exists(os.path.join(folder, cand)):
        n += 1
        cand = f"{stem}-{n}{ext}"
    return cand


def _write_private(path: str, text: str, executable: bool) -> None:
    folder = os.path.dirname(path)
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".new-", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if not WIN:
            os.chmod(tmp, 0o755 if executable else 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def new_template(name: str, lang: str = "bash", registry: Registry | None = None) -> str:
    """`nimbus scripts new NAME`: write a starter script and return its path."""
    lang = {"sh": "bash", "py": "python", "js": "node", "ps1": "powershell", "pwsh": "powershell"}.get(lang, lang)
    if lang not in TEMPLATES:
        raise ScriptError(f"language must be one of {', '.join(TEMPLATES)}")
    reg = registry or REGISTRY
    fn = _unique(reg.dir, safe_filename(name, lang))
    title = re.sub(r"[-_]+", " ", os.path.splitext(fn)[0]).strip().capitalize()
    text = TEMPLATES[_lang_of(fn)].format(title=title, desc=f"Describe what {title.lower()} does",
                                                   alias=title.lower())
    path = os.path.join(reg.dir, fn)
    _write_private(path, text, True)
    return path


def _lang_of(filename: str) -> str:
    return EXTENSIONS.get(os.path.splitext(filename)[1].lower(), "bash")


@dataclass
class Draft:
    filename: str
    source: str
    script: Script


GENERATE_PROMPT = """Write ONE drop-in script for the desktop assistant Nimbus. The user wants: {request}

Target OS: {os}. Pick the simplest fitting language: bash on Linux, PowerShell on Windows, python if it needs logic.
Reply with ONLY the file, nothing else, no markdown fences. The first line must be exactly:
FILENAME: short-name.ext   (.sh, .py, .js or .ps1)
Then the script, which must start with a comment header in this form (use # or //):
# @nimbus.title Short title
# @nimbus.description One line saying what it does
# @nimbus.aliases two or three other phrases a person would say, comma separated
# @nimbus.argument1 {{"name": "city", "placeholder": "City", "optional": false}}   (only if it needs input; argument2... for more)
# @nimbus.output toast   (toast = one spoken line, card = several lines, silent, clipboard)
Rules: print the result as plain text on stdout, print errors on stderr and exit non-zero on failure, read input from
the arguments ($1, sys.argv[1], %1 ...), never delete, overwrite or send anything unless that is exactly what was asked,
never print or hard-code secrets, no sudo, keep it under 60 lines."""


def parse_generated(text: str) -> Draft:
    """The model's reply -> a vetted draft. The reply is data: only a valid, bounded file with a header gets through."""
    t = text.strip()
    t = re.sub(r"^```[\w-]*\n", "", t)
    t = re.sub(r"\n```\s*$", "", t)
    m = re.match(r"^\s*FILENAME:\s*(\S+)[ \t]*\r?\n", t, re.I)
    if not m:
        raise ScriptError("the model's reply had no FILENAME line")
    body = t[m.end():].lstrip("\n")
    if not body.strip() or len(body) > MAX_SOURCE:
        raise ScriptError("the script came back empty or too long")
    if "\x00" in body:
        raise ScriptError("the script contained binary data")
    fn = safe_filename(m.group(1))
    s = parse_header(body, os.path.join("", fn))
    if not s:
        raise ScriptError("the script had no @nimbus header")
    body = ensure_header(body, "confirm", "true")  # a script the model wrote asks before every run until the user edits it
    s = parse_header(body, fn) or s
    return Draft(fn, body.rstrip("\n") + "\n", s)


def ensure_header(source: str, key: str, value: str) -> str:
    """Add ``@nimbus.<key> <value>`` beside the title line, in that line's own comment style, unless already there."""
    lines = source.split("\n")
    for ln in lines[:HEADER_LINES]:
        if re.search(rf"@nimbus\.{re.escape(key)}\b", ln, re.I):
            return source
    for i, ln in enumerate(lines[:HEADER_LINES]):
        m = re.match(r"^(\s*(?:#|//|--|::|REM\s)\s?)\s*@(?:nimbus|raycast)\.title\b", ln)
        if m:
            lines.insert(i + 1, f"{m.group(1)}@nimbus.{key} {value}")
            return "\n".join(lines)
    return source


def draft_summary(d: Draft, max_lines: int = 28) -> str:
    code = d.source.splitlines()
    shown = "\n".join(code[:max_lines]) + (f"\n… {len(code) - max_lines} more lines" if len(code) > max_lines else "")
    return (f"Install script {d.filename}?\n{d.script.description or d.script.title}\n"
            f"It will ask before each run.\n\n{shown}")[:1800]


def install_draft(d: Draft, registry: Registry | None = None) -> str:
    reg = registry or REGISTRY
    fn = _unique(reg.dir, safe_filename(d.filename))
    path = os.path.join(reg.dir, fn)
    _write_private(path, d.source, True)
    reg.refresh()
    return path


def os_label() -> str:
    return "Windows" if WIN else "macOS" if MAC else "Linux"


def create_from_request(request: str, ask, confirm, registry: Registry | None = None) -> tuple[str, str] | None:
    """"Make a script that ...": the model writes it (``ask(prompt) -> text``), the user reads the code on a confirm
    card, and only a yes installs it. Returns (path, spoken line), or None when the user said no."""
    request = request.strip()
    if not request:
        raise ScriptError("say what the script should do")
    d = parse_generated(ask(GENERATE_PROMPT.format(request=request, os=os_label())))
    if not confirm(draft_summary(d)):
        return None
    path = install_draft(d, registry)
    name = d.script.title
    return path, f"Installed {name}. Say \"{(phrases_of(d.script) or [name.lower()])[0]}\" to run it."


# ================================================================ command line

def main(argv: list[str], out=None) -> int:
    out = out or sys.stdout
    reg = REGISTRY
    cmd = argv[0] if argv else "list"
    if cmd == "path":
        print(reg.dir, file=out)
    elif cmd == "list":
        for s in reg.refresh():
            print(f"{s.id:24} {s.mode:8} {s.output:9} {s.title}", file=out)
        for n, e in reg.errors.items():
            print(f"{n:24} ERROR    {e}", file=out)
    elif cmd == "new":
        rest = argv[1:]
        lang = "bash"
        if "--lang" in rest:
            i = rest.index("--lang")
            lang = rest[i + 1] if i + 1 < len(rest) else lang
            del rest[i:i + 2]
        if not rest:
            print("usage: scripts new NAME [--lang bash|python|node|powershell]", file=sys.stderr)
            return 2
        try:
            print(new_template(" ".join(rest), lang, reg), file=out)
        except ScriptError as e:
            print(str(e), file=sys.stderr)
            return 1
    elif cmd == "run":
        if len(argv) < 2:
            print("usage: scripts run NAME [ARG...]", file=sys.stderr)
            return 2
        lines: list[str] = []

        def emit(ev, data):
            if ev == "say":
                lines.append(str(data))
            elif ev == "card" and data.get("text"):
                lines.append(str(data["text"]))
        try:
            execute(argv[1], argv[2:], emit, confirm=lambda s: input(s + "\nRun it? [y/N] ").strip().lower() == "y")
        except (ScriptError, PermissionError) as e:
            print(str(e), file=sys.stderr)
            return 1
        print("\n".join(lines), file=out)
    else:
        print(__doc__.split("Command line", 1)[-1], file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
