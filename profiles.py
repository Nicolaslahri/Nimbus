"""Profiles (modes): Work, Gaming, Streaming, Focus, and your own.

A profile bundles what changes when your situation changes: the model, how Nimbus listens (always-on or push to
talk only), do-not-disturb, which widgets show, which Nimbus hotkeys are live, which actions Nimbus may take, and
whether it should stay light on resources. You switch by voice ("gaming mode", "switch to focus mode", "work mode"),
from the bar, or automatically: when a game is running Nimbus moves to Gaming by itself, and moves back when it ends.

This module is pure Python with no Qt and no daemon imports, so it runs the same on Linux, Windows and macOS and
is easy to test. The OS-specific part is one small adapter, `snapshot()`, that lists running programs; everything it
does to the desktop (do-not-disturb, the model, the bar) goes through callbacks the daemon passes in.

Config (`config.json`, all optional):

    "profiles": {
      "auto": true,                      # switch by running app; "pinned" choices stop it until "automatic modes"
      "interval": 5,                     # seconds between checks of the running programs
      "default": "work",
      "overrides": {"gaming": {"model": "claude-haiku-5-5"}},
      "custom": {"editing": {"name": "Editing", "icon": "movie", "dnd": true, "voice": "always"}},
      "rules": [{"profile": "gaming", "apps": ["mygame"], "cmdline": ["steamapps/common"]}],
      "builtin_rules": true              # false: only your own rules decide
    }

A profile (every key optional):

    {"name": "Gaming", "icon": "sports_esports",
     "model": "claude-haiku-5-5",            # model to use while active (the earlier one comes back after)
     "voice": "ptt",                         # "ptt" push to talk only | "always" always listening | omitted: your setting
     "dnd": true,                            # true on, false off, omitted: leave alone
     "widgets": {"hide": ["media"],          # proactive widgets (quiet cards) of these types stay hidden
                 "block": ["weather"]},      # cards of these types are never shown, even when asked for
     "hotkeys": {"toggle_bar": false},       # toggle_bar | push_to_talk | stop: false frees the key for other programs
     "actions": {"deny": ["@heavy"], "allow": ["quick:*"]},   # what Nimbus may do; groups start with @
     "resources": "low"}                     # slower background polling, no extra background work
"""
from __future__ import annotations

import copy
import fnmatch
import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Callable

WIN = sys.platform.startswith("win")
MAC = sys.platform == "darwin"

class Blocked(PermissionError):
    """The current profile does not allow this action (the message says so, in a sentence for the user)."""


# ---------------------------------------------------------------- what a profile can say

# Action groups. Names are the `do` of a Nimbus action; instant commands are "quick:<do>".
GROUPS = {
    "private": ["quick:mail", "quick:compose", "quick:agenda", "quick:next_event", "quick:add_event", "quick:clipboard",
                "quick:read_notes", "quick:note", "quick:memory", "quick:remember", "quick:forget", "remember",
                "note", "whatsapp", "discord", "open_chat"],
    "messaging": ["quick:compose", "quick:mail", "whatsapp", "discord", "open_chat", "type_in"],
    "power": ["quick:power", "quick:lock"],
    "heavy": ["edit_video", "premiere", "premiere_cmd", "premiere_skill", "premiere_find", "premiere_quick"],
    "screen": ["click", "double", "scroll", "drag", "move", "hover", "key", "type", "wheel", "stroke", "web_click",
               "web_click_selector", "web_type", "web_scroll", "web_go", "web_tab", "web_back", "web_media", "run"],
}
# These keep working whatever a profile says: switching profile itself, waiting, finishing.
ALWAYS = {"profile", "quick:profile", "wait", "done", "answer", "say", "card", "label", "clear_drawing", "debug_report"}
HOTKEYS = ("toggle_bar", "push_to_talk", "stop")
VOICE_MODES = ("always", "ptt")
# Cards that are answers or timers must never vanish: they are not "widgets".
NEVER_HIDDEN = {"timer", "reminder", "cancelled", "job", "setup"}
# Card types that show what is on the user's PC or in their life: the usual things to keep off a stream.
PRIVATE_CARDS = ("notes", "weather", "mail", "agenda")

BUILTIN: dict[str, dict] = {
    "work": {"name": "Work", "icon": "work", "blurb": "Everything on, your own settings"},
    "gaming": {"name": "Gaming", "icon": "sports_esports", "blurb": "Quiet and light",
               "voice": "ptt", "dnd": True, "resources": "low",
               "widgets": {"hide": ["media", "system"]},
               "hotkeys": {"toggle_bar": False},
               "actions": {"deny": ["@heavy", "@screen"]}},
    "streaming": {"name": "Streaming", "icon": "videocam", "blurb": "Nothing private on air",
                  "voice": "ptt", "dnd": True,
                  "widgets": {"hide": ["media"], "block": list(PRIVATE_CARDS)},
                  "actions": {"deny": ["@private", "@power"]}},
    "focus": {"name": "Focus", "icon": "center_focus_strong", "blurb": "No interruptions",
              "dnd": True,
              "widgets": {"hide": ["media", "weather"]},
              "actions": {"deny": ["@messaging"]}},
}

# Auto-switch rules, first match wins. `apps` are program names (no .exe, case-insensitive, * and ? allowed);
# `cmdline` are lowercase fragments of a program's command line (Linux and macOS only: Windows does not list them).
DEFAULT_RULES = [
    {"profile": "streaming", "apps": ["obs", "obs64", "obs-studio", "streamlabs", "streamlabs desktop", "slobs",
                                      "xsplit.core", "twitchstudio", "vmix64", "prismlive*"]},
    {"profile": "gaming",
     "apps": ["gamescope", "gamescope-wl", "easyanticheat*", "beservice", "eosoverlayrenderer*", "mangohud",
              "eldenring", "cs2", "csgo", "dota2", "valorant-win64-shipping", "fortniteclient-win64-shipping",
              "gta5", "rdr2", "cyberpunk2077", "witcher3", "bg3", "bg3_dx11", "hogwartslegacy", "rocketleague",
              "overwatch", "r5apex", "apexlegends", "destiny2", "helldivers2", "palworld-win64-shipping",
              "minecraft*", "factorio", "terraria", "stardewvalley", "hades*", "hollow_knight", "lethalcompany",
              "baldursgate3", "eurotrucks2", "ets2", "tslgame", "pubg*", "rustclient", "left4dead2", "tf_win64"],
     "cmdline": ["steamlaunch", "steamapps/common/", "steamapps\\common\\", "umu-run", "heroic/tools"]},
]
DEFAULT_RULE_SKIP = ("steamlinuxruntime", "steamworks shared", "steam linux runtime")

DEFAULT_AUTO = {"auto": True, "interval": 5.0, "default": "work", "enter_ticks": 2, "leave_ticks": 3}


# ---------------------------------------------------------------- normalizing config

def _strs(v) -> list[str]:
    if isinstance(v, str):
        v = [v]
    return [str(x).strip().lower() for x in v if str(x).strip()] if isinstance(v, (list, tuple)) else []


def normalize(raw: dict, pid: str = "") -> dict:
    """A clean profile from a (possibly sloppy) config entry. Unknown keys are dropped, wrong types ignored."""
    raw = raw if isinstance(raw, dict) else {}
    p: dict = {"id": pid, "name": str(raw.get("name") or pid.replace("_", " ").title() or "Profile")[:24],
               "icon": str(raw.get("icon") or "tune")[:40], "blurb": str(raw.get("blurb") or "")[:80]}
    m = raw.get("model")
    p["model"] = str(m).strip() if isinstance(m, str) and m.strip() else None
    v = raw.get("voice")
    p["voice"] = v.lower().replace("-", "").replace("_", "") if isinstance(v, str) else None
    if p["voice"] in ("pushtotalk", "pushtotalkonly", "talk"):
        p["voice"] = "ptt"
    if p["voice"] not in VOICE_MODES:
        p["voice"] = None
    p["dnd"] = raw["dnd"] if isinstance(raw.get("dnd"), bool) else None
    w = raw.get("widgets") if isinstance(raw.get("widgets"), dict) else {}
    p["hide"] = _strs(w.get("hide"))
    p["block"] = _strs(w.get("block"))
    hk = raw.get("hotkeys") if isinstance(raw.get("hotkeys"), dict) else {}
    p["hotkeys_off"] = [k for k in HOTKEYS if hk.get(k) is False]
    a = raw.get("actions") if isinstance(raw.get("actions"), dict) else {}
    p["deny"] = _strs(a.get("deny"))
    allow = a.get("allow")
    p["allow"] = _strs(allow) if isinstance(allow, (list, tuple, str)) else None
    p["low_resource"] = str(raw.get("resources", "")).lower() in ("low", "light", "saver") or raw.get("low_resource") is True
    return p


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def raw_profiles(cfg: dict) -> dict[str, dict]:
    """Built-in profiles with the user's overrides and custom profiles merged in, not yet normalized."""
    pc = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    raw = copy.deepcopy(BUILTIN)
    for pid, over in (pc.get("overrides") or {}).items() if isinstance(pc.get("overrides"), dict) else []:
        pid = str(pid).lower()
        if pid in raw and isinstance(over, dict):
            raw[pid] = _merge(raw[pid], over)
    for pid, spec in (pc.get("custom") or {}).items() if isinstance(pc.get("custom"), dict) else []:
        pid = re.sub(r"[^a-z0-9_]+", "_", str(pid).lower()).strip("_")
        if pid and isinstance(spec, dict):
            raw[pid] = _merge(raw.get(pid, {}), spec)
    return raw


def build_profiles(cfg: dict) -> dict[str, dict]:
    """Built-in profiles, with the user's overrides and custom profiles applied, all normalized."""
    return {pid: normalize(spec, pid) for pid, spec in raw_profiles(cfg).items()}


# ---------------------------------------------------------------- the settings page (shell/ui/ProfilesPage.qml)
# The page stores only what a profile changes: a field that is None is inherited. Fields the daemon has no
# equivalent for (allowedActions, accentShift) are left alone on save and always read as None.

def page_view(cfg: dict) -> list[dict]:
    """Every profile in the shape ProfilesPage wants."""
    out = []
    for pid, raw in raw_profiles(cfg).items():
        p = normalize(raw, pid)
        w, hk = raw.get("widgets"), raw.get("hotkeys")
        out.append({"id": pid, "name": p["name"], "icon": p["icon"], "blurb": p["blurb"], "builtin": pid in BUILTIN,
                    "model": p["model"], "listening": p["voice"], "dnd": p["dnd"],
                    "widgets": list(p["hide"]) if isinstance(w, dict) and "hide" in w else None,
                    "hotkeys": list(p["hotkeys_off"]) if isinstance(hk, dict) and hk else None,
                    "allowedActions": None, "accentShift": None})
    return out


def _page_spec(prof: dict) -> dict:
    """The config keys the page controls, from a page profile. None means "not set" (inherit)."""
    voice = prof.get("listening")
    w, hk = prof.get("widgets"), prof.get("hotkeys")
    model = prof.get("model")
    return {"name": str(prof.get("name") or "").strip()[:24],
            "model": model.strip() if isinstance(model, str) and model.strip() else None,
            "voice": voice if voice in VOICE_MODES else None,
            "dnd": prof["dnd"] if isinstance(prof.get("dnd"), bool) else None,
            "widgets": {"hide": _strs(w)} if isinstance(w, (list, tuple)) else None,
            "hotkeys": {k: False for k in HOTKEYS if k in _strs(hk)} if isinstance(hk, (list, tuple)) else None}


def _free_id(name: str, taken) -> str:
    base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or "profile"
    pid, n = base, 2
    while pid in taken:
        pid, n = f"{base}_{n}", n + 1
    return pid


def _free_name(name: str, profs: dict, keep: str = "") -> str:
    used = {p["name"].lower() for i, p in profs.items() if i != keep}
    out, n = name[:24], 2
    while out.lower() in used:
        suffix = f" {n}"
        out, n = name[:24 - len(suffix)] + suffix, n + 1
    return out


def edit_config(cfg: dict, op: str, data: dict) -> dict:
    """The new value of config["profiles"] after a page edit (save | delete | duplicate). Raises ValueError with a
    sentence for the user. Never mutates `cfg`."""
    pc = copy.deepcopy(cfg.get("profiles")) if isinstance(cfg.get("profiles"), dict) else {}
    profs = build_profiles(cfg)
    raw = raw_profiles(cfg)
    pid = str(data.get("id") or "").strip().lower()
    custom = pc["custom"] = dict(pc["custom"]) if isinstance(pc.get("custom"), dict) else {}
    over = pc["overrides"] = dict(pc["overrides"]) if isinstance(pc.get("overrides"), dict) else {}
    if op == "delete":
        if pid in BUILTIN:
            raise ValueError("Built-in profiles can't be deleted")
        if pid not in custom:
            raise ValueError("That profile no longer exists")
        del custom[pid]
        if pc.get("default") == pid:
            pc["default"] = "work"
    elif op == "duplicate":
        if pid not in raw:
            raise ValueError("That profile no longer exists")
        spec = copy.deepcopy(raw[pid])
        spec["name"] = _free_name(f"{profs[pid]['name'][:19]} copy", profs)
        custom[_free_id(spec["name"], raw)] = spec
    elif op == "save":
        prof = data.get("profile")
        if not isinstance(prof, dict):
            raise ValueError("Nothing to save")
        spec = _page_spec(prof)
        if not spec["name"]:
            raise ValueError("Give the profile a name")
        if any(p["name"].lower() == spec["name"].lower() for i, p in profs.items() if i != pid):
            if not pid:
                spec["name"] = _free_name(spec["name"], profs)
            else:
                raise ValueError(f"There is already a profile called {spec['name']}")
        if not pid:   # a new custom profile
            custom[_free_id(spec["name"], raw)] = {k: v for k, v in spec.items() if v is not None}
        elif pid not in raw:
            raise ValueError("That profile no longer exists")
        elif pid in BUILTIN:   # an override: an explicit None clears what the built-in set
            over[pid] = _merge(over.get(pid, {}) if isinstance(over.get(pid), dict) else {}, spec)
        else:
            cur = dict(custom.get(pid) or {})
            for k, v in spec.items():
                if v is None:
                    cur.pop(k, None)
                else:
                    cur[k] = v
            custom[pid] = cur
    else:
        raise ValueError("Unknown profile action")
    if not custom:
        del pc["custom"]
    if not over:
        del pc["overrides"]
    return pc


def settings(cfg: dict) -> dict:
    pc = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    s = dict(DEFAULT_AUTO)
    for k, typ in (("auto", bool), ("interval", (int, float)), ("default", str), ("enter_ticks", int), ("leave_ticks", int)):
        if k in pc and isinstance(pc[k], typ) and not (typ is int and isinstance(pc[k], bool)):
            s[k] = pc[k]
    s["interval"] = max(1.0, min(120.0, float(s["interval"])))
    s["enter_ticks"] = max(1, min(10, int(s["enter_ticks"])))
    s["leave_ticks"] = max(1, min(30, int(s["leave_ticks"])))
    s["default"] = str(s["default"]).lower()
    return s


def build_rules(cfg: dict, profiles: dict) -> list[dict]:
    pc = cfg.get("profiles") if isinstance(cfg.get("profiles"), dict) else {}
    rules = []
    mine = pc.get("rules") if isinstance(pc.get("rules"), list) else []
    for r in mine + (DEFAULT_RULES if pc.get("builtin_rules") is not False else []):
        if not isinstance(r, dict) or str(r.get("profile", "")).lower() not in profiles:
            continue
        rules.append({"profile": str(r["profile"]).lower(), "apps": _strs(r.get("apps")), "cmdline": _strs(r.get("cmdline"))})
    return rules


ALIASES = {"game": "gaming", "games": "gaming", "play": "gaming", "stream": "streaming", "streamer": "streaming",
           "live": "streaming", "study": "focus", "concentrate": "focus", "deep work": "focus", "working": "work",
           "office": "work", "normal": "work", "default": "work", "regular": "work", "standard": "work"}


def canonical(name: str, profiles: dict) -> str | None:
    n = re.sub(r"\s+", " ", str(name).strip().lower())
    n = re.sub(r"^(?:the|my)\s+", "", n)
    for cand in (n, ALIASES.get(n, ""), n.replace(" ", "_")):
        if cand in profiles:
            return cand
    for pid, p in profiles.items():  # a custom profile by its display name
        if p["name"].lower() == n:
            return pid
    return None


def known_names(cfg: dict | None = None) -> dict[str, str]:
    """Spoken name -> profile id, for the instant-command rules."""
    cfg = cfg if cfg is not None else load_config()
    profs = build_profiles(cfg)
    out = {pid: pid for pid in profs}
    out.update({p["name"].lower(): pid for pid, p in profs.items()})
    out.update({a: t for a, t in ALIASES.items() if t in profs})
    return out


# ---------------------------------------------------------------- paths and config on disk

def config_dir() -> str:
    home = os.path.expanduser("~")
    if WIN:
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    if MAC:
        return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "nimbus")


def load_config() -> dict:
    try:
        with open(os.path.join(config_dir(), "config.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_private(path: str, text: str) -> None:
    """Atomic write; readable by the user only (no effect on Windows, where the profile folder already is)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    if not WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------------------------------------------------------------- what is running (the OS adapters)

class Snapshot:
    """The running programs: lowercase names without .exe, and (where the OS lists them) command lines."""

    def __init__(self, names=(), cmdlines=()):
        self.names = {n for n in (re.sub(r"\.exe$", "", str(x).strip().lower()) for x in names) if n}
        self.cmdlines = [str(c).lower() for c in cmdlines if c]


def _linux_snapshot(proc: str = "/proc") -> Snapshot:
    names, cmds = set(), []
    try:
        entries = [e for e in os.listdir(proc) if e.isdigit()]
    except OSError:
        return Snapshot()
    for e in entries:
        try:
            with open(os.path.join(proc, e, "comm"), encoding="utf-8", errors="replace") as f:
                names.add(f.read().strip())
            with open(os.path.join(proc, e, "cmdline"), "rb") as f:
                raw = f.read(2048).replace(b"\0", b" ").decode("utf-8", "replace").strip()
            if raw:
                cmds.append(raw)
                # Wine and Proton games show as "wine64-preloader"; the real program is in the command line.
                m = re.search(r"([^\\/\s]+)\.exe\b", raw, re.I)
                if m:
                    names.add(m.group(1))
        except OSError:
            continue  # the process ended while we looked
    return Snapshot(names, cmds)


def _windows_snapshot(run=subprocess.run) -> Snapshot:
    """tasklist ships with every Windows and needs no extra package; names only (no command lines)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=10, creationflags=flags)
    except (OSError, subprocess.SubprocessError, TypeError):
        return Snapshot()
    names = []
    for line in (r.stdout or "").splitlines():
        m = re.match(r'^"([^"]+)"', line)
        if m:
            names.append(m.group(1))
    return Snapshot(names)


def _posix_ps_snapshot(run=subprocess.run) -> Snapshot:
    """macOS (and any other Unix without /proc): ps."""
    try:
        r = run(["ps", "-axo", "args="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return Snapshot()
    names, cmds = [], []
    for line in (r.stdout or "").splitlines():
        line = line.strip()
        if not line:
            continue
        cmds.append(line)
        m = re.search(r"\.app/Contents/MacOS/([^/\s]+)", line)
        names.append(m.group(1) if m else os.path.basename(line.split()[0]))
    return Snapshot(names, cmds)


def _toolhelp_names() -> list[str] | None:
    """Running program names through the Win32 process snapshot: no child process to start, so it is cheap enough to
    run every few seconds in the middle of a game. None when it is not available (the caller falls back to tasklist)."""
    try:
        import ctypes
        from ctypes import wintypes

        class ENTRY(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ENTRY)]
        k.Process32FirstW.restype = k.Process32NextW.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return None
        names: list[str] = []
        try:
            e = ENTRY()
            e.dwSize = ctypes.sizeof(ENTRY)
            ok = k.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                names.append(e.szExeFile)
                ok = k.Process32NextW(snap, ctypes.byref(e))
        finally:
            k.CloseHandle(snap)
        return names or None
    except Exception:  # noqa: BLE001  (no ctypes.WinDLL off Windows, odd sandboxes)
        return None


def snapshot() -> Snapshot:
    if WIN:
        names = _toolhelp_names()
        return Snapshot(names) if names else _windows_snapshot()
    if os.path.isdir("/proc/self"):
        return _linux_snapshot()
    return _posix_ps_snapshot()


def detect(snap: Snapshot, rules: list[dict]) -> str | None:
    """The profile the running programs ask for (first rule that matches), or None."""
    for r in rules:
        for pat in r["apps"]:
            if "*" in pat or "?" in pat:
                if any(fnmatch.fnmatchcase(n, pat) for n in snap.names):
                    return r["profile"]
            elif pat in snap.names:
                return r["profile"]
        for frag in r["cmdline"]:
            for c in snap.cmdlines:
                if frag in c and not (frag.startswith("steamapps") and any(s in c for s in DEFAULT_RULE_SKIP)):
                    return r["profile"]
    return None


def hotkeys_off_from_line(line: str) -> list[str] | None:
    """The hotkeys a "profile" event from the daemon switches off, or None for any other line."""
    if '"profile"' not in line:
        return None
    try:
        o = json.loads(line)
    except ValueError:
        return None
    if not isinstance(o, dict) or o.get("ev") != "profile" or not isinstance(o.get("data"), dict):
        return None
    off = o["data"].get("hotkeys_off")
    return [k for k in off if k in HOTKEYS] if isinstance(off, list) else []


# ---------------------------------------------------------------- the manager

class Effects:
    """What a profile change does to the world. The daemon fills these in; all optional, all may raise."""

    def __init__(self, set_dnd: Callable[[bool], object] | None = None,
                 set_model: Callable[[str], object] | None = None,
                 current_model: Callable[[], str] | None = None,
                 emit: Callable[[str, object], object] | None = None,
                 on_error: Callable[[str, Exception], object] | None = None):
        self.set_dnd, self.set_model, self.current_model = set_dnd, set_model, current_model
        self.emit, self.on_error = emit, on_error


class Manager:
    def __init__(self, load_cfg: Callable[[], dict] = load_config, state_path: str | None = None,
                 snap: Callable[[], Snapshot] = snapshot, save_cfg: Callable[[str, object], None] | None = None) -> None:
        self._load, self._snap, self.save_cfg = load_cfg, snap, save_cfg
        self.state_path = state_path or os.path.join(config_dir(), "profile-state.json")
        self.lock = threading.RLock()
        self.effects = Effects()
        self.profiles: dict[str, dict] = {}
        self.rules: list[dict] = []
        self.conf = dict(DEFAULT_AUTO)
        self.current = "work"
        self.base = "work"       # what we return to when no program asks for another profile
        self.pinned = False      # the user chose by hand: running programs no longer switch it
        self.prev_model: str | None = None
        self.dnd_by_us = False
        self._cand: str | None = None
        self._streak = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.reload()
        self._restore()

    # ---- config and state
    def reload(self) -> None:
        cfg = self._load() or {}
        with self.lock:
            self.profiles = build_profiles(cfg)
            self.conf = settings(cfg)
            self.rules = build_rules(cfg, self.profiles)
            if self.conf["default"] not in self.profiles:
                self.conf["default"] = "work"
            if self.current not in self.profiles:
                self.current = self.base = self.conf["default"]

    def _restore(self) -> None:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                s = json.load(f)
        except (OSError, ValueError):
            self.current = self.base = self.conf["default"]
            return
        if not isinstance(s, dict):
            return
        cur, base = str(s.get("current", "")), str(s.get("base", ""))
        self.current = cur if cur in self.profiles else self.conf["default"]
        self.base = base if base in self.profiles else self.conf["default"]
        self.pinned = s.get("pinned") is True
        pm = s.get("prev_model")
        self.prev_model = pm if isinstance(pm, str) and pm else None
        self.dnd_by_us = s.get("dnd_by_us") is True

    def _save(self) -> None:
        try:
            _write_private(self.state_path, json.dumps({"current": self.current, "base": self.base, "pinned": self.pinned,
                                                         "prev_model": self.prev_model, "dnd_by_us": self.dnd_by_us}))
        except OSError:
            pass

    # ---- reading the current profile
    @property
    def profile(self) -> dict:
        return self.profiles.get(self.current) or self.profiles["work"]

    def voice_mode(self) -> str | None:
        return self.profile["voice"]

    def ptt_only(self) -> bool:
        return self.profile["voice"] == "ptt"

    def presence_scale(self) -> float:
        """How much slower the background watchers run (1 = normal)."""
        return 4.0 if self.profile["low_resource"] else 1.0

    def interval(self) -> float:
        return self.conf["interval"] * (2 if self.profile["low_resource"] else 1)

    # ---- permissions
    def blocked(self, action: dict) -> str | None:
        """Why this action is not allowed in the current profile (a sentence), or None when it is."""
        do = str(action.get("do", ""))
        keys = [do]
        if do == "quick" and isinstance(action.get("args"), dict):
            keys = ["quick:" + str(action["args"].get("do", ""))]
        return self.blocked_key(keys[0])

    def blocked_key(self, key: str) -> str | None:
        p = self.profile
        if not key or key in ALWAYS:
            return None
        if self._listed(key, p["deny"]):
            return f"{p['name']} mode doesn't allow that. Say \"work mode\" to switch back."
        if p["allow"] is not None and not self._listed(key, p["allow"]):
            return f"{p['name']} mode only allows certain actions, and that isn't one of them."
        return None

    @staticmethod
    def _listed(key: str, entries: list[str]) -> bool:
        for e in entries:
            if e.startswith("@"):
                if key in GROUPS.get(e[1:], ()):
                    return True
            elif e == key or fnmatch.fnmatchcase(key, e):
                return True
        return False

    def filter_card(self, card):
        """A card as it may be shown in this profile: the same card, a hidden one (None), or a short note instead."""
        if not isinstance(card, dict):
            return card
        t = str(card.get("type", ""))
        if t in NEVER_HIDDEN:
            return card
        p = self.profile
        if t in p["block"]:
            return None
        if card.get("quiet") and t in p["hide"]:
            return None
        return card

    def gate(self, key: str) -> None:
        """Raise Blocked when `key` (a `do`, or "quick:<do>") is not allowed now."""
        why = self.blocked_key(key)
        if why:
            raise Blocked(why)

    # ---- switching
    def switch(self, name: str, source: str = "manual") -> dict:
        """Go to a profile. Manual choices pin it (running programs stop switching) until `set_auto(True)`."""
        pid = canonical(name, self.profiles)
        if not pid:
            raise ValueError(f"No mode called {name}")
        with self.lock:
            if source == "manual":
                self.pinned, self.base = True, pid
            changed = pid != self.current
            self._enter(pid)
            self._save()
        self._announce()
        return {"changed": changed, "profile": pid}

    def set_auto(self, on: bool) -> str:
        with self.lock:
            self.conf["auto"] = bool(on)
            self.pinned = not on
            if on:
                self._cand, self._streak = None, 0
            self._save()
        self._announce()
        return "Automatic modes on" if on else "Automatic modes off"

    def _enter(self, pid: str) -> None:
        """Make `pid` current and apply what it asks for. Each effect fails alone, never the whole switch."""
        old, new = self.profile, self.profiles[pid]
        self.current = pid
        fx = self.effects

        def guard(what, fn) -> bool:
            try:
                fn()
                return True
            except Exception as e:  # noqa: BLE001
                if fx.on_error:
                    fx.on_error(what, e)
                return False
        if fx.set_dnd:
            if new["dnd"] is True:
                if guard("do not disturb", lambda: fx.set_dnd(True)):
                    self.dnd_by_us = True
            elif new["dnd"] is False or (new["dnd"] is None and self.dnd_by_us):
                guard("do not disturb", lambda: fx.set_dnd(False))
                self.dnd_by_us = False
        if fx.set_model:
            cur = fx.current_model() if fx.current_model else None
            if new["model"]:
                if self.prev_model is None and cur and cur != new["model"]:
                    self.prev_model = cur  # the user's own pick, put back when the profile ends
                if cur != new["model"]:
                    guard("model", lambda: fx.set_model(new["model"]))
            elif self.prev_model:
                prev, self.prev_model = self.prev_model, None
                if prev != cur:
                    guard("model", lambda: fx.set_model(prev))

    # ---- automatic switching
    def tick(self, snap: Snapshot | None = None) -> bool:
        """One look at the running programs; returns True when the profile changed. Enters after a couple of
        consecutive sightings and leaves after a few, so a launcher flashing a window does not flip modes."""
        with self.lock:
            if not self.conf["auto"] or self.pinned:
                return False
            want = detect(snap if snap is not None else self._snap(), self.rules)
            target = want or self.base
            if target == self.current:
                self._cand, self._streak = None, 0
                return False
            if target == self._cand:
                self._streak += 1
            else:
                self._cand, self._streak = target, 1
            need = self.conf["enter_ticks"] if want else self.conf["leave_ticks"]
            if self._streak < need:
                return False
            self._cand, self._streak = None, 0
            self._enter(target)
            self._save()
        self._announce(auto=True)
        return True

    # ---- reporting
    def payload(self) -> dict:
        p = self.profile
        with self.lock:
            return {"id": self.current, "name": p["name"], "icon": p["icon"], "auto": self.conf["auto"] and not self.pinned,
                    "pinned": self.pinned, "voice": p["voice"], "dnd": p["dnd"], "model": p["model"],
                    "low_resource": p["low_resource"], "hide": p["hide"], "hotkeys_off": p["hotkeys_off"],
                    "summary": self.summary(p), "defs": page_view(self._load() or {}),
                    "profiles": [{"id": i, "name": q["name"], "icon": q["icon"], "blurb": q["blurb"]}
                                 for i, q in self.profiles.items()]}

    def edit(self, op: str, data: dict) -> None:
        """The settings page: select | save | delete | duplicate. Answers with a "profile" event; a refusal rides along
        as its "error": {what, error}."""
        data = data if isinstance(data, dict) else {}
        try:
            if op == "select":
                self.switch(str(data.get("id", "")))
                return
            if self.save_cfg is None:
                raise ValueError("Profiles can't be saved here")
            self.save_cfg("profiles", edit_config(self._load() or {}, op, data))
            with self.lock:
                self.reload()
                self._enter(self.current)
                self._save()
            self._announce()
        except ValueError as e:
            if self.effects.emit:
                self.effects.emit("profile", {**self.payload(), "error": {"what": op, "error": str(e)}})

    @staticmethod
    def summary(p: dict) -> str:
        bits = []
        if p["dnd"]:
            bits.append("do not disturb")
        if p["voice"] == "ptt":
            bits.append("push-to-talk only")
        elif p["voice"] == "always":
            bits.append("always listening")
        if p["low_resource"]:
            bits.append("light on resources")
        if p["model"]:
            bits.append(f"model {p['model']}")
        if p["deny"] or p["allow"] is not None:
            bits.append("some actions off")
        return ", ".join(bits).capitalize() if bits else p["blurb"] or "Your normal settings"

    def card(self, auto: bool = False) -> dict:
        p = self.profile
        title = f"{p['name']} mode"
        return {"type": "info", "icon": p["icon"], "title": title,
                "text": ("Switched automatically · " if auto else "") + self.summary(p)}

    def _announce(self, auto: bool = False) -> None:
        fx = self.effects
        if not fx.emit:
            return
        try:
            fx.emit("profile", self.payload())
            if auto:
                fx.emit("card", self.card(auto=True))
        except Exception as e:  # noqa: BLE001
            if fx.on_error:
                fx.on_error("announce", e)

    # ---- running
    def start(self, effects: Effects) -> None:
        """Apply the remembered profile, tell the bar, and begin watching the running programs."""
        self.effects = effects
        with self.lock:
            self.reload()
            self._enter(self.current)
            self._save()
        self._announce()
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def watch():
            while not self._stop.wait(self.interval()):
                try:
                    self.reload()
                    self.tick()
                except Exception as e:  # noqa: BLE001
                    if self.effects.on_error:
                        self.effects.on_error("watch", e)
        self._thread = threading.Thread(target=watch, daemon=True, name="profiles")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---- spoken commands (called by quick.py)
    def command(self, a: dict) -> dict:
        what = a.get("what")
        if what == "set":
            r = self.switch(str(a.get("name", "")))
            p = self.profile
            return {"say": f"{p['name']} mode" + ("" if r["changed"] else " is already on"), "card": self.card()}
        if what == "off":  # "turn off gaming mode": back to work, and automatic again
            self.switch(self.conf["default"])
            self.set_auto(True)
            return {"say": f"Back to {self.profile['name']} mode", "card": self.card()}
        if what == "auto":
            return {"say": self.set_auto(bool(a.get("on", True)))}
        if what == "list":  # the settings page asking for a fresh "profile" event; nothing is spoken
            self._announce()
            return {}
        p = self.profile
        return {"say": f"{p['name']} mode" + (" (chosen by you)" if self.pinned else " (automatic)" if self.conf["auto"] else ""),
                "card": self.card()}

    def hotkey_enabled(self, key: str) -> bool:
        return key not in self.profile["hotkeys_off"]
