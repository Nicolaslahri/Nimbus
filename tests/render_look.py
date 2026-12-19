"""Offscreen render of the Windows bar with the "Look" settings page open, in dark and light.

Run:  QT_QPA_PLATFORM=offscreen python3 tests/render_look.py [outdir]
No daemon, microphone or desktop is touched: the bar gets a stub bridge and fake daemon events.
Also imported by test_themes.py, which runs render_all() when PySide6 is installed.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")


def render_all(outdir: str) -> dict:
    from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot, Property
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest
    import themes
    import bar  # windows/bar.py

    class Stub(QObject):
        client = Signal(str)
        voice = Signal(str)
        toggled = Signal()
        talkPressed = Signal()
        shown = Signal()
        relaunch = Signal()
        sent: list = []

        @Slot(result=str)
        def loadSettings(self): return "{}"
        @Slot(str)
        def saveSettings(self, t): pass
        @Slot(str)
        def send(self, line): self.sent.append(line)
        @Slot(str)
        def voiceSend(self, line): pass
        @Slot(str)
        def setMask(self, r): pass
        @Slot()
        def startMove(self): pass
        @Slot()
        def resetPosition(self): pass
        @Slot(str)
        def placeBar(self, p): self.sent.append("place:" + p)
        @Slot()
        def quit(self): pass
        avatarUrl = Property(str, lambda self: QUrl.fromLocalFile(str(ROOT / "shell/assets/avatar.png")).toString(), constant=True)

    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    qml = bar.build_qml(Path(tempfile.mkdtemp()))
    out = {}
    for mode, accent in (("dark", "nimbus"), ("light", "sunset")):
        stub = Stub()
        view = QQuickView()
        view.setResizeMode(QQuickView.SizeRootObjectToView)
        view.rootContext().setContextProperty("bridge", stub)
        view.setSource(QUrl.fromLocalFile(str(qml)))
        errors = [e.toString() for e in view.errors()]
        assert not errors, errors
        view.resize(760, 700)
        view.show()
        QTest.qWaitForWindowExposed(view)
        root = view.rootObject()
        settings = themes.normalize({"mode": mode, "accent": accent, "name": "Cumulus", "size": "large"})
        stub.client.emit(json.dumps({"ev": "appearance", "data": themes.payload(settings, system_dark=True, probe=False)}))
        root.setProperty("expanded", True)
        root.setProperty("showSettings", True)
        root.setProperty("page", 3)
        view.setColor("#7a7f90")  # a mid grey so the dark and the light bar both show against it
        QTest.qWait(900)          # let the open animations finish
        img = view.grabWindow()
        path = os.path.join(outdir, f"look-{mode}.png")
        img.save(path)
        out[mode] = {"path": path, "w": img.width(), "h": img.height(), "barWidth": root.property("barWidth"),
                     "cyan": root.property("cyan").name(), "wake": root.property("wakeName")}
        view.close()
    return out


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp()
    print(json.dumps(render_all(d), indent=2))
