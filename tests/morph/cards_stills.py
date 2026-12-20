#!/usr/bin/env python3
"""Offscreen stills of the Cards group on the real stage: real card payloads in a mock ui (tests/morph/CardsRig.qml).

  QT_SCALE_FACTOR=1.3333 python3 tests/morph/cards_stills.py --out DIR [--only 0,5,9]

Software renderer, nothing talks to a daemon.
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
    ap.add_argument("--w", type=int, default=1280)
    ap.add_argument("--h", type=int, default=760)
    a = ap.parse_args()
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    view = QQuickView(); view.setColor(QColor("#06070b")); view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(HERE / "CardsRig.qml")))
    if view.errors():
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    root = view.rootObject(); view.resize(a.w, a.h); view.show()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    names = root.property("names").toVariant()
    only = [int(x) for x in a.only.split(",")] if a.only else range(len(names))
    for i in only:
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", i))
        run(root, 0.5); pump(300); run(root, 1.5)
        QMetaObject.invokeMethod(root, "after"); run(root, 0.9)
        view.grabWindow().save(str(out / ("%02d_%s.png" % (i, names[i].replace(" ", "-")))))
        print(i, names[i], root.property("beatNow"), root.property("dbg") if os.environ.get("DBG") else "")
    print("ok")


if __name__ == "__main__":
    main()
