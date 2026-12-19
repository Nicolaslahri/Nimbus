"""tools/render_orb.py smoke and look checks: paints, honours the clamp, no hard edge on any backdrop.

Run: python3 tests/orb/test_render_orb.py   (or python3 -m pytest tests/orb -s)
"""
import os, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(ROOT, "tools", "render_orb.py")
sys.path.insert(0, os.path.join(ROOT, "tools"))


def run(*args):
    out = tempfile.mkdtemp(prefix="orb_test_")
    r = subprocess.run([sys.executable, TOOL, "--out", out, "--skip", "30", *args], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    return out, r.stdout


def diff(a, b):
    return abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue())


def test_paints_on_each_backdrop():
    from PySide6.QtGui import QImage
    for bg in ("dark", "mid", "bright"):
        out, _ = run("--scene", "thinking", "--bg", bg)
        img = QImage(os.path.join(out, "f_0000.png"))
        cx, cy = img.width() // 2, img.height() // 2
        lit = sum(1 for y in range(cy - 40, cy + 40, 2) for x in range(cx - 40, cx + 40, 2)
                  if diff(img.pixelColor(x, y), img.pixelColor(2, y)) > 40)
        assert lit > 15, "orb not visible on %s" % bg


def test_orb_size_is_clamped():
    _, so = run("--scene", "ready", "--orb", "400")
    assert "orb 160" in so
    _, so = run("--scene", "ready", "--orb", "10")
    assert "orb 80" in so


def test_no_hard_edge_around_the_orb():
    """Walk the window's horizontal midline from the border inward. The step between neighbouring pixels must be
    tiny everywhere outside the beads: a bordered disc or clipped canvas shows as one big jump."""
    from PySide6.QtGui import QImage
    import render_orb
    _, so = run("--scene", "ready", "--bg", "dark")
    if "hero props: True" not in so:
        print("  (arc has no hero mode yet, edge check skipped)")
        return
    for bg in ("dark", "mid", "bright"):
        out, _ = run("--scene", "thinking", "--bg", bg)
        img = QImage(os.path.join(out, "f_0000.png"))
        cy = img.height() // 2
        r_out = int(112 * 1.75 / 2)                       # canvas half-width
        worst = max(diff(img.pixelColor(x, cy), img.pixelColor(x + 1, cy))
                    for x in range(img.width() // 2 + int(112 * 0.62), img.width() // 2 + r_out + 6))
        assert worst < 14, "hard edge on %s: step %d" % (bg, worst)


def test_no_hard_edge_in_any_scene_over_time():
    """The first second of every scene (ring bursts, shockwaves) must not be clipped by the canvas square either."""
    from PySide6.QtGui import QImage
    import render_orb as R
    worst_all = 0
    for bg in ("dark", "bright"):
        rig = R.Rig(R.ARC, 112, bg, 30)
        try:
            for label, scene, props in R.STATES + [("complete-late", "complete", {})]:
                rig.arc.setProperty("scene", scene)
                for k in range(0, 36, 3):
                    img = rig.frame(k, props)
                    for _ in range(2):
                        img = rig.frame(k, props)
                    cx, cy = img.width() // 2, img.height() // 2
                    edge = int(112 * 1.75 / 2)
                    for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        for r in range(edge - 6, edge + 6):      # only the canvas boundary: a clipped glow or ring
                            a = img.pixelColor(cx + dx * r, cy + dy * r)
                            b = img.pixelColor(cx + dx * (r + 1), cy + dy * (r + 1))
                            d = diff(a, b)
                            if d > worst_all:
                                worst_all = d
                            assert d < 16, "hard edge in %s on %s at frame %d: step %d at r=%d" % (label, bg, k, d, r)
        finally:
            rig.close()
    print("  worst step over all scenes/frames:", worst_all)


def test_sheet_writes_a_png():
    out, so = run("--sheet")
    assert os.path.getsize(os.path.join(out, "sheet.png")) > 20000


def test_reduced_motion_frames_are_identical():
    from PySide6.QtGui import QImage
    out, _ = run("--scene", "thinking", "--reduced", "--frames", "3")
    f = [QImage(os.path.join(out, "f_%04d.png" % i)) for i in range(3)]
    base = f[0]
    for img in f[1:]:
        moved = sum(1 for y in range(0, base.height(), 3) for x in range(0, base.width(), 3)
                    if diff(base.pixelColor(x, y), img.pixelColor(x, y)) > 12)
        print("  reduced-motion moved px:", moved)
        # the arc scene may still run a slow breath; a static formation must stay nearly still
        assert moved < 40


if __name__ == "__main__":
    fails = 0
    for n, fn in sorted(globals().items()):
        if n.startswith("test_") and callable(fn):
            try:
                fn(); print("ok  ", n)
            except Exception as e:
                import traceback; traceback.print_exc(); print("FAIL", n, e); fails += 1
    sys.exit(1 if fails else 0)
