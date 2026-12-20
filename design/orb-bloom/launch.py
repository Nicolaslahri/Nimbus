"""Nimbus bloom study: the orb draws its own pills. Local preview only: no daemon, microphone or network.

  python3 design/orb-bloom/launch.py              a see-through window on the desktop
  python3 design/orb-bloom/launch.py --shots DIR  offscreen frames instead (for checking)
"""
import os, sys
from pathlib import Path

SHOTS = sys.argv[sys.argv.index("--shots") + 1] if "--shots" in sys.argv else None
if SHOTS:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ.setdefault("QT_QUICK_BACKEND", "software")

from PySide6.QtCore import QUrl, Qt, QTimer, QEventLoop, QMetaObject, Q_ARG
from PySide6.QtGui import QGuiApplication, QColor
from PySide6.QtQuick import QQuickView, QQuickWindow

if __name__ == "__main__":
    if not SHOTS:
        QQuickWindow.setDefaultAlphaBuffer(True)
    app = QGuiApplication(sys.argv[:1])
    view = QQuickView()
    view.setTitle("Nimbus bloom")
    view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setColor(QColor("#06070b") if SHOTS else QColor(Qt.transparent))
    if not SHOTS:
        view.setFlags(Qt.Window | Qt.FramelessWindowHint)
    SETTINGS = "--settings" in sys.argv          # the settings window study instead of the bar
    view.setSource(QUrl.fromLocalFile(str(Path(__file__).with_name("SettingsStudy.qml" if SETTINGS else "Bloom.qml").resolve())))
    root = view.rootObject()
    if not root:
        raise SystemExit("\n".join(e.toString() for e in view.errors()))
    view.engine().quit.connect(app.quit)
    W = 1180 if SETTINGS else 1280
    view.resize(W, 760)
    if SETTINGS: view.setTitle("Nimbus settings study")
    if not SHOTS:      # a fixed size, so tiling compositors float it
        from PySide6.QtCore import QSize
        view.setMinimumSize(QSize(W, 760)); view.setMaximumSize(QSize(W, 760))
    view.show()
    if "--bench" in sys.argv:              # time every state on the real screen, write the numbers, quit
        import json
        out, res, st = sys.argv[sys.argv.index("--bench") + 1], [], {"i": 0}
        beats = root.property("beats").toVariant()
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", 0))
        def tick():
            n = root.property("fN") or 1
            b = beats[st["i"]]
            res.append({"i": st["i"], "n": b["n"], "scene": b.get("scene"), "avg_ms": round(root.property("fSum") / n * 1000, 1),
                        "max_ms": round(root.property("fMax") * 1000, 1), "slow": root.property("fSlow"), "frames": n})
            st["i"] += 1
            if st["i"] >= len(beats):
                Path(out).write_text(json.dumps(res, indent=0)); app.quit(); return
            QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", st["i"]))
        t = QTimer(); t.timeout.connect(tick); t.start(2200)
        sys.exit(app.exec())
    if not SHOTS:
        sys.exit(app.exec())
    Path(SHOTS).mkdir(parents=True, exist_ok=True)
    root.setProperty("offline", True)
    def run(seconds):
        for _ in range(int(seconds * 30)):
            QMetaObject.invokeMethod(root, "step", Q_ARG("QVariant", 1 / 30))
            loop = QEventLoop(); QTimer.singleShot(4, loop.quit); loop.exec()
    n = 0
    def snap(name):
        global n
        view.grabWindow().save(str(Path(SHOTS) / ("%02d_%s.png" % (n, name)))); n += 1
    names = [(b["g"] + "_" + b["n"]).replace(" ", "-") for b in root.property("beats").toVariant()] if hasattr(root.property("beats"), "toVariant") else None
    count = len(root.property("beats").toVariant()) if names is None else len(names)
    only = [int(x) for x in sys.argv[sys.argv.index("--only") + 1].split(",")] if "--only" in sys.argv else range(count)
    for i in only:
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", i)); run(0.5)
        loop = QEventLoop(); QTimer.singleShot(1100, loop.quit); loop.exec()      # let the wall-clock fades finish
        run(2.2); snap(names[i] if names else "s%d" % i)
        if "--film" in sys.argv:                     # more moments of the same state, a second and a bit apart
            for k in range(int(sys.argv[sys.argv.index("--film") + 1])):
                run(0.72); snap((names[i] if names else "s%d" % i) + "_%02d" % k)
    print("ok")
