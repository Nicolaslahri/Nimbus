"""Tests for the new arc scene "pay" (shell/arc/scenes/more/pay.js).

The shared registry (ArcScenes.js) is not edited by this scene, so the test builds a scratch copy of
shell/arc with pay registered and runs the node simulation and the offscreen renderer against it.
Run: python3 -m pytest tests/test_arc_more_pay.py -s   (or python3 tests/test_arc_more_pay.py)
"""
import os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE_CHECK = r"""
const path = require("path"), assert = require("assert")
const { load } = require(process.argv[1] + "/tests/arc/loader")
const root = process.argv[2] + "/shell/arc"
const Engine = load(path.join(root, "ArcEngine.js")), Reg = load(path.join(root, "ArcScenes.js"))
const pay = Reg.get("pay"); assert.strictEqual(pay.id, "pay")
for (const k of ["title", "subtitle", "params", "enter", "prepare", "node"]) assert(pay[k] !== undefined, k)
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch", "palette"]) assert(pay.params[k] !== undefined, k)
for (const s of ["a", "b", "hot", "deep"]) assert.strictEqual(pay.paletteRGB[s].length, 3)
const views = { full: { sc: 1, ink: 1, halo: 1 }, card: { sc: 160 / 360, halo: 0.6, maxEdges: 48 },
    orb: { sc: 44 / 360, halo: 0.3, drawEvery: 5, edges: false, trails: false, spokes: false, sparks: false, extraArc: false, rays: false, lineBoost: 2.2, dotBoost: 3, minW: 1 } }
function run(view, frames, setup) {
    const e = Engine.create({}); e.select(pay, false)
    if (setup) setup(e)
    let sig = 0, worst = 0, tot = 0
    for (let f = 0; f < frames; f++) {
        e.inp.mic = 0.9; e.inp.keys = 7                       // must have no effect on the scene
        e.step(1 / 60, { rms: 0.5, bass: 0.5, mid: 0.5, high: 0.5 })
        const t0 = process.hrtime.bigint(); const D = e.build(view)
        const ms = Number(process.hrtime.bigint() - t0) / 1e6; tot += ms; worst = Math.max(worst, ms)
        const B = e.beads()
        for (let i = 0; i < 120; i++) {
            for (const a of [B.x, B.y, B.z, B.br, B.sz, B.px, B.py]) assert(Number.isFinite(a[i]), "NaN bead " + i + " f" + f)
            assert(Math.hypot(B.px[i] - 180, B.py[i] - 180) < 400, "bead out of bounds")
        }
        assert(D.nd <= 700)
        sig += D.lines * 31 + D.nd * 17 + B.px[3] + B.py[77]
    }
    return { sig, avg: tot / frames, worst, e }
}
// demo cycle: processing, success (cycle 0), failure (cycle 1), at all three sizes
for (const v of ["full", "card", "orb"]) { const a = run(views[v], 60 * 22), b = run(views[v], 60 * 22); assert.strictEqual(a.sig, b.sig, "determinism " + v) }
// fixed inputs: stage + fraction, then ackAt / errorAt
const ok = run(views.full, 60 * 4, e => { e.inp.stage = 2; e.inp.fraction = 0.5 })
const fail = run(views.full, 60 * 4, e => { e.inp.stage = 3; e.inp.fraction = 1 })
function afterEvent(key) {
    const e = Engine.create({}); e.select(pay, false); e.inp.stage = 3; e.inp.fraction = 0.9
    for (let f = 0; f < 120; f++) e.step(1 / 60, null)
    e.inp[key] = e.S.t
    const seen = { rays: 0, frame: 0, arcs3: 0, danger: 0 }
    for (let f = 0; f < 90; f++) {
        e.step(1 / 60, null); e.build(views.full)
        const I = e.instruments()
        seen.rays = Math.max(seen.rays, I.A.ray[0].a); seen.frame = Math.max(seen.frame, I.A.frame.a)
        seen.arcs3 = Math.max(seen.arcs3, I.A.arc[2].a)
        seen.danger = Math.max(seen.danger, I.pal.b[0] > 230 ? 1 : 0)
        if (key === "ackAt" && f === 30) assert(I.A.arc[0].span > 6.0, "arcs closed over 420 ms: " + I.A.arc[0].span)
    }
    return seen
}
const s1 = afterEvent("ackAt"), s2 = afterEvent("errorAt")
assert(s1.rays > 0.3 && s1.frame > 0.3, "success shows rays + lock"); assert(s1.danger === 0, "success never turns danger")
assert(s2.arcs3 > 0.3, "failure splits the arcs"); assert(s2.danger === 1, "failure ring goes danger"); assert(s2.rays < 0.05)
// palette slot b is restored on every (re)select, so another scene never inherits danger
{ const e = Engine.create({}); e.select(pay, false); e.inp.stage = 3; for (let f = 0; f < 30; f++) e.step(1 / 60, null)
  e.inp.errorAt = e.S.t; for (let f = 0; f < 40; f++) e.step(1 / 60, null)
  assert(pay.paletteRGB.b[0] > 200 && pay.paletteRGB.b[0] !== 189, "b moved toward danger")
  e.select(Reg.get("ready"), false); e.select(pay, true)
  assert.deepStrictEqual(Array.from(pay.paletteRGB.b), [189, 170, 255], "b restored on enter") }
// reduced motion: static
{ const e = Engine.create({}); e.setReduced(true); e.select(pay, false); e.step(1 / 60, null); e.build(views.full)
  const x0 = e.beads().px[7]; for (let f = 0; f < 120; f++) e.step(1 / 60, null); e.build(views.full)
  assert.strictEqual(e.beads().px[7], x0, "reduced static"); assert(e.settled()) }
console.log(JSON.stringify({ avg: ok.avg, worst: Math.max(ok.worst, fail.worst) }))
"""


def rig():
    d = tempfile.mkdtemp(prefix="pay_rig_")
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(d, "shell", "arc"))
    os.makedirs(os.path.join(d, "tools"))
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(d, "tools"))
    reg = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    if "scenes/more/pay.js" not in s:
        s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/pay.js" as S26')
        s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    entry(26, S26)")
        open(reg, "w").write(s)
    return d


def test_sim_contract_and_outcomes():
    d = rig()
    r = subprocess.run(["node", "-e", NODE_CHECK, ROOT, d], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    print("pay sim:", r.stdout.strip())


def render(d, size, seconds, extra=()):
    out = tempfile.mkdtemp(prefix="pay_out_")
    r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "pay", "--size", str(size),
                        "--seconds", str(seconds), "--fps", "30", "--no-title", "--out", out, *extra],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
    return out, ms


def lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path); bg = img.pixelColor(1, 1); n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


def test_renders_at_orb_and_full_size_cheaply():
    d = rig()
    for size, lo in ((44, 12), (360, 400)):
        out, ms = render(d, size, 2.0)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        px = lit(os.path.join(out, frames[-1]))
        print("pay %d px: %.2f ms/frame, %d lit samples" % (size, ms, px))
        assert px > lo and ms < 8


def test_reduced_motion_renders_identical_frames():
    d = rig()
    out, ms = render(d, 160, 1.0, ("--reduced",))
    from PySide6.QtGui import QImage
    a, b = QImage(os.path.join(out, "frame_00005.png")), QImage(os.path.join(out, "frame_00029.png"))
    assert a == b


if __name__ == "__main__":
    test_sim_contract_and_outcomes(); test_renders_at_orb_and_full_size_cheaply(); test_reduced_motion_renders_identical_frames()
    print("ok")
