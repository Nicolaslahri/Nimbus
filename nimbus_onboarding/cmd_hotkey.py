"""Onboarding part 5: hotkey probing, conflict detection and the Hyprland bind diff.

Commands (daemon payload in, events out through daemon.emit):
  hotkey_probe {combo, action?}  -> hotkey_result {combo, ok, conflict_with?, alternative?, unknown?, note?, code?, detail?}
  hypr_bind_preview {combo?, action?}  read only -> hypr_binds {kind, diff, path, lines[], block, changed, os, actions[], ...}
  hypr_bind_apply {confirm: true, combo?, action?}  -> hypr_applied {ok, changed, path, backup?, code?, detail?}, then a fresh
                                    hypr_binds carrying the same answer as `applied` (the router only keeps plan-named events)
                                    refuses unless confirm is exactly true; backs the file up first; appends or replaces
                                    only Nimbus's own marked block; a second apply with the same keys changes nothing.
CHECKS['hotkeys'] feeds the setup checks: status ok|warn|todo|na, detail, fix {label, do} (do = "hotkey", the step id).

How a combo is probed
  Windows  RegisterHotKey on the combo, then UnregisterHotKey on the same combo (same thread). Error 1409 = held by another
           program. A combo Nimbus's own bar already holds always fails to register; that case is reported ok.
  Linux    reserved-combo table, then (where present) `hyprctl binds -j`, `gsettings` key lists (GNOME) and
           ~/.config/kglobalshortcutsrc (KDE). When nothing can be asked: ok true, unknown true, with a note.

The default chords are read from the existing hotkeys module (hotkeys.py: ACTIONS, defaults(), load()) when it is importable;
only if it is missing does this file fall back to the small table below, so there is no second source of truth in a full build.
Error codes: hotkey_conflict, hotkey_register_failed (plus confirm_required for a refused apply). Nothing here logs more
than combos and file paths.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

WIN = sys.platform == "win32"
HOME = os.path.expanduser("~")

MOD_ORDER = ["Ctrl", "Super", "Alt", "Shift"]
_MOD_ALIASES = {"ctrl": "Ctrl", "control": "Ctrl", "primary": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Super",
                "win": "Super", "windows": "Super", "meta": "Super", "mod4": "Super", "cmd": "Super"}
_NAMED = {"space": "Space", "enter": "Enter", "return": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape",
          "backspace": "Backspace", "delete": "Delete", "insert": "Insert", "home": "Home", "end": "End",
          "pageup": "PageUp", "prior": "PageUp", "pagedown": "PageDown", "next": "PageDown", "left": "Left",
          "right": "Right", "up": "Up", "down": "Down", "print": "Print", "minus": "Minus", "equal": "Equal",
          "comma": "Comma", "period": "Period", "slash": "Slash", "semicolon": "Semicolon", "apostrophe": "Apostrophe",
          "backslash": "Backslash", "bracketleft": "BracketLeft", "bracketright": "BracketRight", "grave": "Grave"}
_VK = {"Space": 0x20, "Enter": 0x0D, "Tab": 0x09, "Escape": 0x1B, "Backspace": 0x08, "Delete": 0x2E, "Insert": 0x2D,
       "Home": 0x24, "End": 0x23, "PageUp": 0x21, "PageDown": 0x22, "Left": 0x25, "Up": 0x26, "Right": 0x27,
       "Down": 0x28, "Print": 0x2C, "Minus": 0xBD, "Equal": 0xBB, "Comma": 0xBC, "Period": 0xBE, "Slash": 0xBF,
       "Semicolon": 0xBA, "Apostrophe": 0xDE, "Backslash": 0xDC, "BracketLeft": 0xDB, "BracketRight": 0xDD, "Grave": 0xC0}
_HYPR_KEYS = {"Space": "space", "Enter": "Return", "Escape": "Escape", "Backspace": "BackSpace", "PageUp": "Prior",
              "PageDown": "Next", "Minus": "minus", "Equal": "equal", "Comma": "comma", "Period": "period",
              "Slash": "slash", "Semicolon": "semicolon", "Apostrophe": "apostrophe", "Backslash": "backslash",
              "BracketLeft": "bracketleft", "BracketRight": "bracketright", "Grave": "grave"}
_WIN_MOD = {"Alt": 0x1, "Ctrl": 0x2, "Shift": 0x4, "Super": 0x8}
_MOD_NOREPEAT = 0x4000
_PROBE_ID = 0x4E49
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409

# Fallback only when hotkeys.py cannot be imported (same values as its ACTIONS table).
_FALLBACK_ACTIONS = [("toggle", "Open the bar"), ("talk", "Push to talk")]
_FALLBACK_DEFAULTS = {"windows": {"toggle": "Ctrl+Space", "talk": "Ctrl+Alt+Space"},
                      "linux": {"toggle": "Super+Alt+X", "talk": "Super+Alt+Z"}}
STEP_ACTIONS = ("toggle", "talk")

# Combos the OS or every app owns; value = (who, what it does).
_RESERVED_WINDOWS = {
    "Super+L": "locks the PC", "Super+D": "shows the desktop", "Super+E": "opens File Explorer", "Super+R": "opens Run",
    "Super+Tab": "opens Task View", "Alt+Tab": "switches windows", "Alt+F4": "closes the window",
    "Ctrl+Alt+Delete": "opens the security screen", "Ctrl+Shift+Escape": "opens Task Manager",
    "Alt+Escape": "cycles windows", "Ctrl+Escape": "opens Start", "Super+V": "opens the clipboard history",
    "Super+Space": "switches the keyboard layout", "Super+Shift+S": "starts a screen snip", "Super+I": "opens Settings",
    "Super+A": "opens quick settings", "Super+S": "opens search", "Super+X": "opens the Start context menu"}
_RESERVED_LINUX = {"Ctrl+Alt+Delete": "usually logs you out or shows the power menu", "Alt+F4": "closes the window",
                   "Alt+Tab": "switches windows"}
_RESERVED_COMMON = {"Ctrl+C": "copies", "Ctrl+V": "pastes", "Ctrl+X": "cuts", "Ctrl+Z": "undoes", "Ctrl+A": "selects all",
                    "Ctrl+S": "saves", "Ctrl+W": "closes the tab", "Ctrl+Q": "quits the app", "Ctrl+T": "opens a tab",
                    "Ctrl+N": "opens a new window", "Ctrl+F": "finds", "Ctrl+P": "prints", "Ctrl+Y": "redoes",
                    "Ctrl+Shift+Z": "redoes", "Ctrl+Backspace": "deletes a word"}

_ALTERNATIVES = {
    "windows": ["Ctrl+Alt+Space", "Ctrl+Shift+Space", "Ctrl+Alt+J", "Ctrl+Alt+K", "Ctrl+Shift+Alt+Space", "Ctrl+Alt+G"],
    "linux": ["Super+Alt+Z", "Super+Alt+Space", "Super+Shift+Space", "Ctrl+Alt+Space", "Super+Alt+J", "Super+Alt+K"],
}

BLOCK_START = "# >>> nimbus hotkeys (managed by Nimbus: change them in its Hotkeys page)"
BLOCK_END = "# <<< nimbus hotkeys"
LUA_START = BLOCK_START.replace("#", "--", 1)
LUA_END = BLOCK_END.replace("#", "--", 1)


# ----------------------------------------------------------------- seams (tests replace these)
def _plat() -> str:
    return "windows" if WIN else "linux"


def _home() -> str:
    return os.environ.get("HOME") or os.path.expanduser("~")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _which(name: str) -> str | None:
    return shutil.which(name)


def _run(*cmd: str, timeout: float = 1.5) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def _user32():
    import ctypes
    return ctypes.WinDLL("user32", use_last_error=True)


def _last_error() -> int:
    import ctypes
    return ctypes.get_last_error()


def _hk():
    """The existing hotkeys module (defaults, saved bindings) or None."""
    try:
        import hotkeys  # type: ignore
        return hotkeys
    except Exception:  # noqa: BLE001
        return None


# ----------------------------------------------------------------- chords
def parse_chord(text) -> tuple[list[str], str] | None:
    if not isinstance(text, str) or not text.strip():
        return None
    parts = [p.strip() for p in text.strip().split("+")]
    if any(p == "" for p in parts):
        return None
    mods: list[str] = []
    for p in parts[:-1]:
        m = _MOD_ALIASES.get(p.lower())
        if not m:
            return None
        if m not in mods:
            mods.append(m)
    low = parts[-1].lower()
    if low in _NAMED:
        key = _NAMED[low]
    elif re.fullmatch(r"f([1-9]|1\d|2[0-4])", low):
        key = low.upper()
    elif re.fullmatch(r"[a-z0-9]", low):
        key = low.upper()
    else:
        return None
    return sorted(mods, key=MOD_ORDER.index), key


def normalize(text) -> str | None:
    r = parse_chord(text)
    return "+".join(r[0] + [r[1]]) if r else None


def usable(chord: str) -> str:
    """'' when the combo can be a global shortcut, else a short reason."""
    r = parse_chord(chord)
    if not r:
        return "That is not a key combination."
    mods, key = r
    is_f = re.fullmatch(r"F\d+", key) is not None
    if not mods and not is_f:
        return "Add Ctrl, Alt, Shift or Super."
    if mods == ["Shift"] and not is_f:
        return "Shift alone types capitals. Add Ctrl, Alt or Super."
    return ""


def _reserved(plat: str) -> dict[str, str]:
    hk = _hk()
    if hk is not None and hasattr(hk, "RESERVED_COMMON"):
        common = dict(hk.RESERVED_COMMON)
        win = dict(getattr(hk, "RESERVED_WINDOWS", {}))
        lin = dict(getattr(hk, "RESERVED_LINUX", {}))
    else:
        common, win, lin = _RESERVED_COMMON, _RESERVED_WINDOWS, _RESERVED_LINUX
    return {**common, **(win if plat == "windows" else lin)}


# ----------------------------------------------------------------- actions, defaults, saved bindings
def _actions() -> list[tuple[str, str]]:
    hk = _hk()
    if hk is not None and hasattr(hk, "ACTIONS"):
        return [(a[0], a[1]) for a in hk.ACTIONS]
    return list(_FALLBACK_ACTIONS)


def defaults(plat: str | None = None) -> dict[str, str]:
    plat = plat or _plat()
    hk = _hk()
    if hk is not None and hasattr(hk, "defaults"):
        return dict(hk.defaults(plat))
    return dict(_FALLBACK_DEFAULTS[plat if plat in _FALLBACK_DEFAULTS else "linux"])


def _config_dir() -> str:
    hk = _hk()
    if hk is not None and hasattr(hk, "config_dir"):
        return hk.config_dir()
    if WIN:
        return os.path.join(_env("APPDATA") or os.path.join(_home(), "AppData", "Roaming"), "nimbus")
    return os.path.join(_env("XDG_CONFIG_HOME", os.path.join(_home(), ".config")), "nimbus")


def _store_path() -> str:
    return os.path.join(_config_dir(), "hotkeys.json")


def load_bindings(plat: str | None = None) -> dict[str, str]:
    """Chord per action: the defaults with what the user saved on top. Same file format as hotkeys.py."""
    plat = plat or _plat()
    out = defaults(plat)
    try:
        with open(_store_path(), encoding="utf-8") as f:
            saved = json.load(f).get("bindings", {})
    except (OSError, ValueError, AttributeError):
        saved = {}
    if isinstance(saved, dict):
        for k, v in saved.items():
            if k in out and isinstance(v, str):
                n = normalize(v) if v else ""
                if n is not None:
                    out[k] = n
    return out


def save_binding(action: str, chord: str, plat: str | None = None) -> None:
    """Persist one action. Only values that differ from the defaults are kept; the file is private (0600)."""
    plat = plat or _plat()
    base = defaults(plat)
    cur = load_bindings(plat)
    cur[action] = chord
    changed = {k: v for k, v in cur.items() if k in base and v != base[k]}
    path = _store_path()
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


def _labels() -> dict[str, str]:
    return dict(_actions())


# ----------------------------------------------------------------- conflict detection
def _conflict_reserved(chord: str, plat: str) -> tuple[str, str] | None:
    why = _reserved(plat).get(chord)
    if not why:
        return None
    hk = _hk()
    common = getattr(hk, "RESERVED_COMMON", _RESERVED_COMMON) if hk is not None else _RESERVED_COMMON
    if chord in common:
        return "most apps", f"{chord} {why}"
    return ("Windows" if plat == "windows" else "your desktop"), f"{chord} {why}"


def _mods_from_mask(mask: int) -> list[str]:
    mods = []
    if mask & 4:
        mods.append("Ctrl")
    if mask & 64:
        mods.append("Super")
    if mask & 8:
        mods.append("Alt")
    if mask & 1:
        mods.append("Shift")
    return mods


def hypr_external_binds() -> dict[str, str] | None:
    """chord -> description for every Hyprland bind that is not Nimbus's, or None when hyprctl cannot be asked."""
    if not _which("hyprctl"):
        return None
    rc, out = _run("hyprctl", "binds", "-j")
    if rc != 0 or not out.strip():
        return None
    try:
        rows = json.loads(out)
    except ValueError:
        return None
    found: dict[str, str] = {}
    for b in rows if isinstance(rows, list) else []:
        if not isinstance(b, dict):
            continue
        if str(b.get("arg", "")).startswith("nimbus:"):
            continue
        key = str(b.get("key", "")).strip()
        if not key:
            continue
        c = normalize("+".join(_mods_from_mask(int(b.get("modmask", 0) or 0)) + [key]))
        if c:
            found.setdefault(c, str(b.get("dispatcher", "") or "bind"))
    return found


_GS_SCHEMAS = ("org.gnome.desktop.wm.keybindings", "org.gnome.settings-daemon.plugins.media-keys",
               "org.gnome.shell.keybindings", "org.gnome.mutter.keybindings")
_ACCEL = re.compile(r"((?:<[A-Za-z0-9]+>)*)([^<>\s',\]]+)")


def gnome_external_binds() -> dict[str, str] | None:
    if not _which("gsettings"):
        return None
    found: dict[str, str] = {}
    asked = False
    for schema in _GS_SCHEMAS:
        rc, out = _run("gsettings", "list-recursively", schema)
        if rc != 0:
            continue
        asked = True
        for line in out.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            for mods_s, key in _ACCEL.findall(parts[2]):
                mods = [_MOD_ALIASES.get(m.lower()) for m in re.findall(r"<([A-Za-z0-9]+)>", mods_s)]
                if not mods or None in mods:
                    continue
                c = normalize("+".join(mods + [key]))
                if c:
                    found.setdefault(c, parts[1])
    return found if asked else None


def kde_external_binds() -> dict[str, str] | None:
    path = os.path.join(_env("XDG_CONFIG_HOME", os.path.join(_home(), ".config")), "kglobalshortcutsrc")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    found: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line or line.startswith(("[", "#")):
            continue
        name, _, rest = line.partition("=")
        first = rest.split(",", 1)[0]
        for seq in first.split("\t"):
            seq = seq.strip()
            if not seq or seq.lower() == "none":
                continue
            c = normalize(seq)
            if c:
                found.setdefault(c, name)
    return found


def _linux_sources() -> tuple[list[tuple[str, dict[str, str]]], bool]:
    """[(who, {chord: what})] for each source that answered, and whether anything answered at all."""
    got: list[tuple[str, dict[str, str]]] = []
    for who, fn in (("Hyprland", hypr_external_binds), ("GNOME", gnome_external_binds), ("KDE", kde_external_binds)):
        try:
            r = fn()
        except Exception:  # noqa: BLE001
            r = None
        if r is not None:
            got.append((who, r))
    return got, bool(got)


def _register_probe(chord: str) -> tuple[bool, int]:
    """RegisterHotKey then UnregisterHotKey on the same combo. (ok, error code)."""
    r = parse_chord(chord)
    if not r:
        return False, 0
    mods, key = r
    flags = _MOD_NOREPEAT
    for m in mods:
        flags |= _WIN_MOD[m]
    vk = _VK.get(key)
    if vk is None:
        vk = 0x70 + int(key[1:]) - 1 if re.fullmatch(r"F\d+", key) else ord(key)
    u = _user32()
    if u.RegisterHotKey(None, _PROBE_ID, flags, vk):
        u.UnregisterHotKey(None, _PROBE_ID)
        return True, 0
    return False, int(_last_error())


def check(chord: str, action: str = "talk", plat: str | None = None, sources=None) -> dict:
    """Is this combo free? {ok, conflict_with?, detail?, code?, unknown?, note?}. Pure of events and of saved state changes."""
    plat = plat or _plat()
    bad = usable(chord)
    if bad:
        return {"ok": False, "detail": bad, "invalid": True}
    labels = _labels()
    mine = load_bindings(plat)
    for aid, c in mine.items():
        if aid != action and c == chord:
            return {"ok": False, "conflict_with": f"Nimbus ({labels.get(aid, aid)})", "code": "hotkey_conflict",
                    "detail": f"{chord} is already used for {labels.get(aid, aid)}."}
    res = _conflict_reserved(chord, plat)
    if res:
        return {"ok": False, "conflict_with": res[0], "code": "hotkey_conflict", "detail": res[1] + "."}
    if plat == "windows":
        try:
            ok, err = _register_probe(chord)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "code": "hotkey_register_failed", "detail": "Nimbus could not check this shortcut with Windows."}
        if ok:
            return {"ok": True}
        if err == _ERROR_HOTKEY_ALREADY_REGISTERED:
            if chord == mine.get(action):  # Nimbus's own bar holds its current key: that is not a clash
                return {"ok": True, "note": "This is your current shortcut."}
            return {"ok": False, "conflict_with": "another program", "code": "hotkey_conflict",
                    "detail": f"{chord} is already taken by another program."}
        return {"ok": False, "code": "hotkey_register_failed", "detail": "Windows refused this shortcut."}
    got, answered = sources if sources is not None else _linux_sources()
    for who, binds in got:
        if chord in binds:
            return {"ok": False, "conflict_with": who, "code": "hotkey_conflict",
                    "detail": f"{chord} is already bound in {who} ({binds[chord]})."}
    if not answered:
        return {"ok": True, "unknown": True,
                "note": "Nimbus cannot check this desktop's shortcuts, so it could not tell if the keys are free."}
    return {"ok": True}


def alternative(chord: str, action: str = "talk", plat: str | None = None, sources=None) -> str:
    """A free combo to offer instead, or ''."""
    plat = plat or _plat()
    taken = {c for a, c in load_bindings(plat).items() if a != action}
    for cand in _ALTERNATIVES.get(plat, []):
        if cand != chord and cand not in taken and check(cand, action, plat, sources).get("ok"):
            return cand
    return ""


def probe(combo, action: str = "talk", plat: str | None = None) -> dict:
    plat = plat or _plat()
    norm = normalize(combo)
    if norm is None:
        return {"combo": str(combo or ""), "ok": False, "invalid": True, "detail": "That is not a key combination."}
    sources = _linux_sources() if plat != "windows" else None
    r = check(norm, action, plat, sources)
    out = {"combo": norm, **r}
    if not r.get("ok"):
        alt = alternative(norm, action, plat, sources)
        if alt:
            out["alternative"] = alt
    return out


# ----------------------------------------------------------------- Hyprland config block
def hypr_config_candidates(home: str | None = None) -> list[str]:
    home = home or _home()
    return [os.path.join(home, ".config", "caelestia", "hypr-user.lua"),
            os.path.join(home, ".config", "hypr", "hyprland.lua"),
            os.path.join(home, ".config", "hypr", "hyprland.conf")]


def hypr_config_path() -> str:
    return next((p for p in hypr_config_candidates() if os.path.isfile(p)), "")


def is_hyprland() -> bool:
    return _plat() == "linux" and bool(_env("HYPRLAND_INSTANCE_SIGNATURE") or hypr_config_path())


def _hypr_key(key: str) -> str:
    return _HYPR_KEYS.get(key, key if len(key) > 1 else key.lower())


def render_block(bindings: dict[str, str], lua: bool) -> str:
    """Nimbus's marked block. Same text as hotkeys.py writes, so the two never fight."""
    ids = [a for a, _l in _actions()]
    lines = [LUA_START if lua else BLOCK_START]
    for aid in ids:
        r = parse_chord(bindings.get(aid, ""))
        if not r:
            continue
        mods, key = r
        hk = _hypr_key(key)
        if lua:
            combo = " + ".join([m.upper() for m in mods] + [hk.upper() if len(hk) == 1 else hk])
            lines.append(f'hl.bind("{combo}", hl.dsp.global("nimbus:{aid}"))')
        else:
            lines.append(f"bind = {' '.join(m.upper() for m in mods)}, {hk}, global, nimbus:{aid}")
    if lua:
        lines.append('hl.bind("Escape", hl.dsp.global("nimbus:esc"), { non_consuming = true, ignore_mods = true })')
    else:
        lines.append("bindn = , Escape, global, nimbus:esc")
    lines.append(LUA_END if lua else BLOCK_END)
    return "\n".join(lines) + "\n"


def splice_block(text: str, lua: bool, block: str) -> str:
    """text with Nimbus's block replaced in place, or appended when there is none. Nothing else is touched."""
    lines = text.splitlines(keepends=True)
    s = e = None
    for i, line in enumerate(lines):
        st = line.strip()
        if s is None and st.startswith(("--", "#")) and ">>> nimbus hotkeys" in st:
            s = i
        elif s is not None and "<<< nimbus hotkeys" in st:
            e = i
            break
    if s is not None and e is not None:
        return "".join(lines[:s]) + block + "".join(lines[e + 1:])
    base = text
    if base and not base.endswith("\n"):
        base += "\n"
    if base.strip():
        base += "\n"
    return base + block


def _bindings_for(combo, action: str) -> dict[str, str] | None:
    b = load_bindings()
    if combo not in (None, ""):
        n = normalize(combo)
        if n is None or action not in b:
            return None
        b[action] = n
    return b


def build_preview(combo=None, action: str = "talk") -> dict:
    """Everything the step shows, no side effects. kind: hyprland | manual | windows."""
    plat = _plat()
    b = _bindings_for(combo, action)
    labels = _labels()
    cur = load_bindings(plat)  # `actions` always lists the saved keys; a proposed combo only shapes the lines and the diff
    base = {"os": plat, "action": action,
            "actions": [{"id": a, "label": labels.get(a, a), "chord": cur.get(a, ""), "default": defaults(plat).get(a, "")}
                        for a in STEP_ACTIONS if a in labels or a in defaults(plat)]}
    if b is None:
        return {**base, "kind": "manual", "diff": "", "path": "", "lines": [], "block": "", "changed": False,
                "code": "hotkey_register_failed", "detail": "That is not a key combination."}
    if plat == "windows":
        return {**base, "kind": "windows", "diff": "", "path": "", "lines": [], "block": "", "changed": False}
    path = hypr_config_path()
    if is_hyprland() and path:
        real = os.path.realpath(path)
        lua = real.endswith(".lua")
        block = render_block(b, lua)
        try:
            with open(real, encoding="utf-8") as f:
                old = f.read()
        except OSError as e:
            return {**base, "kind": "manual", "diff": "", "path": path, "lines": block.strip().splitlines(), "block": block,
                    "changed": False, "code": "hotkey_register_failed", "detail": f"Could not read {path}: {e.strerror or e}"}
        new = splice_block(old, lua, block)
        diff = "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                            fromfile=path, tofile=path + " (after)", n=1))
        lines = [ln for ln in block.splitlines() if ln and not ln.lstrip().startswith(("#", "--"))]
        return {**base, "kind": "hyprland", "diff": diff, "path": path, "short_path": _tilde(path), "lines": lines,
                "block": block, "changed": new != old, "lua": lua}
    # any other desktop: the lines to bind by hand, nothing to write
    return {**base, "kind": "manual", "diff": "", "path": "", "lines": _manual_lines(b), "block": "", "changed": False}


def _tilde(path: str) -> str:
    h = _home()
    return "~" + path[len(h):] if h and path.startswith(h + os.sep) else path


def _manual_lines(b: dict[str, str]) -> list[str]:
    shell = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "shell")
    out = []
    for a in STEP_ACTIONS:
        if b.get(a):
            out.append(f"{b[a]}  ->  qs -p {shell} ipc call nimbus hotkey {a}")
    return out


def apply_hypr(combo=None, action: str = "talk") -> dict:
    """Write Nimbus's block into the Hyprland config after the caller has the user's yes. Idempotent, backed up."""
    prev = build_preview(combo, action)
    if prev["kind"] != "hyprland":
        return {"ok": False, "code": "hotkey_register_failed", "path": prev.get("path", ""),
                "detail": prev.get("detail") or "No Hyprland config found to write the keys into."}
    real = os.path.realpath(prev["path"])
    b = _bindings_for(combo, action) or {}
    try:
        with open(real, encoding="utf-8") as f:
            old = f.read()
        new = splice_block(old, real.endswith(".lua"), render_block(b, real.endswith(".lua")))
        if new == old:
            _persist(combo, action)
            return {"ok": True, "changed": False, "path": prev["path"]}
        backup = f"{real}.nimbus-backup-{time.strftime('%Y%m%d-%H%M%S')}"
        n = 0
        while os.path.exists(backup):
            n += 1
            backup = f"{real}.nimbus-backup-{time.strftime('%Y%m%d-%H%M%S')}-{n}"
        shutil.copy2(real, backup)  # the backup exists before anything is replaced
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(real), prefix=".nimbus-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new)
            os.chmod(tmp, os.stat(real).st_mode & 0o7777)
            os.replace(tmp, real)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError as e:
        return {"ok": False, "code": "hotkey_register_failed", "path": prev["path"],
                "detail": f"Could not write {prev['path']}: {e.strerror or e}"}
    _persist(combo, action)
    return {"ok": True, "changed": True, "path": prev["path"], "backup": backup}


def _persist(combo, action: str) -> None:
    n = normalize(combo) if combo not in (None, "") else None
    if n:
        save_binding(action, n)


# ----------------------------------------------------------------- commands
def cmd_hotkey_probe(daemon, payload) -> None:
    p = payload or {}
    action = str(p.get("action") or "talk")
    res = probe(p.get("combo"), action)
    daemon.emit("hotkey_result", res)


def cmd_hypr_bind_preview(daemon, payload) -> None:
    p = payload or {}
    daemon.emit("hypr_binds", build_preview(p.get("combo"), str(p.get("action") or "talk")))


def cmd_hypr_bind_apply(daemon, payload) -> None:
    p = payload or {}
    if p.get("confirm") is not True:
        daemon.emit("hypr_applied", {"ok": False, "changed": False, "code": "confirm_required",
                                     "detail": "Nothing was written. Nimbus changes your Hyprland config only after you confirm."})
        return
    res = apply_hypr(p.get("combo"), str(p.get("action") or "talk"))
    daemon.emit("hypr_applied", res)
    # the wizard's router only keeps the events named in the plan, so the answer also rides on a fresh hypr_binds
    daemon.emit("hypr_binds", {**build_preview(p.get("combo"), str(p.get("action") or "talk")), "applied": res})


COMMANDS = {"hotkey_probe": cmd_hotkey_probe, "hypr_bind_preview": cmd_hypr_bind_preview,
            "hypr_bind_apply": cmd_hypr_bind_apply}


# ----------------------------------------------------------------- setup check
def check_hotkeys() -> dict:
    fix = {"label": "Choose a shortcut", "do": "hotkey"}
    try:
        plat = _plat()
        b = load_bindings(plat)
        names = [b[a] for a in STEP_ACTIONS if b.get(a)]
        for a in STEP_ACTIONS:
            c = b.get(a, "")
            r = _conflict_reserved(c, plat) if c else None
            if r:
                return {"status": "warn", "detail": f"{r[1]}.", "fix": fix}
        if plat == "windows":
            return {"status": "ok", "detail": " and ".join(names), "fix": None}
        if is_hyprland() and hypr_config_path():
            prev = build_preview()
            if prev.get("changed"):
                return {"status": "todo", "detail": "Nimbus's keys are not in your Hyprland config yet.", "fix": fix}
            return {"status": "ok", "detail": " and ".join(names), "fix": None}
        return {"status": "todo", "detail": "Bind " + " and ".join(names) + " in your desktop's settings.", "fix": fix}
    except Exception as e:  # noqa: BLE001
        return {"status": "warn", "detail": f"Could not check the shortcuts ({type(e).__name__}).", "fix": fix}


CHECKS = {"hotkeys": check_hotkeys}


def fix_hotkeys(daemon) -> None:
    """setup_fix for the hotkeys check: the one safe thing, show what would change. Writing needs the person's yes."""
    cmd_hypr_bind_preview(daemon, {})


FIXES = {"hotkeys": fix_hotkeys}
