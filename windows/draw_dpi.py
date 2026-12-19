"""Windows: per-monitor DPI awareness (PMv2) and per-screen DPR refresh for the drawing overlay.

Nimbus speaks in physical desktop pixels. That only holds if the process is Per-Monitor-V2 DPI aware *before* any
window exists and before windows/UIA (comtypes) or the screenshot code asks for a rectangle: a system-aware process
gets virtualised (scaled) coordinates from GetWindowRect / UIA BoundingRectangle on a 150 % monitor and every
drawing lands in the wrong place. Call enable_pmv2() first thing in bar.py / nimbusd.py (before importing PySide6
widgets or comtypes). It is a no-op off Windows and idempotent.

DprWatcher keeps each DrawScreen current when the user changes scaling, plugs a monitor or drags the window to a
screen with another DPR; all conversions between physical px and Qt DIPs go through scale_rect().
Pure helpers (scale_rect, dpr_from_dpi, physical_rect) are tested on any OS; the ctypes bits are guarded.
Untested on a real Windows box: see docs/drawing.md.
"""
from __future__ import annotations

import sys

WIN = sys.platform == "win32"

# DPI_AWARENESS_CONTEXT handles (user32): -4 is PER_MONITOR_AWARE_V2, -3 PER_MONITOR_AWARE, -2 SYSTEM_AWARE
PMV2 = -4
PMV1 = -3
_state = {"mode": "none"}


def enable_pmv2() -> str:
    """Make this process Per-Monitor-V2 DPI aware. Returns 'pmv2', 'pmv1', 'system', 'already' or 'none' (not Windows)."""
    if not WIN:
        return "none"
    import ctypes
    if _state["mode"] != "none":
        return "already"
    user32 = ctypes.windll.user32
    try:   # Windows 10 1703+
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(PMV2)):
            _state["mode"] = "pmv2"
            return "pmv2"
        if ctypes.get_last_error() == 5 or ctypes.windll.kernel32.GetLastError() == 5:
            _state["mode"] = "already"      # ERROR_ACCESS_DENIED: awareness was already set (manifest / Qt)
            return "already"
    except (AttributeError, OSError):
        pass
    try:   # Windows 8.1+: shcore, 2 = PROCESS_PER_MONITOR_DPI_AWARE
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            _state["mode"] = "pmv1"
            return "pmv1"
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
        _state["mode"] = "system"
        return "system"
    except (AttributeError, OSError):
        return "none"


def qt_platform_args() -> list[str]:
    """Extra argv for QGuiApplication so Qt itself asks for PMv2 too (-platform windows:dpiawareness=2 is Qt 6's default,
    spelled out so a changed default cannot silently de-sync Qt and the daemon)."""
    return ["-platform", "windows:dpiawareness=2"] if WIN else []


def dpr_from_dpi(dpi: float) -> float:
    """96 dpi = 1.0; snapped to the 25 % steps Windows offers so a 143 dpi report does not give 1.489."""
    return max(1.0, round(dpi / 96.0 * 4) / 4) if dpi > 0 else 1.0


def scale_rect(rect: tuple[float, float, float, float], dpr: float) -> tuple[float, float, float, float]:
    """(l, t, r, b) physical px -> the same box in DIPs of a screen with this dpr (size only: origins of mixed-DPI
    layouts are not a simple divide, which is why monitor_rects() reports the physical origin separately)."""
    d = dpr or 1.0
    return (rect[0] / d, rect[1] / d, rect[2] / d, rect[3] / d)


def physical_rect(geometry: tuple[float, float, float, float], dpr: float) -> tuple[int, int, int, int]:
    """Fallback when Win32 cannot say: Qt geometry (x, y, w, h in DIPs) -> physical (l, t, r, b)."""
    x, y, w, h = geometry
    d = dpr or 1.0
    return (round(x * d), round(y * d), round((x + w) * d), round((y + h) * d))


def monitor_info() -> dict:
    """Windows: device name -> {rect: (l, t, r, b) physical px, dpr}. Empty off Windows or on any failure."""
    if not WIN:
        return {}
    import ctypes
    from ctypes import wintypes
    out: dict = {}

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", ctypes.c_wchar * 32)]
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, _hdc, _rc, _lp):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
            try:   # MDT_EFFECTIVE_DPI = 0
                ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
            except (AttributeError, OSError):
                pass
            out[mi.szDevice] = {"rect": (r.left, r.top, r.right, r.bottom), "dpr": dpr_from_dpi(dx.value)}
        return 1
    try:
        ctypes.windll.user32.EnumDisplayMonitors(None, None, proc(cb), 0)
    except (AttributeError, OSError):
        return {}
    return out


def screen_rect(screen) -> tuple[tuple[int, int, int, int], float]:
    """(physical rect, dpr) for a QScreen: Win32 truth when available, Qt's numbers otherwise."""
    info = monitor_info().get(screen.name())
    if info:
        return info["rect"], info["dpr"]
    g, dpr = screen.geometry(), screen.devicePixelRatio() or 1.0
    return physical_rect((g.x(), g.y(), g.width(), g.height()), dpr), dpr


class DprWatcher:
    """Calls refresh() on every DrawScreen whenever a screen's DPI or geometry changes, or screens come and go.

    `draw_screens` is a live list (bar.py's Overlay.draw_screens). Qt delivers the change signals on the GUI thread.
    """

    def __init__(self, app, draw_screens: list) -> None:
        self.app, self.screens = app, draw_screens
        self._hooked: set = set()
        app.screenAdded.connect(self._hook)
        app.screenRemoved.connect(lambda _s: self.refresh_all())
        for sc in app.screens():
            self._hook(sc)

    def _hook(self, sc) -> None:
        if id(sc) in self._hooked:
            return
        self._hooked.add(id(sc))
        for sig in ("logicalDotsPerInchChanged", "physicalDotsPerInchChanged", "geometryChanged", "availableGeometryChanged"):
            getattr(sc, sig).connect(lambda *_a: self.refresh_all())
        self.refresh_all()

    def refresh_all(self) -> int:
        n = 0
        for ds in list(self.screens):
            try:
                n += 1 if ds.refresh() else 0
            except Exception as e:  # noqa: BLE001  (a screen that vanished mid-refresh must not break the others)
                print("draw dpi refresh:", e, file=sys.stderr)
        return n
