"""Click-to-dismiss for Nimbus's drawings on Windows.

On Linux the overlay layer takes clicks only on the drawings (a Wayland input mask). Windows has no input-only mask:
a window region (SetWindowRgn, what QWindow.setMask uses) would clip the pictures too, and the overlay window itself
must stay fully click-through (WS_EX_TRANSPARENT) so the pointer and the drawings never block the apps. So each
drawing gets a small borderless "hit window" of its own, laid over the drawing's hit rectangle: nearly invisible
(alpha 1, so it is hit-testable even where Windows treats alpha 0 as transparent), topmost, never takes focus, and a
click on it dismisses that drawing. The geometry maths is plain Python so it can be tested without Qt.
"""
from __future__ import annotations

MAX_HITS = 8  # the Linux shell has 8 hit slots; the newest drawings win


def plan_hits(rects, width: float, height: float, limit: int = MAX_HITS) -> list[tuple[str, int, int, int, int]]:
    """rects: [{id, x, y, w, h}] in the overlay window's device-independent pixels (as QML's Annotation.hit gives them).
    Returns [(id, x, y, w, h)] clipped to the window (0, 0, width, height), empty or off-screen ones dropped,
    keeping the last `limit`."""
    out: list[tuple[str, int, int, int, int]] = []
    for r in rects or []:
        try:
            x0, y0 = float(r["x"]), float(r["y"])
            x1, y1 = x0 + float(r["w"]), y0 + float(r["h"])
            did = str(r["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (x0 == x0 and y0 == y0 and x1 == x1 and y1 == y1):  # NaN from a half-built QML binding
            continue
        x0, y0, x1, y1 = max(x0, 0.0), max(y0, 0.0), min(x1, float(width)), min(y1, float(height))
        if x1 - x0 < 1 or y1 - y0 < 1:
            continue
        out.append((did, int(x0), int(y0), max(1, int(round(x1)) - int(x0)), max(1, int(round(y1)) - int(y0))))
    return out[-limit:] if limit > 0 else []


def make_hit_window_class():
    """Built lazily so importing this module (and plan_hits) never needs Qt."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QRasterWindow, QSurfaceFormat

    class HitWindow(QRasterWindow):
        def __init__(self, on_click) -> None:
            super().__init__()
            self.did = ""
            self._on_click = on_click
            self.setFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WindowDoesNotAcceptFocus)
            fmt = QSurfaceFormat()
            fmt.setAlphaBufferSize(8)
            self.setFormat(fmt)
            self.setCursor(Qt.PointingHandCursor)

        def paintEvent(self, _e) -> None:
            p = QPainter(self)
            p.setCompositionMode(QPainter.CompositionMode_Source)
            p.fillRect(0, 0, self.width(), self.height(), QColor(0, 0, 0, 1))
            p.end()

        def mouseReleaseEvent(self, e) -> None:
            if e.button() == Qt.LeftButton and self.did:
                self._on_click(self.did)

    return HitWindow
