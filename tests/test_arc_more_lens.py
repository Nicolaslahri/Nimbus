"""Tests for the Nimbus original arc scene "lens" (shell/arc/scenes/more/lens.js).

Run: python3 tests/test_arc_more_lens.py   (or pytest). Offscreen only, never opens a window.
The scene is not in the shared registry yet, so both checks register it in a throw-away copy.
"""
import os, re, shutil, subprocess, sys, tempfile, json

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[1], "tests", "arc", "loader.js"))
const root = path.join(process.argv[1], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js")), P = load(path.join(root, "ArcPalette.js"))
const M = load(path.join(root, "scenes", "more", "lens.js"))
for (const k of ["id", "title", "subtitle", "params", "enter", "prepare", "node"]) assert(M[k] !== undefined, "missing " + k)
assert.strictEqual(M.id, "lens")
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch"]) assert(M.params[k] !== undefined, "param " + k)
const rgb = P.resolve(M.params.palette)
for (const s of ["a", "b", "hot", "deep", "accent"]) assert(rgb[s].length === 3, "palette " + s)
for (const n of Object.values(M.params.palette)) assert(["cyan", "violet", "danger", "ink", "dim", "amber"].includes(n))
assert(!Object.values(M.params.palette).includes("amber") && !Object.values(M.params.palette).includes("danger"))
const entry = { index: 99, id: M.id, title: M.title, subtitle: M.subtitle, params: M.params, enter: M.enter, prepare: M.prepare,
                node: M.node, mark: M.mark || null, hold: 0, paletteRGB: rgb, accent: rgb.accent }
const views = { full: { sc: 1, ink: 1, ps: 1, bias: 0, halo: 1, drawEvery: 1, edges: true, spokes: true, trails: true, sparks: true,
                        extraArc: true, rays: true, streak: true, fullDetail: true, curves: true, maxEdges: 192, lineBoost: 1, dotBoost: 1, minW: 0.6, haloOn: true },
                orb: { sc: 44 / 360, ink: 1, ps: 1.3, bias: 0, halo: 0.3, drawEvery: 5, edges: false, spokes: false, trails: false, sparks: false,
                       extraArc: true, rays: false, streak: false, fullDetail: false, curves: false, maxEdges: 0, lineBoost: 2, dotBoost: 2.8, minW: 1, haloOn: true } }
function run(view, reduced, ack) {
    const e = Engine.create({}); e.setReduced(reduced); e.select(entry, false)
    let tot = 0, max = 0, sig = []
    for (let f = 0; f < 600; f++) {
        if (ack && f === 200) e.inp.ackAt = e.S.t
        e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 })
        const t0 = process.hrtime.bigint(); const D = e.build(view); const ms = Number(process.hrtime.bigint() - t0) / 1e6
        tot += ms; max = Math.max(max, ms)
        const B = e.beads()
        for (let i = 0; i < 120; i++) { assert(Number.isFinite(B.px[i]) && Number.isFinite(B.py[i]) && Number.isFinite(B.br[i])); assert(Math.hypot(B.px[i] - 180, B.py[i] - 180) < 400) }
        for (let b = 0; b < D.nb; b++) for (let k = 0; k < D.buckets[b].n; k++) assert(Number.isFinite(D.buckets[b].pts[k]))
        if (f % 50 === 0) sig.push(Math.round(B.px[0] * 100) + ":" + Math.round(B.py[61] * 100))
    }
    return { avg: tot / 600, max, sig: sig.join(",") }
}
const a = run(views.full, false, true), b = run(views.full, false, true)
assert.strictEqual(a.sig, b.sig, "not deterministic")
const o = run(views.orb, false, true), r = run(views.full, true, false)
// reduced motion: frozen formation
const e = Engine.create({}); e.setReduced(true); e.select(entry, false); e.step(1 / 60, null); e.build(views.full)
const x0 = e.beads().px[7]; for (let f = 0; f < 90; f++) e.step(1 / 60, null); e.build(views.full)
assert.strictEqual(e.beads().px[7], x0, "reduced motion must be static")
console.log(JSON.stringify({ full: a.avg, fullMax: a.max, orb: o.avg, reduced: r.avg }))
"""


def staged():
    """Copy shell/arc, tools and tests/arc loader to a temp tree and register lens (shared files untouched)."""
    d = tempfile.mkdtemp(prefix="lens_test_")
    shutil.copytree(os.path.join(ROOT, "shell"), os.path.join(d, "shell"))
    shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(d, "tools"))
    os.makedirs(os.path.join(d, "tests"))
    shutil.copytree(os.path.join(ROOT, "tests", "arc"), os.path.join(d, "tests", "arc"))
    reg = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/lens.js" as SL')
    s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    entry(26, SL)")
    open(reg, "w").write(s)
    return d


def test_sim_contract_cost_reduced():
    d = staged()
    try:
        r = subprocess.run(["node", "-e", NODE, d], capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stdout + r.stderr
        m = json.loads(r.stdout.strip().splitlines()[-1])
        print("lens build ms:", m)
        assert m["full"] < 3.0 and m["orb"] < 1.5
    finally:
        shutil.rmtree(d, ignore_errors=True)


def lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path); bg = img.pixelColor(1, 1); n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


def test_renders_orb_and_full_offscreen():
    d = staged()
    try:
        for size, floor in ((44, 25), (360, 300)):
            out = os.path.join(d, "o%d" % size)
            r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "lens", "--size", str(size),
                                "--seconds", "1.5", "--fps", "30", "--no-title", "--out", out], capture_output=True, text=True, timeout=120)
            assert r.returncode == 0, r.stdout + r.stderr
            assert "lens" in r.stdout
            n = int(re.search(r"discs (\d+)", r.stdout).group(1)); assert n > 5
            assert lit(os.path.join(out, "frame_00044.png")) > floor
            m = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1)); assert m < 8, m
            print("lens", size, "px frame ms", m)
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    test_sim_contract_cost_reduced(); test_renders_orb_and_full_offscreen(); print("ok")
