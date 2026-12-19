"""Render a drawing scene over a sample screenshot to PNG (offscreen Qt, software renderer).

    python -m drawing.harness.render scene.json out.png [--grab-ms 1500] [--bg screenshot.png]

A scene is JSON: {"screen": {"w":1920,"h":1080,"iw":1280,"ih":720}, "actions": [{"do":"draw",...}, {"do":"next"}, ...],
"marks": [...optional, default sample app...]}. Actions are the model's: draw, draw_edit, clear_drawing, plus the
voice words next/back. The final visible drawings are rendered with the same QML the shell and Windows hosts use.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def run_scene(scene: dict, dark: bool = False) -> tuple[list[dict], "object"]:
    sys.path.insert(0, str(ROOT))
    from drawing import providers
    from drawing.engine import DrawEngine
    from drawing.geometry import Monitor, ShotMap
    from . import sample

    s = scene.get("screen", {})
    w, h = s.get("w", 1920), s.get("h", 1080)
    iw, ih = s.get("iw", 1280), s.get("ih", round(h * s.get("iw", 1280) / w))
    ox, oy = s.get("x", 0), s.get("y", 0)       # a second monitor sits at an offset in the global layout
    shot = ShotMap.plain("HARNESS", ox, oy, w, h, iw, ih)
    marks = scene.get("marks") or sample.marks(ox=ox, oy=oy)
    words = [providers.Word(t, providers.Box(b[0] + ox, b[1] + oy, b[2], b[3], "HARNESS", "ocr"), 0.95) for t, b in scene.get("words", [])]
    src = providers.build_sources(shot, marks=marks, words=(lambda: words) if words else None)
    events: list = []
    frame = sample.image(iw, ih, scene.get("dark", False))
    eng = DrawEngine(lambda ev, d: events.append(d), lambda: src, lambda: [Monitor("HARNESS", ox, oy, w, h)],
                     frame=lambda: frame)
    results = []
    for a in scene.get("actions", []):
        do = a.get("do", "draw")
        if do == "draw":
            results.append(eng.draw(a))
        elif do == "draw_edit":
            results.append(eng.edit(a))
        elif do == "clear_drawing":
            results.append(eng.clear(a))
        elif do in ("next", "back"):
            results.append(eng.step(1 if do == "next" else -1))
        elif do == "voice":
            results.append(eng.voice(a["text"]) or {"ok": False})
    for r in results:
        if not r.get("ok", True):
            print("note:", r, file=sys.stderr)
    return [eng.payload(d) for d in eng.store.visible()], (shot, eng)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scene")
    ap.add_argument("out")
    ap.add_argument("--grab-ms", type=int, default=1500)
    ap.add_argument("--bg", default="")
    ap.add_argument("--reduce-motion", action="store_true")
    ap.add_argument("--dark", action="store_true", help="dark app window under the drawings")
    ap.add_argument("--dpr", type=float, default=0, help="screenshot pixels per layout point (2 = HiDPI)")
    ap.add_argument("--origin", default="", help="x,y of this monitor in the global layout, e.g. 1920,0")
    a = ap.parse_args(argv)
    scene = json.loads(Path(a.scene).read_text(encoding="utf-8"))
    scr = scene.setdefault("screen", {})
    if a.dark:
        scene["dark"] = True
    if a.dpr:
        scr["iw"], scr["ih"] = round(scr.get("w", 1920) * a.dpr), round(scr.get("h", 1080) * a.dpr)
    if a.origin:
        scr["x"], scr["y"] = (float(v) for v in a.origin.split(","))
    payloads, (shot, _) = run_scene(scene, a.dark)
    w, h = scene.get("screen", {}).get("w", 1920), scene.get("screen", {}).get("h", 1080)

    os.environ["QT_QPA_PLATFORM"] = "offscreen"; os.environ.pop("QT_QPA_PLATFORMTHEME", None)
    os.environ.pop("QT_QPA_PLATFORMTHEME", None)
    os.environ.setdefault("QT_QUICK_BACKEND", "software")
    os.environ["QT_SCALE_FACTOR"] = "1"
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    os.environ["QT_FONT_DPI"] = "96"
    from PySide6.QtCore import QSize, QTimer, QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from . import sample

    scale = min(1.0, 1800 / w, 1000 / h)   # the offscreen screen is smaller than a 1920x1080 scene; DrawMap dpr does the scaling
    tmp = Path(tempfile.mkdtemp(prefix="nimbus-draw-"))
    bg = a.bg or str(tmp / "bg.png")
    if not a.bg:
        sample.image(scene["screen"].get("iw", w), scene["screen"].get("ih", h), scene.get("dark", False)).save(bg)
    outw, outh = round(w * scale), round(h * scale)
    qml = (HERE / "Scene.qml").read_text(encoding="utf-8").replace("SHELL_DRAW", (ROOT / "shell" / "draw").as_posix())
    (tmp / "Scene.qml").write_text(qml, encoding="utf-8")
    app = QGuiApplication(sys.argv[:1])
    v = QQuickView()
    ctx = v.rootContext()
    ctx.setContextProperty("sceneJson", json.dumps(payloads))
    ctx.setContextProperty("sceneScale", scale)
    ctx.setContextProperty("sceneW", w)
    ctx.setContextProperty("sceneH", h)
    ctx.setContextProperty("sceneX", scene["screen"].get("x", 0))
    ctx.setContextProperty("sceneY", scene["screen"].get("y", 0))
    ctx.setContextProperty("bgUrl", QUrl.fromLocalFile(bg))
    ctx.setContextProperty("reduceMotion", a.reduce_motion)
    v.setSource(QUrl.fromLocalFile(str(tmp / "Scene.qml")))
    if v.status() != QQuickView.Ready:
        print("ERR", [e.toString() for e in v.errors()], file=sys.stderr)
        return 1
    v.setResizeMode(QQuickView.SizeViewToRootObject)
    v.show()

    holder = {}

    def grab():
        # grab the root item, not the window: the offscreen screen is smaller than a 1920x1080 scene
        res = v.rootObject().grabToImage()
        holder["r"] = res

        def done():
            res.saveToFile(a.out)
            from PIL import Image
            im = Image.open(a.out)
            if im.size != (outw, outh):   # the offscreen screen can report a device pixel ratio
                im.resize((outw, outh), Image.LANCZOS).save(a.out)
            print("ok", a.out, f"({len(payloads)} drawings)")
            app.quit()
        res.ready.connect(done)
    QTimer.singleShot(a.grab_ms, grab)
    app.exec()
    return 0


if __name__ == "__main__":
    sys.exit(main())
