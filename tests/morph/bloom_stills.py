#!/usr/bin/env python3
"""Offscreen stills of the bloom stage: the prototype's 81 beats mapped to real beats (tests/morph/BloomRig.qml).

  QT_SCALE_FACTOR=1.3333 python3 tests/morph/bloom_stills.py --out DIR [--only 0,5,9] [--hc] [--w 1280 --h 760]

Always offscreen with the software renderer. Nothing talks to a daemon.
"""
import os, sys, argparse
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
from pathlib import Path
from PySide6.QtCore import QUrl, QTimer, QEventLoop, QMetaObject, Q_ARG
from PySide6.QtGui import QGuiApplication, QColor
from PySide6.QtQuick import QQuickView

HERE = Path(__file__).resolve().parent


def make(hc=False, w=1280, h=760):
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    view = QQuickView()
    view.setColor(QColor("#06070b"))
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(HERE / "BloomRig.qml")))
    if view.errors():
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    root = view.rootObject()
    root.setProperty("hc", hc)
    view.resize(w, h)
    view.show()
    return app, view, root


def pump(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def run(root, seconds):
    for _ in range(int(seconds * 30)):
        QMetaObject.invokeMethod(root, "step", Q_ARG("QVariant", 1 / 30))
        pump(4)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="")
    ap.add_argument("--hc", action="store_true")
    ap.add_argument("--w", type=int, default=1280)
    ap.add_argument("--h", type=int, default=760)
    a = ap.parse_args()
    app, view, root = make(a.hc, a.w, a.h)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    beats = root.property("protoBeats").toVariant()
    only = [int(x) for x in a.only.split(",")] if a.only else range(len(beats))
    for i in only:
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", i))
        run(root, 0.5); pump(1100); run(root, 2.2)
        name = (beats[i]["g"] + "_" + beats[i]["n"]).replace(" ", "-").replace(":", "").replace("’", "")
        view.grabWindow().save(str(out / ("%02d_%s.png" % (i, name))))
    print("ok", len(list(only)))


if __name__ == "__main__":
    main()
