#!/usr/bin/env python3
"""Render the hero orb (borderless arc on a transparent backdrop) offscreen, to look at it.

  python3 tools/render_orb.py --sheet --out /tmp/orb            contact sheet: every state x dark/mid/bright
  python3 tools/render_orb.py --scene thinking --bg bright      one scene, frames in --out
  python3 tools/render_orb.py --scene speaking --level 0.7 --mp4
  python3 tools/render_orb.py --scene thinking --bg wall.jpg --orb 128 --frames 90 --skip 30
  python3 tools/render_orb.py --reduced --scene thinking        reduced-motion static frame
  python3 tools/render_orb.py --arc DIR                         use another copy of shell/arc (prototype)

Hero props are set only if the ArcView on disk has them (hero, orbD, glow, shade, ...), so the tool also
runs against older arc copies. Always offscreen: QT_QPA_PLATFORM is forced, no window is opened.
"""
import argparse, math, os, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
ARC = os.path.join(os.path.dirname(HERE), "shell", "arc")

# name -> (top, bottom). Sampled-wallpaper stand-ins: a night desktop, a mid-tone photo, a white document.
BACKDROPS = {"dark": ("#0e1018", "#1b1d30"), "mid": ("#5b6b86", "#8b7fa6"), "bright": ("#e9edf5", "#c7d6ee")}
# shade strength by backdrop (design doc 2: 0.30 dark, 0.40 mid, 0.50 bright)
SHADE = {"dark": 0.30, "mid": 0.40, "bright": 0.50}
# sheet rows: (label, scene, extra props)
STATES = [
    ("idle", "ready", {}),
    ("listening", "listening", {"micLevel": 0.6}),
    ("thinking", "thinking", {}),
    ("screenshot", "screenshot", {}),
    ("click", "click", {}),
    ("type", "type", {}),
    ("speaking", "speaking", {"speakLevel": 0.6}),
    ("done", "complete", {}),
    ("error", "fault", {}),
    ("review", "countdown", {"extra": {"cdLeft": 3, "cdTotal": 5}}),
]
QML = """
import QtQuick
import "file:%(arc)s" as Arc
Item {
    width: %(win)d; height: %(win)d
    %(bg)s
    Arc.ArcView {
        objectName: "arc"
        anchors.centerIn: parent
        width: %(canvas)d; height: %(canvas)d
        preset: "full"
        forceImage: true
        animate: false
        fixedDt: %(dt)f
        showTitle: false
        showFace: false
    }
}
"""


def bg_qml(bg, win):
    if bg in BACKDROPS:
        c0, c1 = BACKDROPS[bg]
        return 'Rectangle { anchors.fill: parent; gradient: Gradient { GradientStop { position: 0; color: "%s" } GradientStop { position: 1; color: "%s" } } }' % (c0, c1)
    if os.path.isfile(bg):
        return 'Image { anchors.fill: parent; fillMode: Image.PreserveAspectCrop; source: "file://%s" }' % os.path.abspath(bg)
    return 'Rectangle { anchors.fill: parent; color: "%s" }' % bg


def has_prop(obj, name):
    return obj.metaObject().indexOfProperty(name) >= 0


class Rig:
    def __init__(self, arc_dir, orb, bg, fps, win_scale=2.1, canvas_scale=1.75):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        from PySide6.QtCore import QUrl, QObject
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        self.orb, self.fps, self.bg = orb, fps, bg
        self.win = int(orb * win_scale)
        self.canvas = int(orb * canvas_scale)
        self.tmp = tempfile.mkdtemp(prefix="orbrender_")
        q = os.path.join(self.tmp, "W.qml")
        open(q, "w", encoding="utf-8").write(QML % dict(arc=arc_dir.replace("\\", "/"), win=self.win, canvas=self.canvas,
                                      dt=1.0 / fps, bg=bg_qml(bg, self.win)))
        self.view = QQuickView()
        self.view.setSource(QUrl.fromLocalFile(q))
        if self.view.errors():
            print(self.view.errors()); sys.exit(2)
        self.view.resize(self.win, self.win)
        self.view.show()
        self.pump(300)
        self.arc = self.view.rootObject().findChild(QObject, "arc")
        self.set("orbD", orb)            # both hero and prototype arcs call it orbD
        self.set("hero", True)
        self.set("glow", 3)
        self.set("glowStyle", 3)         # prototype name
        self.set("shade", SHADE.get(bg, 0.40))
        self.set("vignette", SHADE.get(bg, 0.40))

    def set(self, name, value):
        if has_prop(self.arc, name):
            self.arc.setProperty(name, value)

    def pump(self, ms):
        from PySide6.QtCore import QEventLoop, QTimer
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def frame(self, k, scene_props):
        """Advance one step with the synthetic mic / voice envelopes, return a QImage."""
        t = k / self.fps
        for n, val in scene_props.items():
            if n == "micLevel":
                val = val * (0.55 + 0.45 * math.sin(t * 9) * math.sin(t * 2.3))
            elif n == "speakLevel":
                val = val * (0.55 + 0.45 * math.sin(t * 11) * math.sin(t * 3.1))
            self.arc.setProperty(n, val)
        self.arc.renderOnce()
        self.pump(1)
        return self.view.grabWindow()

    def play(self, scene, props, skip, frames):
        self.arc.setProperty("scene", scene)
        for n in ("micLevel", "speakLevel"):
            self.arc.setProperty(n, 0.0)
        out = []
        for k in range(skip + frames):
            img = self.frame(k, props)
            if k >= skip:
                out.append(img)
        return out

    def close(self):
        self.view.close()
        shutil.rmtree(self.tmp, ignore_errors=True)


def make_sheet(args):
    from PySide6.QtGui import QImage, QPainter, QColor, QFont
    from PySide6.QtCore import QRect, Qt
    backs = ["dark", "mid", "bright"]
    cell = int(args.orb * 2.1)
    lab = 90
    sheet = QImage(lab + cell * len(backs), cell * len(STATES), QImage.Format_RGB32)
    sheet.fill(QColor("#0b0c14"))
    p = QPainter(sheet)
    p.setPen(QColor("#d8dbf0")); f = QFont(); f.setPixelSize(13); p.setFont(f)
    for ci, b in enumerate(backs):
        rig = Rig(args.arc, args.orb, b, args.fps)
        rig.set("reducedMotion", args.reduced)
        for ri, (label, scene, props) in enumerate(STATES):
            img = rig.play(scene, props, args.skip, 1)[0]
            p.drawImage(lab + ci * cell, ri * cell, img)
            if ci == 0:
                p.drawText(QRect(8, ri * cell, lab - 8, cell), Qt.AlignVCenter | Qt.AlignLeft, label)
        rig.close()
    p.end()
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "sheet.png")
    sheet.save(path)
    print("wrote", path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scene", default="thinking")
    ap.add_argument("--orb", type=int, default=112, help="orb diameter in logical px (80..160)")
    ap.add_argument("--bg", default="dark", help="dark | mid | bright | #rrggbb | path to a wallpaper image")
    ap.add_argument("--frames", type=int, default=1)
    ap.add_argument("--skip", type=int, default=45, help="warm-up frames before the first saved one")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--level", type=float, default=0.0, help="speaking level 0..1")
    ap.add_argument("--mic", type=float, default=0.0, help="mic level 0..1")
    ap.add_argument("--reduced", action="store_true", help="reduced motion")
    ap.add_argument("--sheet", action="store_true", help="contact sheet of every state on dark, mid and bright")
    ap.add_argument("--mp4", action="store_true")
    ap.add_argument("--arc", default=ARC, help="directory holding ArcView.qml (default shell/arc)")
    ap.add_argument("--out", default="orb_out")
    a = ap.parse_args()
    a.orb = max(80, min(160, a.orb))
    if a.sheet:
        make_sheet(a); return
    rig = Rig(a.arc, a.orb, a.bg, a.fps)
    rig.set("reducedMotion", a.reduced)
    props = {}
    if a.level > 0: props["speakLevel"] = a.level
    if a.mic > 0: props["micLevel"] = a.mic
    for label, scene, p in STATES:
        if scene == a.scene:
            props = {**p, **props}
    os.makedirs(a.out, exist_ok=True)
    for f in os.listdir(a.out):
        if f.startswith("f_") and f.endswith(".png"): os.remove(os.path.join(a.out, f))
    imgs = rig.play(a.scene, props, a.skip, a.frames)
    for i, img in enumerate(imgs):
        img.save(os.path.join(a.out, "f_%04d.png" % i))
    print("wrote %d frame(s) to %s (scene %s, orb %d, bg %s, hero props: %s)" % (
        len(imgs), a.out, a.scene, a.orb, a.bg, has_prop(rig.arc, "hero")))
    if a.mp4 and shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", os.path.join(a.out, "f_%04d.png"),
                        "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "16", os.path.join(a.out, "orb.mp4")], check=True)
        print("wrote", os.path.join(a.out, "orb.mp4"))
    rig.close()


if __name__ == "__main__":
    main()
