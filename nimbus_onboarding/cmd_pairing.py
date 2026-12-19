"""Onboarding, part 7: browser extension pairing and the Premiere panel.

Commands (daemon, payload) -> None, results go out as events:
  pair_code        -> pair {code, paired, connected, connected_app?, port, browsers[], extension_dir, ...}
  pair_rotate      -> pair {..., rotated: true}   (a new code; the old one stops working at once)
  pair_open {browser}   open that browser on its extensions page (the unpacked-folder install)
  premiere_status  -> premiere_status {detected, panel, connected, running}
  premiere_install -> premiere_status {..., installed_now, restart?, error?}   (premiere.install(), the existing setup path)

CHECKS: `browser` and `premiere` for the setup report; FIXES: `browser` (look again) and `premiere` (install the panel).

The pairing code is a secret. It leaves this module only in the `pair` event, written straight to the
host's stdout WITHOUT the daemon's log line (nimbusd.emit also appends every event to nimbus.log). It is never put
in a log line, an error `detail`, an exception text or a URL. It runs inside the daemon, so it needs no python3 on PATH.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# A browser the pairing screen can name. `ext_url` is its extensions page (the unpacked-folder install).
BROWSERS = (
    {"id": "chrome", "name": "Chrome", "ext_url": "chrome://extensions",
     "win_exe": "chrome.exe", "win_dirs": (r"Google\Chrome\Application\chrome.exe",),
     "bins": ("google-chrome-stable", "google-chrome"), "desktop": ("google-chrome.desktop",),
     "flatpak": "com.google.Chrome", "proc": ("chrome", "google-chrome")},
    {"id": "edge", "name": "Edge", "ext_url": "edge://extensions",
     "win_exe": "msedge.exe", "win_dirs": (r"Microsoft\Edge\Application\msedge.exe",),
     "bins": ("microsoft-edge-stable", "microsoft-edge"), "desktop": ("microsoft-edge.desktop",),
     "flatpak": "com.microsoft.Edge", "proc": ("msedge", "microsoft-edge")},
    {"id": "brave", "name": "Brave", "ext_url": "brave://extensions",
     "win_exe": "brave.exe", "win_dirs": (r"BraveSoftware\Brave-Browser\Application\brave.exe",),
     "bins": ("brave-browser-stable", "brave-browser", "brave"), "desktop": ("brave-browser.desktop",),
     "flatpak": "com.brave.Browser", "proc": ("brave", "brave-browser")},
    {"id": "chromium", "name": "Chromium", "ext_url": "chrome://extensions",
     "win_exe": "", "win_dirs": (), "bins": ("chromium", "chromium-browser"),
     "desktop": ("chromium.desktop", "chromium-browser.desktop"), "flatpak": "org.chromium.Chromium",
     "proc": ("chromium", "chromium-browser")},
)

SHOW_AFTER_S = 90.0     # a code on screen this long with no extension connecting is a problem worth naming
_lock = threading.Lock()
_state: dict = {"daemon": None, "shown_at": 0.0, "rejected_at_show": 0}
_stdout_lock = threading.Lock()


# ---------------------------------------------------------------- small plumbing

def bind(daemon) -> None:
    """Optional: let CHECKS see the daemon's bridge. Commands bind it on first use anyway."""
    _state["daemon"] = daemon


def _nb():
    import nimbus_bridge  # the daemon's own module; imported late so tests can stand in for it
    return nimbus_bridge


_SECRETISH = re.compile(r"\b[A-Za-z0-9]{4}(?:-[A-Za-z0-9]{4}){2}\b|\b[0-9a-f]{32,}\b|sk-[A-Za-z0-9_-]{8,}")


def _clean(text) -> str:
    """Error detail text, with anything shaped like a pairing code or a token removed."""
    return _SECRETISH.sub("***", str(text or ""))[:300]


def _err(code: str, detail: str = "") -> dict:
    """{code, detail} through errors.describe (part 12). The code is ours and is trusted; the detail is sanitised twice."""
    detail = _clean(detail)
    try:
        from nimbus_onboarding.errors import describe
        r = describe(detail, {"code": code, "source": "pair" if code.startswith(("pair", "ext", "bridge")) else "premiere"})
        return {"code": str(r.get("code") or code), "detail": _clean(r.get("detail", detail))}
    except Exception:  # noqa: BLE001
        return {"code": code, "detail": detail}


def _emit(daemon, ev: str, data) -> None:
    daemon.emit(ev, data)


def _emit_secret(daemon, ev: str, data) -> None:
    """Send an event that carries the pairing code to the host WITHOUT the log line nimbusd.emit would write."""
    fn = getattr(daemon, "emit_unlogged", None)
    if callable(fn):
        fn(ev, data)
        return
    line = json.dumps({"ev": ev, "data": data}, ensure_ascii=False)
    mod = sys.modules.get(type(daemon).__module__) or sys.modules.get("__main__")
    lock = getattr(mod, "_out", None) or _stdout_lock
    with lock:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


def _bridge(daemon=None):
    d = daemon or _state["daemon"]
    if d is None:  # CHECKS run without a daemon argument: ask the onboarding service
        d = getattr(getattr(sys.modules.get("nimbus_onboarding"), "SERVICE", None), "daemon", None)
    return getattr(d, "bridge", None) if d is not None else None


def group_code(token) -> str:
    """XXXX-XXXX-XXXX, the way the screen shows it."""
    raw = _nb().normalise_token(token)
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


# ---------------------------------------------------------------- browser detection

def _reg_app_path(exe: str) -> str:
    """Windows: HKLM/HKCU ...\\App Paths\\<exe> default value, or ''."""
    try:
        import winreg
    except ImportError:
        return ""
    sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\%s" % exe
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, sub) as k:
                return str(winreg.QueryValue(k, None) or "")
        except OSError:
            continue
    return ""


def _desktop_dirs(env) -> list[str]:
    home = os.path.expanduser("~")
    data = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    dirs = [os.path.join(data, "applications")]
    for d in (env.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"):
        if d:
            dirs.append(os.path.join(d, "applications"))
    dirs.append("/var/lib/flatpak/exports/share/applications")
    dirs.append(os.path.join(home, ".local", "share", "flatpak", "exports", "share", "applications"))
    return dirs


def _desktop_exec(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Exec="):
                    cmd = re.sub(r"\s%[A-Za-z]", "", line[5:].strip())
                    return cmd
    except OSError:
        pass
    return ""


def detect_browsers(platform: str | None = None, *, which=shutil.which, exists=os.path.exists,
                    registry=_reg_app_path, env=None, desktop_dirs=None, read_exec=_desktop_exec) -> list[dict]:
    """Installed Chromium browsers: [{id, name, path, ext_url}]. Every OS dependency is injectable for tests.
    Windows: App Paths in the registry, then the known install folders. Linux: `which`, then .desktop files."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    found: list[dict] = []
    for b in BROWSERS:
        path = ""
        if platform.startswith("win"):
            if b["win_exe"]:
                reg = registry(b["win_exe"]) or ""
                reg = reg.strip().strip('"')
                if reg and exists(reg):
                    path = reg
            if not path:
                for base in (env.get("PROGRAMFILES"), env.get("PROGRAMFILES(X86)"), env.get("LOCALAPPDATA")):
                    for rel in b["win_dirs"]:
                        if base and exists(os.path.join(base, rel)):
                            path = os.path.join(base, rel)
                            break
                    if path:
                        break
        else:
            for n in b["bins"]:
                p = which(n)
                if p:
                    path = p
                    break
            if not path:
                dirs = desktop_dirs if desktop_dirs is not None else _desktop_dirs(env)
                for d in dirs:
                    for df in b["desktop"]:
                        f = os.path.join(d, df)
                        if exists(f):
                            cmd = read_exec(f)
                            path = cmd or f
                            break
                    if path:
                        break
            if not path and b["flatpak"] and which("flatpak"):
                for base in ("/var/lib/flatpak/app", os.path.join(os.path.expanduser("~"), ".local/share/flatpak/app")):
                    if exists(os.path.join(base, b["flatpak"])):
                        path = "flatpak run " + b["flatpak"]
                        break
        if path:
            found.append({"id": b["id"], "name": b["name"], "path": path, "ext_url": b["ext_url"]})
    return found


def _running_ids() -> set[str]:
    try:
        import psutil
        names = {(p.info["name"] or "").lower().removesuffix(".exe") for p in psutil.process_iter(["name"])}
    except Exception:  # noqa: BLE001
        return set()
    return {b["id"] for b in BROWSERS if any(p in names for p in b["proc"])}


def extension_dir() -> str:
    """Where the unpacked extension lives: next to the code, or the Windows install folder."""
    here = os.path.join(ROOT, "extension")
    if os.path.isdir(here):
        return here
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return os.path.join(local, "Nimbus", "app", "extension")
    return here


def connected_app(daemon, browsers: list[dict]) -> str | None:
    """Which browser the connected extension is in. The bridge only knows an extension id, so this is the one
    detected browser that is running (the focused one when several are)."""
    ids = [b["id"] for b in browsers]
    run = [i for i in _running_ids() if i in ids]
    if not run:
        return None
    last = str(getattr(daemon, "last_app", "") or "").lower()
    for b in browsers:
        if b["id"] in run and (b["id"] in last or b["name"].lower() in last):
            return b["name"]
    names = {b["id"]: b["name"] for b in browsers}
    return names[sorted(run, key=ids.index)[0]]


# ---------------------------------------------------------------- the pair event

def _clients_live(bridge) -> bool:
    try:
        return bool(bridge.up)
    except Exception:  # noqa: BLE001
        return False


def _pair_payload(daemon, rotated: bool = False) -> dict:
    nb = _nb()
    browsers = detect_browsers()
    bridge = _bridge(daemon)
    token = nb.ensure_token()
    if bridge is not None and token and getattr(bridge, "token", None) != token and nb.load_token() == token:
        bridge.token = token  # the code was made after the bridge started
    with _lock:
        if not _state["shown_at"]:
            _state["shown_at"] = time.monotonic()
            _state["rejected_at_show"] = int(getattr(bridge, "rejected", 0) or 0)
        shown_for = time.monotonic() - _state["shown_at"]
        rejected_since = int(getattr(bridge, "rejected", 0) or 0) - _state["rejected_at_show"]
    connected = _clients_live(bridge) if bridge is not None else False
    out = {"code": group_code(token) if token else None, "paired": bool(token), "connected": connected,
           "port": getattr(bridge, "port", None), "rotated": bool(rotated),
           "browsers": [{"id": b["id"], "name": b["name"], "ext_url": b["ext_url"]} for b in browsers],
           "connected_app": connected_app(daemon, browsers) if connected else None,
           "extension_dir": extension_dir(), "error": None}
    bind_error = getattr(bridge, "bind_error", None)
    if bind_error:
        out["error"] = _err("bridge_port_busy", bind_error)
    elif not connected and rejected_since > 0:
        out["error"] = _err("pair_expired", "The extension sent a code that does not match.")
    elif not connected and shown_for > SHOW_AFTER_S and browsers:
        out["error"] = _err("ext_not_connected", "No extension has connected yet.")
    return out


def pair_code(daemon, payload=None) -> None:
    bind(daemon)
    try:
        _emit_secret(daemon, "pair", _pair_payload(daemon))
    except Exception as e:  # noqa: BLE001
        _emit(daemon, "pair", {"code": None, "paired": False, "connected": False, "browsers": [],
                               "error": _err("unknown", f"{type(e).__name__}")})


def pair_rotate(daemon, payload=None) -> None:
    """A new code. The old one stops working at once; a connected extension is dropped and must paste the new one."""
    bind(daemon)
    nb = _nb()
    if (os.environ.get("NIMBUS_BRIDGE_TOKEN") or "").strip():
        _emit(daemon, "pair", {"code": None, "paired": True, "connected": False, "browsers": [],
                               "error": _err("unknown", "The pairing code is fixed by NIMBUS_BRIDGE_TOKEN.")})
        return
    new = nb.new_token()
    try:
        nb.save_token(new)
    except OSError as e:
        _emit(daemon, "pair", {"code": None, "paired": True, "connected": False, "browsers": [],
                               "error": _err("unknown", f"could not save the pairing code ({type(e).__name__})")})
        return
    bridge = _bridge(daemon)
    if bridge is not None:
        bridge.token = new
        for c in list(getattr(bridge, "clients", {}) or {}):
            try:
                bridge._drop(c, "pairing code changed", code="replaced")
            except Exception:  # noqa: BLE001
                pass
    with _lock:
        _state["shown_at"] = time.monotonic()
        _state["rejected_at_show"] = int(getattr(bridge, "rejected", 0) or 0)
    try:
        _emit_secret(daemon, "pair", _pair_payload(daemon, rotated=True))
    except Exception as e:  # noqa: BLE001
        _emit(daemon, "pair", {"code": None, "paired": True, "connected": False, "browsers": [],
                               "error": _err("unknown", type(e).__name__)})


def pair_open(daemon, payload=None) -> None:
    """Open a browser on its extensions page. Detached; nothing is read back from it."""
    want = str((payload or {}).get("browser") or "")
    found = {b["id"]: b for b in detect_browsers()}
    b = found.get(want) or (next(iter(found.values())) if found else None)
    if b is None:
        _emit(daemon, "pair_open", {"ok": False, "error": _err("unknown", "No supported browser was found.")})
        return
    cmd = b["path"].split() if b["path"].startswith("flatpak ") else (
        [b["path"]] if os.path.exists(b["path"]) or shutil.which(b["path"]) else b["path"].split())
    try:
        flags = {}
        if sys.platform.startswith("win"):
            flags["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
        else:
            flags["start_new_session"] = True
        subprocess.Popen(cmd + [b["ext_url"]], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **flags)
    except OSError as e:
        _emit(daemon, "pair_open", {"ok": False, "browser": b["id"], "error": _err("unknown", type(e).__name__)})
        return
    _emit(daemon, "pair_open", {"ok": True, "browser": b["id"], "name": b["name"], "extension_dir": extension_dir()})


# ---------------------------------------------------------------- Premiere

def _premiere():
    import premiere
    return premiere


def premiere_info() -> dict:
    """{detected, panel, connected, running}; never raises."""
    try:
        s = _premiere().state()
    except Exception:  # noqa: BLE001
        return {"detected": False, "panel": False, "connected": False, "running": False}
    return {"detected": bool(s.get("premiere")), "panel": bool(s.get("premiere_panel")),
            "connected": bool(s.get("premiere_connected")), "running": bool(s.get("premiere_running"))}


def premiere_status(daemon, payload=None) -> None:
    bind(daemon)
    _emit(daemon, "premiere_status", premiere_info())


def premiere_install(daemon, payload=None) -> None:
    """Put the Nimbus panel into Premiere (premiere.install, the same call the daemon makes at start)."""
    bind(daemon)

    def work():
        info = premiere_info()
        if not info["detected"]:
            _emit(daemon, "premiere_status", {**info, "error": _err("premiere_missing", "Premiere Pro was not found.")})
            return
        try:
            r = _premiere().install(force=bool((payload or {}).get("force")))
        except Exception as e:  # noqa: BLE001
            r = f"failed: {type(e).__name__}"
        info = premiere_info()
        ok = r in ("installed", "current")
        out = {**info, "installed_now": r == "installed", "restart": ok and info["running"] and not info["connected"]}
        if not ok:
            out["error"] = _err("premiere_install_failed", r)
        _emit(daemon, "premiere_status", out)

    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- setup checks

def _check(status: str, detail: str, fix, **data) -> dict:
    return {"status": status, "detail": detail, "fix": fix, "checked": True, "data": data}


def check_browser() -> dict:
    browsers = detect_browsers()
    names = [b["name"] for b in browsers]
    try:
        paired = bool(_nb().load_token())
    except Exception:  # noqa: BLE001
        paired = False
    bridge = _bridge()
    if bridge is not None and _clients_live(bridge):
        return _check("ok", "Extension connected.", None, browsers=names, paired=True, connected=True)
    if not browsers:
        return _check("todo", "No supported browser found (Chrome, Edge or Brave).", None, browsers=[], paired=paired, connected=False)
    return _check("todo", "Not connected. Install the extension and paste the pairing code.",
                  {"label": "Connect", "do": "browser"}, browsers=names, paired=paired, connected=False)


def check_premiere() -> dict:
    p = premiere_info()
    if not p["detected"]:
        return _check("na", "Premiere Pro was not found.", None, **p)
    if p["connected"]:
        return _check("ok", "Premiere panel connected.", None, **p)
    if p["panel"]:
        d = "Panel installed. Restart Premiere to connect." if p["running"] else "Panel installed. It connects when you open Premiere."
        return _check("todo", d, None, **p)
    return _check("todo", "The Nimbus panel is not installed in Premiere.", {"label": "Install panel", "do": "premiere"}, **p)


def fix_browser(daemon) -> None:
    pair_code(daemon, {})


def fix_premiere(daemon) -> None:
    premiere_install(daemon, {})


COMMANDS = {"pair_code": pair_code, "pair_rotate": pair_rotate, "pair_open": pair_open,
            "premiere_status": premiere_status, "premiere_install": premiere_install}
CHECKS = {"browser": check_browser, "premiere": check_premiere}
FIXES = {"browser": fix_browser, "premiere": fix_premiere}
