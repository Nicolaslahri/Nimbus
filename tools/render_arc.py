#!/usr/bin/env python3
"""Render a Nimbus arc scene offscreen to PNG frames and an MP4/GIF.

  python3 tools/render_arc.py --scene thinking --size 360 --seconds 3 --fps 30 --out /tmp/arc
  python3 tools/render_arc.py --sequence ready:1,thinking:2,complete:2 --size 160 --gif
  python3 tools/render_arc.py --scene speaking --level 0.6 --size 44

Always offscreen: QT_QPA_PLATFORM is forced here, a real window is never opened.
Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md (the scenes it renders).
"""
import argparse, os, shutil, subprocess, sys, tempfile, time

os.environ["QT_QPA_PLATFORM"] = "offscreen"          # never a real window
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
ARC = os.path.join(os.path.dirname(HERE), "shell", "arc")

WRAP = """
import QtQuick
import "file:%s" as Arc
Rectangle {
    id: bg
    width: %d; height: %d; color: "%s"
    Arc.ArcView {
        id: v
        objectName: "arc"
        anchors.centerIn: parent
        width: %d; height: %d
        preset: "%s"
        forceImage: true
        animate: false
        fixedDt: %f
%s
        showFace: false
    }
}
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default="thinking")
    ap.add_argument("--sequence", help="scene:seconds,scene:seconds (overrides --scene/--seconds)")
    ap.add_argument("--size", type=int, default=360)
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--out", default="arc_out")
    ap.add_argument("--preset", default="auto", choices=["auto", "orb", "card", "full"])
    ap.add_argument("--bg", default="#161725", help="backdrop colour (Nimbus glass navy)")
    ap.add_argument("--level", type=float, default=0.0, help="speaking level 0..1 (synthetic envelope when > 0)")
    ap.add_argument("--mic", type=float, default=0.0, help="mic level 0..1")
    ap.add_argument("--reduced", action="store_true", help="reduced motion (static formation)")
    ap.add_argument("--mp4", action="store_true")
    ap.add_argument("--gif", action="store_true")
    ap.add_argument("--keep-frames", action="store_true")
    ap.add_argument("--no-title", action="store_true")
    a = ap.parse_args()

    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    from PySide6.QtCore import QUrl
    import math

    app = QGuiApplication(sys.argv)
    pad = 12
    win = a.size + pad * 2
    qml = WRAP % (ARC.replace("\\", "/"), win, win, a.bg, a.size, a.size, a.preset, 1.0 / a.fps,
                  "        showTitle: false" if a.no_title else "")
    os.makedirs(a.out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".arcrender_", dir=a.out)
    qpath = os.path.join(tmp, "Wrap.qml")
    open(qpath, "w", encoding="utf-8").write(qml)
    v = QQuickView()
    v.setSource(QUrl.fromLocalFile(qpath))
    if v.errors():
        print(v.errors()); sys.exit(2)
    v.resize(win, win)
    v.show()
    from PySide6.QtCore import QEventLoop, QTimer
    def pump(ms):
        loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()
    pump(400)
    root = v.rootObject()
    from PySide6.QtCore import QObject
    arc = root.findChild(QObject, "arc")
    arc.setProperty("reducedMotion", a.reduced)

    seq = []
    if a.sequence:
        for part in a.sequence.split(","):
            n, _, s = part.partition(":")
            seq.append((n.strip(), float(s or 1)))
    else:
        seq = [(a.scene, a.seconds)]

    os.makedirs(a.out, exist_ok=True)
    for f in os.listdir(a.out):
        if f.startswith("frame_") and f.endswith(".png"):
            os.remove(os.path.join(a.out, f))
    frame = 0
    wall = []
    for name, secs in seq:
        arc.setProperty("scene", name)
        n = max(1, int(round(secs * a.fps)))
        for k in range(n):
            tt = frame / a.fps
            if a.level > 0:
                env = 0.5 + 0.5 * math.sin(tt * 11) * math.sin(tt * 3.1)
                arc.setProperty("speakLevel", a.level * env)
            arc.setProperty("micLevel", a.mic)
            t0 = time.perf_counter()
            arc.metaObject()  # keep the object alive
            arc.renderOnce()
            pump(1)
            img = v.grabWindow()
            wall.append((time.perf_counter() - t0) * 1000)
            img.save(os.path.join(a.out, "frame_%05d.png" % frame))
            frame += 1
    ms = float(arc.property("frameMs"))
    wall.sort()
    print("scene(s): %s  size %d  preset %s  frames %d" % (",".join(s for s, _ in seq), a.size, arc.property("effectivePreset"), frame))
    print("engine+draw JS time per frame (smoothed): %.2f ms; grab wall time median %.1f ms p95 %.1f ms"
          % (ms, wall[len(wall) // 2], wall[int(len(wall) * 0.95) - 1]))
    print("quality level %s, lines %s, discs %s" % (arc.property("quality"), arc.property("lineCount"), arc.property("discCount")))

    ff = shutil.which("ffmpeg")
    pattern = os.path.join(a.out, "frame_%05d.png")
    if (a.mp4 or a.gif) and not ff:
        print("ffmpeg not found, skipping video"); 
    if a.mp4 and ff:
        out = os.path.join(a.out, "arc.mp4")
        subprocess.run([ff, "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", pattern,
                        "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "16", out], check=True)
        print("wrote", out)
    if a.gif and ff:
        out = os.path.join(a.out, "arc.gif")
        pal = os.path.join(tmp, "pal.png")
        subprocess.run([ff, "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", pattern, "-vf", "palettegen", pal], check=True)
        subprocess.run([ff, "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", pattern, "-i", pal, "-lavfi", "paletteuse", out], check=True)
        print("wrote", out)
    if not a.keep_frames and (a.mp4 or a.gif):
        pass
    shutil.rmtree(tmp, ignore_errors=True)
    v.close()


if __name__ == "__main__":
    main()
