"""Windows window management for Nimbus: list, focus, snap, move between monitors, virtual desktop info.

Everything that touches Win32 sits behind _api(), built on first use, so importing this module on Linux is free and
tests can swap _api() for a fake. The geometry (snap regions, moving between monitors) is plain Python and runs
anywhere. Not yet tried on a real Windows machine.
"""
from __future__ import annotations

import os
import re
import time

# Windows that belong to the shell, not to the user's work.
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd", "NotifyIconOverflowWindow",
                 "XamlExplorerHostIslandWindow", "TopLevelWindowForOverflowXamlIsland"}

# What people call things, mapped to the program names Windows gives them (no extension, lower case, letters+digits).
APP_ALIASES = {
    "terminal": ("windowsterminal", "wt", "cmd", "powershell", "pwsh", "conhost", "openconsole", "alacritty",
                 "wezterm", "ghostty", "kitty"),
    "console": ("cmd", "powershell", "pwsh", "conhost"),
    "shell": ("powershell", "pwsh", "cmd", "windowsterminal"),
    "powershell": ("powershell", "pwsh"),
    "browser": ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "zen", "arc"),
    "chrome": ("chrome", "googlechrome"),
    "edge": ("msedge", "microsoftedge"),
    "files": ("explorer", "fileexplorer", "files", "totalcmd", "doublecmd"),
    "explorer": ("explorer", "fileexplorer"),
    "fileexplorer": ("explorer",),
    "filemanager": ("explorer", "files"),
    "folder": ("explorer",),
    "code": ("code", "vscodium", "cursor", "windsurf"),
    "vscode": ("code",),
    "editor": ("code", "notepad", "notepad++", "sublimetext", "cursor"),
    "notepad": ("notepad", "notepad++"),
    "calculator": ("calculator", "calculatorapp", "calc"),
    "settings": ("systemsettings", "settings"),
    "taskmanager": ("taskmgr",),
    "word": ("winword",),
    "excel": ("excel",),
    "powerpoint": ("powerpnt",),
    "outlook": ("outlook", "olk"),
    "teams": ("teams", "msteams", "ms-teams"),
    "music": ("spotify", "applemusic", "itunes", "musicbee", "vlc"),
    "video": ("vlc", "mpv", "potplayer", "mpc-hc"),
    "photoshop": ("photoshop",),
    "premiere": ("adobe premiere pro", "premiere"),
}

# UWP apps all live in this host process: for them the title is the better name.
_FRAME_HOST = {"applicationframehost"}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def aliases_for(want: str) -> tuple[str, ...]:
    """The program names a spoken app name can mean on Windows (the name itself comes first)."""
    return (want,) + tuple(dict.fromkeys(n for n in map(_norm, APP_ALIASES.get(want, ())) if n and n != want))


def app_name(exe: str, cls: str, title: str) -> str:
    """The name to show for a window: the program ('chrome', 'code'), the title for UWP frame windows, else the class."""
    stem = _norm(exe.lower().removesuffix(".exe"))
    if stem and stem not in _FRAME_HOST:
        return exe.lower().removesuffix(".exe")
    if stem in _FRAME_HOST and title:
        return title
    return cls


# ---------------------------------------------------------------- geometry (pure)

SNAP_NAMES = {
    "left": "left", "right": "right", "top": "top", "bottom": "bottom", "upper": "top", "lower": "bottom",
    "topleft": "topleft", "upperleft": "topleft", "topright": "topright", "upperright": "topright",
    "bottomleft": "bottomleft", "lowerleft": "bottomleft", "bottomright": "bottomright", "lowerright": "bottomright",
    "center": "center", "centre": "center", "middle": "center", "full": "full", "whole": "full", "all": "full",
    "lefthalf": "left", "righthalf": "right", "tophalf": "top", "bottomhalf": "bottom",
    "leftthird": "leftthird", "centerthird": "centerthird", "rightthird": "rightthird",
    "lefttwothirds": "lefttwothirds", "righttwothirds": "righttwothirds",
}


def snap_name(text: str) -> str:
    """'top left' / 'upper-left corner' / 'left half' -> 'topleft'. '' if it names no region."""
    t = re.sub(r"\b(?:the|of|screen|monitor|half|side|corner|part|a)\b", " ", text.lower())
    return SNAP_NAMES.get(_norm(t), "")


def snap_rect(work: tuple[int, int, int, int], region: str) -> tuple[int, int, int, int]:
    """(x, y, w, h) of a region of the work area (x, y, w, h) that excludes the taskbar."""
    x, y, w, h = work
    hw, hh = w // 2, h // 2
    t = w // 3
    table = {
        "left": (x, y, hw, h), "right": (x + hw, y, w - hw, h),
        "top": (x, y, w, hh), "bottom": (x, y + hh, w, h - hh),
        "topleft": (x, y, hw, hh), "topright": (x + hw, y, w - hw, hh),
        "bottomleft": (x, y + hh, hw, h - hh), "bottomright": (x + hw, y + hh, w - hw, h - hh),
        "leftthird": (x, y, t, h), "centerthird": (x + t, y, t, h), "rightthird": (x + 2 * t, y, w - 2 * t, h),
        "lefttwothirds": (x, y, w - t, h), "righttwothirds": (x + t, y, w - t, h),
        "full": (x, y, w, h),
        # centre: 70 % of the area, which is roomy without being a maximised window
        "center": (x + w * 15 // 100, y + h * 15 // 100, w * 70 // 100, h * 70 // 100),
    }
    if region not in table:
        raise ValueError(f"unknown screen region {region!r}")
    return table[region]


def relocate(rect: tuple[int, int, int, int], src: tuple[int, int, int, int],
             dst: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Put a window on another monitor keeping its relative place and size (shrunk to fit a smaller work area)."""
    rx, ry, rw, rh = rect
    sx, sy, sw, sh = src
    dx, dy, dw, dh = dst
    nw, nh = min(rw, dw), min(rh, dh)
    fx = (rx - sx) / max(1, sw - rw) if sw > rw else 0.0
    fy = (ry - sy) / max(1, sh - rh) if sh > rh else 0.0
    nx = dx + round(min(1.0, max(0.0, fx)) * (dw - nw))
    ny = dy + round(min(1.0, max(0.0, fy)) * (dh - nh))
    return nx, ny, nw, nh


def next_monitor(works: list[tuple[int, int, int, int]], current: int, step: int = 1) -> int:
    """Index of the neighbouring monitor in left-to-right, top-to-bottom order, wrapping around."""
    order = sorted(range(len(works)), key=lambda i: (works[i][0], works[i][1]))
    return order[(order.index(current) + step) % len(order)]


# ---------------------------------------------------------------- Win32

_A = None


def _api():
    """user32 / kernel32 / dwmapi with explicit argument types, built once (64-bit handles break without them)."""
    global _A
    if _A is not None:
        return _A
    import ctypes
    import types
    from ctypes import wintypes as w
    try:  # per-monitor DPI awareness, set before the first window query so rectangles are physical pixels
        import desktop
        desktop._win()
    except Exception:  # noqa: BLE001
        pass
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    dwm = ctypes.WinDLL("dwmapi")
    P = ctypes.c_void_p

    def sig(fn, args, res):
        fn.argtypes, fn.restype = args, res

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT), ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
    EnumProc = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    MonProc = ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
    sig(u.EnumWindows, [EnumProc, w.LPARAM], w.BOOL)
    sig(u.IsWindowVisible, [w.HWND], w.BOOL)
    sig(u.IsWindow, [w.HWND], w.BOOL)
    sig(u.IsIconic, [w.HWND], w.BOOL)
    sig(u.IsZoomed, [w.HWND], w.BOOL)
    sig(u.GetWindowTextLengthW, [w.HWND], ctypes.c_int)
    sig(u.GetWindowTextW, [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int)
    sig(u.GetClassNameW, [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int)
    sig(u.GetWindowRect, [w.HWND, ctypes.POINTER(w.RECT)], w.BOOL)
    sig(u.GetWindowLongW, [w.HWND, ctypes.c_int], w.LONG)
    sig(u.GetWindowThreadProcessId, [w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD)
    sig(u.GetForegroundWindow, [], w.HWND)
    sig(u.SetForegroundWindow, [w.HWND], w.BOOL)
    sig(u.BringWindowToTop, [w.HWND], w.BOOL)
    sig(u.ShowWindow, [w.HWND, ctypes.c_int], w.BOOL)
    sig(u.SetWindowPos, [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.UINT], w.BOOL)
    sig(u.AttachThreadInput, [w.DWORD, w.DWORD, w.BOOL], w.BOOL)
    sig(u.MonitorFromWindow, [w.HWND, w.DWORD], w.HANDLE)
    sig(u.GetMonitorInfoW, [w.HANDLE, ctypes.POINTER(MONITORINFO)], w.BOOL)
    sig(u.EnumDisplayMonitors, [w.HDC, ctypes.POINTER(w.RECT), MonProc, w.LPARAM], w.BOOL)
    sig(u.keybd_event, [w.BYTE, w.BYTE, w.DWORD, P], None)
    sig(k.GetCurrentThreadId, [], w.DWORD)
    sig(k.OpenProcess, [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
    sig(k.CloseHandle, [w.HANDLE], w.BOOL)
    sig(k.QueryFullProcessImageNameW, [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)], w.BOOL)
    sig(dwm.DwmGetWindowAttribute, [w.HWND, w.DWORD, P, w.DWORD], ctypes.c_long)
    _A = types.SimpleNamespace(ctypes=ctypes, w=w, u=u, k=k, dwm=dwm, EnumProc=EnumProc, MonProc=MonProc,
                               MONITORINFO=MONITORINFO)
    return _A


# ---------------------------------------------------------------- program names, cached

_exe_cache: dict[int, tuple[float, str]] = {}
_EXE_TTL = 60.0


def exe_of_pid(pid: int, now: float | None = None) -> str:
    """'chrome.exe' for a process id ('' when Windows will not say). Cached: a window list asks for every window."""
    now = time.monotonic() if now is None else now
    hit = _exe_cache.get(pid)
    if hit and now - hit[0] < _EXE_TTL:
        return hit[1]
    a = _api()
    name = ""
    h = a.k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = a.ctypes.create_unicode_buffer(1024)
            size = a.w.DWORD(1024)
            if a.k.QueryFullProcessImageNameW(h, 0, buf, a.ctypes.byref(size)):
                name = os.path.basename(buf.value.replace("\\", "/"))
        finally:
            a.k.CloseHandle(h)
    if len(_exe_cache) > 512:
        _exe_cache.clear()
    _exe_cache[pid] = (now, name)
    return name


def window_pid(hwnd: int) -> int:
    a = _api()
    pid = a.w.DWORD(0)
    a.u.GetWindowThreadProcessId(hwnd, a.ctypes.byref(pid))
    return pid.value


# ---------------------------------------------------------------- virtual desktops

_desk_cache = (0.0, None)


def current_desktop(max_age: float = 1.0) -> int | None:
    """The number (1-based) of the virtual desktop in front, or None when pyvda or this Windows build says no."""
    global _desk_cache
    now = time.monotonic()
    if now - _desk_cache[0] < max_age:
        return _desk_cache[1]
    n = None
    try:
        try:  # pyvda talks COM, which every thread must join first (nimbusd calls from worker threads)
            import comtypes
            comtypes.CoInitialize()
        except Exception:  # noqa: BLE001  already joined, or comtypes missing
            pass
        from pyvda import VirtualDesktop
        n = int(VirtualDesktop.current().number)
    except Exception:  # noqa: BLE001
        n = None
    _desk_cache = (now, n)
    return n


def desktop_count() -> int | None:
    try:
        from pyvda import get_virtual_desktops
        return len(get_virtual_desktops())
    except Exception:  # noqa: BLE001
        return None


def _com_init() -> None:
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:  # noqa: BLE001  already joined, or comtypes missing
        pass


def window_desktop(hwnd: int) -> int | None:  # winfix-r2:windows-desktops
    """The number (1-based) of the virtual desktop a window lives on, or None when pyvda cannot say."""
    try:
        _com_init()
        from pyvda import AppView
        return int(AppView(int(hwnd)).desktop.number)
    except Exception:  # noqa: BLE001
        return None


def move_to_desktop(hwnd: int, n: int, follow: bool = False) -> str:  # winfix-r2:windows-desktops
    """Move a window to virtual desktop N (made if missing) and check it really got there. The user stays on the
    desktop they were on unless `follow`. Raises RuntimeError when the window did not end up on N."""
    try:
        _com_init()
        from pyvda import AppView, VirtualDesktop, get_virtual_desktops
        before = current_desktop(0)
        while len(get_virtual_desktops()) < n:
            VirtualDesktop.create()
        AppView(int(hwnd)).move(VirtualDesktop(n))
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"could not move the window to desktop {n}: {e}") from e
    now = window_desktop(hwnd)
    if now is not None and now != n:
        raise RuntimeError(f"the window is still on desktop {now}, not {n}")
    if follow:
        switch_desktop(n)
    else:
        after = current_desktop(0)
        if before and after and after != before:  # some builds follow a moved window: put the user back
            switch_desktop(before)
    return f"Moved to desktop {n}" + (" and switched there" if follow else "")


def switch_desktop(n: int) -> str:  # winfix-r2:windows-desktops
    """Go to virtual desktop N (made if missing) and check that it is the one in front."""
    import desktop
    r = desktop._win_switch_desktop(n)
    if r != "ok":
        raise RuntimeError(str(r).removeprefix("FAILED: "))
    now = current_desktop(0)
    if now is not None and now != n:
        raise RuntimeError(f"still on desktop {now}, could not switch to {n}")
    return f"Desktop {n}"


# ---------------------------------------------------------------- windows

_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW, _WS_EX_APPWINDOW, _WS_EX_NOACTIVATE = 0x80, 0x40000, 0x08000000
_DWMWA_EXTENDED_FRAME_BOUNDS, _DWMWA_CLOAKED = 9, 14


def _text(a, fn, hwnd, n):
    buf = a.ctypes.create_unicode_buffer(n)
    fn(hwnd, buf, n)
    return buf.value


def _rect(a, hwnd) -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of what the user sees: Windows 10/11 add ~7 px of invisible border to GetWindowRect."""
    r = a.w.RECT()
    if a.dwm.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, a.ctypes.byref(r), a.ctypes.sizeof(r)) == 0 \
            and r.right > r.left:
        return r.left, r.top, r.right, r.bottom
    a.u.GetWindowRect(hwnd, a.ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def list_windows(include_minimized: bool = False, all_desktops: bool = False) -> list[dict]:
    """Top-level windows the user can see, front to back. `recent` is 0 for the one in front. With
    include_minimized the minimised ones are listed too (at 0,0 / 0x0) so "open X" can find and restore them.
    With all_desktops the windows on other virtual desktops (cloaked by the shell) are listed too, with their own
    desktop number in `workspace`."""
    a = _api()
    fg = a.u.GetForegroundWindow()
    try:   # winfix-r5: a Store app's foreground window can be its child (CoreWindow); the top-level frame is the one listed
        a.u.GetAncestor.argtypes = [a.w.HWND, a.w.UINT]
        a.u.GetAncestor.restype = a.w.HWND
        fg = a.u.GetAncestor(fg, 2) or fg   # GA_ROOT
    except Exception:  # noqa: BLE001
        pass
    desk = current_desktop()
    out: list[dict] = []
    cloaked = a.ctypes.c_int(0)

    def cb(hwnd, _):
        try:
            if not a.u.IsWindowVisible(hwnd) or not a.u.GetWindowTextLengthW(hwnd):
                return True
            icon = bool(a.u.IsIconic(hwnd))
            if icon and not include_minimized:
                return True
            cloaked.value = 0  # on another virtual desktop, or a suspended UWP shell window: not on screen
            a.dwm.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, a.ctypes.byref(cloaked), 4)
            wdesk = desk
            if cloaked.value:
                if not all_desktops:
                    return True
                wdesk = window_desktop(hwnd)  # winfix-r2:windows-desktops
                if wdesk is None or wdesk == desk:  # no answer, or a suspended UWP shell window on this desktop
                    return True
            ex = a.u.GetWindowLongW(hwnd, _GWL_EXSTYLE)
            if ex & _WS_EX_TOOLWINDOW and not ex & _WS_EX_APPWINDOW:  # floating palettes, tooltips, overlays
                return True
            cls = _text(a, a.u.GetClassNameW, hwnd, 256)
            if cls in SHELL_CLASSES:
                return True
            if icon:
                at, size = [0, 0], [0, 0]
            else:
                l, t, r, b = _rect(a, hwnd)
                if r - l <= 0 or b - t <= 0:
                    return True
                at, size = [l, t], [r - l, b - t]
            title = _text(a, a.u.GetWindowTextW, hwnd, 512)
            pid = window_pid(hwnd)
            exe = exe_of_pid(pid)
            # EnumWindows walks top to bottom, so the order is a usable "how recently in front".
            out.append({"address": str(int(hwnd or 0)), "class": cls, "title": title, "at": at, "size": size,
                        "workspace": str(wdesk) if wdesk else "", "app": app_name(exe, cls, title), "exe": exe,
                        "pid": pid, "minimized": icon, "maximized": bool(a.u.IsZoomed(hwnd)),
                        "recent": 0 if hwnd == fg else min(99, 1 + len(out))})
        except Exception:  # noqa: BLE001  an exception escaping a ctypes callback returns FALSE and ends the walk
            pass
        return True
    a.u.EnumWindows(a.EnumProc(cb), 0)
    return out


def find_window(target: str, include_minimized: bool = True, skip_pids: set[int] | None = None,
                all_desktops: bool = False) -> dict | None:
    """Best window for a spoken app name: program name (exact beats partial), then class, then title."""
    want = _norm(target)
    if not want:
        return None
    wants = aliases_for(want)
    best = None
    for w in (list_windows(include_minimized, True) if all_desktops else list_windows(include_minimized)):
        if skip_pids and w.get("pid") in skip_pids:
            continue
        exe = _norm(w.get("exe", "").lower().removesuffix(".exe"))
        cls, title = _norm(w.get("class", "")), _norm(w.get("title", ""))
        if exe and exe in wants:
            score = 4 if exe == want else 3
        elif want in exe or want in cls:
            score = 2
        elif want in title:
            score = 1
        else:
            continue
        key = (score, -w.get("recent", 99))
        if best is None or key > best[0]:
            best = (key, w)
    return best[1] if best else None


def focus(hwnd: int) -> bool:
    """Bring a window to the front and give it the keyboard. Windows refuses SetForegroundWindow from a process that
    is not in front (the taskbar button just flashes), so: restore if minimised, try plainly, then borrow the front
    window's input queue, then tap Alt (which lifts the lock). True if the window is in front afterwards."""
    a = _api()
    if not a.u.IsWindow(hwnd):
        return False
    if a.u.IsIconic(hwnd):
        a.u.ShowWindow(hwnd, 9)  # SW_RESTORE; a maximised window that was minimised comes back maximised
    if a.u.SetForegroundWindow(hwnd) and a.u.GetForegroundWindow() == hwnd:
        return True
    front = a.u.GetForegroundWindow()
    if front:
        me = a.k.GetCurrentThreadId()
        theirs = a.u.GetWindowThreadProcessId(front, None)
        attached = bool(theirs and theirs != me and a.u.AttachThreadInput(me, theirs, True))
        try:
            a.u.BringWindowToTop(hwnd)
            a.u.SetForegroundWindow(hwnd)
        finally:
            if attached:
                a.u.AttachThreadInput(me, theirs, False)
        if a.u.GetForegroundWindow() == hwnd:
            return True
    a.u.keybd_event(0x12, 0, 0, None)  # Alt down / up
    a.u.keybd_event(0x12, 0, 2, None)
    a.u.SetForegroundWindow(hwnd)
    return a.u.GetForegroundWindow() == hwnd


def monitors() -> list[dict]:
    """[{work: (x, y, w, h), full: (x, y, w, h), primary}] in physical pixels, left to right."""
    a = _api()
    out: list[dict] = []

    def cb(hmon, hdc, rect, lparam):
        mi = a.MONITORINFO()
        mi.cbSize = a.ctypes.sizeof(mi)
        if a.u.GetMonitorInfoW(hmon, a.ctypes.byref(mi)):
            f, k = mi.rcMonitor, mi.rcWork
            out.append({"work": (k.left, k.top, k.right - k.left, k.bottom - k.top),
                        "full": (f.left, f.top, f.right - f.left, f.bottom - f.top), "primary": bool(mi.dwFlags & 1)})
        return True
    a.u.EnumDisplayMonitors(None, None, a.MonProc(cb), 0)
    out.sort(key=lambda m: (m["full"][0], m["full"][1]))
    return out


def _monitor_index(a, mons: list[dict], hwnd: int) -> int:
    hmon = a.u.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
    mi = a.MONITORINFO()
    mi.cbSize = a.ctypes.sizeof(mi)
    if hmon and a.u.GetMonitorInfoW(hmon, a.ctypes.byref(mi)):
        f = mi.rcMonitor
        for i, m in enumerate(mons):
            if m["full"] == (f.left, f.top, f.right - f.left, f.bottom - f.top):
                return i
    return next((i for i, m in enumerate(mons) if m["primary"]), 0)


def _place(a, hwnd: int, x: int, y: int, w: int, h: int) -> None:
    """Put the visible frame at x, y, w, h: grow the rectangle by the invisible border Windows adds around it."""
    if a.u.IsIconic(hwnd) or a.u.IsZoomed(hwnd):
        a.u.ShowWindow(hwnd, 9)  # a maximised or minimised window ignores SetWindowPos until restored
    r = a.w.RECT()
    a.u.GetWindowRect(hwnd, a.ctypes.byref(r))
    vl, vt, vr, vb = _rect(a, hwnd)
    il, it, ir, ib = vl - r.left, vt - r.top, r.right - vr, r.bottom - vb  # invisible border widths
    # SWP_NOZORDER | SWP_NOACTIVATE
    if not a.u.SetWindowPos(hwnd, None, x - il, y - it, w + il + ir, h + it + ib, 0x0004 | 0x0010):
        raise RuntimeError("Windows would not move that window (it runs as administrator?)")


def snap(hwnd: int, region: str) -> str:
    """Snap a window to a part of the monitor it is on: left, right, top, bottom, a corner, a third, centre, full."""
    a = _api()
    mons = monitors()
    if not mons:
        raise RuntimeError("cannot read the screen layout")
    work = mons[_monitor_index(a, mons, hwnd)]["work"]
    if region == "full":
        a.u.ShowWindow(hwnd, 3)  # SW_MAXIMIZE: the real maximised state, not a lookalike
        return "Maximized"
    _place(a, hwnd, *snap_rect(work, region))
    return f"Snapped {region}"


def to_monitor(hwnd: int, step: int = 1) -> str:
    """Move a window to the next (or previous) monitor, keeping its place and size as far as they fit."""
    a = _api()
    mons = monitors()
    if len(mons) < 2:
        raise RuntimeError("there is only one monitor")
    cur = _monitor_index(a, mons, hwnd)
    works = [m["work"] for m in mons]
    dst = next_monitor(works, cur, step)
    was_max = bool(a.u.IsZoomed(hwnd))
    if was_max:
        a.u.ShowWindow(hwnd, 9)
    l, t, r, b = _rect(a, hwnd)
    nx, ny, nw, nh = relocate((l, t, r - l, b - t), works[cur], works[dst])
    _place(a, hwnd, nx, ny, nw, nh)
    if was_max:
        a.u.ShowWindow(hwnd, 3)  # maximised stays maximised, now on the new monitor
    return f"Moved to monitor {dst + 1}"


def restore(hwnd: int) -> str:
    _api().u.ShowWindow(hwnd, 9)
    return "Restored"


def always_on_top(hwnd: int, on: bool = True) -> str:
    a = _api()
    # HWND_TOPMOST = -1, HWND_NOTOPMOST = -2; SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
    a.u.SetWindowPos(hwnd, a.w.HWND(-1 if on else -2), 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0010)
    return "Pinned on top" if on else "Unpinned"
