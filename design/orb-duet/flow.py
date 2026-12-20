"""Nimbus Arc UI study. Local preview only. No daemon, network, audio or device access."""
from pathlib import Path
import sys
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

if __name__ == "__main__":
    app = QGuiApplication(sys.argv)
    view = QQuickView()
    view.setTitle("Nimbus   /   Bar and settings    •    1 Quick settings    2 Bar    3 Timer    4 Full settings    5 Media")
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("FlowPreview.qml").resolve())))
    if not view.rootObject():
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    rect = app.primaryScreen().availableGeometry()
    view.resize(min(1120,int(rect.width()*.92)),min(816,int(rect.height()*.92)))
    view.show()
    sys.exit(app.exec())
