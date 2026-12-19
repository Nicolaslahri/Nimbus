"""Tests for the new arc scene "handoff" (shell/arc/scenes/more/handoff.js).

The shared registry is not edited by this scene, so the test works on a temp copy of shell/arc and
tools/render_arc.py with the registry patched to load the scene. Always offscreen.
Run: python3 -m pytest tests/test_arc_more_handoff.py -s
"""
import os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE_SIM = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[2], "tests", "arc", "loader.js"))
const root = path.join(process.argv[2], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js")), Reg = load(path.join(root, "ArcScenes.js"))
const e = Engine.create({}), sc = Reg.get("handoff")
assert.strictEqual(sc.id, "handoff")
e.select(sc, false)
const V = { sc: 1, ink: 1, halo: 1 }
function run(sec, a) { for (let f = 0; f < sec * 60; f++) { e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 }); e.build(V) } }
run(2.5)
let B = e.beads()
// open: node outside the ring, gap at the bottom (edge beads 0 and 110 either side of x = 0)
assert(B.y[115] > 95, "node outside ring " + B.y[115])
assert(B.x[0] < -5 && B.x[110] > 5 && B.y[0] > 40 && B.y[110] > 40, "gap edges at the bottom")
for (let i = 1; i < 110; i++) assert(Math.hypot(B.x[i], B.y[i]) < 90 && Math.hypot(B.x[i], B.y[i]) > 82, "ring radius")
// user acts: node comes home, gap closes
e.inp.ackAt = e.S.t
run(0.6)
B = e.beads()
assert(Math.hypot(B.x[115], B.y[115]) < 92, "node returned " + B.y[115])
assert(Math.abs(B.x[110] - B.x[0]) < 12, "gap closed " + (B.x[110] - B.x[0]))
// retrigger is a fresh start (an old ack must not close the new gap)
e.select(sc, true); run(2.5); B = e.beads()
assert(B.y[115] > 95, "retrigger reopens")
// reduced motion: static, gap open, node outside
const r = Engine.create({}); r.setReduced(true); r.select(sc, false)
r.step(1 / 60, null); r.build(V)
const R = r.beads(), x0 = R.px[115], y0 = R.py[115]
for (let f = 0; f < 90; f++) r.step(1 / 60, null)
r.build(V)
assert.strictEqual(r.beads().px[115], x0); assert.strictEqual(r.beads().py[115], y0)
assert(R.y[115] > 95 && R.x[110] - R.x[0] > 50, "reduced: static open gap, node outside")
// cost
let tot = 0; const e2 = Engine.create({}); e2.select(sc, false)
for (let f = 0; f < 600; f++) { e2.step(1 / 60, null); const t = process.hrtime.bigint(); e2.build(V); tot += Number(process.hrtime.bigint() - t) / 1e6 }
console.log("build avg ms " + (tot / 600).toFixed(3)); assert(tot / 600 < 3)
"""


def staged():
    d = tempfile.mkdtemp(prefix="handoff_test_")
    shutil.copytree(os.path.join(ROOT, "shell"), os.path.join(d, "shell"))
    shutil.copytree(os.path.join(ROOT, "tests", "arc"), os.path.join(d, "tests", "arc"))
    os.makedirs(os.path.join(d, "tools"))
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(d, "tools"))
    p = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    if "more/handoff.js" not in s:
        s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/handoff.js" as MH')
        s = re.sub(r"(\n\s*entry\(25, S25\))", r"\1\n    entry(26, MH)", s)
        open(p, "w").write(s)
    return d


def test_sim_open_return_reduced():
    d = staged()
    open(os.path.join(d, "sim.js"), "w").write(NODE_SIM)
    r = subprocess.run(["node", os.path.join(d, "sim.js"), d], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr


def test_render_sizes():
    from PySide6.QtGui import QImage
    d = staged()
    for size, reduced in ((44, False), (360, False), (44, True), (360, True)):
        out = os.path.join(d, "o%d%s" % (size, "r" if reduced else ""))
        cmd = [sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "handoff", "--size", str(size),
               "--seconds", "2", "--fps", "30", "--no-title", "--out", out] + (["--reduced"] if reduced else [])
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
        img = QImage(os.path.join(out, sorted(f for f in os.listdir(out) if f.endswith(".png"))[-1]))
        bg = img.pixelColor(1, 1)
        amber = lit = 0
        for y in range(0, img.height()):
            for x in range(0, img.width()):
                c = img.pixelColor(x, y)
                if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 60:
                    lit += 1
                    if c.red() > c.blue() + 25:
                        amber += 1
        print("size %d reduced %s: %.2f ms, %d lit px, %d amber px" % (size, reduced, ms, lit, amber))
        assert lit > 20 and amber > 0 and ms < 8


if __name__ == "__main__":
    test_sim_open_return_reduced(); test_render_sizes(); print("ok")
