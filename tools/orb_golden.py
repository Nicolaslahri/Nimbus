#!/usr/bin/env python3
"""Golden reference frames of the hero orb, and the frame-by-frame comparison a new renderer must pass.

  python3 tools/orb_golden.py capture --size 112 --out DIR            every scene, 60 frames @ 30 fps each, PNG + MP4
  python3 tools/orb_golden.py capture --size 360 --scenes thinking,eq --out DIR
  python3 tools/orb_golden.py compare GOLDEN_DIR NEW_DIR [--min 0.95]  per scene / per frame SSIM, exit 1 below --min
  python3 tools/orb_golden.py layers --size 112 --out DIR [--scenes a,b] [--sheet]
        parity of the hero light layers only (vignette + bloom + scene signature): the Canvas painters in ArcHero.js against a
        float raster of the numeric primitives ArcHero.collectAll() hands the shader. Per scene/frame SSIM + max error, exit 1
        below --min or above --max-err; --sheet writes canvas | prims | diff x8 side-by-sides.

Layout: DIR/<size>/<scene>/f_0000.png ... and DIR/<size>/<scene>.mp4.  Always offscreen (QT_QPA_PLATFORM=offscreen).
Frames start at scene entry (no warm-up) so the enter/morph is covered. Fixed dt 1/30, dark backdrop, hero shade 0.30,
the scene inputs of SCENE_PROPS below, so a capture can be reproduced. `--arc DIR` renders another copy of shell/arc.
Known non-determinism of the CURRENT renderer: ArcView derives the mid/high speech bands from wall-clock
(sin(now*7.3), sin(now*11.1)), so the `speaking` scene differs a little between captures.
"""
import argparse, os, shutil, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# scene -> inputs held for the whole capture (what the daemon would feed it)
SCENE_PROPS = {
    "listening": {"micLevel": 0.6}, "userspeaking": {"micLevel": 0.6}, "speaking": {"speakLevel": 0.6},
    "ota": {"progress": 0.5},
    "countdown": {"extra": {"cdLeft": 3, "cdTotal": 5}}, "alarm": {"extra": {"cdLeft": 0, "cdTotal": 5}},
    "loop-scroll": {"extra": {"loopSpeed": 1}}, "lens": {"extra": {"cam": 1}}, "doc-scan": {"extra": {"analysing": False}},
    "pay": {"extra": {"stage": 1}}, "otp": {"extra": {"filled": 3}}, "vault": {"extra": {"fraction": 0.5}},
    "clone": {"extra": {"fraction": 0.5, "stage": 1}}, "eq": {"speakLevel": 0.6},
    "shortcut": {"keyCount": 3}, "scroll": {"scrollDir": 1},
}


def scene_ids(arc):
    import re
    src = open(os.path.join(arc, "ArcScenes.js"), encoding="utf-8").read()
    mods = re.findall(r'\.import "(scenes/[^"]+)" as [SM]\d+', src)
    ids = []
    for m in mods:
        t = open(os.path.join(arc, m), encoding="utf-8").read()
        ids.append(re.search(r'^var id\s*=\s*"([^"]+)"', t, re.M).group(1))
    return ids


def capture(a):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    import render_orb as R
    R.os.environ["QT_QPA_PLATFORM"] = "offscreen"
    ids = a.scenes.split(",") if a.scenes else scene_ids(a.arc)
    rig = R.Rig(a.arc, a.size, "dark", a.fps)
    rig.set("reducedMotion", False)
    root = os.path.join(a.out, str(a.size))
    os.makedirs(root, exist_ok=True)
    for sid in ids:
        d = os.path.join(root, sid)
        shutil.rmtree(d, ignore_errors=True); os.makedirs(d)
        for n, v in (("extra", {}), ("keyCount", 2), ("scrollDir", 0), ("progress", 0.0)):
            rig.arc.setProperty(n, v)
        props = SCENE_PROPS.get(sid, {})
        for n in ("extra", "keyCount", "scrollDir", "progress"):
            if n in props: rig.arc.setProperty(n, props[n])
        live = {k: v for k, v in props.items() if k in ("micLevel", "speakLevel")}
        imgs = rig.play(sid, live, 0, a.frames)
        for i, img in enumerate(imgs):
            img.save(os.path.join(d, "f_%04d.png" % i))
        if shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(a.fps), "-i", os.path.join(d, "f_%04d.png"),
                            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "14",
                            os.path.join(root, sid + ".mp4")], check=True)
        print("captured", a.size, sid, len(imgs), flush=True)
    rig.close()


_LAYERS_QML = """
import QtQuick
import "file://%(arc)s/ArcHero.js" as Hero
Rectangle {
    id: root
    width: %(w)d; height: %(w)d; color: "#0b0c14"
    property string job: ""
    Canvas {
        id: cv
        anchors.fill: parent
        renderTarget: Canvas.Image
        renderStrategy: Canvas.Cooperative
        onPaint: {
            var g = getContext("2d")
            g.clearRect(0, 0, width, height)
            if (root.job === "") return
            var j = JSON.parse(root.job), o = j.o, tl = o.tl
            o.cycle = function (period) { return tl %% period }
            var c = width / 2, R = j.R
            g.save()
            Hero.paintVignette(g, c, R, j.shade)
            g.globalCompositeOperation = "lighter"
            Hero.paintGlow(g, c, R, o, Hero.bloomFor(o))
            g.globalCompositeOperation = "lighter"
            Hero.paintSignature(g, c, R, o)
            g.restore()
        }
    }
}
"""

_DUMP_JS = r"""
const path = require("path")
const { load } = require(process.argv[1] + "/tests/arc/loader")
const arc = process.argv[1] + "/shell/arc/"
const H = load(arc + "ArcHero.js"), S = load(arc + "ArcScenes.js")
const job = JSON.parse(process.argv[2])      // {scenes, size, frames, fps, props, shade}
const out = []
const R = job.size / 2, cs = Math.round(job.size * H.CANVAS_K), c = cs / 2
for (const id of job.scenes) {
    const p = job.props[id] || {}, acc = S.get(id).accent
    for (let i = 0; i < job.frames; i++) {
        const t = i / job.fps
        const o = { id, t, tl: t, mic: p.micLevel || 0, speak: p.speakLevel || 0, aimX: 0.5, aimY: 0.5, dir: p.scrollDir || 0,
                    extra: p.extra || {}, accent: acc, glow: 1, hover: 0, radius: 1, reduced: false }
        const cyc = (period) => o.tl % period
        o.cycle = cyc
        const r = H.collectAll(c, R, o, job.shade)
        const oj = Object.assign({}, o); delete oj.cycle
        out.push({ id, i, size: cs, R, shade: job.shade, o: oj, n: r.n, stride: r.stride, data: r.data })
    }
}
process.stdout.write(JSON.stringify(out))
"""


def _raster(job):
    """Float reference of the shader maths: premultiplied RGBA sum of the primitives, then source-over a backdrop."""
    import numpy as np
    n, st, cs = job["n"], job["stride"], job["size"]
    d = np.array(job["data"], dtype="float64").reshape(n, st)
    YS, XS = np.mgrid[0:cs, 0:cs]
    YS = YS + 0.5; XS = XS + 0.5
    P = np.zeros((cs, cs, 4))
    INK = np.array([245, 245, 255.0])
    def interp(t, stops):
        ts = np.array([s[0] for s in stops]); vs = np.array([s[1] for s in stops])
        return np.interp(np.clip(t, 0, 1), ts, vs)
    for type_, cx, cy, rx, ry, r0, pk, a, R_, G_, B_, a2 in d:
        x0, x1 = max(0, int(cx - rx) - 1), min(cs, int(cx + rx) + 2)       # every primitive is zero outside its radii
        y0, y1 = max(0, int(cy - ry) - 1), min(cs, int(cy + ry) + 2)
        if x1 <= x0 or y1 <= y0: continue
        xs, ys = XS[y0:y1, x0:x1], YS[y0:y1, x0:x1]
        sh = xs.shape
        col = np.array([R_, G_, B_])
        dist = np.hypot((xs - cx) / max(rx, 1e-6), (ys - cy) / max(ry, 1e-6))
        al = None; rgb = col
        if type_ == 0: al = a * interp(dist, [(0, 1), (.3, .5), (.62, .12), (1, 0)]); al = np.where(dist < 1, al, 0)
        elif type_ == 1: al = a * interp(dist, [(0, 1), (.35, .55), (.7, .12), (1, 0)]); al = np.where(dist < 1, al, 0)
        elif type_ == 2:
            dd = np.hypot(xs - cx, ys - cy); t = (dd - r0) / (rx - r0)
            al = a * interp(t, [(0, 0), (pk * .5, .3), (pk, 1), (pk + (1 - pk) * .5, .3), (1, 0)]); al = np.where((t > 0) & (t < 1), al, 0)
        elif type_ == 3:
            t = np.hypot(xs - cx, ys - cy) / rx; k = np.arange(9) / 8
            al = interp(t, list(zip(k, a * np.exp(-4.6 * k * k) * np.array([1] * 8 + [0])))); al = np.where(t < 1, al, 0)
        elif type_ == 4:
            t = np.hypot(xs - cx, ys - cy) / rx
            al = interp(t, [(0, a), (.45, a * .5), (1, 0)]); al = np.where(t < 1, al, 0)
            m = np.clip(t / .45, 0, 1)[..., None]        # colour INK -> colour over the first stop span, then flat
            rgb = INK * (1 - m) + col * m
        elif type_ == 5:
            t = (np.hypot(xs - cx, ys - cy) - r0) / (rx - r0)
            al = interp(t, [(0, a), (.5, a2), (1, 0)]); al = np.where(t < 1, al, 0)
        elif type_ == 6:
            t = np.hypot(xs - cx, ys - cy) / rx; k = np.arange(9) / 8
            al = interp(t, list(zip(k, a * np.exp(-4.2 * k * k) * (1 - k ** 4 * .05) * np.array([1] * 8 + [0])))); al = np.where(t < 1, al, 0)
        if rgb.ndim == 1: rgb = np.broadcast_to(rgb, sh + (3,))
        P[y0:y1, x0:x1, :3] += rgb / 255.0 * al[..., None]
        P[y0:y1, x0:x1, 3] += al
    P = np.clip(P, 0, 1)
    bg = np.array([0x0b, 0x0c, 0x14]) / 255.0
    rgb = P[..., :3] + bg * (1 - P[..., 3:4])
    return np.clip(rgb * 255 + 0.5, 0, 255)


def layers(a):
    import json, tempfile, numpy as np
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtGui import QGuiApplication, QImage
    from PySide6.QtQuick import QQuickView
    from PySide6.QtCore import QUrl, QEventLoop, QTimer
    repo = os.path.dirname(HERE)
    arc = os.path.abspath(a.arc)
    ids = a.scenes.split(",") if a.scenes else scene_ids(arc)
    app = QGuiApplication.instance() or QGuiApplication(sys.argv)
    cs = round(a.size * 1.75)
    tmp = tempfile.mkdtemp(prefix="orblayers_")
    open(os.path.join(tmp, "L.qml"), "w", encoding="utf-8").write(_LAYERS_QML % dict(arc=arc, w=cs))
    spec = json.dumps(dict(scenes=ids, size=a.size, frames=a.frames, fps=a.fps, props=SCENE_PROPS, shade=0.30))
    jobs = json.loads(subprocess.run(["node", "-e", _DUMP_JS, repo, spec], check=True, capture_output=True, text=True, encoding="utf-8").stdout)
    view = QQuickView(); view.setSource(QUrl.fromLocalFile(os.path.join(tmp, "L.qml")))
    if view.errors(): print(view.errors()); sys.exit(2)
    view.resize(cs, cs); view.show()
    def pump(ms):
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()
    pump(200)
    root = view.rootObject(); bad = 0; cur = None; res = []
    for j in jobs:
        root.setProperty("job", json.dumps(dict(o=j["o"], R=j["R"], shade=j["shade"])))
        cv = root.childItems()[0]; cv.requestPaint(); pump(30)
        img = view.grabWindow().convertToFormat(QImage.Format_RGB888)
        w, h = img.width(), img.height()
        can = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(h, img.bytesPerLine())[:, :w * 3].reshape(h, w, 3).astype("float64")
        new = _raster(j)
        s = ssim(can, new); err = float(np.percentile(np.abs(can - new), 99.99))   # Qt's canvas leaves the odd stray dark pixel; p99.99 ignores those
        res.append((j["id"], j["i"], s, err))
        if a.sheet and (j["i"] in (0, 14, 44) or err > 10):
            os.makedirs(a.out, exist_ok=True)
            diff = np.clip(np.abs(can - new) * 8, 0, 255)
            row = np.concatenate([can, new, diff], 1).astype("uint8")
            qi = QImage(row.data, row.shape[1], row.shape[0], row.shape[1] * 3, QImage.Format_RGB888)
            qi.save(os.path.join(a.out, "%d_%s_f%02d.png" % (a.size, j["id"], j["i"])))
    import statistics
    for sid in ids:
        r = [x for x in res if x[0] == sid]
        ss = [x[2] for x in r]; flag = "ok" if min(ss) >= a.min and max(x[3] for x in r) <= a.max_err else "FAIL"; bad += flag == "FAIL"
        print("%d %-14s layers ssim min %.4f mean %.4f  p99.99 abs err %4.1f/255  %s" % (a.size, sid, min(ss), statistics.mean(ss), max(x[3] for x in r), flag))
        if a.verbose: print("   per-frame max err:", " ".join("%d" % round(x[3]) for x in r))
    view.close(); shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(1 if bad else 0)


def _load(path):
    import numpy as np
    from PySide6.QtGui import QImage
    img = QImage(path).convertToFormat(QImage.Format_RGB888)
    w, h = img.width(), img.height()
    arr = np.frombuffer(img.constBits(), dtype=np.uint8).reshape(h, img.bytesPerLine())[:, :w * 3].reshape(h, w, 3)
    return arr.astype("float64")


def ssim(x, y):
    """Mean SSIM over the three channels (Wang et al., 7x7 uniform window, data range 255)."""
    import numpy as np
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    k = 7
    def box(a):
        s = np.cumsum(np.cumsum(np.pad(a, ((1, 0), (1, 0))), 0), 1)
        return (s[k:, k:] - s[:-k, k:] - s[k:, :-k] + s[:-k, :-k]) / (k * k)
    out = []
    for c in range(3):
        a, b = x[:, :, c], y[:, :, c]
        ma, mb = box(a), box(b)
        va, vb, cab = box(a * a) - ma * ma, box(b * b) - mb * mb, box(a * b) - ma * mb
        out.append((((2 * ma * mb + c1) * (2 * cab + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))).mean())
    return float(sum(out) / 3)


def compare(a):
    import glob, statistics
    bad = 0
    for size in sorted(os.listdir(a.golden)):
        gs = os.path.join(a.golden, size)
        if not os.path.isdir(gs): continue
        for sid in sorted(d for d in os.listdir(gs) if os.path.isdir(os.path.join(gs, d))):
            gf = sorted(glob.glob(os.path.join(gs, sid, "f_*.png")))
            nf = [os.path.join(a.new, size, sid, os.path.basename(p)) for p in gf]
            if not all(os.path.exists(p) for p in nf):
                print("%s %-14s MISSING frames" % (size, sid)); bad += 1; continue
            s = [ssim(_load(g), _load(n)) for g, n in zip(gf, nf)]
            flag = "ok" if min(s) >= a.min else "FAIL"
            bad += flag == "FAIL"
            print("%s %-14s frames %d  ssim min %.4f  mean %.4f  median %.4f  %s" % (
                size, sid, len(s), min(s), statistics.mean(s), statistics.median(s), flag))
    sys.exit(1 if bad else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture")
    c.add_argument("--size", type=int, default=112)
    c.add_argument("--scenes", default="")
    c.add_argument("--frames", type=int, default=60)
    c.add_argument("--fps", type=int, default=30)
    c.add_argument("--arc", default=os.path.join(os.path.dirname(HERE), "shell", "arc"))
    c.add_argument("--out", required=True)
    m = sub.add_parser("compare")
    m.add_argument("golden"); m.add_argument("new")
    m.add_argument("--min", type=float, default=0.95)
    l = sub.add_parser("layers")
    l.add_argument("--size", type=int, default=112)
    l.add_argument("--scenes", default="")
    l.add_argument("--frames", type=int, default=60)
    l.add_argument("--fps", type=int, default=30)
    l.add_argument("--min", type=float, default=0.95)
    l.add_argument("--sheet", action="store_true")
    l.add_argument("--verbose", action="store_true")
    l.add_argument("--max-err", type=float, default=8.0, help="fail above this p99.99 abs error (0..255)")
    l.add_argument("--arc", default=os.path.join(os.path.dirname(HERE), "shell", "arc"))
    l.add_argument("--out", default="orb_layers_out")
    a = ap.parse_args()
    {"capture": capture, "compare": compare, "layers": layers}[a.cmd](a)


if __name__ == "__main__":
    main()
