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


class ComShellLink:  # winfix-r4:lnk
    """IShellLinkW + IPersistFile through ctypes: every string is UTF-16, unlike WScript.Shell (ANSI: an emoji becomes
    "?" and U+201B becomes "'" in Arguments/WorkingDirectory). Windows only; raises OSError on any failed HRESULT."""

    CLSID = "{00021401-0000-0000-C000-000000000046}"
    IID_LINK = "{000214F9-0000-0000-C000-000000000046}"      # IShellLinkW
    IID_FILE = "{0000010B-0000-0000-C000-000000000046}"      # IPersistFile
    # vtable slots (IUnknown is 0..2)
    GET_PATH, GET_DESC, SET_DESC, GET_WD, SET_WD, GET_ARGS, SET_ARGS, SET_ICON, SET_PATH = 3, 6, 7, 8, 9, 10, 11, 17, 20
    LOAD, SAVE = 5, 6

    @staticmethod
    def _check(hr: int, what: str) -> None:
        if hr < 0:   # HRESULT failure
            raise OSError("%s failed (HRESULT 0x%08X)" % (what, hr & 0xFFFFFFFF))

    def _with_link(self, fn):
        import ctypes
        from ctypes import wintypes
        vp = ctypes.c_void_p

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

        ole32 = ctypes.OleDLL("ole32")
        hr = ole32.CoInitializeEx(None, 2)   # apartment; S_FALSE (already) and RPC_E_CHANGED_MODE both leave COM usable
        inited = hr in (0, 1)

        def guid(text):
            g = GUID()
            self._check(ole32.IIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g)), "IIDFromString")
            return g

        def method(ptr, slot, *argtypes):
            vtbl = ctypes.cast(ctypes.cast(ptr, ctypes.POINTER(vp))[0], ctypes.POINTER(vp))
            return ctypes.WINFUNCTYPE(ctypes.c_long, vp, *argtypes)(vtbl[slot])

        link, pf = vp(), vp()
        try:
            self._check(ole32.CoCreateInstance(ctypes.byref(guid(self.CLSID)), None, 1, ctypes.byref(guid(self.IID_LINK)),
                                               ctypes.byref(link)), "CoCreateInstance(ShellLink)")
            self._check(method(link, 0, ctypes.POINTER(GUID), ctypes.POINTER(vp))(
                link, ctypes.byref(guid(self.IID_FILE)), ctypes.byref(pf)), "QueryInterface(IPersistFile)")
            return fn(ctypes, method, link, pf)
        finally:
            for ptr in (pf, link):
                if ptr.value:
                    try:
                        method(ptr, 2)(ptr)   # Release (its HRESULT slot is really a ULONG; ignored)
                    except Exception:  # noqa: BLE001
                        pass
            if inited:
                ole32.CoUninitialize()

    def write(self, lnk: str, target: str, args: str, workdir: str, icon: str | None, description: str = "") -> None:
        def go(ctypes, method, link, pf):
            wp = ctypes.c_wchar_p
            self._check(method(link, self.SET_PATH, wp)(link, target), "SetPath")
            self._check(method(link, self.SET_ARGS, wp)(link, args), "SetArguments")
            self._check(method(link, self.SET_WD, wp)(link, workdir), "SetWorkingDirectory")
            if description:
                self._check(method(link, self.SET_DESC, wp)(link, description), "SetDescription")
            if icon:
                self._check(method(link, self.SET_ICON, wp, ctypes.c_int)(link, icon, 0), "SetIconLocation")
            self._check(method(pf, self.SAVE, wp, ctypes.c_int)(pf, lnk, 1), "IPersistFile.Save")
        self._with_link(go)

    def read(self, lnk: str) -> tuple[str, str, str]:
        """(target, arguments, working directory) as stored in the file."""
        def go(ctypes, method, link, pf):
            wp = ctypes.c_wchar_p
            self._check(method(pf, self.LOAD, wp, ctypes.c_ulong)(pf, lnk, 0), "IPersistFile.Load")
            out = []
            for slot, extra in ((self.GET_PATH, True), (self.GET_ARGS, False), (self.GET_WD, False)):
                buf = ctypes.create_unicode_buffer(32768)
                if extra:   # GetPath(psz, cch, WIN32_FIND_DATAW*, flags): SLGP_RAWPATH = 4, no expansion
                    fn = method(link, slot, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong)
                    self._check(fn(link, ctypes.cast(buf, ctypes.c_void_p), 32768, None, 4), "GetPath")
                else:
                    fn = method(link, slot, ctypes.c_void_p, ctypes.c_int)
                    self._check(fn(link, ctypes.cast(buf, ctypes.c_void_p), 32768), "GetArguments/GetWorkingDirectory")
                out.append(buf.value)
            return tuple(out)
        return self._with_link(go)


def _backend():  # winfix-r4:lnk  (tests replace this with a fake)
    return ComShellLink()


def _norm(p: str) -> str:
    import ntpath
    return ntpath.normcase(ntpath.normpath(p)) if p else ""


def set_autostart(on: bool, bar_py: Path, argv_extra: list[str], python: str, run: Callable[[str], bool] | None = None,
                  env=None, com=None) -> bool:
    """Turn the Start-up shortcut on or off. The shortcut is written with IShellLinkW (UTF-16) and read back: target,
    arguments and working directory must all match, else the file is removed and False is returned.
    `run` is kept for callers; it is no longer used. Returns the state afterwards (True = starts with Windows)."""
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
    workdir = str(bar_py.parent.parent)
    try:
        lnk.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    try:   # winfix-r4:lnk
        com = com or _backend()
        com.write(str(lnk), str(pyw), args, workdir, str(ico) if ico.exists() else None, "Nimbus desktop assistant")
        got = com.read(str(lnk))
        good = (_norm(got[0]) == _norm(str(pyw)) and got[1] == args and _norm(got[2]) == _norm(workdir))
    except Exception:  # noqa: BLE001  COM unavailable or a failed HRESULT: no shortcut we cannot vouch for
        good = False
    if not good:
        try:
            lnk.unlink()
        except OSError:
            pass
        return False
    return lnk.exists()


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


# ---------------------------------------------------------------- keep a window on a monitor's work area

def clamp_to_work_area(x: int, y: int, w: int, h: int, areas, top_margin: int = 0,
                       keep_bottom: bool = False):
    """(x, y) for a w x h window so it sits inside the work area it mostly overlaps.

    areas: [(ax, ay, aw, ah), ...] the monitors' work areas (any of them may have a negative
    origin, e.g. a laptop panel above the main screen). A window that overlaps none goes to
    the first area. top_margin keeps room above the window for its title bar. A window taller
    or wider than the area is pinned to the top-left (title bar reachable), or to the bottom
    when keep_bottom is set (the bar keeps its orb row on screen)."""
    areas = [tuple(int(v) for v in a) for a in areas if a]
    if not areas:
        return int(x), int(y)
    x, y, w, h = int(x), int(y), int(w), int(h)

    def overlap(a):
        ax, ay, aw, ah = a
        ow = min(x + w, ax + aw) - max(x, ax)
        oh = min(y + h, ay + ah) - max(y, ay)
        return ow * oh if ow > 0 and oh > 0 else 0

    ax, ay, aw, ah = max(areas, key=overlap) if any(overlap(a) for a in areas) else areas[0]
    lo_x, hi_x = ax, ax + aw - w
    lo_y, hi_y = ay + top_margin, ay + ah - h
    nx = lo_x if hi_x < lo_x else min(max(x, lo_x), hi_x)
    if hi_y < lo_y:
        ny = hi_y if keep_bottom else lo_y
    else:
        ny = min(max(y, lo_y), hi_y)
    return nx, ny


def center_in_area(area, w: int, h: int, top_margin: int = 0):
    """(x, y) centring a w x h window in one monitor's work area (ax, ay, aw, ah), clamped inside it."""
    ax, ay, aw, ah = (int(v) for v in area)
    x, y = ax + (aw - int(w)) // 2, ay + (ah - int(h)) // 2
    return clamp_to_work_area(x, y, w, h, [(ax, ay, aw, ah)], top_margin=top_margin)


# ---------------------------------------------------------------- the orb may sit off the window's middle

def _rect_distance(area, px: float, py: float) -> float:
    ax, ay, aw, ah = area
    dx = max(ax - px, 0, px - (ax + aw))
    dy = max(ay - py, 0, py - (ay + ah))
    return (dx * dx + dy * dy) ** 0.5


def _contains(area, px: float, py: float) -> bool:
    ax, ay, aw, ah = area
    return ax <= px < ax + aw and ay <= py < ay + ah


def pick_area(areas, cx: float, cy: float, cursor=None):
    """The work area a dropped orb belongs to: the monitor under the cursor, else the one holding the orb centre,
    else the nearest one. Never another monitor just because the drop was past an edge."""
    areas = [tuple(int(v) for v in a) for a in areas if a]
    if not areas:
        return None
    for pt in ((cursor,) if cursor else ()) + ((cx, cy),):
        for a in areas:
            if _contains(a, pt[0], pt[1]):
                return a
    ref = cursor or (cx, cy)
    return min(areas, key=lambda a: _rect_distance(a, ref[0], ref[1]))


def plan_orb_window(cx: float, cy: float, areas, win_w: int, win_h: int, inset: int, radius: float, cursor=None,
                    centred: bool = False):
    """Where a win_w x win_h bar window goes so the orb centre lands at (cx, cy), and where the orb is in it.

    The window always stays inside one monitor's work area; the orb may leave the window's middle (and its bottom
    edge), so its centre reaches radius + 12 px from any edge of that work area, the corners included. In the top half
    the window hangs from the top edge (top=True) and the bar and cards open downward, otherwise upward.
    Returns dict: x, y (window), cx, cy (orb centre, clamped), ox, oy (orb centre in the window), top, area,
    dx (ox - win_w / 2), dy (oy - inset from the bar-side edge: 0 at the default spot). centred=True keeps the orb in
    the window's middle at the bottom (dx = dy = 0, top=False)."""
    area = pick_area(areas, cx, cy, cursor)
    if area is None:
        area = (0, 0, win_w, win_h)
    ax, ay, aw, ah = area
    m = radius + 12
    cx = min(max(cx, ax + m), max(ax + m, ax + aw - m))
    cy = min(max(cy, ay + m), max(ay + m, ay + ah - m))
    top = cy < ay + ah / 2
    lo_x, hi_x = ax, ax + aw - win_w
    x = ax if hi_x < lo_x else min(max(round(cx - win_w / 2), lo_x), hi_x)
    lo_y, hi_y = ay, ay + ah - win_h
    want = round(cy - inset) if top else round(cy + inset - win_h)
    if hi_y < lo_y:
        y = lo_y if top else hi_y
    else:
        y = min(max(want, lo_y), hi_y)
    if centred:   # the old small orb is fixed in the window's middle, bottom: the window follows it, nothing is off-centre
        top = False
        y = hi_y if hi_y < lo_y else min(max(round(cy + inset - win_h), lo_y), hi_y)
        cx, cy = x + win_w / 2, y + win_h - inset
    ox, oy = cx - x, cy - y
    return {"x": int(x), "y": int(y), "cx": cx, "cy": cy, "ox": ox, "oy": oy, "top": top, "area": area,
            "dx": ox - win_w / 2, "dy": (oy - inset) if top else (oy - (win_h - inset))}


# ---------------------------------------------------------------- bloom: one see-through window over a monitor's work area

def clamp_orb(area, cx: float, cy: float, radius: float, margin: float = 12.0):
    """The orb centre (cx, cy) pulled inside a work area (ax, ay, aw, ah) so its whole disc stays on it."""
    ax, ay, aw, ah = (float(v) for v in area)
    m = float(radius) + margin
    lo_x, hi_x = ax + m, ax + aw - m
    lo_y, hi_y = ay + m, ay + ah - m
    return (ax + aw / 2 if hi_x < lo_x else min(max(cx, lo_x), hi_x),
            ay + ah / 2 if hi_y < lo_y else min(max(cy, lo_y), hi_y))


def plan_bloom(areas, orb=None, radius: float = 24.0, cursor=None):
    """The bloom window and where the orb sits in it.

    areas: every monitor's work area (x, y, w, h), Qt logical pixels. orb: the orb centre in desktop pixels, or None
    (never placed: the first area, the main screen's, with the orb at its default spot). The window IS the chosen work
    area (frameless, see-through, click-through except the hit rectangles), so it never covers the taskbar. The monitor
    is the one under the cursor, else the one holding the orb, else the nearest (pick_area): never another monitor
    just because a drop ended past an edge.
    Returns {"area": (x, y, w, h), "home": (hx, hy) | None, "orb": (cx, cy) | None}: home is the orb centre in window
    coordinates (None = the stage's default spot, bottom centre), orb the same in desktop pixels."""
    areas = [tuple(int(v) for v in a) for a in areas if a]
    if not areas:
        return {"area": (0, 0, 1280, 720), "home": None, "orb": None}
    if orb is None:
        return {"area": areas[0], "home": None, "orb": None}
    area = pick_area(areas, orb[0], orb[1], cursor)
    cx, cy = clamp_orb(area, orb[0], orb[1], radius)
    return {"area": area, "home": (cx - area[0], cy - area[1]), "orb": (cx, cy)}


def orb_from_position(d: dict | None):
    """The saved orb centre in desktop pixels from position.json. New files hold cx / cy; an old (pre-bloom) file held
    the window's x / y and, when the orb was off the default spot, its place in the window (ox / oy)."""
    if not isinstance(d, dict):
        return None
    try:
        if "cx" in d and "cy" in d:
            return float(d["cx"]), float(d["cy"])
        if "x" in d and "y" in d:
            if "ox" in d and "oy" in d:
                return float(d["x"]) + float(d["ox"]), float(d["y"]) + float(d["oy"])
            return float(d["x"]) + 760 / 2, float(d["y"]) + 700 - 84
    except (TypeError, ValueError):
        return None
    return None


WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20


def set_no_activate(user32, hwnd: int, on: bool) -> bool:
    """Windows: add or remove WS_EX_NOACTIVATE on a window, so a click on the orb does not take the keyboard away from
    the user's app, but a typing pill can have it. `user32` has GetWindowLongPtrW / SetWindowLongPtrW. Returns whether
    the style changed."""
    if not hwnd:
        return False
    cur = int(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)) & 0xFFFFFFFF
    want = (cur | WS_EX_NOACTIVATE) if on else (cur & ~WS_EX_NOACTIVATE)
    if want == cur:
        return False
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    return True
