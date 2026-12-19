#!/usr/bin/env python3
"""Golden reference frames of the hero orb, and the frame-by-frame comparison a new renderer must pass.

  python3 tools/orb_golden.py capture --size 112 --out DIR            every scene, 60 frames @ 30 fps each, PNG + MP4
  python3 tools/orb_golden.py capture --size 360 --scenes thinking,eq --out DIR
  python3 tools/orb_golden.py compare GOLDEN_DIR NEW_DIR [--min 0.95]  per scene / per frame SSIM, exit 1 below --min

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
    src = open(os.path.join(arc, "ArcScenes.js")).read()
    mods = re.findall(r'\.import "(scenes/[^"]+)" as [SM]\d+', src)
    ids = []
    for m in mods:
        t = open(os.path.join(arc, m)).read()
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
    a = ap.parse_args()
    capture(a) if a.cmd == "capture" else compare(a)


if __name__ == "__main__":
    main()
