"""Nimbus bloom study: the orb draws its own pills. Local preview only: no daemon, microphone or network.

  python3 design/orb-bloom/launch.py              a see-through window on the desktop
  python3 design/orb-bloom/launch.py --shots DIR  offscreen frames instead (for checking)
"""
import os, sys
from pathlib import Path

SHOTS = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
if SHOTS:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QUrl, Qt, QTimer, QEventLoop, QMetaObject, Q_ARG
from PySide6.QtGui import QGuiApplication, QColor
from PySide6.QtQuick import QQuickView, QQuickWindow

if __name__ == "__main__":
    if not SHOTS:
        QQuickWindow.setDefaultAlphaBuffer(True)
    app = QGuiApplication(sys.argv[:1])
    view = QQuickView()
    view.setTitle("Nimbus bloom")
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setColor(QColor("#06070b") if SHOTS else QColor(Qt.transparent))
    if not SHOTS:
        view.setFlags(Qt.Window | Qt.FramelessWindowHint)
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("Bloom.qml").resolve())))
    root = view.rootObject()
    if not root:
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    view.engine().quit.connect(app.quit)
    view.resize(1280, 760)
    if not SHOTS:      # a fixed size, so tiling compositors float it
        from PySide6.QtCore import QSize
        view.setMinimumSize(QSize(1280, 760)); view.setMaximumSize(QSize(1280, 760))
    view.show()
    if not SHOTS:
        sys.exit(app.exec())
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    root.setProperty("offline", True)
    def run(seconds):
        for _ in range(int(seconds * 30)):
            QMetaObject.invokeMethod(root, "step", Q_ARG("QVariant", 1 / 30))
            loop = QEventLoop(); QTimer.singleShot(4, loop.quit); loop.exec()
    n = 0
    def snap(name):
        global n
        view.grabWindow().save(str(Path(SHOTS) / ("%02d_%s.png" % (n, name)))); n += 1
    run(1.0); snap("idle")
    QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", 1))
    for i, s in enumerate((0.2, 0.2, 0.2, 0.3, 0.9)):
        run(s); snap("grow%d" % i)
    for i, name in ((2, "hearing"), (3, "thinking"), (4, "speaking"), (5, "permission"), (6, "done"), (7, "timer"), (8, "weather"), (9, "media"), (10, "calc"), (11, "fault"), (12, "ask")):
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", i)); run(0.5)
        loop = QEventLoop(); QTimer.singleShot(1100, loop.quit); loop.exec()      # let the wall-clock fades finish
        run(2.0); snap(name)
    for (x, y, name) in ((1100, 380, "left"), (640, 600, "top_or_right"), (200, 150, "corner")):
        root.setProperty("ox", x); root.setProperty("oy", y)
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", 4)); run(2.2); snap(name)
    print("ok")
