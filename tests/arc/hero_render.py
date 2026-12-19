#!/usr/bin/env python3
"""Render the hero orb (ArcView hero mode) offscreen on dark / mid / bright backdrops, as PNG frames or a contact sheet.

  python3 tests/arc/hero_render.py --scenes ready,thinking,listening --bg dark,bright --sheet /tmp/hero.png
  python3 tests/arc/hero_render.py --scene complete --times 0.1,0.4,0.8,1.5 --bg mid --out /tmp/hero_complete
  python3 tests/arc/hero_render.py --scene speaking --level 0.7 --mp4 /tmp/speaking.mp4 --seconds 3

Offscreen only: QT_QPA_PLATFORM is forced here, a real window is never opened.
"""
import argparse, math, os, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
HERE = os.path.dirname(os.path.abspath(__file__))
ARC = os.path.join(os.path.dirname(os.path.dirname(HERE)), "shell", "arc")
BGS = {"dark": ("#0e1018", "#1b1d30"), "mid": ("#5b6b86", "#8b7fa6"), "bright": ("#e9edf5", "#c7d6ee")}
LUMA = {"dark": 0.07, "mid": 0.42, "bright": 0.92}
QML = """
import QtQuick
import "file:%(arc)s" as Arc
Rectangle { width: %(w)d; height: %(w)d
  gradient: Gradient { GradientStop { position: 0; color: "%(c0)s" } GradientStop { position: 1; color: "%(c1)s" } }
  Arc.ArcView { objectName: "arc"; anchors.centerIn: parent; hero: true; orbD: %(orb)d; shade: %(shade)f; glow: %(glow)f
    forceImage: true; animate: false; fixedDt: %(dt)f; showTitle: false; reducedMotion: %(reduced)s } }
"""


def shade_for(bg):
    l = LUMA[bg]
    return 0.30 if l <= 0.30 else (0.30 + 0.10 * (l - 0.30) / 0.25 if l <= 0.55 else (0.40 + 0.10 * (l - 0.55) / 0.25 if l <= 0.80 else 0.50))


class Rig:
    def __init__(self, bg="dark", orb=112, fps=30, shade=None, glow=1.0, reduced=False):
        from PySide6.QtGui import QGuiApplication
        from PySide6.QtQuick import QQuickView
        from PySide6.QtCore import QUrl
        self.app = QGuiApplication.instance() or QGuiApplication(sys.argv)
        self.fps, self.win = fps, int(orb * 2.1)
        self.tmp = tempfile.mkdtemp(prefix="herorig_")
        c0, c1 = BGS[bg]
        open(self.tmp + "/W.qml", "w").write(QML % dict(arc=ARC, w=self.win, c0=c0, c1=c1, orb=orb, dt=1.0 / fps, reduced="true" if reduced else "false",
                                                        shade=shade_for(bg) if shade is None else shade, glow=glow))
        self.v = QQuickView()
        self.v.setSource(QUrl.fromLocalFile(self.tmp + "/W.qml"))
        if self.v.errors():
            raise RuntimeError(self.v.errors())
        self.v.resize(self.win, self.win)
        self.v.show()
        self.pump(250)
        self.arc = self.v.rootObject().findChild(__import__("PySide6.QtCore", fromlist=["QObject"]).QObject, "arc")

    def pump(self, ms):
        from PySide6.QtCore import QEventLoop, QTimer
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()

    def set(self, **kw):
        for k, val in kw.items():
            self.arc.setProperty(k, val)

    def step(self, n=1):
        for _ in range(n):
            self.arc.renderOnce(); self.pump(1)

    def grab(self):
        return self.v.grabWindow()

    def close(self):
        self.v.close(); shutil.rmtree(self.tmp, ignore_errors=True)


def run_scene(rig, scene, times, level=0.0, mic=0.0, extra=None, warm=0.0):
    """Select the scene, step the clock, return a QImage at each requested time (seconds since select)."""
    rig.set(scene=scene, seq=rig.arc.property("seq") + 1)
    if extra is not None:
        rig.set(extra=extra)
    imgs, k, dt = [], 0, 1.0 / rig.fps
    for t in times:
        while k * dt < t + warm:
            if level > 0:
                rig.set(speakLevel=level * (0.5 + 0.5 * math.sin(k * 0.37) * math.sin(k * 0.11 + 1)))
            if mic > 0:
                rig.set(micLevel=mic * (0.5 + 0.5 * math.sin(k * 0.5) * math.sin(k * 0.13)))
            rig.step(); k += 1
        imgs.append(rig.grab())
    return imgs


def sheet(rows, path, label_h=14):
    """rows: list of (label, [QImage])  ->  PNG contact sheet."""
    from PySide6.QtGui import QImage, QPainter, QColor
    iw, ih = rows[0][1][0].width(), rows[0][1][0].height()
    cols = max(len(r[1]) for r in rows)
    out = QImage(iw * cols, (ih + label_h) * len(rows), QImage.Format_RGB32); out.fill(QColor("#000"))
    p = QPainter(out); p.setPen(QColor("#fff"))
    for ri, (label, imgs) in enumerate(rows):
        y = ri * (ih + label_h)
        p.drawText(4, y + 11, label)
        for ci, im in enumerate(imgs):
            p.drawImage(ci * iw, y + label_h, im)
    p.end(); out.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenes", default=""); ap.add_argument("--scene", default="")
    ap.add_argument("--bg", default="dark"); ap.add_argument("--orb", type=int, default=112)
    ap.add_argument("--times", default="1.5"); ap.add_argument("--level", type=float, default=0.0); ap.add_argument("--mic", type=float, default=0.0)
    ap.add_argument("--fps", type=int, default=30); ap.add_argument("--glow", type=float, default=1.0); ap.add_argument("--shade", type=float, default=None)
    ap.add_argument("--reduced", action="store_true")
    ap.add_argument("--sheet"); ap.add_argument("--out"); ap.add_argument("--mp4"); ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--zoom", type=int, default=1, help="integer upscale of saved frames")
    a = ap.parse_args()
    scenes = [s for s in (a.scenes or a.scene or "thinking").split(",") if s]
    times = [float(x) for x in a.times.split(",")]
    bgs = a.bg.split(",")
    if a.mp4:
        rig = Rig(bgs[0], a.orb, a.fps, a.shade, a.glow, a.reduced)
        d = tempfile.mkdtemp(prefix="heroclip_")
        n = int(a.seconds * a.fps)
        imgs = run_scene(rig, scenes[0], [i / a.fps for i in range(n)], a.level, a.mic)
        for i, im in enumerate(imgs):
            im.save(os.path.join(d, "f_%04d.png" % i))
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", d + "/f_%04d.png", "-pix_fmt", "yuv420p", a.mp4], check=True)
        shutil.rmtree(d); rig.close(); print(a.mp4); return
    rows = []
    for bg in bgs:
        rig = Rig(bg, a.orb, a.fps, a.shade, a.glow, a.reduced)
        for s in scenes:
            imgs = run_scene(rig, s, times, a.level, a.mic)
            rows.append(("%s  %s  t=%s" % (s, bg, a.times), imgs))
        rig.close()
    if a.sheet:
        sheet(rows, a.sheet); print(a.sheet)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        for label, imgs in rows:
            for i, im in enumerate(imgs):
                im.save(os.path.join(a.out, "%s_%d.png" % (label.split()[0] + "_" + label.split()[1], i)))


if __name__ == "__main__":
    main()
