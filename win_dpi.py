"""High-DPI and multi-monitor arithmetic for Windows, kept free of Win32 imports so it runs (and is tested) anywhere.

Nimbus speaks in physical desktop pixels: the units of SendInput, EnumDisplayMonitors and ImageGrab once the process
is per-monitor DPI aware. Qt draws in device-independent pixels (DIPs) that differ per monitor. This module holds the
conversions between the two, the DPI-awareness switch, and the monitor picking rules."""
from __future__ import annotations

# SetProcessDpiAwarenessContext values (they are small negative "handles").
CTX_UNAWARE, CTX_SYSTEM, CTX_PER_MONITOR, CTX_PER_MONITOR_V2 = -1, -2, -3, -4

_state: str | None = None


ERROR_ACCESS_DENIED = 5


def _last_error() -> int | None:
    """The Win32 error of the call just made (needs a WinDLL built with use_last_error), None where unknown."""
    try:
        import ctypes
        return ctypes.get_last_error()
    except AttributeError:
        return None


def ensure_process_dpi_aware(user32=None, shcore=None, force: bool = False, last_error=_last_error) -> str:
    """Make this process per-monitor DPI aware, once, before any window or screen query is made.

    Without it every Win32 geometry call is virtualised on scaled displays, so window boxes, screenshots and clicks
    disagree. Tries the Windows 10 1703+ API, then the 8.1 one, then the old system-wide flag. Returns which one
    took: "v2", "v1", "system", "already" (Qt or the host set it first, which is fine) or "none".

    A refusal only counts as "already" when Windows says ACCESS_DENIED (the awareness is fixed). Any other failure
    (an unsupported or invalid context) moves on to the next, older API instead of being reported as success."""
    global _state
    if _state is not None and not force:
        return _state
    if user32 is None:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            shcore = ctypes.WinDLL("shcore")
        except OSError:
            shcore = None
    state = "none"
    try:
        import ctypes
        user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_int
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(CTX_PER_MONITOR_V2)):
            _state = "v2"
            return _state
        err = last_error()
        if err is None or err == ERROR_ACCESS_DENIED:
            _state = "already"  # the awareness was fixed already (manifest, Qt, a parent call)
            return _state
    except (AttributeError, OSError):
        pass
    try:
        hr = shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE; 0 = S_OK
        if hr == 0:
            state = "v1"
        elif (hr & 0xFFFFFFFF) == 0x80070005:  # E_ACCESSDENIED: already set
            state = "already"
    except (AttributeError, OSError):
        pass
    if state == "none":
        try:
            user32.SetProcessDPIAware()
            state = "system"
        except (AttributeError, OSError):
            pass
    _state = state
    return state


def to_abs(x: float, y: float, vx: int, vy: int, vw: int, vh: int) -> tuple[int, int]:
    """A physical point -> SendInput's 0..65535 grid over the virtual desktop (MOUSEEVENTF_VIRTUALDESK), aimed at the
    middle of the pixel and clamped, so a point on a monitor left of or above the primary (negative origin) works."""
    vw, vh = max(1, vw), max(1, vh)
    return (min(65535, max(0, int((x - vx + 0.5) * 65536 / vw))),
            min(65535, max(0, int((y - vy + 0.5) * 65536 / vh))))


def monitor_at(mons, x: float, y: float):
    """The monitor (name, x, y, w, h, ...) containing a physical point; a point in a gap between monitors of different
    sizes, or just off the desktop, goes to the nearest one. None when there are no monitors."""
    best, best_d = None, None
    for m in mons:
        l, t, w, h = m[1], m[2], m[3], m[4]
        dx = max(l - x, 0, x - (l + w - 1))
        dy = max(t - y, 0, y - (t + h - 1))
        d = dx * dx + dy * dy
        if d == 0:
            return m
        if best_d is None or d < best_d:
            best, best_d = m, d
    return best


def match_screen_rect(name: str, geo: tuple[int, int, int, int], dpr: float, rects: dict):
    """The physical rect (l, t, r, b) of a Qt screen. geo is Qt's (x, y, w, h) in DIPs and rects maps Win32 device
    names to physical rects. By name first (Qt reports "\\\\.\\DISPLAY1" like Win32 does), then the monitor whose
    physical size matches geo*dpr and whose origin is nearest, then a guess from the DIP geometry (exact only when
    every monitor has the same scale)."""
    if name in rects:
        return rects[name]
    gx, gy, gw, gh = geo
    pw, ph = round(gw * dpr), round(gh * dpr)
    cands = [r for r in rects.values() if abs((r[2] - r[0]) - pw) <= 2 and abs((r[3] - r[1]) - ph) <= 2]
    if cands:
        return min(cands, key=lambda r: abs(r[0] - gx * dpr) + abs(r[1] - gy * dpr))
    return (round(gx * dpr), round(gy * dpr), round((gx + gw) * dpr), round((gy + gh) * dpr))


def screen_dpr(rect: tuple[int, int, int, int], geo: tuple[int, int, int, int], fallback: float = 1.0) -> float:
    """The real physical/DIP ratio of a screen: its physical width over Qt's DIP width. More exact than
    devicePixelRatio() when Qt rounds the scale (125% reported as 1.25 is fine, a rounding policy may say 1 or 2)."""
    gw = geo[2]
    return (rect[2] - rect[0]) / gw if gw > 0 and rect[2] > rect[0] else (fallback or 1.0)


def to_local(x: float, y: float, rect: tuple[int, int, int, int], dpr: float) -> dict:
    """Physical desktop point -> this monitor's own DIP coordinates, with 'on' = the point lies on this monitor."""
    l, t, r, b = rect
    return {"x": (x - l) / dpr, "y": (y - t) / dpr, "on": l <= x < r and t <= y < b}


def phys_to_qt(x: float, y: float, screens) -> tuple[float, float]:
    """A physical desktop point -> Qt's global (device-independent) coordinates, using the scale of the monitor the
    point is on. screens: [(phys_rect (l, t, r, b), qt_geo (x, y, w, h)), ...]. Each monitor keeps its own origin in Qt
    space, so a point on a 150% panel right of a 100% primary is NOT simply divided by 1.5."""
    mons = [(i, r[0], r[1], r[2] - r[0], r[3] - r[1]) for i, (r, _g) in enumerate(screens)]
    m = monitor_at(mons, x, y)
    if m is None:
        return float(x), float(y)
    rect, geo = screens[m[0]]
    dpr = screen_dpr(rect, geo)
    return geo[0] + (x - rect[0]) / dpr, geo[1] + (y - rect[1]) / dpr
