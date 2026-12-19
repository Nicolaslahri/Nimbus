"""Offscreen renderer for the repo-setup cards. Used by tests/test_repo_setup_ui.py and by hand:

    python tests/repo_setup_ui/render.py OUT_DIR scene [scene ...]

Needs PySide6. Software backend, no display. Returns the QML-side `sent` list (what the cards told the daemon)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
os.environ.setdefault("QT_FONT_DPI", "96")

HERE = Path(__file__).resolve().parent


def _app():
    from PySide6.QtGui import QGuiApplication
    return QGuiApplication.instance() or QGuiApplication(sys.argv[:1])


def spin(ms: int) -> None:
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class Scene:
    """Load one scene; `click(label)` presses the visible button with that text; `sent` is what the UI told the daemon."""

    def __init__(self, name: str, width: int = 700):
        from PySide6.QtCore import QUrl
        from PySide6.QtQuick import QQuickView
        self.app = _app()
        self.view = QQuickView()
        self.view.rootContext().setContextProperty("sceneName", name)
        self.view.setSource(QUrl.fromLocalFile(str(HERE / "Scene.qml")))
        if self.view.status() != QQuickView.Ready:
            raise RuntimeError("; ".join(e.toString() for e in self.view.errors()))
        self.root = self.view.rootObject()
        self.name = name
        self.view.setResizeMode(QQuickView.SizeViewToRootObject)
        self.view.show()
        self.view.requestActivate()
        spin(700)
        for _ in range(30):  # the previous scene's window may still hold activation for a moment
            if self.view.isActive():
                break
            self.view.requestActivate()
            spin(100)
        spin(300)
        self.fit()

    def fit(self) -> None:
        spin(450)

    def call(self, name: str, *args):
        """Call a JS function on the scene root and return its result as plain Python."""
        from PySide6.QtCore import Q_ARG, Q_RETURN_ARG, QMetaObject, Qt
        a = [Q_ARG("QVariant", x) for x in args]
        out = QMetaObject.invokeMethod(self.root, name, Qt.DirectConnection, Q_RETURN_ARG("QVariant"), *a)
        return out.toVariant() if hasattr(out, "toVariant") else out

    @property
    def buttons(self) -> dict:
        self.call("rescan")
        spin(500)
        v = self.root.property("buttons")
        return dict(v.toVariant() if hasattr(v, "toVariant") else v)

    @property
    def sent(self) -> list:
        v = self.root.property("sent")
        v = v.toVariant() if hasattr(v, "toVariant") else v
        return list(v or [])

    def click_at(self, x: int, y: int) -> None:
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
        spin(250)

    def type(self, text: str) -> None:
        from PySide6.QtTest import QTest
        for ch in text:
            QTest.keyClick(self.view, ch)
        spin(150)

    def click(self, label: str) -> None:
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        b = self.buttons
        if label not in b:
            raise KeyError(f"no visible button {label!r}; have {sorted(b)}")
        QTest.mouseClick(self.view, Qt.LeftButton, Qt.NoModifier, QPoint(*b[label]))
        spin(250)

    def key(self, key) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        QTest.keyClick(self.view, key)
        spin(200)

    def shot(self, path) -> None:
        self.fit()
        img = self.view.grabWindow()
        r = img.devicePixelRatio() or 1.0
        w, h = int(self.root.property("width") * r), int(self.root.property("height") * r)
        img.copy(0, 0, min(w, img.width()), min(h, img.height())).save(str(path))

    def close(self) -> None:
        if self.view is None:
            return
        self.view.close()
        self.view.deleteLater()
        self.view = None
        spin(100)


def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for name in sys.argv[2:]:
        s = Scene(name)
        s.shot(out / f"{name}.png")
        print("ok", name, s.view.width(), s.view.height())
        s.close()


if __name__ == "__main__":
    main()
