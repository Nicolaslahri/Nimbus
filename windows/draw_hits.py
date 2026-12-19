"""Windows: the per-monitor drawing window and its click mask.

The v1 overlay window is transparent for input (nothing can be clicked). v2 drawings need clicks on their own
strokes only, so each monitor gets a SEPARATE view (shell/draw/DrawShape.qml via windows/draw_overlay.qml) that is
*not* transparent for input but is masked with QWindow.setMask to the union of the drawings' hit rects: Windows
turns the mask into a window region, and clicks outside it fall through to the app below.

Spike to confirm on real Windows before relying on it (see docs/drawing.md): setMask on a layered, frameless,
transparent Qt window must be honoured for hit testing and must not clip the painted pixels of the shapes (they live
inside the hit rects anyway, except the spotlight dim, which has NO hit region and therefore needs the window to be
transparent-for-input while only a dim is showing). Fallback if setMask is not honoured: tiny topmost alpha-1
windows per hit rect (agents/win-overlay-drawing, cap 64).

mask_rects() is pure and tested on any OS; DrawScreen needs PySide6.
"""
from __future__ import annotations

MAX_RECTS = 64


def mask_rects(hits: list[dict], limit: int = MAX_RECTS) -> list[tuple[int, int, int, int]]:
    """Window-local DIP rects (dicts x y w h) -> integer rects for the mask, drawn rects first, capped."""
    out = []
    for h in hits:
        x0, y0 = int(h["x"] // 1), int(h["y"] // 1)
        x1, y1 = int(-(-(h["x"] + h["w"]) // 1)), int(-(-(h["y"] + h["h"]) // 1))
        if x1 > x0 and y1 > y0:
            out.append((x0, y0, x1 - x0, y1 - y0))
    if len(out) > limit:  # merge pairs until it fits (a merged rect only covers its own neighbourhood)
        while len(out) > limit:
            nxt = []
            for i in range(0, len(out), 2):
                if i + 1 < len(out):
                    a, b = out[i], out[i + 1]
                    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
                    nxt.append((x0, y0, max(a[0] + a[2], b[0] + b[2]) - x0, max(a[1] + a[3], b[1] + b[3]) - y0))
                else:
                    nxt.append(out[i])
            out = nxt
    return out


def input_wanted(hits: list[dict]) -> bool:
    """False when only click-free drawings (a spotlight dim) are showing: the window must stay input-transparent."""
    return bool(mask_rects(hits))


try:  # the Qt part
    from PySide6.QtCore import Property, QObject, QUrl, Qt, Signal, Slot
    from PySide6.QtGui import QRegion
    from PySide6.QtQuick import QQuickView
except ImportError:  # pragma: no cover - lets the pure part import without Qt
    QObject = object  # type: ignore


class DrawScreen(QObject):  # type: ignore[misc]
    """One monitor's drawing window. `mon` is {name, x, y, w, h, dpr} in physical pixels (the daemon's units)."""

    sent = Signal(object) if QObject is not object else None  # type: ignore[assignment]

    def __init__(self, screen, rect, name: str, qml_path, bridge, send) -> None:
        super().__init__()
        self.screen, self.rect, self._name, self._send = screen, rect, name, send
        self._dpr = screen.devicePixelRatio() or 1.0
        self.view = QQuickView()
        self.view.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
        self.view.setColor(Qt.transparent)
        self.view.setResizeMode(QQuickView.SizeRootObjectToView)
        self.view.setScreen(screen)
        self.view.setGeometry(screen.geometry())
        ctx = self.view.rootContext()
        ctx.setContextProperty("bridge", bridge)
        ctx.setContextProperty("ov", self)
        self.view.setSource(QUrl.fromLocalFile(str(qml_path)))
        self._shown = False

    def _mon(self):
        l, t, r, b = self.rect
        return {"name": self._name, "x": l, "y": t, "w": r - l, "h": b - t, "dpr": self._dpr}

    mon = Property("QVariantMap", lambda self: self._mon(), constant=True)   # QML: ov.mon.x / .dpr

    @Slot(result="QVariantMap")
    def monitor(self) -> dict:
        return self._mon()

    @Slot(bool)
    def setActive(self, on: bool) -> None:
        if on:
            self.view.setGeometry(self.screen.geometry())
            if not self._shown:
                self.view.show()
                self._shown = True
        elif self._shown:
            self.view.hide()
            self._shown = False

    @Slot("QVariantList")
    def setHits(self, hits) -> None:
        rects = mask_rects([dict(h) for h in hits])
        if not rects:   # no hit regions: the whole window is input-transparent
            self.view.setFlag(Qt.WindowTransparentForInput, True)
            self.view.setMask(QRegion())
            return
        self.view.setFlag(Qt.WindowTransparentForInput, False)
        reg = QRegion()
        for x, y, w, h in rects:
            reg = reg.united(QRegion(x, y, w, h))
        self.view.setMask(reg)

    @Slot("QVariantMap")
    def send(self, obj) -> None:
        self._send(dict(obj))
