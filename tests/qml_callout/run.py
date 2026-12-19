"""Out-of-process QML runner for the callout family tests.

    python tests/qml_callout/run.py '<json job>'  ->  one JSON line on stdout

job: {"type": "Callout", "spec": {...}, "mon": {x,y,w,h,dpr}, "w": 800, "h": 600, "props": ["hits", ...],
      "png": "/path/out.png", "wait_ms": 1200, "hover": [x, y] | null, "extra": "qml props string"}
The component is drawn over a flat "app" background; the named properties are read back as JSON.
"""
import json
import os
import sys
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.pop("QT_QPA_PLATFORMTHEME", None)
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ["QT_SCALE_FACTOR"] = "1"
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
os.environ["QT_FONT_DPI"] = "96"

ROOT = Path(__file__).resolve().parents[2]
QML = """import QtQuick
import "%(draw)s"
Rectangle {
    width: %(w)d; height: %(h)d; color: "#e8ebf2"
    Rectangle { x: 40; y: 40; width: %(w)d - 80; height: %(h)d - 80; color: "#ffffff"; border.color: "#c3c8d6" }
    %(target)s
    %(type)s { objectName: "sut"; spec: %(spec)s; mon: %(mon)s; family: "DejaVu Sans"; mono: "DejaVu Sans Mono"; %(extra)s }
}
"""


def main() -> int:
    job = json.loads(sys.argv[1])
    from PySide6.QtCore import QObject, QTimer, QUrl, QPoint, Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtTest import QTest

    qml = QML % {"draw": QUrl.fromLocalFile(str(ROOT / "shell" / "draw")).toString(), "w": job["w"], "h": job["h"], "type": job["type"],
                 "spec": json.dumps(job["spec"]), "mon": json.dumps(job["mon"]), "extra": job.get("extra", ""),
                 "target": ('Rectangle { x: %d; y: %d; width: %d; height: %d; radius: 8; color: "#dfe6ff"; border.color: "#7b8bd6"; '
                            'Text { anchors.centerIn: parent; text: "Save"; font.pixelSize: 15 } }' % tuple(job["tgt"])) if job.get("tgt") else ""}
    tmp = Path(job["png"]).parent / f"scene_{job['type']}.qml"
    tmp.write_text(qml)
    app = QGuiApplication(sys.argv[:1])
    v = QQuickView()
    v.setSource(QUrl.fromLocalFile(str(tmp)))
    if v.status() != QQuickView.Ready:
        print(json.dumps({"error": [e.toString() for e in v.errors()]}))
        return 1
    v.setResizeMode(QQuickView.SizeViewToRootObject)
    v.show()
    out = {}

    def read():
        sut = v.rootObject().findChild(QObject, "sut")
        for p in job.get("props", []):
            val = sut.property(p)
            out[p] = val.toVariant() if hasattr(val, "toVariant") else val
        res = v.rootObject().grabToImage()
        holder.append(res)

        def done():
            res.saveToFile(job["png"])
            from PIL import Image
            im = Image.open(job["png"])
            if im.size != (job["w"], job["h"]):
                im.resize((job["w"], job["h"]), Image.LANCZOS).save(job["png"])
            print(json.dumps(out, default=lambda o: [o.x(), o.y()] if hasattr(o, "x") else str(o)))
            app.quit()
        QTimer.singleShot(150, done)

    holder = []
    hv = job.get("hover")
    if hv:
        def move():
            QTest.mouseMove(v, QPoint(int(hv[0]), int(hv[1])))
        QTimer.singleShot(200, move)
    QTimer.singleShot(job.get("wait_ms", 1200), read)
    app.exec()
    return 0


sys.exit(main())
