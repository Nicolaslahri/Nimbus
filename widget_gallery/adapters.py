"""Everything OS-specific the widgets need, behind small functions. Linux and Windows are supported; elsewhere
(macOS) each adapter either has a portable fallback (psutil, `open`) or raises Unsupported, which a provider shows
as a quiet "not available here" line instead of crashing.

Tests replace these functions (or `OS`) to exercise the Windows paths on Linux.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import webbrowser

if sys.platform.startswith("win"):
    OS = "windows"
elif sys.platform == "darwin":
    OS = "darwin"
else:
    OS = "linux"


class Unsupported(RuntimeError):
    """This adapter has nothing to offer on the current system."""


def config_dir() -> str:
    """Nimbus's config folder: %APPDATA%\\nimbus on Windows (the user profile), ~/.config/nimbus elsewhere."""
    home = os.path.expanduser("~")
    if OS == "windows":
        return os.path.join(os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"), "nimbus")
    if OS == "darwin":
        return os.path.join(home, ".config", "nimbus")
    return os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")), "nimbus")


def _psutil():
    try:
        import psutil
        return psutil
    except ImportError:
        return None


# ---------------------------------------------------------------- system monitor

def sysinfo() -> dict:
    """cpu %, ram used/total bytes, disk used/total bytes of the home drive, battery % (or None)."""
    ps = _psutil()
    home = os.path.expanduser("~")
    du = shutil.disk_usage(home)
    out = {"disk_used": du.used, "disk_total": du.total, "battery": None}
    if ps:
        m = ps.virtual_memory()
        out.update(cpu=round(ps.cpu_percent(interval=None)), ram_used=m.total - m.available, ram_total=m.total)
        try:
            b = ps.sensors_battery()
            out["battery"] = round(b.percent) if b else None
        except (AttributeError, OSError):
            pass
        return out
    if OS == "linux":  # no psutil: /proc is enough
        mem = dict((k, int(v)) for k, v in
                   (line.replace(":", "").split()[:2] for line in open("/proc/meminfo", encoding="utf-8").read().splitlines() if line.strip()))
        a, b = _proc_cpu(), None
        time.sleep(0.2)
        b = _proc_cpu()
        busy = (b[0] - a[0]) - (b[1] - a[1])
        out.update(cpu=round(100 * busy / max(1, b[0] - a[0])), ram_used=(mem["MemTotal"] - mem["MemAvailable"]) * 1024,
                   ram_total=mem["MemTotal"] * 1024)
        return out
    raise Unsupported("system monitor needs psutil on this system")


def _proc_cpu() -> tuple[int, int]:
    v = list(map(int, open("/proc/stat", encoding="utf-8").readline().split()[1:]))
    return sum(v), v[3] + v[4]


# ---------------------------------------------------------------- network counters

def net_counters() -> tuple[int, int]:
    """Total (bytes received, bytes sent) over every real network interface."""
    ps = _psutil()
    if ps:
        rx = tx = 0
        for name, c in ps.net_io_counters(pernic=True).items():
            if name == "lo" or name.lower().startswith(("loopback", "lo0")):
                continue
            rx, tx = rx + c.bytes_recv, tx + c.bytes_sent
        return rx, tx
    if OS == "linux":
        rx = tx = 0
        for line in open("/proc/net/dev", encoding="utf-8").read().splitlines()[2:]:
            name, _, rest = line.partition(":")
            if name.strip() == "lo":
                continue
            f = rest.split()
            rx, tx = rx + int(f[0]), tx + int(f[8])
        return rx, tx
    raise Unsupported("network speed needs psutil on this system")


# ---------------------------------------------------------------- media

def media_now() -> dict:
    """{title, artist, playing, pos, len} of the active player, or raises RuntimeError("nothing is playing")."""
    if OS not in ("linux", "windows"):
        raise Unsupported("now playing is not available on this system")
    import quick
    return quick.now_playing()["card"]


def media_control(what: str) -> None:
    """what: previous | next | toggle, sent to the active player."""
    if what not in ("previous", "next", "toggle"):
        raise ValueError(what)
    import quick
    if OS == "windows":
        import winsys
        p = quick._win_active(quick._win_players())
        if p:
            winsys.media_command(p["sid"], what)
        return
    if OS != "linux":
        raise Unsupported("media keys are not available on this system")
    p = quick._active_player()
    if p:
        method = {"previous": "Previous", "next": "Next", "toggle": "PlayPause"}[what]
        quick.sh("dbus-send", "--session", "--type=method_call", f"--dest={p}", "/org/mpris/MediaPlayer2",
                 f"org.mpris.MediaPlayer2.Player.{method}")


# ---------------------------------------------------------------- weather

def weather(where: str = "") -> dict:
    """Nimbus's own cached Open-Meteo lookup (no key). Returns the weather card dict."""
    import quick
    return quick.weather(where, "")["card"]


# ---------------------------------------------------------------- launcher

def launch(target: str) -> str:
    """Open an app, folder or link the way Nimbus's own "open ..." command does."""
    t = target.strip()
    if not t:
        raise ValueError("empty target")
    if "://" in t:  # a link: the browser, never a shell, and only web links (no ms-msdt:// style protocol handlers)
        if not t.lower().startswith(("http://", "https://")):
            raise ValueError("only http and https links can be opened from a widget")
        webbrowser.open(t)
        return t
    if any(c in t for c in "'\"`\n\r\0") or (OS == "windows" and any(c in t for c in "&|<>^%")):
        # Anything else ends up inside a shell command line (xdg-open '...' / start "" "..."): refuse what could break out.
        raise ValueError("that target has characters Nimbus will not pass to a shell")
    if OS == "darwin":
        path = os.path.expanduser(t)
        subprocess.Popen(["open", path] if os.path.exists(path) else ["open", "-a", t])
        return t
    import desktop
    cmd = desktop.open_command(t)
    desktop.hypr_exec(cmd)
    return cmd
