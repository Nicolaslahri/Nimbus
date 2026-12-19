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


def test_hero_mode_renders_every_state():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hero_render as hr
    rig = hr.Rig("dark", 112)
    try:
        for s in ("ready", "thinking", "listening", "speaking", "screenshot", "click", "type", "complete", "fault"):
            im = hr.run_scene(rig, s, [1.0], level=0.5, mic=0.5)[0]
            cx = im.width() // 2
            lit = sum(1 for y in range(0, im.height(), 3) for x in range(0, im.width(), 3) if im.pixelColor(x, y).red() + im.pixelColor(x, y).green() + im.pixelColor(x, y).blue() > 330)
            assert lit > 15, s
            # no hard edge: the outermost columns equal the backdrop gradient (bloom has faded out)
            c0 = im.pixelColor(2, im.height() // 2); c1 = im.pixelColor(cx, 2)
            assert c0.red() < 40 and c1.red() < 40, s
    finally:
        rig.close()


def test_hero_reduced_motion_is_static():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import hero_render as hr
    rig = hr.Rig("dark", 112, reduced=True)
    try:
        a, b = hr.run_scene(rig, "thinking", [1.0, 2.0])
        assert a == b or a.toImage() == b.toImage() if hasattr(a, "toImage") else a == b
    finally:
        rig.close()


if __name__ == "__main__":
    test_sizes_paint_and_cost(); test_every_scene_renders(); test_reduced_motion_is_static(); test_hero_mode_renders_every_state(); test_hero_reduced_motion_is_static(); print("ok")
