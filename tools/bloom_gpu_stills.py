#!/usr/bin/env python3
"""Stills of the bloom stage on a real GPU scene graph, shader path against the 2D canvas path, to prove the look is the same.

  QT_QPA_PLATFORM=xcb python3 tools/bloom_gpu_stills.py --out DIR [--cpu] [--states eyes,timer-figure,...] [--scale 1.3333]
  python3 tools/bloom_gpu_stills.py compare DIR_GPU DIR_CPU      mean/max pixel difference and SSIM per still

The stage is stepped by hand (offscreen=true: fixed dt, no wall clock) so the two paths see the same clock. The bead seeds are
random per run, so figures differ a little in twinkle; the eyes are deterministic.
"""
import os, sys, argparse
from pathlib import Path
HERE = Path(__file__).resolve().parent
STATES = {"idle": 1, "eyes": 2, "listening": 6, "thinking": 9, "speaking": 10, "typing": 11, "timer-figure": 31, "weather-figure": 34,
          "reminder-figure": 33, "sum-figure": 37, "convert-figure": 38, "time-figure": 39, "playing": 36}


def compare(a, b):
    import numpy as np
    from PIL import Image
    try:
        from skimage.metrics import structural_similarity as ssim
    except ImportError:
        ssim = None
    worst = 1.0
    for f in sorted(Path(a).glob("*.png")):
        g = Path(b) / f.name
        if not g.exists(): continue
        x = np.asarray(Image.open(f).convert("RGB")).astype(float); y = np.asarray(Image.open(g).convert("RGB")).astype(float)
        d = np.abs(x - y)
        s = ssim(x, y, channel_axis=2, data_range=255) if ssim else float("nan")
        worst = min(worst, s) if s == s else worst
        print(f"{f.name:28s} mean {d.mean():.3f}  max {d.max():.0f}  ssim {s:.4f}")
    return worst


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "compare":
        compare(sys.argv[2], sys.argv[3]); return
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--cpu", action="store_true")
    ap.add_argument("--states", default="eyes,timer-figure,weather-figure,reminder-figure,idle,listening,typing")
    ap.add_argument("--seconds", type=float, default=3.0)
    a = ap.parse_args()
    os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
    from PySide6.QtCore import QUrl, QTimer, QEventLoop, QMetaObject, Q_ARG
    from PySide6.QtGui import QGuiApplication, QColor
    from PySide6.QtQuick import QQuickView
    app = QGuiApplication(sys.argv[:1])
    view = QQuickView(); view.setColor(QColor("#06070b")); view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(HERE.parent / "tests" / "morph" / "BloomRig.qml")))
    if view.errors(): raise SystemExit("\n".join(e.toString() for e in view.errors()))
    root = view.rootObject(); root.setProperty("gpu", not a.cpu)
    view.resize(1280, 760); view.show()

    def pump(ms):
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()
    pump(600)
    print("api", view.rendererInterface().graphicsApi(), "cpu path" if a.cpu else "gpu path")
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    for name in a.states.split(","):
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", STATES[name]))
        for _ in range(int(a.seconds * 30)):
            QMetaObject.invokeMethod(root, "step", Q_ARG("QVariant", 1 / 30)); pump(6)
        pump(1000)
        for _ in range(3):
            QMetaObject.invokeMethod(root, "step", Q_ARG("QVariant", 1 / 30)); pump(30)
        view.grabWindow().save(str(out / f"{name}.png"))
    view.close()


if __name__ == "__main__":
    main()
