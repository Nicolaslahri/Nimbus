"""Offscreen check that the History page of the settings panel loads in the Windows bar and renders.

Run: QT_QPA_PLATFORM=offscreen python3 tests/render_history.py [out.png]
Uses a stub `bridge`, so no daemon, mic or desktop is touched. Exit 0 and a PNG when it works."""
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "windows"))

from PySide6.QtCore import QObject, QUrl, Signal, Slot, Property  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402


class Stub(QObject):
    client = Signal(str)
    voice = Signal(str)
    toggled = Signal()
    talkPressed = Signal()
    shown = Signal()
    relaunch = Signal()

    def __init__(self):
        super().__init__()
        self.sent = []

    avatarUrl = Property(str, lambda self: "", constant=True)

    @Slot(str)
    def send(self, line):
        self.sent.append(json.loads(line))

    @Slot(str)
    def voiceSend(self, line): pass

    @Slot(result=str)
    def loadSettings(self): return "{}"

    @Slot(str)
    def saveSettings(self, t): pass

    @Slot(str)
    def setMask(self, r): pass

    @Slot()
    def startMove(self): pass

    @Slot()
    def resetPosition(self): pass

    @Slot()
    def quit(self): pass


def QTestWaitExposed(view):
    from PySide6.QtTest import QTest
    QTest.qWaitForWindowExposed(view)


def main(out: str) -> int:
    import importlib.util
    spec = importlib.util.spec_from_file_location("winbar", ROOT / "windows" / "bar.py")
    winbar = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(winbar)
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    qml = winbar.build_qml(Path(tempfile.mkdtemp()) / "qml")
    view = QQuickView()
    stub = Stub()
    view.rootContext().setContextProperty("bridge", stub)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.resize(760, 700)
    view.setSource(QUrl.fromLocalFile(str(qml)))
    if view.status() == QQuickView.Error:
        for e in view.errors():
            print(e.toString(), file=sys.stderr)
        return 1
    view.setColor("#20222f")
    view.show()
    QTestWaitExposed(view)
    root = view.rootObject()
    rows = [{"id": i, "at": 0, "when": "3:0%d pm" % i, "request": r, "result": res, "said": "", "mode": "drive", "steps": st}
            for i, (r, res, st) in enumerate([("open spotify and play lo-fi", "done", ["Open spotify", "Spotify: lo-fi"]),
                                               ("volume to 30", "done", ["Volume 30%"]),
                                               ("what's the weather", "failed: no network", [])], 1)]
    stub.client.emit(json.dumps({"ev": "history", "data": {"items": rows, "q": "", "total": 3, "privacy": "full", "days": 90,
                                                          "open": True, "note": "Saved /home/u/Downloads/nimbus-history.json"}}))
    from PySide6.QtTest import QTest
    root.setProperty("expanded", True)
    QTest.qWait(900)  # the panel fades in
    ok = root.property("page") == 7 and root.property("showSettings") is True
    asked = [m for m in stub.sent if m.get("cmd") == "history"]
    from PySide6.QtQuick import QQuickItem
    for it in root.findChildren(QQuickItem):
        if it.metaObject().className().startswith("AssistantPanel"):
            print("panel", it.property("visible"), it.property("opacity"), it.width(), it.height(), it.mapToScene(it.position()))
    print("root", root.width(), root.height(), "expanded", root.property("expanded"))
    img = view.grabWindow()
    img.save(out)
    print("page", root.property("page"), "showSettings", root.property("showSettings"), "history requests", len(asked), "png", out)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/history-page.png"))
