"""Onboarding part 8: permission checks, deep links and the first-use hook.

Permissions Nimbus can need: mic (all), input_control, screen_capture, notifications (optional).
Commands (daemon payload in, events out through daemon.emit):
  perm_check {id}          -> perm {id, status granted|denied|unknown, how, os, code?, detail?, settings, optional}
  perm_open_settings {id}  -> perm_settings {id, kind url|command|doc|none, target, label, opened}
  setup_fix input_control | screen_capture (FIXES) -> perm_settings, the same as perm_open_settings
  perm_dismiss {id}        -> remembers a "Not now" (two of them stop automatic primers; Settings still works)
Other modules call needed(daemon, id, for_) at the first use of a capability; it emits
  perm_needed {id, for}    only when the permission is not granted, once per launch.
CHECKS['input_control'] and CHECKS['screen_capture'] feed the setup checks (status ok|warn|fail|todo|na).
Nothing here runs sudo or changes the system: Linux fixes are shown as text for the user to run.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading

WIN = sys.platform == "win32"
OS = "windows" if WIN else "linux"

PERMISSIONS = ("mic", "input_control", "screen_capture", "notifications")
OPTIONAL = {"notifications"}
ERROR_CODES = {"mic": "mic_denied", "screen_capture": "screen_denied"}  # input_control picks uinput_missing / ydotool_missing

_SYNC = False  # tests flip this so handlers finish before they return
_lock = threading.Lock()
_asked: set[str] = set()      # primers already requested this launch
_observed: dict[str, str] = {}  # results other modules saw first-hand (a failed capture, a refused key press)


# ----------------------------------------------------------------- small seams (tests replace these)
def _run(*cmd: str, timeout: float = 1.5) -> tuple[int, str]:
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def _which(name: str) -> str | None:
    return shutil.which(name)


def _writable(path: str) -> bool:
    return os.access(path, os.W_OK)


def _exists(path: str) -> bool:
    return os.path.exists(path)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def _winreg():
    try:
        import winreg  # type: ignore
        return winreg
    except ImportError:
        return None


def _is_admin() -> bool:
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return False


def _open_uri(uri: str) -> bool:
    try:
        os.startfile(uri)  # type: ignore[attr-defined]  # Windows only; ms-settings: links
        return True
    except Exception:  # noqa: BLE001
        return False


def _config_dir() -> str:
    try:
        import quick
        return quick.CONFIG_DIR
    except Exception:  # noqa: BLE001
        base = _env("APPDATA") if WIN else _env("XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config"))
        return os.path.join(base or os.path.expanduser("~"), "nimbus")


# ----------------------------------------------------------------- Windows registry
CONSENT = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"


def _consent_value(capability: str, hive_name: str = "HKEY_CURRENT_USER") -> str | None:
    """'Allow' / 'Deny' for a capability, or None when it is not set (treated as unknown)."""
    wr = _winreg()
    if wr is None:
        return None
    try:
        with wr.OpenKey(getattr(wr, hive_name), CONSENT + "\\" + capability) as k:
            val, _ = wr.QueryValueEx(k, "Value")
            return str(val)
    except OSError:
        return None


def _toast_enabled() -> bool | None:
    wr = _winreg()
    if wr is None:
        return None
    try:
        with wr.OpenKey(wr.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\PushNotifications") as k:
            val, _ = wr.QueryValueEx(k, "ToastEnabled")
            return bool(val)
    except OSError:
        return None


# ----------------------------------------------------------------- per-permission checks
def _result(status: str, how: str, code: str | None = None, **extra) -> dict:
    r = {"status": status, "how": how}
    if code:
        r["code"] = code
    r.update(extra)
    return r


def _check_mic() -> dict:
    if WIN:
        # The user switch and the per-app (desktop apps) switch must both allow it.
        vals = [_consent_value("microphone"), _consent_value("microphone", "HKEY_LOCAL_MACHINE")]
        if any(v == "Deny" for v in vals):
            return _result("denied", "Windows has the microphone turned off for desktop apps.", "mic_denied")
        if vals[0] == "Allow":
            return _result("granted", "Windows allows desktop apps to use the microphone.")
        return _result("unknown", "Windows has not recorded a choice yet. It asks the first time Nimbus listens.")
    if not _which("pactl"):
        return _result("unknown", "Could not look for a microphone because pactl is missing.")
    rc, out = _run("pactl", "list", "short", "sources")
    if rc != 0:
        return _result("unknown", "The sound server did not answer, so the microphone could not be checked.")
    inputs = [ln for ln in out.splitlines() if ln.strip() and not (ln.split("\t") + ["", ""])[1].endswith(".monitor")]
    if inputs:
        return _result("granted", "A microphone is available to apps on this session.")
    return _result("denied", "No microphone input is available to this session.", "mic_denied")


def _check_input_control() -> dict:
    if WIN:
        if _is_admin():
            return _result("granted", "Nimbus runs as administrator, so it can also control elevated windows.", note="elevated")
        return _result("granted", "Windows ignores Nimbus in windows that run as administrator. Everything else works.", note="elevated_windows_ignored")
    missing_yd = not _which("ydotool")
    no_uinput = not (_exists("/dev/uinput") and _writable("/dev/uinput"))
    if missing_yd and no_uinput:
        return _result("denied", "ydotool is not installed and /dev/uinput is not writable.", "ydotool_missing", also="uinput_missing")
    if missing_yd:
        return _result("denied", "ydotool is not installed.", "ydotool_missing")
    if no_uinput:
        return _result("denied", "/dev/uinput is not writable by your user.", "uinput_missing")
    return _result("granted", "ydotool is installed and /dev/uinput is writable.")


def _wayland() -> bool:
    return _env("XDG_SESSION_TYPE").lower() == "wayland" or bool(_env("WAYLAND_DISPLAY"))


def _portal_present() -> bool:
    if not _which("busctl"):
        return False
    rc, out = _run("busctl", "--user", "--no-pager", "list", timeout=2.0)
    return rc == 0 and "org.freedesktop.portal.Desktop" in out


def _check_screen() -> dict:
    if WIN:
        return _result("granted", "Windows does not ask before an app captures the screen.")
    if not _wayland():
        return _result("granted", "This X11 session lets apps capture the screen without asking.")
    desktop = (_env("XDG_CURRENT_DESKTOP") or _env("DESKTOP_SESSION")).lower()
    wlroots = any(d in desktop for d in ("hyprland", "sway", "river", "wayfire", "niri")) or bool(_env("HYPRLAND_INSTANCE_SIGNATURE"))
    if wlroots and _which("grim"):
        return _result("granted", "grim captures this compositor directly, no prompt needed.")
    if _portal_present():
        return _result("unknown", "The screenshot portal will ask once the first time Nimbus looks at your screen.")
    return _result("denied", "No screenshot portal or grim was found for this Wayland session.", "screen_denied")


def _check_notifications() -> dict:
    if WIN:
        en = _toast_enabled()
        if en is False:
            return _result("denied", "Windows notifications are off.", "notifications_off")
        return _result("granted" if en else "unknown", "Windows notifications are on." if en else "Windows has not recorded a choice.")
    if _which("notify-send"):
        return _result("granted", "notify-send is available.")
    return _result("unknown", "notify-send is not installed, so Nimbus cannot check notifications.")


_CHECKERS = {
    "mic": _check_mic,
    "input_control": _check_input_control,
    "screen_capture": _check_screen,
    "notifications": _check_notifications,
}


def _detail(exc: BaseException) -> str:
    try:  # part 12's sanitiser when it is there; the exception name alone otherwise
        from nimbus_onboarding.errors import describe
        return describe(exc)["detail"]
    except Exception:  # noqa: BLE001
        return type(exc).__name__


def check(pid: str) -> dict:
    """Current state of one permission: {id, status, how, os, optional, settings, [code, detail]}."""
    if pid not in _CHECKERS:
        return {"id": pid, "status": "unknown", "how": "Unknown permission.", "os": OS, "optional": False,
                "code": "unknown", "detail": f"no such permission: {pid}", "settings": settings_for(pid)}
    try:
        r = _CHECKERS[pid]()
    except Exception as e:  # noqa: BLE001  (a probe must never take the daemon down)
        r = _result("unknown", "Could not check this right now.", None, detail=_detail(e))
    seen = _observed.get(pid)
    if seen == "denied" and r["status"] in ("unknown",):  # a real failure beats "no way to tell"
        r = _result("denied", r["how"], ERROR_CODES.get(pid, "unknown"))
    elif seen == "granted" and r["status"] == "unknown":
        r = _result("granted", r["how"])
    r.update({"id": pid, "os": OS, "optional": pid in OPTIONAL, "settings": settings_for(pid)})
    if r["status"] == "denied" and "code" not in r:
        r["code"] = ERROR_CODES.get(pid, "unknown")
    if r.get("code"):
        r.setdefault("detail", r["how"])
    return r


def note_result(pid: str, ok: bool) -> None:
    """Another module saw first-hand that a capability worked or was refused (e.g. grim failed)."""
    if pid in _CHECKERS:
        _observed[pid] = "granted" if ok else "denied"


# ----------------------------------------------------------------- deep links and fixes
WIN_LINKS = {
    "mic": ("ms-settings:privacy-microphone", "Open microphone settings"),
    "notifications": ("ms-settings:notifications", "Open notification settings"),
}
DOCS = "https://github.com/Nicolaslahri/nimbus/blob/main/README.md"


def _install_cmd(pkg: str) -> str:
    if _which("pacman"):
        return f"sudo pacman -S {pkg}"
    if _which("apt-get"):
        return f"sudo apt install {pkg}"
    if _which("dnf"):
        return f"sudo dnf install {pkg}"
    return f"install {pkg} with your package manager"


def settings_for(pid: str, code: str | None = None) -> dict:
    """Where the user fixes a denied permission: {kind url|command|doc|none, target, label}."""
    if WIN:
        if pid in WIN_LINKS:
            uri, label = WIN_LINKS[pid]
            return {"kind": "url", "target": uri, "label": label}
        return {"kind": "none", "target": "", "label": ""}
    if pid == "mic":
        return {"kind": "command", "target": "pactl list short sources", "label": "Check your microphone"}
    if pid == "input_control":
        if code == "ydotool_missing" or (code is None and not _which("ydotool")):
            return {"kind": "command", "target": _install_cmd("ydotool"), "label": "Install ydotool"}
        rule = 'echo \'KERNEL=="uinput", GROUP="input", MODE="0660"\' | sudo tee /etc/udev/rules.d/80-uinput.rules && sudo usermod -aG input $USER'
        return {"kind": "command", "target": rule, "label": "Allow /dev/uinput"}
    if pid == "screen_capture":
        return {"kind": "command", "target": _install_cmd("xdg-desktop-portal"), "label": "Install a screenshot portal"}
    if pid == "notifications":
        return {"kind": "command", "target": _install_cmd("libnotify"), "label": "Install notify-send"}
    return {"kind": "none", "target": "", "label": ""}


def open_settings(pid: str) -> dict:
    """Windows: open the ms-settings page. Linux: only describe the fix (nothing is executed)."""
    chk = check(pid) if pid in _CHECKERS else {"code": None}
    st = settings_for(pid, chk.get("code"))
    opened = False
    if st["kind"] == "url" and WIN:
        opened = _open_uri(st["target"])
    return {"id": pid, **st, "opened": opened, "os": OS}


# ----------------------------------------------------------------- first-use hook and dismissals
def _state_path() -> str:
    return os.path.join(_config_dir(), "permissions.json")


def _load() -> dict:
    try:
        with open(_state_path(), encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_state_path()), exist_ok=True)
        with open(_state_path(), "w", encoding="utf-8") as f:
            json.dump(d, f)
    except OSError:
        pass


def dismissals(pid: str) -> int:
    return int(_load().get("dismissed", {}).get(pid, 0))


def needed(daemon, pid: str, for_: str = "") -> bool:
    """Call at the first use of a capability. Emits perm_needed once per launch when it is not granted."""
    if pid not in _CHECKERS:
        return False
    with _lock:
        if pid in _asked:
            return False
        _asked.add(pid)
    if dismissals(pid) >= 2 or check(pid)["status"] == "granted":
        return False
    daemon.emit("perm_needed", {"id": pid, "for": for_})
    return True


def _async(fn) -> None:
    if _SYNC:
        fn()
    else:
        threading.Thread(target=fn, daemon=True).start()


# ----------------------------------------------------------------- commands
def cmd_perm_check(daemon, payload) -> None:
    pid = str((payload or {}).get("id", ""))
    _async(lambda: daemon.emit("perm", check(pid)))


def cmd_perm_open_settings(daemon, payload) -> None:
    pid = str((payload or {}).get("id", ""))
    _async(lambda: daemon.emit("perm_settings", open_settings(pid)))


def cmd_perm_dismiss(daemon, payload) -> None:
    pid = str((payload or {}).get("id", ""))
    if pid not in _CHECKERS:
        return
    d = _load()
    d.setdefault("dismissed", {})[pid] = dismissals(pid) + 1
    _save(d)


COMMANDS = {
    "perm_check": cmd_perm_check,
    "perm_open_settings": cmd_perm_open_settings,
    "perm_dismiss": cmd_perm_dismiss,
}


def _setup_check(pid: str, label: str) -> dict:
    r = check(pid)
    status = {"granted": "ok", "denied": "fail", "unknown": "todo"}[r["status"]]
    if pid in OPTIONAL and status == "fail":
        status = "warn"
    fix = None
    if r["status"] != "granted":
        fix = {"label": label, "do": pid}  # setup_fix runs FIXES[pid]
    return {"status": status, "detail": r["how"], "fix": fix}


def _fix(pid: str):
    def fix(daemon) -> None:
        """setup_fix for this check: show (Linux) or open (Windows) where to fix it. Nothing runs with sudo."""
        daemon.emit("perm_settings", open_settings(pid))
    return fix


FIXES = {"input_control": _fix("input_control"), "screen_capture": _fix("screen_capture")}
CHECKS = {
    "input_control": lambda: _setup_check("input_control", "Show me how"),
    "screen_capture": lambda: _setup_check("screen_capture", "Show me how"),
}
