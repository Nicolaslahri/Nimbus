#!/usr/bin/env python3
"""Render any QML file offscreen to PNG with PySide6 (software renderer).

  python tools/render_qml.py shell/ui/Gallery.qml -o /tmp/out
  python tools/render_qml.py shell/ui/Gallery.qml --scheme dark --scheme hc --scale 1.3 --fixture tools/fixtures/gallery.json

The target is loaded inside a small host that applies the scheme/accent/scale and exposes
the JSON fixture as the context property `fixture` (an object; `{}` when none is given).
Output: <out>/<name>-<scheme>.png for each scheme (default: dark and light).
"""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"  # never a real window on the user's desktop
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
os.environ.setdefault("QT_ENABLE_HIGHDPI_SCALING", "0")

from PySide6.QtCore import QTimer, QUrl, QEventLoop, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtQuick import QQuickView  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
UI_DIR = REPO / "shell" / "ui"

HOST = """
import QtQuick
// Written next to Theme.qml (see render): a host that imports the folder by URL gets its own
// Theme singleton, so the scheme it sets never reaches the components under test.
Item {
    id: host
    property int loaderStatus: loader.status
    property real cw: loader.item ? loader.item.implicitWidth : 0
    property real ch: loader.item ? loader.item.implicitHeight : 0
    Rectangle { anchors.fill: parent; color: Theme.bg }
    Component.onCompleted: {
        Theme.scheme = renderScheme
        if (renderAccent !== "") Theme.accentCustom = renderAccent
        Type.scale = renderScale
        Motion.mode = renderMotion
    }
    Loader { id: loader; anchors.fill: parent; source: "%(target)s" }
}
"""


def render(app, target: Path, scheme: str, out: Path, args, fixture) -> bool:
    view = QQuickView()
    ctx = view.rootContext()
    ctx.setContextProperty("fixture", fixture)
    ctx.setContextProperty("renderScheme", scheme)
    ctx.setContextProperty("renderAccent", args.accent or "")
    ctx.setContextProperty("renderScale", args.scale)
    ctx.setContextProperty("renderMotion", "on")  # deterministic frames: no animation
    ctx.setContextProperty("renderW", args.width)
    ctx.setContextProperty("renderH", args.height)
    ok = True

    def on_warn(warnings):
        nonlocal ok
        for w in warnings:
            print("QML:", w.toString(), file=sys.stderr)
            if "Error" in w.description() or "is not a type" in w.description() or "not installed" in w.description():
                ok = False

    view.engine().warnings.connect(on_warn)
    with tempfile.NamedTemporaryFile("w", prefix="_render_host_", suffix=".qml", delete=False, dir=UI_DIR) as f:
        try:
            src = target.resolve().relative_to(UI_DIR).as_posix()   # relative: shares the host's Theme singleton
        except ValueError:
            src = target.as_uri()
        f.write(HOST % {"ui": UI_DIR.as_posix(), "target": src})
        host_path = f.name
    view.setResizeMode(QQuickView.ResizeMode.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(host_path))
    if view.status() != QQuickView.Status.Ready:
        for e in view.errors():
            print("QML error:", e.toString(), file=sys.stderr)
        os.unlink(host_path)
        return False
    root = view.rootObject()
    view.setWidth(args.width or 800)
    view.setHeight(args.height or 600)
    view.show()

    def spin(ms):
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    spin(250)
    if root.property("loaderStatus") != 1:
        print("QML error: target did not load (Loader status %s)" % root.property("loaderStatus"), file=sys.stderr)
        ok = False
    if not args.width or not args.height:
        w = args.width or int(root.property("cw") or 800)
        h = args.height or int(root.property("ch") or 600)
        view.resize(w, h)
        spin(300)
    spin(args.wait)
    img = view.grabWindow()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(out))
    print(f"wrote {out} ({img.width()}x{img.height()})")
    view.close()
    os.unlink(host_path)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("qml", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=Path("render"))
    ap.add_argument("--scheme", action="append", choices=["dark", "light", "hc"])
    ap.add_argument("--fixture", type=Path, default=None)
    ap.add_argument("--accent", default=None, help="override accent, e.g. #e8a0ff")
    ap.add_argument("--scale", type=float, default=1.0, help="text scale (0.85 .. 1.5)")
    ap.add_argument("--width", type=int, default=0)
    ap.add_argument("--height", type=int, default=0)
    ap.add_argument("--wait", type=int, default=150, help="extra ms before the grab")
    args = ap.parse_args()

    fixture = {}
    fx = args.fixture
    if fx is None:
        guess = REPO / "tools" / "fixtures" / (args.qml.stem.lower() + ".json")
        fx = guess if guess.exists() else None
    if fx is not None:
        fixture = json.loads(fx.read_text("utf-8"))

    qInstallMessageHandler(lambda mode, ctx, msg: print("QT:", msg, file=sys.stderr))
    app = QGuiApplication(sys.argv[:1])
    target = args.qml.resolve()
    all_ok = True
    for scheme in args.scheme or ["dark", "light"]:
        out = args.out / f"{target.stem}-{scheme}.png"
        all_ok &= render(app, target, scheme, out, args, fixture)
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
