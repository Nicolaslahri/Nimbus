"""Nimbus Arc UI study. Local preview only. No daemon, network, audio or device access."""
from pathlib import Path
import sys
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

if __name__ == "__main__":
    app = QGuiApplication(sys.argv)
    view = QQuickView()
    view.setTitle("Nimbus   /   Arc preview")
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("Preview.qml").resolve())))
    if not view.rootObject():
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    rect = app.primaryScreen().availableGeometry()
    view.resize(min(1440,int(rect.width()*.92)),min(900,int(rect.height()*.92)))
    view.show()
    sys.exit(app.exec())
