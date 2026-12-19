"""macOS adapter (groundwork): paths, screenshots, windows, clipboard, notifications, volume, opening things.

Everything shells out to tools that ship with macOS (screencapture, osascript, pbcopy, open, afplay), so there is no
extra dependency. This module is import-safe on every platform; nothing runs until a function is called. It has never
been run on a real Mac: see docs/MACOS.md for what is covered and what is a known gap. Anything not implemented
raises Unsupported (or returns an empty result for pure queries) so callers can fall back instead of crashing.
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys

MAC = sys.platform == "darwin"
HOME = os.path.expanduser("~")


class Unsupported(RuntimeError):
    """This feature has no macOS implementation yet."""


# ---------------------------------------------------------------- paths

def config_dir() -> str:
    return os.path.join(HOME, "Library", "Application Support", "nimbus")


def state_dir() -> str:
    return os.path.join(config_dir(), "state")


def log_path() -> str:
    return os.path.join(HOME, "Library", "Logs", "nimbus.log")


# ---------------------------------------------------------------- helpers

def _run(cmd: list[str], timeout: float = 10, input: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, timeout=timeout, input=input)


def applescript_quote(s: str) -> str:
    """A string literal for AppleScript: backslash and double quote are the only characters that need escaping."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def osa(script: str, timeout: float = 10) -> str:
    """Run AppleScript, return stdout stripped. Raises RuntimeError with osascript's message on failure."""
    p = _run(["osascript", "-e", script], timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError("osascript: " + p.stderr.decode(errors="replace").strip()[:300])
    return p.stdout.decode(errors="replace").strip()


# ---------------------------------------------------------------- screen

def grab_region(x: int, y: int, w: int, h: int):
    """A screen region as an RGB PIL image. screencapture -R takes points; Retina output is 2x pixels, so scale back."""
    from PIL import Image
    p = _run(["screencapture", "-x", "-t", "png", "-R", f"{x},{y},{w},{h}", "-"], timeout=15)
    # Older macOS cannot write to stdout ("-"): fall back to a temp file.
    if p.returncode != 0 or not p.stdout:
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            q = _run(["screencapture", "-x", "-t", "png", "-R", f"{x},{y},{w},{h}", path], timeout=15)
            if q.returncode != 0:
                raise RuntimeError("screencapture failed (grant Screen Recording permission to the terminal/app)")
            img = Image.open(path).convert("RGB")
            img.load()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
    else:
        img = Image.open(io.BytesIO(p.stdout)).convert("RGB")
    if img.size != (w, h) and w > 0 and h > 0:
        img = img.resize((w, h))
    return img


def screenshot_dir() -> str:
    """Where the system saves screenshots (defaults write com.apple.screencapture location), else ~/Desktop."""
    try:
        p = _run(["defaults", "read", "com.apple.screencapture", "location"], timeout=3)
        d = os.path.expanduser(p.stdout.decode().strip())
        if p.returncode == 0 and d and os.path.isdir(d):
            return d
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.join(HOME, "Desktop")


def main_display() -> tuple[str, int, int, int, int]:
    """(name, x, y, w, h) of the main display in points, from the bounds of the desktop via AppleScript."""
    out = osa('tell application "Finder" to get bounds of window of desktop')
    nums = [int(float(n)) for n in re.findall(r"-?\d+(?:\.\d+)?", out)]
    if len(nums) != 4:
        raise RuntimeError(f"bad desktop bounds {out!r}")
    x0, y0, x1, y1 = nums
    return ("main", x0, y0, x1 - x0, y1 - y0)


# ---------------------------------------------------------------- windows

_LIST_SCRIPT = r'''
set out to ""
tell application "System Events"
  repeat with p in (every process whose background only is false)
    set pname to name of p
    set pid to unix id of p
    set isFront to frontmost of p
    try
      repeat with w in (every window of p)
        try
          set {px, py} to position of w
          set {sw, sh} to size of w
          set wn to name of w
          if wn is missing value then set wn to ""
          set out to out & pid & tab & pname & tab & wn & tab & px & tab & py & tab & sw & tab & sh & tab & isFront & linefeed
        end try
      end repeat
    end try
  end repeat
end tell
return out
'''


def parse_windows(raw: str) -> list[dict]:
    """Parse the tab-separated osascript output into desktop.list_windows() dicts. Address is "pid:index"."""
    out: list[dict] = []
    seen: dict[str, int] = {}
    order = 0
    for line in raw.splitlines():
        f = line.split("\t")
        if len(f) < 8:
            continue
        pid, app, title = f[0], f[1], f[2]
        try:
            x, y, w, h = (int(float(v)) for v in f[3:7])
        except ValueError:
            continue
        idx = seen.get(pid, 0)
        seen[pid] = idx + 1
        front = f[7].strip().lower() == "true"
        out.append({"address": f"{pid}:{idx}", "class": app, "title": title, "at": [x, y], "size": [w, h],
                    "workspace": "1", "recent": 0 if front and idx == 0 else 1 + order})
        order += 1
    return out


def list_windows() -> list[dict]:
    """Needs the Accessibility permission; without it osascript errors and we return [] (a pure query)."""
    try:
        return parse_windows(osa(_LIST_SCRIPT, timeout=15))
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return []


def focus_window(address: str) -> None:
    pid, _, idx = str(address).partition(":")
    if not pid.isdigit():
        raise ValueError(f"bad window address {address!r}")
    n = int(idx) + 1 if idx.isdigit() else 1
    osa('tell application "System Events"\n'
        f'  set p to first process whose unix id is {int(pid)}\n'
        '  set frontmost of p to true\n'
        f'  try\n    perform action "AXRaise" of window {n} of p\n  end try\n'
        'end tell')


def close_front_window() -> None:
    osa('tell application "System Events" to keystroke "w" using command down')


def activate_app(name: str) -> None:
    osa(f'tell application {applescript_quote(name)} to activate')


# ---------------------------------------------------------------- opening things

_FOLDERS = {"downloads": "Downloads", "documents": "Documents", "desktop": "Desktop", "pictures": "Pictures",
            "photos": "Pictures", "music": "Music", "videos": "Movies", "movies": "Movies", "home": ""}
_ALIASES = {"browser": "Safari", "chrome": "Google Chrome", "terminal": "Terminal", "files": "Finder",
            "file manager": "Finder", "finder": "Finder", "settings": "System Settings", "code": "Visual Studio Code"}


def open_argv(target: str) -> list[str]:
    """argv for `open` that opens a URL, folder, path or app by name. ValueError when it is nothing we recognise."""
    t = target.strip().strip('"')
    low = t.lower().removesuffix(" folder").removeprefix("my ").strip()
    if "://" in t or re.match(r"^[\w-]+(\.[\w-]+)+(/\S*)?$", t):
        return ["open", t if "://" in t else "https://" + t]
    if low in _FOLDERS:
        return ["open", os.path.join(HOME, _FOLDERS[low]) if _FOLDERS[low] else HOME]
    if t.startswith(("/", "~/")):
        return ["open", os.path.expanduser(t)]
    if not t or t.startswith("-") or "\n" in t:
        raise ValueError(f"no app, folder or link called {t!r}")
    return ["open", "-a", _ALIASES.get(low, t)]


def open_command(target: str) -> str:
    """The same shell-string shape desktop.open_command returns on Linux (run through a shell)."""
    import shlex
    return shlex.join(open_argv(target))


# ---------------------------------------------------------------- clipboard, notifications, sound, volume

def clipboard_set(text: str) -> None:
    _run(["pbcopy"], input=text.encode("utf-8"))


def clipboard_get() -> str:
    return _run(["pbpaste"]).stdout.decode("utf-8", errors="replace")


def notify(title: str, body: str = "") -> None:
    osa(f'display notification {applescript_quote(body)} with title {applescript_quote(title)}')


def sound(path: str = "/System/Library/Sounds/Glass.aiff") -> None:
    subprocess.Popen(["afplay", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def volume_get() -> int:
    return int(osa("output volume of (get volume settings)") or 0)


def volume_set(pct: int) -> None:
    osa(f"set volume output volume {max(0, min(100, int(pct)))}")


def volume_mute(on: bool | None = None) -> None:
    if on is None:
        on = osa("output muted of (get volume settings)").lower() != "true"
    osa(f"set volume output muted {'true' if on else 'false'}")


def lock_screen() -> None:
    _run(["pmset", "displaysleepnow"])


def sleep_system() -> None:
    osa('tell application "System Events" to sleep')


# ---------------------------------------------------------------- media (gap)

def media_key(action: str) -> None:
    """Play/pause and track keys need an NX system-defined event (PyObjC / Quartz); not done yet."""
    if action in ("next", "previous", "playpause"):
        raise Unsupported("media keys on macOS need Quartz NX events (not implemented)")
    raise ValueError(action)


def media_sessions() -> list[dict]:
    return []  # TODO: MediaRemote is private API; Music/Spotify can be driven by AppleScript per app


# ---------------------------------------------------------------- gaps, for the debug report

GAPS = [
    "input: mouse and keyboard injection (needs Quartz CGEvent via pyobjc; Accessibility permission)",
    "media keys and now-playing sessions",
    "bluetooth, wifi, brightness, night light, Do Not Disturb toggles",
    "virtual desktops (Spaces) switching",
    "wake word / voice stack not validated",
]
