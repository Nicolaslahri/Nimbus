"""QML smoke render of ArcView at orb / card / full size (offscreen software canvas).

Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md.
Run: python3 -m pytest tests/arc/test_arcview.py -s   (or python3 tests/arc/test_arcview.py)
qmltestrunner is not used: it exits silently on this Qt build.
"""
import os, re, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(ROOT, "tools", "render_arc.py")
SCENES = ["paired", "thinking", "screenshot", "powershell", "click", "type", "shortcut", "scroll", "applaunch",
          "speaking", "fault", "complete", "wifi", "tunnel", "ready", "waiting", "ignition", "ota", "listening",
          "userspeaking", "muted", "dormant", "desktop", "reconnecting", "waking", "switching"]


def render(scene, size, seconds=1.0, extra=()):
    out = tempfile.mkdtemp(prefix="arc_test_")
    r = subprocess.run([sys.executable, TOOL, "--scene", scene, "--size", str(size), "--seconds", str(seconds),
                        "--fps", "30", "--no-title", "--out", out, *extra], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"smoothed\): ([\d.]+) ms", r.stdout)
    n = re.search(r"lines (\d+), discs (\d+)", r.stdout)
    return out, float(m.group(1)), int(n.group(1)), int(n.group(2))


def lit_pixels(path):
    from PySide6.QtGui import QImage
    img = QImage(path)
    bg = img.pixelColor(1, 1)
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


def test_sizes_paint_and_cost():
    res = {}
    for size in (44, 160, 360):
        out, ms, lines, discs = render("thinking", size)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        px = lit_pixels(os.path.join(out, frames[-1]))
        print("size %3d: %.2f ms/frame JS, %d lines, %d discs, %d lit px" % (size, ms, lines, discs, px))
        assert px > 20, "nothing painted at %d" % size
        assert ms < 8, "frame cost too high at %d" % size
        res[size] = lines
    assert res[44] < res[360]


def test_every_scene_renders():
    for s in SCENES:
        out, ms, lines, discs = render(s, 160, 0.5)
        assert discs > 0, s


def test_reduced_motion_is_static():
    out, ms, lines, discs = render("thinking", 160, 1.0, ("--reduced",))
    frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    a = open(os.path.join(out, frames[2]), "rb").read()
    b = open(os.path.join(out, frames[-1]), "rb").read()
    assert a == b, "reduced motion frames must be identical"


if __name__ == "__main__":
    test_sizes_paint_and_cost(); test_every_scene_renders(); test_reduced_motion_is_static(); print("ok")
