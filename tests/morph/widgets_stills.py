#!/usr/bin/env python3
"""Offscreen stills of the desktop widgets as bloom tiles: the real WidgetView with frames the real widgets.py engine renders.

  QT_SCALE_FACTOR=1.3333 PYTHONPATH=. python3 tests/morph/widgets_stills.py --out DIR

Stills: all tiles; one tile hovered (the cross); one tile dragged somewhere else; all hidden (the orb menu's bead).
"""
import os, sys, argparse, json, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
from pathlib import Path
from PySide6.QtCore import QUrl, QTimer, QEventLoop, QPoint, Qt
from PySide6.QtGui import QGuiApplication, QColor
from PySide6.QtQuick import QQuickView
from PySide6.QtTest import QTest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
import widgets as W


def pump(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def engine_state():
    ev = []
    tmp = tempfile.mkdtemp()
    eng = W.Engine(lambda e, d: ev.append((e, d)), W.Store(tmp), None, sync=True)
    for t, pos in (("clock", (150, 70)), ("system", (362, 70)), ("agenda", (362, 230)), ("notes", (634, 70)), ("timers", (634, 250))):
        eng.create({"template": t}, quiet=True)
    ids = [w.id for w in eng.store.widgets.values()]
    for (t, pos), wid in zip((("clock", (150, 70)), ("system", (362, 70)), ("agenda", (362, 230)), ("notes", (634, 70)), ("timers", (634, 250))), ids):
        eng.move(wid, pos[0], pos[1])
    eng.tick()
    summ = eng.summary()
    frames = {}
    for e, d in ev:
        if e == "widget_frame":
            frames[d["id"]] = d["frame"]
    return summ, frames


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", required=True)
    a = ap.parse_args()
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    view = QQuickView(); view.setColor(QColor("#0b0d14")); view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(HERE / "WidgetsRig.qml")))
    if view.errors():
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    root = view.rootObject(); view.resize(1280, 760); view.show()
    summ, frames = engine_state()
    root.setProperty("list", summ); root.setProperty("frames", frames)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    pump(1200)
    view.grabWindow().save(str(out / "00_tiles.png"))
    # hover the second tile: its cross shows
    QTest.mouseMove(view, QPoint(int(362 + 120), int(70 + 60))); pump(500)
    view.grabWindow().save(str(out / "01_hovered.png"))
    # drag it anywhere
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, QPoint(362 + 120, 70 + 60)); pump(100)
    for k in range(1, 9):
        QTest.mouseMove(view, QPoint(362 + 120 + k * 40, 70 + 60 + k * 30)); pump(40)
    pump(300)
    view.grabWindow().save(str(out / "02_dragging.png"))
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, QPoint(362 + 120 + 320, 70 + 60 + 240)); pump(200)
    QTest.mouseMove(view, QPoint(5, 5)); pump(300)
    view.grabWindow().save(str(out / "03_moved.png"))
    root.setProperty("allHidden", True); pump(400)
    view.grabWindow().save(str(out / "04_all_hidden.png"))
    print("ok")


if __name__ == "__main__":
    main()
