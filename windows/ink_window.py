"""Windows: the pen-mode window ("let me draw"), same ink_done contract as the Linux shell.

While pen mode is on, ONE top-level window covers the monitor and takes the mouse / tablet pen (InkLayer.qml does the
drawing and the 1.2 s pause / Enter / Esc handling). It is NOT click-through (that is the point: the user's strokes
must not click the apps below) and it takes keyboard focus so Esc / Enter work. It is created per pen session and
destroyed after it, so nothing swallows clicks afterwards.

Contract with the daemon (drawing/engine.py), unchanged from Linux:
  in : {"op":"pen","on":true,"screen":NAME}, {"op":"pen","on":false}, {"op":"pen_finish"}
  out: {"cmd":"ink_done","strokes":[[[x,y,pressure],...],...],"screen":NAME}   x,y = physical desktop px (the daemon's
       layout points on Windows), pressure 0..1 (a mouse reports 0.5)
       {"cmd":"pen_cancel"}
Screen choice: the named screen when it exists (the engine computes the crop origin from that name, so strokes must
belong to it); otherwise the monitor under the cursor. Windows pen/touch input needs no extra work: Qt delivers
Windows Ink as tablet events, which PointHandler in InkLayer.qml reads with pressure.

Pure parts (to_physical, pick_screen_name, PenHost state machine) are tested anywhere; the window needs PySide6.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
INK_QML = HERE.parent / "shell" / "draw" / "InkLayer.qml"


def to_physical(strokes, origin: tuple[float, float], dpr: float) -> list[list[list[float]]]:
    """Window-local DIP strokes [[x, y, p], ...] -> physical desktop px: phys = origin + local * dpr."""
    d = dpr or 1.0
    ox, oy = origin
    return [[[round(p[0] * d + ox, 2), round(p[1] * d + oy, 2), float(p[2]) if len(p) > 2 else 0.5] for p in s] for s in strokes]


def pick_screen_name(names: list[str], wanted: str, cursor_name: str | None) -> str | None:
    """The named screen if it exists, else the one under the cursor, else the first."""
    if wanted and wanted in names:
        return wanted
    if cursor_name and cursor_name in names:
        return cursor_name
    return names[0] if names else None


class PenHost:
    """Starts / stops / finishes the ink window from draw2 pen events. Idempotent: every DrawScreen forwards the same
    event, only the first one counts.

    `make_window(screen_name) -> window` is injectable for tests; the real one is InkWindow."""

    def __init__(self, app, send, make_window=None, provider=None) -> None:
        self.app, self.send = app, send
        self._make = make_window or (lambda sc: InkWindow(sc, self._on_done, self._on_cancel, provider))
        self.window = None
        self.screen = ""

    def handle(self, op: str, on: bool = True, screen: str = "") -> None:
        if op == "pen" and on and self.window is None:
            self.start(screen)
        elif op == "pen" and not on:
            self.stop()
        elif op == "pen_finish" and self.window is not None:
            self.window.finish()

    def start(self, wanted: str) -> bool:
        from PySide6.QtGui import QCursor
        screens = {s.name(): s for s in self.app.screens()}
        cur = self.app.screenAt(QCursor.pos())
        name = pick_screen_name(list(screens), wanted, cur.name() if cur else None)
        if name is None:
            return False
        self.screen = name
        self.window = self._make(screens[name])
        return True

    def stop(self) -> None:
        w, self.window = self.window, None
        if w is not None:
            w.close_window()

    def _on_done(self, msg: dict) -> None:
        self.send(msg)
        self.stop()

    def _on_cancel(self) -> None:
        self.send({"cmd": "pen_cancel"})
        self.stop()


try:
    from PySide6.QtCore import QObject, QUrl, Qt
    from PySide6.QtQuick import QQuickView
    HAVE_QT = True
except ImportError:  # pragma: no cover
    QObject = object  # type: ignore
    HAVE_QT = False


class InkWindow(QObject):  # type: ignore[misc]
    """The pen window for one screen. `provider(screen) -> (rect, dpr)` (draw_dpi.screen_rect) gives the physical origin."""

    def __init__(self, screen, on_done, on_cancel, provider=None) -> None:
        super().__init__()
        self.screen, self._done, self._cancel = screen, on_done, on_cancel
        if provider is None:
            from draw_dpi import screen_rect as provider  # type: ignore
        (l, t, _r, _b), self.dpr = provider(screen)
        self.origin = (l, t)
        self.view = QQuickView()
        self.view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)   # takes focus, takes input
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setScreen(screen)
        self.view.setGeometry(screen.geometry())
        self.view.setInitialProperties({"screenName": screen.name()})   # origin stays 0: to_physical adds it
        try:   # winfix-r5: no Python Qt log handler while QML loads (GIL deadlock), see qt_quiet.py
            from qt_quiet import quiet_load
        except ImportError:
            from contextlib import nullcontext as quiet_load
        with quiet_load():
            self.view.setSource(QUrl.fromLocalFile(str(INK_QML)))
        self.root = self.view.rootObject()
        if self.root is None:
            print("ink window:", [e.toString() for e in self.view.errors()], file=sys.stderr)
            return
        self.root.finished.connect(self._finished)
        self.root.cancelled.connect(self._cancelled)
        self.view.show()
        if sys.platform == "win32":
            self._exclude_from_capture()
        self.view.requestActivate()
        self.root.forceActiveFocus()

    def _exclude_from_capture(self) -> None:
        import ctypes
        try:   # the model must not see the hint card; the strokes themselves travel as the polyline
            ctypes.windll.user32.SetWindowDisplayAffinity(int(self.view.winId()), 0x11)
        except OSError:
            pass

    def _finished(self, strokes) -> None:
        # a QML var arrives as nested lists (or QJSValue-converted lists)
        s = [[list(map(float, p)) for p in stroke] for stroke in strokes]
        self._done({"cmd": "ink_done", "strokes": to_physical(s, self.origin, self.dpr), "screen": self.screen.name()})

    def _cancelled(self) -> None:
        self._cancel()

    def finish(self) -> None:
        if self.root is not None:
            self.root.finishRequested = not self.root.finishRequested

    def close_window(self) -> None:
        self.view.hide()
        self.view.deleteLater()
