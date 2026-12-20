"""Offscreen checks for the event preview. Run in its own process."""
import os
from pathlib import Path

os.environ.update(QT_QPA_PLATFORM="offscreen", QT_QUICK_BACKEND="software")
from PySide6.QtCore import QObject, QPoint, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest

app = QGuiApplication([])
view = QQuickView()
view.setSource(QUrl.fromLocalFile(str(Path(__file__).resolve().with_name("Duet.qml"))))
root = view.rootObject()
assert root, view.errors()
root.setProperty("recording", True)
view.show()
arc = root.findChild(QObject, "arc")


def step(dt=1 / 30):
    root.advance(dt)
    app.processEvents()
    assert not view.grabWindow().isNull()


expected = """listening userspeaking thinking doc-scan speaking complete ready
applaunch screenshot click scroll loop-scroll shortcut type notebook learn
waiting handoff desktop lens vault otp pay clone powershell eq countdown
alarm muted dormant waking wifi tunnel paired offline reconnecting fault
switching ota ignition""".split()
for i, scene in enumerate(expected):
    root.eventAt(i)
    for _ in range(6):
        step()
    assert arc.property("scene") == scene, (i, arc.property("scene"))
    assert arc.property("discCount") > 0
root.eventAt(0)
step(1.7)
assert arc.property("scene") == "userspeaking"
for index, name, level in [(1, "micInput", "micLevel"), (4, "replyInput", "speakLevel")]:
    root.eventAt(index)
    for value in [0, 0.9, 0.1]:
        root.setProperty(name, value)
        step()
        assert abs(arc.property(level) - value) < 0.001
QTest.keyClick(view, Qt.Key_1)
step(1.5)
paints = arc.property("paintCount")
QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, QPoint(480, 437))
assert not root.property("ticking")
QTest.keyClick(view, Qt.Key_2)
step(1.5)
QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, QPoint(553, 463))
assert root.property("track") == 1
assert arc.property("paintCount") == paints
print("Passed 40 event routes, voice inputs, auto-advance, controls and hidden Arc checks")
