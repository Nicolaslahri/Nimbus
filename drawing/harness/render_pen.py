"""Render the pen-mode layer (InkLayer + PenToolbar) with preset strokes over the sample screen to PNG.

    python -m drawing.harness.render_pen out.png [--grab-ms 400]
"""
from __future__ import annotations

import argparse
import math
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

QML = '''import QtQuick
import "%s"
Rectangle {
    width: %d; height: %d; color: "#0d0e16"
    Image { anchors.fill: parent; source: bgUrl }
    InkLayer { anchors.fill: parent; preset: JSON.parse(strokesJson); family: "DejaVu Sans" }
}
'''


def demo_strokes(w: int, h: int):
    """A loop around the middle-right of the screen (pressure swells), and an underline with a tablet-like taper."""
    cx, cy = w * 0.737, h * 0.857
    N = 60
    loop = [[cx + 135 * math.cos(-2.2 + t / N * 7.0) * (1 + .05 * t / N), cy + 52 * math.sin(-2.2 + t / N * 7.0) * (1 + .05 * t / N),
             0.3 + 0.55 * math.sin(math.pi * t / N)] for t in range(N + 1)]
    under = [[w * 0.37 + i * 12, h * 0.40 + 5 * math.sin(i / 5), 0.2 + 0.7 * math.sin(math.pi * i / 22)] for i in range(23)]
    return [loop, under]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--grab-ms", type=int, default=400)
    ap.add_argument("--w", type=int, default=1920)
    ap.add_argument("--h", type=int, default=1080)
    a = ap.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.pop("QT_QPA_PLATFORMTHEME", None)
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    import json
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from . import sample
    tmp = Path(tempfile.mkdtemp(prefix="nimbus-pen-"))
    bg = tmp / "bg.png"
    sample.image(a.w, a.h).save(bg)
    (tmp / "Scene.qml").write_text(QML % ((ROOT / "shell" / "draw").as_uri(), a.w, a.h), encoding="utf-8")
    app = QGuiApplication(sys.argv[:1])
    from PySide6.QtCore import qInstallMessageHandler
    qInstallMessageHandler(lambda t, c, m: print('LOG', m, file=sys.stderr))
    v = QQuickView()
    ctx = v.rootContext()
    ctx.setContextProperty("bgUrl", QUrl.fromLocalFile(str(bg)))
    ctx.setContextProperty("strokesJson", json.dumps(demo_strokes(a.w, a.h)))
    v.setSource(QUrl.fromLocalFile(str(tmp / "Scene.qml")))
    if v.status() != QQuickView.Ready:
        print("ERR", [e.toString() for e in v.errors()], file=sys.stderr)
        return 1
    v.engine().warnings.connect(lambda ws: [print('QML', w.toString(), file=sys.stderr) for w in ws])
    v.setResizeMode(QQuickView.SizeViewToRootObject)
    v.show()
    holder = {}

    def grab():
        res = v.rootObject().grabToImage()
        holder["r"] = res
        res.ready.connect(lambda: (res.saveToFile(a.out), print("ok", a.out), app.quit()))
    QTimer.singleShot(a.grab_ms, grab)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
