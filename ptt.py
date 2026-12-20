"""Push-to-talk hotkey: the key combo, hold/toggle mode, and one small adapter per platform.

The pieces here are pure and testable; the operating system is only touched through the adapters at the bottom:
  - Linux/Hyprland: key presses arrive as `qs ipc call nimbus pttDown|pttUp` from Hyprland binds. `hypr_binds()`
    makes the config lines, `hypr_apply()` loads them live with `hyprctl keyword`.
  - Windows: a low-level keyboard hook (`WinHook`, driven by the pure `ComboTracker`) reports down and up of the
    combo, so hold-to-talk sees the release.
  - macOS and anything else: `platform_kind()` says "none", the settings show a note and nothing is bound.

The setting lives in ptt.json in Nimbus's config folder: {"enabled": true, "key": "Super+Space", "mode": "hold"}.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

DEFAULT = {"enabled": True, "key": "Super+Space", "mode": "hold"}
# Windows keeps Super+Space for switching the keyboard layout (so the hook never saw it reliably) and its own
# Ctrl+Alt+Space is the "tap to talk" hotkey: hold to talk gets its own free chord.
WINDOWS_KEY = "Ctrl+Alt+H"
WINDOWS_RESERVED = ("Super+Space",)


def default(plat: str | None = None) -> dict:
    """The default setting for a platform ('windows' or anything else)."""
    plat = plat or sys.platform
    return dict(DEFAULT, key=WINDOWS_KEY) if plat in ("win32", "windows") else dict(DEFAULT)
MODES = ("hold", "toggle")
MOD_ORDER = ("ctrl", "alt", "shift", "super")
_MOD_ALIAS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "alt", "shift": "shift",
              "super": "super", "win": "super", "windows": "super", "meta": "super", "cmd": "super",
              "command": "super", "mod4": "super"}
_MOD_LABEL = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Super"}
# Hyprland names for the modifier masks and for the modifier keys themselves (used for the release binds).
_HYPR_MOD = {"ctrl": "CTRL", "alt": "ALT", "shift": "SHIFT", "super": "SUPER"}
_HYPR_MODKEY = {"ctrl": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L"}
# name -> (Hyprland key name, Windows virtual-key code)
_NAMED = {"space": ("space", 0x20), "enter": ("Return", 0x0D), "tab": ("Tab", 0x09), "grave": ("grave", 0xC0),
          "minus": ("minus", 0xBD), "equal": ("equal", 0xBB), "comma": ("comma", 0xBC), "period": ("period", 0xBE),
          "slash": ("slash", 0xBF), "semicolon": ("semicolon", 0xBA), "apostrophe": ("apostrophe", 0xDE),
          "bracketleft": ("bracketleft", 0xDB), "bracketright": ("bracketright", 0xDD),
          "backslash": ("backslash", 0xDC), "capslock": ("Caps_Lock", 0x14)}
_KEY_ALIAS = {"return": "enter", "`": "grave", "-": "minus", "=": "equal", ",": "comma", ".": "period",
              "/": "slash", ";": "semicolon", "'": "apostrophe", "[": "bracketleft", "]": "bracketright",
              "\\": "backslash", "spacebar": "space", "caps": "capslock", "caps_lock": "capslock"}
_KEY_LABEL = {"space": "Space", "enter": "Enter", "tab": "Tab", "capslock": "CapsLock"}


def _key_ok(k: str) -> bool:
    if k in _NAMED:
        return True
    if len(k) == 1 and k.isascii() and k.isalnum():
        return True
    return k.startswith("f") and k[1:].isdigit() and 1 <= int(k[1:]) <= 24


def parse(combo: str):
    """'Super + space' -> (frozenset({'super'}), 'space'). Raises ValueError with a message fit to show the user."""
    parts = [p.strip().lower() for p in str(combo or "").replace(" ", "+").split("+") if p.strip()]
    if not parts and "+" in str(combo or ""):  # a bare "+" key
        parts = ["+"]
    mods, key = set(), None
    for p in parts:
        if p in _MOD_ALIAS:
            mods.add(_MOD_ALIAS[p])
            continue
        p = _KEY_ALIAS.get(p, p)
        if key is not None:
            raise ValueError("Use one key plus modifiers, like Super+Space")
        key = p
    if key is None:
        raise ValueError("Add a key after the modifiers, like Super+Space")
    if not _key_ok(key):
        raise ValueError(f"'{key}' is not a key Nimbus can bind")
    if not mods and not (key.startswith("f") and len(key) > 1):
        raise ValueError("Add a modifier (Ctrl, Alt, Shift or Super) so typing is not hijacked")
    return frozenset(mods), key


def normalize(combo: str) -> str:
    mods, key = parse(combo)
    return "+".join([_MOD_LABEL[m] for m in MOD_ORDER if m in mods] +
                    [_KEY_LABEL.get(key, key.upper() if len(key) == 1 or key.startswith("f") else key)])


# ---------------------------------------------------------------- settings file

def config_dir() -> str:
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config"), "nimbus")


def config_path() -> str:
    return os.path.join(config_dir(), "ptt.json")


def clean(raw) -> dict:
    """Any saved or submitted value -> a valid setting (bad parts fall back to the defaults)."""
    out = default()
    if isinstance(raw, dict):
        if isinstance(raw.get("enabled"), bool):
            out["enabled"] = raw["enabled"]
        if raw.get("mode") in MODES:
            out["mode"] = raw["mode"]
        if "key" in raw:
            try:
                key = normalize(raw["key"])
                if not (sys.platform == "win32" and key in WINDOWS_RESERVED):  # an old Windows setting: the OS owns it
                    out["key"] = key
            except ValueError:
                pass
    return out


def conflict(key: str, bindings: dict, labels: dict | None = None) -> str:
    """'' when no Nimbus hotkey in `bindings` ({action: chord}) uses this chord, else a sentence saying which does."""
    try:
        want = normalize(key)
    except ValueError:
        return ""
    for aid, chord in (bindings or {}).items():
        try:
            same = bool(chord) and normalize(chord) == want
        except ValueError:
            same = False
        if same:
            return f"{want} is already used for \u201c{(labels or {}).get(aid, aid)}\u201d. Pick another key, or change that one first."
    return ""


def load(path: str | None = None) -> dict:
    try:
        with open(path or config_path(), encoding="utf-8") as f:
            return clean(json.load(f))
    except (OSError, ValueError):
        return default()


def save(cfg: dict, path: str | None = None) -> dict:
    """Validate (raises ValueError for a bad key), write ptt.json with owner-only permissions, return what was saved."""
    path = path or config_path()
    new = clean(cfg)
    if isinstance(cfg, dict) and "key" in cfg:
        new["key"] = normalize(cfg["key"])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(new, f)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return new


# ---------------------------------------------------------------- platform

def platform_kind(plat: str | None = None, env: dict | None = None) -> str:
    """'hyprland' | 'windows' | 'none' (macOS, other Linux desktops: not wired up)."""
    plat = plat or sys.platform
    env = os.environ if env is None else env
    if plat == "win32":
        return "windows"
    if plat.startswith("linux") and env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        return "hyprland"
    return "none"


def apply_settings(new: dict, old: dict | None = None, kind: str | None = None, **adapters) -> None:
    """Make the system match `new` (Hyprland only; Windows rebinds inside the bar, nothing to do elsewhere)."""
    kind = kind or platform_kind()
    if kind != "hyprland":
        return
    if not new["enabled"]:
        hypr_remove(new["key"], **adapters)
        if old and old["key"] != new["key"]:
            hypr_remove(old["key"], **adapters)
        return
    hypr_apply(new["key"], new["mode"], old=(old or {}).get("key", new["key"]), **adapters)


def state(cfg: dict | None = None, kind: str | None = None) -> dict:
    """What the settings page shows: the saved setting, whether this system can do it, and the Hyprland lines."""
    cfg = cfg or load()
    kind = kind or platform_kind()
    out = dict(cfg, platform=kind, supported=kind != "none")
    if kind == "hyprland":
        out["hypr"] = hypr_binds(cfg["key"], cfg["mode"])
    if kind == "none":
        out["note"] = "Push-to-talk keys work on Hyprland and Windows; use the bar's mic button here."
    return out


# ---------------------------------------------------------------- Hyprland adapter

IPC = "qs ipc call nimbus"


def hypr_binds(combo: str, mode: str = "hold") -> list[str]:
    """Config lines for hyprland.conf. Hold: press = pttDown, release = pttUp (also on releasing a modifier first).
    Toggle: press only (pttDown flips listening)."""
    mods, key = parse(combo)
    m = " ".join(_HYPR_MOD[x] for x in MOD_ORDER if x in mods)
    hkey = _NAMED[key][0] if key in _NAMED else key
    lines = [f"bind = {m}, {hkey}, exec, {IPC} pttDown"]
    if mode == "hold":
        lines.append(f"bindr = {m}, {hkey}, exec, {IPC} pttUp")
        for x in MOD_ORDER:
            if x in mods:
                lines.append(f"bindr = {m}, {_HYPR_MODKEY[x]}, exec, {IPC} pttUp")
    return lines


def hypr_commands(combo: str, mode: str = "hold", unbind: str | None = None) -> list[list[str]]:
    """The hyprctl calls that apply the same binds live (runtime only, gone when Hyprland restarts)."""
    cmds: list[list[str]] = []
    if unbind:
        for ub in hypr_unbinds(unbind):
            cmds.append(["hyprctl", "keyword", "unbind", ub])
    for line in hypr_binds(combo, mode):
        kind, rest = line.split(" = ", 1)
        cmds.append(["hyprctl", "keyword", kind, rest])
    return cmds


def hypr_unbinds(combo: str) -> list[str]:
    mods, key = parse(combo)
    m = " ".join(_HYPR_MOD[x] for x in MOD_ORDER if x in mods)
    hk = _NAMED[key][0] if key in _NAMED else key
    out = [f"{m},{hk}"]
    out += [f"{m},{_HYPR_MODKEY[x]}" for x in MOD_ORDER if x in mods]
    return out


def hypr_remove(combo: str, run=subprocess.run, which=shutil.which) -> bool:
    if not which("hyprctl"):
        return False
    for ub in hypr_unbinds(combo):
        try:
            run(["hyprctl", "keyword", "unbind", ub], capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
    return True


def hypr_apply(combo: str, mode: str, old: str | None = None, run=subprocess.run, which=shutil.which) -> bool:
    """Load the binds into the running Hyprland. False when hyprctl is missing or refuses."""
    if not which("hyprctl"):
        return False
    ok = True
    for argv in hypr_commands(combo, mode, unbind=old):
        try:
            r = run(argv, capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return False
        if argv[2] != "unbind" and getattr(r, "returncode", 0) != 0:
            ok = False
    return ok


# ---------------------------------------------------------------- Windows adapter

_WIN_MODVK = {0x10: "shift", 0xA0: "shift", 0xA1: "shift", 0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
              0x12: "alt", 0xA4: "alt", 0xA5: "alt", 0x5B: "super", 0x5C: "super"}


def win_vk(key: str) -> int:
    if key in _NAMED:
        return _NAMED[key][1]
    if len(key) == 1:
        return ord(key.upper())
    return 0x70 + int(key[1:]) - 1  # F1 = 0x70


class ComboTracker:
    """Turns raw key events (virtual-key code, is_down) into 'down' / 'up' of the push-to-talk combo.

    feed() returns (event, swallow): event is 'down' (combo just pressed), 'up' (combo just released) or None;
    swallow says the key event belongs to the combo and should not reach other programs (only the main key is
    swallowed, never the modifiers, so Ctrl and Shift keep working everywhere else)."""

    def __init__(self, combo: str):
        self.mods, self.key = parse(combo)
        self.vk = win_vk(self.key)
        self.held: set[str] = set()
        self.active = False

    def feed(self, vk: int, down: bool):
        mod = _WIN_MODVK.get(vk)
        if mod:
            if down:
                self.held.add(mod)
            else:
                self.held.discard(mod)
                if self.active and mod in self.mods:  # a modifier let go first still ends the hold
                    self.active = False
                    return "up", False
            return None, False
        if vk != self.vk:
            return None, False
        if down:
            if self.active:
                return None, True  # key repeat while held
            if self.mods <= self.held:
                self.active = True
                return "down", True
            return None, False
        if self.active:
            self.active = False
            return "up", True
        return None, False


class WinHook:
    """WH_KEYBOARD_LL on the thread that creates it (the Qt GUI thread has the message loop it needs).
    on_event('down'|'up') runs inside the hook, so it must only emit a signal. Windows only."""
    WH_KEYBOARD_LL, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 13, 0x100, 0x101, 0x104, 0x105

    def __init__(self, combo: str, on_event, api=None):
        self.tracker = ComboTracker(combo)
        self.on_event = on_event
        self.api = api  # tests pass a fake with SetWindowsHookExW / UnhookWindowsHookEx / CallNextHookEx / cancel_start
        self.handle = None
        self._cb = None

    def start(self) -> bool:
        import ctypes
        from ctypes import wintypes
        api = self.api
        if api is None:
            u = ctypes.windll.user32
            u.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
            u.CallNextHookEx.restype = ctypes.c_ssize_t
            u.SetWindowsHookExW.restype = wintypes.HHOOK  # a 64-bit handle must not be cut to 32 bits
            api = self.api = u
        proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

        class KBD(ctypes.Structure):
            _fields_ = [("vk", wintypes.DWORD), ("scan", wintypes.DWORD), ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]

        def cb(n, wparam, lparam):
            if n >= 0:
                k = KBD.from_address(lparam)
                if not (k.flags & 0x10):  # LLKHF_INJECTED: our own cancel-Start tap below, and other programs' keys
                    down = wparam in (self.WM_KEYDOWN, self.WM_SYSKEYDOWN)
                    ev, swallow = self.tracker.feed(k.vk, down)
                    if ev:
                        self.on_event(ev)
                        if ev == "down" and "super" in self.tracker.mods:
                            api.keybd_event(0xFF, 0, 0, 0)  # an unrelated key tap stops the Start menu opening
                            api.keybd_event(0xFF, 0, 2, 0)
                    if swallow:
                        return 1
            return api.CallNextHookEx(self.handle, n, wparam, lparam)
        self._cb = proc(cb)  # kept alive for as long as the hook
        self.handle = api.SetWindowsHookExW(self.WH_KEYBOARD_LL, self._cb, None, 0)
        return bool(self.handle)

    def stop(self) -> None:
        if self.handle and self.api:
            self.api.UnhookWindowsHookEx(self.handle)
        self.handle = None


# ---------------------------------------------------------------- listen.py: skip the wake word while held

class Gate:
    """The always-on listener asks this whether it may run. Held (or a moment after release, so the tail of the
    spoken request is not heard twice as a wake-word phrase) means no."""

    def __init__(self, hold_after_s: float = 0.6, clock=None, max_hold_s: float = 90.0):
        import time
        self.held = False
        self.since = 0.0
        self.max_hold_s = max_hold_s  # a lost "ptt up" must not mute the wake word for good
        self.until = 0.0
        self.hold_after_s = hold_after_s
        self.clock = clock or time.monotonic

    def press(self) -> None:
        self.held = True
        self.since = self.clock()

    def release(self) -> None:
        self.held = False
        self.until = self.clock() + self.hold_after_s

    def blocked(self) -> bool:
        now = self.clock()
        if self.held and now - self.since > self.max_hold_s:
            self.held = False
        return self.held or now < self.until
