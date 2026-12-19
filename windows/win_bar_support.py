"""Logic for windows/bar.py that has no Qt in it, so it can be tested on any platform.

Start with Windows (the shortcut in the Start-up folder), the one-bar-at-a-time mutex that waits for an old bar
to leave after an update, and the bookkeeping that tells the daemon when the last drawing has been clicked away.
"""
from __future__ import annotations

import json
import os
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
    sfx = ""   # winfix-r2:bar-install  (a NIMBUS_DATA install has its own shortcut: Nimbus-<hash>.lnk)
    if env.get("NIMBUS_DATA"):
        import win_proc
        sfx = win_proc.instance_suffix(env["NIMBUS_DATA"])
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / ("Nimbus%s.lnk" % sfx)


def autostart_enabled(env=None) -> bool:
    return startup_lnk(env).exists()


try:  # winfix-r2:quoting  (bar.py imports this module before it puts the repo root on sys.path)
    from win_ps import ps_quote as _ps_quote
except ImportError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from win_ps import ps_quote as _ps_quote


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
    # winfix-r2:... winfix-r3:misc  WScript.Shell saves ANSI: an emoji or U+2019 in the path becomes "?" and Save() still
    # succeeds. Read the target back; a shortcut that points somewhere else is worse than none.
    if not ok or not lnk.exists():
        return False
    if not _lnk_points_at(lnk, str(pyw)):
        try:
            lnk.unlink()
        except OSError:
            pass
        return False
    return True


def _lnk_points_at(lnk: Path, want: str) -> bool:  # winfix-r3:misc
    """False only when the saved shortcut parses and its target differs from `want` (unparseable = cannot tell)."""
    try:
        import ntpath
        sys_path_fix = str(Path(__file__).resolve().parent.parent)
        import sys
        if sys_path_fix not in sys.path:
            sys.path.insert(0, sys_path_fix)
        import win_files
        got = win_files.lnk_target(str(lnk))
    except Exception:  # noqa: BLE001
        return True
    if got is None:
        return True
    return ntpath.normcase(ntpath.normpath(got)) == ntpath.normcase(ntpath.normpath(want))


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
