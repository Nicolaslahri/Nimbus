"""Logic for windows/bar.py that has no Qt in it, so it can be tested on any platform.

Start with Windows (the shortcut in the Start-up folder), the one-bar-at-a-time mutex that waits for an old bar
to leave after an update, and the bookkeeping that tells the daemon when the last drawing has been clicked away.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

ERROR_ALREADY_EXISTS = 183


# ---------------------------------------------------------------- Start with Windows

def startup_lnk(env=None) -> Path:
    """shell:startup\\Nimbus.lnk, the file windows\\install.ps1 writes."""
    env = os.environ if env is None else env
    base = env.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Nimbus.lnk"


def autostart_enabled(env=None) -> bool:
    return startup_lnk(env).exists()


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def shortcut_script(lnk: Path, target: str, args: str, workdir: str, icon: str | None) -> str:
    """The PowerShell that writes the shortcut (the same fields as install.ps1's Shortcut function)."""
    lines = [
        "$ws = New-Object -ComObject WScript.Shell",
        f"$s = $ws.CreateShortcut({_ps_quote(str(lnk))})",
        f"$s.TargetPath = {_ps_quote(target)}",
        f"$s.Arguments = {_ps_quote(args)}",
        f"$s.WorkingDirectory = {_ps_quote(workdir)}",
        "$s.Description = 'Nimbus desktop assistant'",
    ]
    if icon:
        lines.append(f"$s.IconLocation = {_ps_quote(icon)}")
    lines.append("$s.Save()")
    return "; ".join(lines)


def powershell_exe(env=None) -> str:
    """Windows PowerShell by full path (System32), so a lookalike earlier in PATH is never run; bare name as a fallback."""
    env = os.environ if env is None else env
    root = env.get("SystemRoot") or env.get("windir")
    if root:
        p = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if p.exists():
            return str(p)
    return "powershell"


def run_powershell(script: str, env=None, runner=subprocess.run, flags: int | None = None) -> bool:
    """Run a PowerShell script hidden; True only when it exits 0."""
    if flags is None:
        flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW; other platforms reject the argument
    try:
        r = runner([powershell_exe(env), "-NoProfile", "-NonInteractive", "-Command", script],
                   capture_output=True, timeout=30, creationflags=flags)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def set_autostart(on: bool, bar_py: Path, argv_extra: list[str], python: str, run: Callable[[str], bool],
                  env=None) -> bool:
    """Turn the Start-up shortcut on or off. `run(script)` executes PowerShell and says whether it worked.
    Returns the state afterwards (True = starts with Windows)."""
    lnk = startup_lnk(env)
    if not on:
        try:
            lnk.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            return lnk.exists()
        return False
    pyw = Path(python)
    if pyw.name.lower() == "python.exe" and (pyw.parent / "pythonw.exe").exists():
        pyw = pyw.parent / "pythonw.exe"   # no console window at sign-in
    args = " ".join(['"%s"' % bar_py] + [a for a in argv_extra if a == "--no-voice"])
    ico = bar_py.parent / "nimbus.ico"
    try:
        lnk.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    ok = run(shortcut_script(lnk, str(pyw), args, str(bar_py.parent.parent), str(ico) if ico.exists() else None))
    return bool(ok) and lnk.exists()   # a script that failed must not pass for success because an old shortcut is there


# ---------------------------------------------------------------- one bar at a time

def acquire_single_instance(create_mutex: Callable[[], int], last_error: Callable[[], int], wait_s: float = 0.0,
                            sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                            close: Callable[[int], object] | None = None) -> bool:
    """True when this process is the only bar. After an update the old bar is still shutting down while the new one
    starts, so a relaunched bar keeps asking for up to `wait_s` seconds instead of giving up on the first try."""
    deadline = clock() + max(0.0, wait_s)
    while True:
        handle = create_mutex()
        if last_error() != ERROR_ALREADY_EXISTS:
            return True
        if close and handle:   # holding a handle to the old bar's mutex would keep it alive after the old bar exits
            close(handle)
        if clock() >= deadline:
            return False
        sleep(0.25)


# ---------------------------------------------------------------- drawings the user clicks away

class DrawTracker:
    """Which drawings are on screen, fed from the daemon's "draw" events. The Linux bar tells the daemon
    ({"cmd": "draw_cleared"}) when the user clicks the last one away, so it stops thinking there is an overlay."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.lock = threading.Lock()

    def on_line(self, line: str) -> None:
        if '"draw"' not in line:
            return
        try:
            o = json.loads(line)
        except ValueError:
            return
        if o.get("ev") != "draw" or not isinstance(o.get("data"), dict):
            return
        d = o["data"]
        with self.lock:
            if d.get("clear"):
                self.ids.clear()
            elif d.get("id") is not None:
                self.ids.add(str(d["id"]))

    def gone(self, did: str, clicked: bool) -> bool:
        """One drawing left. True when the daemon should hear "draw_cleared" (a click took the last one)."""
        with self.lock:
            self.ids.discard(str(did))
            return clicked and not self.ids
