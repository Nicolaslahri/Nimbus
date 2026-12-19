"""Windows (and any desktop without the Quickshell shell): drag a rectangle on a dimmed screen.

Run as its own process by region_ask.select_with_qt(). Prints "x,y WxH" in physical desktop pixels, the space
desktop.grab_region takes, and nothing when cancelled (Esc, right click, or a drag too small to mean anything).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import QApplication, QWidget

import region_ask


class Picker(QWidget):
    """One frameless window over every monitor (the virtual desktop). Coordinates are device pixels of that desktop."""

    def __init__(self, geometry: QRect, dpr: float) -> None:
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setGeometry(geometry)
        self.dpr = dpr
        self.origin = geometry.topLeft()
        self.a: QPoint | None = None
        self.b: QPoint | None = None
        self.result: region_ask.Region | None = None

    def rect(self) -> QRect | None:  # noqa: A003
        return QRect(self.a, self.b).normalized() if self.a and self.b else None

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect_all(), QColor(8, 10, 20, 150))
        r = self.rect()
        if r:
            p.setCompositionMode(QPainter.CompositionMode_Clear)
            p.fillRect(r, Qt.transparent)
            p.setCompositionMode(QPainter.CompositionMode_SourceOver)
            p.setPen(QPen(QColor("#83e4fa"), 2))
            p.drawRect(r)
            p.setPen(QColor("#f5f5ff"))
            p.drawText(r.left(), max(14, r.top() - 6), f"{round(r.width() * self.dpr)} × {round(r.height() * self.dpr)}")
        else:
            p.setPen(QColor("#f5f5ff"))
            p.drawText(self.rect_all(), Qt.AlignHCenter | Qt.AlignTop, "\n\nDrag around what you want to ask about. Esc cancels.")

    def rect_all(self) -> QRect:
        return QRect(0, 0, self.width(), self.height())

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.RightButton:
            return self.finish(None)
        self.a = self.b = e.position().toPoint()

    def mouseMoveEvent(self, e) -> None:
        if self.a:
            self.b = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        r = self.rect()
        if not r:
            return
        k = self.dpr
        x, y = (self.origin.x() + r.left()) * k, (self.origin.y() + r.top()) * k
        reg = region_ask.Region.from_drag(x, y, x + r.width() * k, y + r.height() * k)
        if reg is None:
            self.a = self.b = None   # too small: keep waiting
            self.update()
            return
        self.finish(reg)

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key_Escape:
            self.finish(None)

    def finish(self, reg) -> None:
        self.result = reg
        self.hide()
        QApplication.quit()


def main() -> int:
    app = QApplication(sys.argv)
    union = QRect()
    for s in QGuiApplication.screens():
        union = union.united(s.geometry())
    dpr = QGuiApplication.primaryScreen().devicePixelRatio()
    w = Picker(union, dpr)
    w.show()
    w.activateWindow()
    w.setFocus()
    app.exec()
    if w.result:
        print(w.result.geo())
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
