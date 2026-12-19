#!/usr/bin/env python3
"""Render shell QML components offscreen with a mock ui, for before/after screenshots and a load check.

    QT_QPA_PLATFORM=offscreen python3 tests/render_shell.py OUTDIR [scene ...]

Scenes: cards, cards2, preview, tray, bar. Exits non-zero if the QML reports errors. Needs PySide6.
"""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
from pathlib import Path
from PySide6.QtCore import QUrl, QTimer, QEventLoop
from PySide6.QtGui import QGuiApplication
from PySide6.QtQuick import QQuickView

HERE = Path(__file__).resolve().parent


def render(scenes, out):
    app = QGuiApplication.instance() or QGuiApplication([])
    out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for scene in scenes:
        view = QQuickView()
        errors = []
        view.engine().warnings.connect(lambda ws: errors.extend(w.toString() for w in ws))
        view.setSource(QUrl.fromLocalFile(str(HERE / "qml" / "Scene.qml")))
        root = view.rootObject()
        if root is None:
            print(scene, "failed to load", *[e.toString() for e in view.errors()], sep="\n  "); bad += 1; continue
        root.setProperty("scene", scene)
        view.setResizeMode(QQuickView.SizeViewToRootObject)
        view.resize(int(root.property("width")), int(root.property("height")))
        view.show()
        loop = QEventLoop(); QTimer.singleShot(700, loop.quit); loop.exec()
        img = view.grabWindow()
        dpr = view.devicePixelRatio()
        img = img.copy(0, 0, min(img.width(), int(root.property("width") * dpr)), min(img.height(), int(root.property("height") * dpr)))
        path = out / f"{scene}.png"
        img.save(str(path))
        errs = [e for e in errors if "Material" not in e]
        print(f"{scene}: {path} {img.width()}x{img.height()} warnings={len(errs)}")
        for e in errs[:10]: print("   ", e)
        bad += bool(errs)
        view.close()
    return bad


if __name__ == "__main__":
    outdir = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/nimbus-render")
    names = sys.argv[2:] or ["cards", "cards2", "preview", "tray", "bar"]
    sys.exit(1 if render(names, outdir) else 0)
