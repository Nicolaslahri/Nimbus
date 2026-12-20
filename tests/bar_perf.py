"""Offscreen render timing for the Windows bar's QML (windows/bar.qml + shell/*.qml).

Not a unit test (the numbers depend on the machine): run it by hand before and after a UI change.
    python3 tests/bar_perf.py [--json]
It uses Qt's software renderer on the offscreen platform, so it also runs on a machine without a display.
Measures: build_qml (cold and warm), QML load until the first frame, expanding the bar, idle frames and CPU
per second (collapsed and expanded), and the cost of a burst of status events.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "windows"))

from PySide6.QtCore import Q_ARG, QMetaObject, QObject, QTimer, QUrl, Signal, Slot, Property, QCoreApplication, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402


class StubBridge(QObject):
    client = Signal(str)
    voice = Signal(str)
    toggled = Signal()
    talkPressed = Signal()
    shown = Signal()
    relaunch = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.mask_calls = 0
        self.last_mask = ""
        self.settings_saves = 0

    avatarUrl = Property(str, lambda self: QUrl.fromLocalFile(str(ROOT / "shell" / "assets" / "avatar.png")).toString(),
                         constant=True)

    @Slot(str)
    def send(self, line): pass

    @Slot(str)
    def voiceSend(self, line): pass

    @Slot(result=str)
    def loadSettings(self): return "{}"

    @Slot()
    def resetPosition(self): pass

    @Slot(result=str)
    def screenInfo(self): return json.dumps({"screenW": 1280, "screenH": 720, "workArea": [0, 0, 1280, 720], "dpr": 1.0})

    @Slot(result=str)
    def orbHome(self): return "[-1, -1]"

    @Slot(float, float)
    def saveOrb(self, cx, cy): pass

    @Slot(bool, bool)
    def setKeys(self, on, exclusive): pass

    @Slot(result=str)
    def pointer(self): return "[-1, -1]"

    @Slot(str)
    def saveSettings(self, text): self.settings_saves += 1

    @Slot(str)
    def setMask(self, rects_json):
        self.mask_calls += 1
        self.last_mask = rects_json

    @Slot()
    def quit(self): pass


def spin(ms: int) -> None:
    end = time.perf_counter() + ms / 1000
    while time.perf_counter() < end:
        QCoreApplication.processEvents()
        time.sleep(0.001)


def main() -> int:
    import bar  # windows/bar.py
    app = QApplication(sys.argv)
    out: dict = {}

    d = Path(tempfile.mkdtemp(prefix="nimbus-qml-"))
    t = time.perf_counter(); bar.build_qml(d); out["build_qml_cold_ms"] = round((time.perf_counter() - t) * 1000, 2)
    t = time.perf_counter(); qml = bar.build_qml(d); out["build_qml_warm_ms"] = round((time.perf_counter() - t) * 1000, 2)

    view = QQuickView()
    view.setFlags(Qt.FramelessWindowHint)
    view.setColor(Qt.transparent)
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    br = StubBridge()
    view.rootContext().setContextProperty("bridge", br)
    view.resize(1280, 720)      # the bloom window is the monitor's work area
    frames = [0]
    view.frameSwapped.connect(lambda: frames.__setitem__(0, frames[0] + 1))

    t0 = time.perf_counter()
    view.setSource(QUrl.fromLocalFile(str(qml)))
    out["qml_load_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    if view.status() == QQuickView.Error:
        for e in view.errors():
            print(e.toString(), file=sys.stderr)
        return 1
    view.show()
    t1 = time.perf_counter()
    while frames[0] == 0 and time.perf_counter() - t1 < 5:
        QCoreApplication.processEvents()
    out["first_frame_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    spin(800)

    def idle(label: str, secs: float = 3.0) -> None:
        f0, c0, m0, w0 = frames[0], time.process_time(), br.mask_calls, time.perf_counter()
        spin(int(secs * 1000))
        dt = time.perf_counter() - w0
        out[f"{label}_frames_per_s"] = round((frames[0] - f0) / dt, 1)
        out[f"{label}_cpu_pct"] = round((time.process_time() - c0) / dt * 100, 1)
        out[f"{label}_mask_calls_per_s"] = round((br.mask_calls - m0) / dt, 1)

    # The orb breathes for a few seconds after any activity (8 s in bar.qml); "idle" is measured once that is over.
    f0 = frames[0]; spin(500)
    out["frames_right_after_start_per_s"] = round((frames[0] - f0) / 0.5, 1)
    spin(int(float(os.environ.get("PERF_SETTLE_S", "8.5")) * 1000))
    idle("idle_collapsed")
    f0 = frames[0]
    t = time.perf_counter()
    br.toggled.emit()
    while frames[0] == f0 and time.perf_counter() - t < 3:
        QCoreApplication.processEvents()
    out["expand_to_frame_ms"] = round((time.perf_counter() - t) * 1000, 1)
    spin(int(float(os.environ.get("PERF_SETTLE_S", "8.5")) * 1000))
    idle("idle_expanded")

    # a running task: the tray is on screen while steps arrive (what a real run looks like)
    root = view.rootObject()
    QMetaObject.invokeMethod(root, "send", Qt.DirectConnection, Q_ARG("QVariant", "do the thing"))
    spin(200)
    f0, t = frames[0], time.perf_counter()
    for i in range(300):
        br.client.emit(json.dumps({"ev": "status", "data": f"Working {i}"}))
        br.client.emit(json.dumps({"ev": "step", "data": {"id": f"s{i}", "label": f"Step {i}"}}))
        br.client.emit(json.dumps({"ev": "result", "data": {"id": f"s{i}", "ok": True}}))
        QCoreApplication.processEvents()
    out["task_900_events_ms"] = round((time.perf_counter() - t) * 1000, 1)
    out["task_900_events_frames"] = frames[0] - f0
    spin(300)
    br.client.emit(json.dumps({"ev": "exit", "data": {"ok": True, "ms": 1200}}))
    spin(300)

    # open the settings panel
    f0 = frames[0]
    t = time.perf_counter()
    root.setProperty("showSettings", True)
    while frames[0] == f0 and time.perf_counter() - t < 3:
        QCoreApplication.processEvents()
    out["open_settings_to_frame_ms"] = round((time.perf_counter() - t) * 1000, 1)

    if "--json" in sys.argv:
        print(json.dumps(out))
    else:
        for k, v in out.items():
            print(f"{k:34s} {v}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
