"""Window events from the compositor, as one small normalised stream.

Linux: HyprEvents reads Hyprland's socket2 (movewindowv2, activewindowv2, workspacev2, closewindow, ...).
Windows: WinEventHook is the SetWinEventHook counterpart with the same interface (start / stop / on_event).

Both deliver WindowEvent(kind, addr, workspace). kind is one of: move, focus, close, workspace, minimize, restore.
Window addresses are normalised to lowercase "0x<hex>": Hyprland's socket2 sends them without the 0x prefix
while hyprctl prints them with it, so every comparison has to go through norm_addr().
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator


@dataclass(frozen=True)
class WindowEvent:
    kind: str                # move | focus | close | workspace | minimize | restore
    addr: str = ""           # normalised window address ("" when none, e.g. focus left every window)
    workspace: str = ""      # workspace id the event is about (move: destination, workspace: the one now shown)


def norm_addr(a: str | int | None) -> str:
    if a is None or a == "":
        return ""
    if isinstance(a, int):
        return f"0x{a:x}"
    s = str(a).strip().lower()
    if not s:
        return ""
    return s if s.startswith("0x") else "0x" + s


def parse_hypr_line(line: str) -> tuple[str, list[str]]:
    """'movewindowv2>>80a1b2,2,web' -> ('movewindowv2', ['80a1b2', '2', 'web'])."""
    name, _, rest = line.strip().partition(">>")
    return name, rest.split(",") if rest else []


def hypr_event(line: str) -> WindowEvent | None:
    """One socket2 line as a WindowEvent, or None for events nobody follows."""
    name, a = parse_hypr_line(line)
    if name == "movewindowv2" and a:
        return WindowEvent("move", norm_addr(a[0]), a[1] if len(a) > 1 else "")
    if name == "activewindowv2":
        return WindowEvent("focus", norm_addr(a[0]) if a else "")
    if name == "closewindow" and a:
        return WindowEvent("close", norm_addr(a[0]))
    if name == "workspacev2":
        return WindowEvent("workspace", "", a[0] if a else "")
    if name == "workspace" and a:                       # old form: the name only
        return WindowEvent("workspace", "", a[0])
    return None


def lines(chunks: Iterator[bytes]) -> Iterator[str]:
    """Reassemble socket chunks into lines (a read can end mid-line)."""
    buf = b""
    for chunk in chunks:
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            yield line.decode("utf-8", "replace")


def socket2_path(env: dict | None = None) -> str:
    env = env if env is not None else os.environ
    sig, rt = env.get("HYPRLAND_INSTANCE_SIGNATURE"), env.get("XDG_RUNTIME_DIR")
    return f"{rt}/hypr/{sig}/.socket2.sock" if sig and rt else ""


class HyprEvents:
    """Reads Hyprland's socket2 on a thread and calls on_event(WindowEvent). Reconnects when the socket drops.

    Resizes need no event of their own: Hyprland reports them through movewindowv2 only for workspace moves, so a
    resize or a drag shows up at the next poll (follow.py compares window boxes every 300 ms). The events here
    are the fast path for focus, workspace and close."""

    def __init__(self, on_event: Callable[[WindowEvent], None], path: str = "",
                 connect: Callable[[str], object] | None = None, sleep: Callable[[float], None] = time.sleep):
        self.on_event = on_event
        self.path = path or socket2_path()
        self._connect = connect or self._unix
        self._sleep = sleep
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None

    @staticmethod
    def _unix(path: str):
        s = socket.socket(socket.AF_UNIX)
        s.connect(path)
        return s

    def feed(self, line: str) -> WindowEvent | None:
        ev = hypr_event(line)
        if ev is not None:
            try:
                self.on_event(ev)
            except Exception:  # noqa: BLE001  a bad consumer must not kill the reader
                pass
        return ev

    def run_once(self) -> None:
        """One connection: read until it closes or stop() is called."""
        s = self._connect(self.path)

        def chunks():
            while not self._stop.is_set():
                c = s.recv(4096)
                if not c:
                    return
                yield c
        try:
            for line in lines(chunks()):
                self.feed(line)
        finally:
            try:
                s.close()
            except Exception:  # noqa: BLE001
                pass

    def run(self) -> None:
        if not self.path:
            return
        while not self._stop.is_set():
            try:
                self.run_once()
            except OSError:
                pass
            if not self._stop.is_set():
                self._sleep(2)

    def start(self) -> bool:
        if not self.path or self.thread:
            return bool(self.thread)
        self.thread = threading.Thread(target=self.run, daemon=True, name="hypr-events")
        self.thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()


# ------------------------------------------------------------------ Windows
EVENT_SYSTEM_FOREGROUND = 0x0003
EVENT_SYSTEM_MINIMIZESTART = 0x0016
EVENT_SYSTEM_MINIMIZEEND = 0x0017
EVENT_OBJECT_DESTROY = 0x8001
EVENT_OBJECT_LOCATIONCHANGE = 0x800B
OBJID_WINDOW = 0
WINEVENT_OUTOFCONTEXT = 0x0000

WIN_KINDS = {EVENT_SYSTEM_FOREGROUND: "focus", EVENT_SYSTEM_MINIMIZESTART: "minimize",
             EVENT_SYSTEM_MINIMIZEEND: "restore", EVENT_OBJECT_DESTROY: "close", EVENT_OBJECT_LOCATIONCHANGE: "move"}


def win_event(event: int, hwnd: int, id_object: int = OBJID_WINDOW) -> WindowEvent | None:
    """A SetWinEventHook callback as a WindowEvent. Only whole-window events count (not carets, cursors, children)."""
    kind = WIN_KINDS.get(event)
    if kind is None or id_object != OBJID_WINDOW or not hwnd:
        return None
    return WindowEvent(kind, norm_addr(int(hwnd)))


class WinEventHook:
    """Windows: SetWinEventHook out-of-context, pumped on its own thread. Same interface as HyprEvents.

    Not exercised on Linux: start() returns False there, and win_event() above is what the tests cover. Windows has no
    workspace concept; virtual desktops do not raise a window event, so the 300 ms poll covers those."""

    def __init__(self, on_event: Callable[[WindowEvent], None]):
        self.on_event = on_event
        self.thread: threading.Thread | None = None
        self._tid = 0
        self._hooks: list[int] = []

    def feed(self, event: int, hwnd: int, id_object: int = OBJID_WINDOW) -> WindowEvent | None:
        ev = win_event(event, hwnd, id_object)
        if ev is not None:
            try:
                self.on_event(ev)
            except Exception:  # noqa: BLE001
                pass
        return ev

    def start(self) -> bool:
        if sys.platform != "win32" or self.thread:
            return bool(self.thread)
        self.thread = threading.Thread(target=self._pump, daemon=True, name="win-events")
        self.thread.start()
        return True

    def _pump(self) -> None:  # pragma: no cover  (needs Windows)
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        CB = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG, wintypes.LONG,
                                wintypes.DWORD, wintypes.DWORD)

        def cb(_h, event, hwnd, id_obj, _child, _tid, _t):
            self.feed(int(event), int(hwnd or 0), int(id_obj))
        keep = CB(cb)
        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        for lo, hi in ((EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND), (EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZEEND),
                       (EVENT_OBJECT_DESTROY, EVENT_OBJECT_DESTROY), (EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE)):
            self._hooks.append(u.SetWinEventHook(lo, hi, 0, keep, 0, 0, WINEVENT_OUTOFCONTEXT))
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))

    def stop(self) -> None:  # pragma: no cover
        if sys.platform != "win32":
            return
        import ctypes
        for h in self._hooks:
            ctypes.windll.user32.UnhookWinEvent(h)
        if self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)   # WM_QUIT


def make_source(on_event: Callable[[WindowEvent], None]):
    """The right reader for this platform (not started)."""
    return WinEventHook(on_event) if sys.platform == "win32" else HyprEvents(on_event)
