"""Offscreen render of the Windows/Qt bar with the offline chip showing (also used by test_offline.py).

    QT_QPA_PLATFORM=offscreen python3 tests/render_offline_bar.py out.png [online|offline|queued]

A stub stands in for the bridge, so no daemon, microphone or desktop is touched.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))


def render(out: str, state: str = "offline") -> dict:
    from PySide6.QtCore import QObject, QUrl, Signal, Slot, Property
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView

    class Stub(QObject):
        client, voice, toggled, talkPressed, shown, relaunch = (Signal(str), Signal(str), Signal(), Signal(), Signal(), Signal())
        avatarUrl = Property(str, lambda self: QUrl.fromLocalFile(str(ROOT / "shell" / "assets" / "avatar.png")).toString(), constant=True)

        @Slot(str)
        def send(self, line): pass
        @Slot(str)
        def voiceSend(self, line): pass
        @Slot(result=str)
        def loadSettings(self): return "{}"
        @Slot()
        def startMove(self): pass
        @Slot()
        def resetPosition(self): pass
        @Slot(str)
        def saveSettings(self, text): pass
        @Slot(str)
        def setMask(self, rects_json): pass
        @Slot()
        def quit(self): pass

    import bar  # windows/bar.py: only build_qml is used
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    view = QQuickView()
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    stub = Stub()
    view.rootContext().setContextProperty("bridge", stub)
    qml = bar.build_qml(Path(tempfile.mkdtemp()) / "qml")
    view.setSource(QUrl.fromLocalFile(str(qml)))
    errors = [e.toString() for e in view.errors()]
    view.setColor("#0e0f1a")
    view.resize(760, 700)
    view.show()
    root = view.rootObject()
    if root is not None:
        root.setProperty("expanded", True)
        ev = {"offline": {"offline": state != "online", "queued": 2 if state != "online" else 0,
                          "hint": "No internet, using qwen3.8-27b, speech recognition on this PC"},
              "queued": {"offline": False, "queued": 3, "hint": "3 waiting"}}.get(state if state != "online" else "offline")
        if state == "online":
            ev = {"offline": False, "queued": 0, "hint": ""}
        stub.client.emit(json.dumps({"ev": "offline", "data": ev}))
    import time
    for _ in range(40):  # let the arrive animations and the first frame finish
        app.processEvents()
        time.sleep(0.03)
    img = view.grabWindow()
    img.save(out)
    info = {"errors": errors, "ok": root is not None, "offline": root.property("offline") if root else None,
            "queued": root.property("offlineQueued") if root else None, "w": img.width(), "h": img.height()}
    view.close()
    return info


if __name__ == "__main__":
    print(json.dumps(render(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "offline")))
