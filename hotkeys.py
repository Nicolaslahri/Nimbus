"""Configurable hotkeys for Nimbus: one list of actions, one chord per action, saved in the config folder.

Shared by the daemon (nimbusd.py), the Windows bar (windows/bar.py) and the tests. Everything OS-specific sits behind a
small backend:

  HyprlandBackend  Linux on Hyprland: rewrites a marked block of binds in the user's Hyprland config (a backup is kept)
                   that point at the bar's GlobalShortcuts. Hyprland reloads its config by itself when it is saved.
  WindowsBackend   RegisterHotKey through a user32 object that is passed in (so tests can mock it).
  ManualBackend    Any other desktop, macOS included: no keys are bound, the page shows the command to bind by hand.

A chord is written "Ctrl+Alt+Space": modifiers in the order Ctrl, Super, Alt, Shift, then one key.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile

WIN = sys.platform == "win32"
MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")

# id, label, what it does, default chord on Linux, default chord on Windows
ACTIONS = [
    ("toggle", "Open the bar", "Show or fold the prompt bar", "Super+Alt+X", "Ctrl+Space"),
    ("talk", "Tap to talk", "Tap once to start listening, tap again to send. (Holding a key while you speak is the separate Hold to talk key below.)", "Super+Alt+Z", "Ctrl+Alt+Space"),
    ("stop", "Stop the task", "Stop what Nimbus is doing right now", "Super+Alt+C", "Ctrl+Alt+S"),
    ("repeat", "Repeat last request", "Run your last request again", "Super+Alt+R", "Ctrl+Alt+R"),
    ("askscreen", "What is this?", "Look at the screen and explain what is on it", "Super+Alt+A", "Ctrl+Alt+A"),
    ("note", "Quick note", "Open the bar ready to jot a note down", "Super+Alt+N", "Ctrl+Alt+N"),
    ("region", "Circle and ask", "Drag a rectangle on the screen, then ask about it", "Super+Alt+V", "Ctrl+Alt+V"),
    ("dictate", "Dictation on or off", "Type what you say into the focused field", "Super+Alt+D", "Ctrl+Alt+D"),
    ("dictate_talk", "Push to dictate", "Hold, speak, release: the words are typed into the focused field", "Super+Alt+S", ""),
    ("actions", "Actions on the selection", "Rewrite, translate, summarise or search the text you selected", "Super+Alt+M", "Ctrl+Alt+M"),
    ("rewrite", "Rewrite selected text", "Proofread the selected text and paste it back (say \"undo that\" to restore it)", "Super+Alt+W", "Ctrl+Alt+W"),
    ("read_selection", "Read selection aloud", "Speak the selected text", "Super+Alt+T", "Ctrl+Alt+E"),
    ("mute", "Mute or unmute listening", "Stop Nimbus listening, or bring it back", "Super+Alt+U", "Ctrl+Alt+U"),
    ("listen_only", "Listen to me only", "Answer only your voice, or everyone again (off by default: set a key)", "", ""),
]
ACTION_IDS = [a[0] for a in ACTIONS]
SCREEN_QUESTION = "What is this? Look at my screen and tell me what I am looking at."

MOD_ORDER = ["Ctrl", "Super", "Alt", "Shift"]
_MOD_ALIASES = {"ctrl": "Ctrl", "control": "Ctrl", "ctl": "Ctrl", "alt": "Alt", "option": "Alt", "opt": "Alt",
                "mod1": "Alt", "shift": "Shift", "super": "Super", "win": "Super", "windows": "Super",
                "meta": "Super", "cmd": "Super", "command": "Super", "mod4": "Super", "$mainmod": "Super"}

_NAMED_KEYS = {
    "space": "Space", "enter": "Enter", "return": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape",
    "backspace": "Backspace", "delete": "Delete", "del": "Delete", "insert": "Insert", "ins": "Insert",
    "home": "Home", "end": "End", "pageup": "PageUp", "prior": "PageUp", "pagedown": "PageDown", "next": "PageDown",
    "left": "Left", "right": "Right", "up": "Up", "down": "Down", "print": "Print", "printscreen": "Print",
    "minus": "Minus", "-": "Minus", "equal": "Equal", "=": "Equal", "comma": "Comma", ",": "Comma",
    "period": "Period", ".": "Period", "slash": "Slash", "/": "Slash", "semicolon": "Semicolon", ";": "Semicolon",
    "apostrophe": "Apostrophe", "'": "Apostrophe", "backslash": "Backslash", "\\": "Backslash",
    "bracketleft": "BracketLeft", "[": "BracketLeft", "bracketright": "BracketRight", "]": "BracketRight",
    "grave": "Grave", "`": "Grave",
}
# key names the two OSes want
_HYPR_KEYS = {"Space": "space", "Enter": "Return", "Escape": "Escape", "Backspace": "BackSpace", "PageUp": "Prior",
              "PageDown": "Next", "Minus": "minus", "Equal": "equal", "Comma": "comma", "Period": "period",
              "Slash": "slash", "Semicolon": "semicolon", "Apostrophe": "apostrophe", "Backslash": "backslash",
              "BracketLeft": "bracketleft", "BracketRight": "bracketright", "Grave": "grave"}
_VK = {"Space": 0x20, "Enter": 0x0D, "Tab": 0x09, "Escape": 0x1B, "Backspace": 0x08, "Delete": 0x2E, "Insert": 0x2D,
       "Home": 0x24, "End": 0x23, "PageUp": 0x21, "PageDown": 0x22, "Left": 0x25, "Up": 0x26, "Right": 0x27,
       "Down": 0x28, "Print": 0x2C, "Minus": 0xBD, "Equal": 0xBB, "Comma": 0xBC, "Period": 0xBE, "Slash": 0xBF,
       "Semicolon": 0xBA, "Apostrophe": 0xDE, "Backslash": 0xDC, "BracketLeft": 0xDB, "BracketRight": 0xDD,
       "Grave": 0xC0}

# Chords the OS (or every app) already owns. Blocked: they would either not work or break something basic.
RESERVED_WINDOWS = {
    "Super+L": "locks the PC", "Super+D": "shows the desktop", "Super+E": "opens File Explorer",
    "Super+R": "opens Run", "Super+Tab": "opens Task View", "Alt+Tab": "switches windows",
    "Alt+F4": "closes the window", "Ctrl+Alt+Delete": "opens the security screen", "Ctrl+Shift+Escape": "opens Task Manager",
    "Alt+Escape": "cycles windows", "Ctrl+Escape": "opens Start", "Super+V": "opens the clipboard history",
    "Super+Space": "switches the keyboard layout", "Super+Shift+S": "starts a screen snip", "Super+I": "opens Settings",
    "Super+A": "opens quick settings", "Super+S": "opens search", "Super+X": "opens the Start context menu",
}
RESERVED_LINUX = {"Ctrl+Alt+Delete": "usually logs you out or shows the power menu", "Alt+F4": "closes the window",
                  "Alt+Tab": "switches windows"}
RESERVED_COMMON = {"Ctrl+C": "copies", "Ctrl+V": "pastes", "Ctrl+X": "cuts", "Ctrl+Z": "undoes", "Ctrl+A": "selects all",
                   "Ctrl+S": "saves", "Ctrl+W": "closes the tab", "Ctrl+Q": "quits the app", "Ctrl+T": "opens a tab",
                   "Ctrl+N": "opens a new window", "Ctrl+F": "finds", "Ctrl+P": "prints", "Ctrl+Y": "redoes",
                   "Ctrl+Shift+Z": "redoes", "Ctrl+Backspace": "deletes a word"}


# ---------------------------------------------------------------- chords

def platform() -> str:
    return "windows" if WIN else "mac" if MAC else "linux"


def parse_chord(text: str) -> tuple[list[str], str] | None:
    """'ctrl + alt+space' -> (['Ctrl', 'Alt'], 'Space'). None when it is not a valid chord."""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    parts = [p.strip() for p in raw.split("+")]
    if not parts or any(p == "" for p in parts):
        return None
    mods: list[str] = []
    key = ""
    for i, p in enumerate(parts):
        low = p.lower()
        if i < len(parts) - 1:
            m = _MOD_ALIASES.get(low)
            if not m:
                return None
            if m not in mods:
                mods.append(m)
        else:
            key = _canon_key(p)
    if not key:
        return None
    return sorted(mods, key=MOD_ORDER.index), key


def _canon_key(p: str) -> str:
    low = p.lower()
    if low in _NAMED_KEYS:
        return _NAMED_KEYS[low]
    if re.fullmatch(r"f([1-9]|1\d|2[0-4])", low):
        return low.upper()
    if re.fullmatch(r"[a-z0-9]", low):
        return low.upper()
    return ""


def normalize(text: str) -> str | None:
    """The one spelling of a chord, or None when it is not valid. '' (unbound) stays ''."""
    if text == "":
        return ""
    r = parse_chord(text)
    if not r:
        return None
    return "+".join(r[0] + [r[1]])


def check_chord(chord: str, plat: str | None = None) -> str:
    """'' when the chord is usable, else why not (needs a modifier, or the system owns it)."""
    plat = plat or platform()
    r = parse_chord(chord)
    if not r:
        return "That is not a key combination"
    mods, key = r
    if not mods and not re.fullmatch(r"F\d+", key):
        return "Add a modifier key (Ctrl, Alt, Shift or Super), or use an F-key"
    if mods == ["Shift"] and not re.fullmatch(r"F\d+", key):
        return "Shift alone types capitals and symbols: add Ctrl, Alt or Super"
    if not mods and key in ("F1",):
        return "F1 opens help in most apps"
    canon = "+".join(mods + [key])
    table = {**RESERVED_COMMON, **(RESERVED_WINDOWS if plat == "windows" else RESERVED_LINUX if plat == "linux" else {})}
    if canon in table:
        return f"{canon} already {table[canon]}"
    return ""


def defaults(plat: str | None = None) -> dict[str, str]:
    plat = plat or platform()
    return {a[0]: (a[4] if plat == "windows" else a[3]) for a in ACTIONS}


# ---------------------------------------------------------------- saved file

def config_dir() -> str:
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(HOME, "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(HOME, ".config")), "nimbus")


def store_path(cdir: str | None = None) -> str:
    return os.path.join(cdir or config_dir(), "hotkeys.json")


def load(cdir: str | None = None, plat: str | None = None) -> dict[str, str]:
    """Chord per action: the defaults, with what the user changed on top ('' means switched off)."""
    out = defaults(plat)
    try:
        saved = json.load(open(store_path(cdir), encoding="utf-8")).get("bindings", {})
    except (OSError, ValueError, AttributeError):
        saved = {}
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k in out:
                n = normalize(v) if isinstance(v, str) else None
                if n is not None:
                    out[k] = n
    return out


def save(bindings: dict[str, str], cdir: str | None = None, plat: str | None = None) -> None:
    """Only what differs from the defaults is kept. The file is private to the user (0600; on Windows it sits in the profile)."""
    base = defaults(plat)
    changed = {k: v for k, v in bindings.items() if k in base and v != base[k]}
    path = store_path(cdir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".hotkeys-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"v": 1, "bindings": changed}, f, indent=1)
        if not WIN:
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------- conflicts

def find_conflicts(bindings: dict[str, str], external: dict[str, str] | None = None,
                   plat: str | None = None) -> dict[str, dict]:
    """action -> {"level": "block"|"warn", "why": str}. Block: unusable or used twice here. Warn: another program has it."""
    plat = plat or platform()
    out: dict[str, dict] = {}
    seen: dict[str, str] = {}
    labels = {a[0]: a[1] for a in ACTIONS}
    for aid in ACTION_IDS:
        chord = bindings.get(aid, "")
        if not chord:
            continue
        bad = check_chord(chord, plat)
        if bad:
            out[aid] = {"level": "block", "why": bad}
            continue
        if chord in seen:
            other = seen[chord]
            out[aid] = {"level": "block", "why": f"{chord} is already used for “{labels[other]}”"}
            out[other] = ({"level": "block", "why": f"{chord} is also used for “{labels[aid]}”"})
            continue
        seen[chord] = aid
        if external and chord in external:
            out[aid] = {"level": "warn", "why": f"{chord} is also bound to {external[chord]}"}
    return out


# ---------------------------------------------------------------- backends

class Backend:
    name = "manual"
    supported = False
    in_daemon = True  # who applies it: the daemon (True) or the bar process (False)

    def external_binds(self) -> dict[str, str]:
        return {}

    def apply(self, bindings: dict[str, str]) -> dict:
        return {"ok": True, "note": "Bind these keys in your desktop's settings."}

    def note(self) -> str:
        return ""

    def pause(self, on: bool) -> None:
        """A key box is recording (on) or has finished (off). Backends whose binds would swallow the chord step aside."""


class ManualBackend(Backend):
    """macOS and Linux desktops other than Hyprland: nothing is bound for you; the page shows the command per action."""
    def __init__(self, reason: str = "") -> None:
        self.reason = reason

    def note(self) -> str:
        return self.reason or "Global keys are not set up on this desktop yet: bind each chord to the command shown."


# --- Linux / Hyprland

BLOCK_START = "# >>> nimbus hotkeys (managed by Nimbus: change them in its Hotkeys page)"
BLOCK_END = "# <<< nimbus hotkeys"
LUA_START = BLOCK_START.replace("#", "--", 1)
LUA_END = BLOCK_END.replace("#", "--", 1)
SHORTCUTS = {"toggle": "toggle", "talk": "talk", "stop": "stop", "repeat": "repeat", "askscreen": "askscreen",
             "note": "note", "region": "region", "dictate": "dictate", "dictate_talk": "dictate-talk", "actions": "actions",
             "rewrite": "rewrite", "read_selection": "read-selection", "mute": "mute", "listen_only": "listen-only"}


def hypr_config_candidates(home: str | None = None) -> list[str]:
    home = home or HOME
    return [os.path.join(home, ".config", "caelestia", "hypr-user.lua"),
            os.path.join(home, ".config", "hypr", "hyprland.lua"),
            os.path.join(home, ".config", "hypr", "hyprland.conf")]


def hypr_key(key: str) -> str:
    return _HYPR_KEYS.get(key, key if len(key) > 1 else key.lower())


def render_hypr_conf(bindings: dict[str, str]) -> str:
    lines = [BLOCK_START]
    for aid in ACTION_IDS:
        chord = bindings.get(aid, "")
        r = parse_chord(chord) if chord else None
        if not r:
            continue
        mods, key = r
        lines.append(f"bind = {' '.join(m.upper() for m in mods)}, {hypr_key(key)}, global, nimbus:{SHORTCUTS[aid]}")
    lines.append("bindn = , Escape, global, nimbus:esc")  # Esc twice stops a task: fixed, never consumed
    lines.append(BLOCK_END)
    return "\n".join(lines) + "\n"


def render_hypr_lua(bindings: dict[str, str]) -> str:
    lines = [LUA_START]
    for aid in ACTION_IDS:
        chord = bindings.get(aid, "")
        r = parse_chord(chord) if chord else None
        if not r:
            continue
        mods, key = r
        combo = " + ".join([m.upper() for m in mods] + [hypr_key(key).upper() if len(hypr_key(key)) == 1 else hypr_key(key)])
        lines.append(f'hl.bind("{combo}", hl.dsp.global("nimbus:{SHORTCUTS[aid]}"))')
    lines.append('hl.bind("Escape", hl.dsp.global("nimbus:esc"), { non_consuming = true, ignore_mods = true })')
    lines.append(LUA_END)
    return "\n".join(lines) + "\n"


_LEGACY_CONF = re.compile(r"^\s*bind[a-z]*\s*=.*\bglobal\s*,\s*nimbus:")
_LEGACY_LUA = re.compile(r"hl\.bind\(.*nimbus:")


def rewrite_config(text: str, lua: bool, bindings: dict[str, str]) -> str:
    """The config text with Nimbus's binds replaced by the managed block (old block and the installer's lines go)."""
    start, end = (LUA_START, LUA_END) if lua else (BLOCK_START, BLOCK_END)
    legacy = _LEGACY_LUA if lua else _LEGACY_CONF
    kept: list[str] = []
    inside = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith(start[:14]) and "nimbus hotkeys" in s and ">>>" in s:
            inside = True
            continue
        if inside:
            if "<<<" in s and "nimbus hotkeys" in s:
                inside = False
            continue
        if legacy.search(line):
            continue
        kept.append(line)
    while kept and kept[-1].strip() == "":
        kept.pop()
    block = render_hypr_lua(bindings) if lua else render_hypr_conf(bindings)
    return "\n".join(kept) + ("\n\n" if kept else "") + block


def parse_hypr_binds(text: str, lua: bool) -> dict[str, str]:
    """chord -> a short description of the existing bind, skipping Nimbus's own and anything in its managed block."""
    out: dict[str, str] = {}
    inside = False
    for line in text.splitlines():
        s = line.strip()
        if ">>> nimbus hotkeys" in s:
            inside = True
            continue
        if inside:
            if "<<< nimbus hotkeys" in s:
                inside = False
            continue
        if not s or s.startswith(("#", "--")) or "nimbus:" in s:
            continue
        if lua:
            m = re.search(r'hl\.bind\(\s*"([^"]+)"\s*,\s*(.*)$', s)
            if not m:
                continue
            tokens = [t.strip() for t in m.group(1).split("+")]
            what = m.group(2).rstrip(") ,")[:40]
        else:
            m = re.match(r"bind[a-z]*\s*=\s*([^,]*),\s*([^,]+),?\s*(.*)$", s)
            if not m:
                continue
            tokens = [t for t in re.split(r"[\s&+]+", m.group(1).strip()) if t] + [m.group(2).strip()]
            what = m.group(3)[:40]
        chord = normalize("+".join(tokens))
        if chord:
            out.setdefault(chord, "an existing Hyprland bind" + (f" ({what})" if what else ""))
    return out


class HyprlandBackend(Backend):
    name = "hyprland"
    supported = True

    def __init__(self, home: str | None = None) -> None:
        self.home = home or HOME
        self.path = next((p for p in hypr_config_candidates(self.home) if os.path.isfile(p)), "")

    def _files(self) -> list[str]:
        d = os.path.join(self.home, ".config", "hypr")
        found = [p for p in hypr_config_candidates(self.home) if os.path.isfile(p)]
        try:
            for n in sorted(os.listdir(d)):
                p = os.path.join(d, n)
                if n.endswith((".conf", ".lua")) and p not in found and os.path.isfile(p):
                    found.append(p)
        except OSError:
            pass
        return found

    def external_binds(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for p in self._files():
            try:
                text = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for k, v in parse_hypr_binds(text, p.endswith(".lua")).items():
                out.setdefault(k, v)
        return out

    def note(self) -> str:
        return ("Keys are saved to " + self.path.replace(self.home, "~") + " and Hyprland picks them up on its own."
                if self.path else "No Hyprland config found: bind each chord to the command shown.")

    REC_SUBMAP = "nimbus_record"

    def pause(self, on: bool) -> None:
        """Hyprland takes a chord before any window sees it. A submap nothing is bound in turns every bind off until
        `submap reset`, so the key box can record the chord."""
        import subprocess  # noqa: PLC0415
        try:
            subprocess.run(["hyprctl", "dispatch", "submap", self.REC_SUBMAP if on else "reset"], capture_output=True, timeout=2, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    def apply(self, bindings: dict[str, str]) -> dict:
        if not self.path:
            return {"ok": False, "note": "No Hyprland config found to write the keys into."}
        real = os.path.realpath(self.path)  # dotfile managers symlink it: write the real file
        try:
            text = open(real, encoding="utf-8").read()
            new = rewrite_config(text, real.endswith(".lua"), bindings)
            if new == text:
                return {"ok": True, "note": "Already up to date."}
            bak = real + ".bak-nimbus"
            if not os.path.exists(bak):
                with open(bak, "w", encoding="utf-8") as f:
                    f.write(text)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".nimbus-")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new)
            os.chmod(tmp, os.stat(real).st_mode & 0o7777)
            os.replace(tmp, real)
        except OSError as e:
            return {"ok": False, "note": f"Could not write {self.path}: {e.strerror or e}"}
        return {"ok": True, "note": "Saved to your Hyprland config."}


# --- Windows

class WindowsBackend(Backend):
    """RegisterHotKey through a user32 object (ctypes.windll.user32, or a mock in tests). Runs in the bar's process,
    on the thread whose message queue receives WM_HOTKEY."""
    name = "windows"
    supported = True
    in_daemon = False
    MOD = {"Alt": 0x1, "Ctrl": 0x2, "Shift": 0x4, "Super": 0x8}
    NOREPEAT = 0x4000

    def __init__(self, user32=None) -> None:
        self.user32 = user32
        self.ids: dict[int, str] = {}  # hotkey id -> action

    def _u(self):
        if self.user32 is None:
            import ctypes
            self.user32 = ctypes.windll.user32
        return self.user32

    @staticmethod
    def vk(key: str) -> int:
        if key in _VK:
            return _VK[key]
        if re.fullmatch(r"F\d+", key):
            return 0x70 + int(key[1:]) - 1
        return ord(key)  # letters and digits: the virtual-key code is the capital letter / digit

    def apply(self, bindings: dict[str, str]) -> dict:
        """(Re)register every chord. 'failed' lists the actions whose chord another program already holds."""
        u = self._u()
        for hid in list(self.ids):
            u.UnregisterHotKey(None, hid)
        self.ids = {}
        failed: list[str] = []
        for n, aid in enumerate(ACTION_IDS, start=1):
            r = parse_chord(bindings.get(aid, ""))
            if not r:
                continue
            mods, key = r
            flags = self.NOREPEAT
            for m in mods:
                flags |= self.MOD[m]
            if u.RegisterHotKey(None, n, flags, self.vk(key)):
                self.ids[n] = aid
            else:
                failed.append(aid)
        return {"ok": not failed, "failed": failed,
                "note": "" if not failed else "Another program already uses: " + ", ".join(bindings[a] for a in failed)}

    def release(self) -> None:
        if self.ids:
            for hid in list(self.ids):
                self._u().UnregisterHotKey(None, hid)
            self.ids = {}


def make_backend(plat: str | None = None, home: str | None = None) -> Backend:
    plat = plat or platform()
    if plat == "windows":
        return WindowsBackend()
    if plat == "linux":
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or any(os.path.isfile(p) for p in hypr_config_candidates(home)):
            return HyprlandBackend(home)
        return ManualBackend("Nimbus binds keys on Hyprland and Windows. On this desktop, bind each chord to the command shown.")
    return ManualBackend("Global keys are not available on this system yet. Use the bar's own buttons, or bind the commands shown.")


# ---------------------------------------------------------------- what the page shows

def ipc_command(action: str, shell_dir: str = "<nimbus>/shell") -> str:
    return f"qs -p {shell_dir} ipc call nimbus hotkey {action}"


def state(bindings: dict[str, str], backend: Backend, plat: str | None = None, shell_dir: str = "<nimbus>/shell",
          error: str = "", can_force: bool = False, note: str = "") -> dict:
    plat = plat or platform()
    dflt = defaults(plat)
    conflicts = find_conflicts(bindings, backend.external_binds(), plat)
    acts = []
    for aid, label, hint, _l, _w in ACTIONS:
        c = conflicts.get(aid)
        acts.append({"id": aid, "label": label, "hint": hint, "chord": bindings.get(aid, ""), "default": dflt[aid],
                     "conflict": c["why"] if c else "", "level": c["level"] if c else "",
                     "command": "" if backend.supported else ipc_command(aid, shell_dir)})
    return {"platform": plat, "backend": backend.name, "supported": backend.supported,
            "note": note or backend.note(), "error": error, "canForce": can_force, "actions": acts}


def _holder(trial: dict[str, str], action: str, chord: str) -> str:
    """The other action that already has this chord ('' when none)."""
    return next((a for a in ACTION_IDS if a != action and chord and trial.get(a) == chord), "")


def _ptt_key() -> str:
    """The hold-to-talk key (ptt.py) as a chord, '' when it is off or unreadable."""
    try:
        import ptt
        cfg = ptt.load()
        return normalize(cfg["key"]) or "" if cfg.get("enabled") else ""
    except Exception:  # noqa: BLE001
        return ""


def set_binding(action: str, chord: str | None, backend: Backend, force: bool = False, cdir: str | None = None,
                plat: str | None = None, shell_dir: str = "<nimbus>/shell", swap: bool = False,
                ptt_key: str | None = None) -> dict:
    """Change one action ('' switches it off, None resets it), check it, save it and apply it. Returns the page state;
    on a refusal nothing is saved and state['error'] says why (canForce: it is only another program's key)."""
    plat = plat or platform()
    cur = load(cdir, plat)
    if action not in cur:
        return state(cur, backend, plat, shell_dir, error="Unknown action")
    if chord is None:
        new = defaults(plat)[action]
    else:
        new = normalize(chord)
        if new is None:
            return state(cur, backend, plat, shell_dir, error="That is not a key combination")
    trial = {**cur, action: new}
    labels = {a[0]: a[1] for a in ACTIONS}
    if new:
        why = check_chord(new, plat)
        if why:
            return state(cur, backend, plat, shell_dir, error=why)
        other = _holder(cur, action, new)
        if other and swap:
            # "Swap": the other action takes the key this one had (or is switched off when this one had none)
            trial[other] = cur.get(action, "")
        elif other:
            st = state(cur, backend, plat, shell_dir,
                       error=f"{new} is already used for \u201c{labels[other]}\u201d.")
            st.update(canSwap=True, swapWith=other, swapWithLabel=labels[other], swapChord=cur.get(action, ""))
            return st
        if ptt_key is None:
            ptt_key = _ptt_key()
        if ptt_key and ptt_key == new:
            return state(cur, backend, plat, shell_dir, error=f"{new} is already your Hold to talk key. Change that one first.")
        c = find_conflicts(trial, backend.external_binds(), plat).get(action)
        if c and c["level"] == "block":
            return state(cur, backend, plat, shell_dir, error=c["why"])
        if c and c["level"] == "warn" and not force:
            return state(cur, backend, plat, shell_dir, error=c["why"], can_force=True)
    save(trial, cdir, plat)
    note = ""
    if backend.in_daemon and backend.supported:
        r = backend.apply(trial)
        if not r.get("ok"):
            return state(trial, backend, plat, shell_dir, error=r.get("note", "Could not apply the keys"))
        note = r.get("note", "")
    return state(trial, backend, plat, shell_dir, note=note)


def main(argv: list[str]) -> int:
    """python3 hotkeys.py [show|apply]: print the keys, or write them into the Hyprland config (install.sh does this)."""
    be = make_backend()
    keys = load()
    if argv[:1] == ["apply"]:
        if be.in_daemon and be.supported:
            print(be.apply(keys)["note"])
        else:
            print("Nothing to write on this desktop: " + be.note())
        return 0
    for a in ACTIONS:
        print(f"{keys[a[0]] or 'off':<18} {a[1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
