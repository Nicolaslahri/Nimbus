"""Windows: keep drawings attached while windows move (SetWinEventHook) plus a UIA re-resolve stub.

Same interface as the Linux side in drawing/follow.py: HyprEvents (socket2) and WinEventHook both deliver
drawing.win_events.WindowEvent to `FollowTracker.on_window`, and the tracker's FollowSources supply window_box /
active_window. WinEventSource is the hook plus drag coalescing, win_sources() builds the FollowSources for Windows.

    tracker = FollowTracker(engine, follow_win.win_sources())
    src = follow_win.WinEventSource(tracker.on_window); src.start()    # src.stop() to end it

Addresses: a window's address is its HWND as normalised 0x<hex> (hwnd_addr / addr_hwnd, same as win_events.norm_addr).
Boxes are physical px in the same space as the daemon (needs draw_dpi.enable_pmv2() first). Move/size events fire per mouse-move while dragging,
so they are coalesced to ~30 Hz per window (Coalescer, pure and tested).

NOT run on a real Windows machine: the hook thread, DwmGetWindowAttribute bounds and the UIA stub are untested bits
(docs/drawing.md). The pure parts are tested anywhere.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Callable

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:       # bar.py runs from windows/: the drawing package is one level up
    sys.path.insert(0, _ROOT)
from drawing.win_events import OBJID_WINDOW, WinEventHook, WindowEvent, norm_addr, win_event  # noqa: E402

WIN = sys.platform == "win32"

DWMWA_EXTENDED_FRAME_BOUNDS = 9

MIN_INTERVAL = 1 / 30


def hwnd_addr(hwnd: int) -> str:
    """The address the tracker and the store use: normalised lowercase 0x<hex> (drawing.win_events.norm_addr)."""
    return norm_addr(int(hwnd))


def addr_hwnd(addr: str) -> int:
    return int(str(addr).strip().lower().removeprefix("0x"), 16)


class Coalescer:
    """Per-window rate limit: location events during a drag arrive at mouse rate; pass at most one per MIN_INTERVAL and
    remember the rest so flush() can deliver the final position (the last event of a drag must never be lost)."""

    def __init__(self, interval: float = MIN_INTERVAL, now: Callable[[], float] = time.monotonic) -> None:
        self.interval, self.now = interval, now
        self._last: dict[int, float] = {}
        self._pending: set[int] = set()

    def allow(self, hwnd: int) -> bool:
        t = self.now()
        if t - self._last.get(hwnd, -1e9) >= self.interval:
            self._last[hwnd] = t
            self._pending.discard(hwnd)
            return True
        self._pending.add(hwnd)
        return False

    def flush(self) -> list[int]:
        """Windows with a swallowed event whose interval has passed: deliver them now."""
        t, out = self.now(), []
        for h in sorted(self._pending):
            if t - self._last.get(h, -1e9) >= self.interval:
                self._last[h] = t
                out.append(h)
        self._pending.difference_update(out)
        return out

    def forget(self, hwnd: int) -> None:
        self._last.pop(hwnd, None)
        self._pending.discard(hwnd)


def window_rect(hwnd: int):
    """(x, y, w, h) physical px of the visible frame (without the invisible resize border), or None if the window is gone."""
    if not WIN:
        return None
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    if not user32.IsWindow(wintypes.HWND(hwnd)):
        return None
    r = wintypes.RECT()
    try:
        ok = ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
                                                        ctypes.byref(r), ctypes.sizeof(r)) == 0
    except (AttributeError, OSError):
        ok = False
    if not ok and not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def foreground_addr() -> str:
    if not WIN:
        return ""
    import ctypes
    h = ctypes.windll.user32.GetForegroundWindow()
    return hwnd_addr(h) if h else ""


def win_sources(window_rect_fn=window_rect, foreground_fn=foreground_addr, mark_box=None):
    """FollowSources for Windows (imports drawing.follow lazily so this file also loads on its own)."""
    from drawing.follow import FollowSources
    from drawing.geometry import Box

    def box_of(addr: str):
        try:
            r = window_rect_fn(addr_hwnd(addr))
        except (ValueError, OSError):
            return None
        return Box(r[0], r[1], r[2], r[3], "", "win") if r else None

    return FollowSources(window_box=box_of, active_window=foreground_fn, mark_box=mark_box)


class UiaResolver:
    """STUB for the UIA re-resolve of a11y marks (every 0.3 to 1 s, like AT-SPI on Linux).

    Same signature as FollowSources.mark_box: ref (the mark's id from windows/UIA) -> Box in physical px, or None when
    the element is gone. Until it is written it returns the box it was last given, never None, so the tracker does not
    drop drawings whose element it simply cannot re-read. A real version walks the UIA tree from the window's
    NativeWindowHandle, finds the element by RuntimeId / AutomationId + name + control type, and reads
    BoundingRectangle (physical px once the process is PMv2). Pass `UiaResolver().mark_box` to win_sources() only when
    that is done; leaving mark_box unset (the default) disables re-resolve entirely."""

    def __init__(self) -> None:
        self.last: dict = {}

    def remember(self, ref: str, box) -> None:
        self.last[ref] = box

    def mark_box(self, ref: str):
        return self.last.get(ref)


class WinEventSource(WinEventHook):
    """drawing.win_events.WinEventHook (SetWinEventHook on its own thread, same interface as HyprEvents) plus the
    per-window rate limit: LOCATIONCHANGE fires at mouse rate while a window is dragged, so moves are coalesced to
    ~30 Hz and a tiny flusher thread delivers the last swallowed position (the end of a drag must never be lost).

        tracker = FollowTracker(engine, follow_win.win_sources())
        src = follow_win.WinEventSource(tracker.on_window); src.start()
    """

    def __init__(self, on_event: Callable[[WindowEvent], None], coalescer: Coalescer | None = None) -> None:
        super().__init__(on_event)
        self.co = coalescer or Coalescer()
        self._stop_flush = threading.Event()

    def feed(self, event: int, hwnd: int, id_object: int = OBJID_WINDOW) -> WindowEvent | None:
        ev = win_event(event, hwnd, id_object)
        if ev is None:
            return None
        if ev.kind == "move" and not self.co.allow(int(hwnd)):
            return None
        if ev.kind == "close":
            self.co.forget(int(hwnd))
        return super().feed(event, hwnd, id_object)

    def flush(self) -> int:
        n = 0
        for h in self.co.flush():
            try:
                self.on_event(WindowEvent("move", hwnd_addr(h)))
            except Exception:  # noqa: BLE001
                pass
            n += 1
        return n

    def start(self) -> bool:
        ok = super().start()
        if ok and WIN:   # pragma: no cover - needs Windows
            threading.Thread(target=self._flusher, daemon=True, name="win-events-flush").start()
        return ok

    def _flusher(self) -> None:  # pragma: no cover
        while not self._stop_flush.wait(MIN_INTERVAL):
            self.flush()

    def stop(self) -> None:  # pragma: no cover
        self._stop_flush.set()
        super().stop()
