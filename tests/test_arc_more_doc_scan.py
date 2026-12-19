"""Tests for the Nimbus original arc scene "doc-scan" (shell/arc/scenes/more/doc-scan.js).

Run: python3 tests/test_arc_more_doc_scan.py   (or pytest). Offscreen only, never opens a window.
The scene is not in the shared registry yet, so every check registers it in a throw-away copy.
"""
import os, re, shutil, subprocess, sys, tempfile, json

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[1], "tests", "arc", "loader.js"))
const root = path.join(process.argv[1], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js")), P = load(path.join(root, "ArcPalette.js"))
const M = load(path.join(root, "scenes", "more", "doc-scan.js"))
for (const k of ["id", "title", "subtitle", "params", "enter", "prepare", "node"]) assert(M[k] !== undefined, "missing " + k)
assert.strictEqual(M.id, "doc-scan"); assert.strictEqual(M.mark, null)
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch"]) assert(M.params[k] !== undefined, "param " + k)
const rgb = P.resolve(M.params.palette)
for (const s of ["a", "b", "hot", "deep", "accent"]) assert(rgb[s].length === 3, "palette " + s)
for (const n of Object.values(M.params.palette)) assert(["cyan", "violet", "ink"].includes(n), "palette colour " + n)
const entry = { index: 99, id: M.id, title: M.title, subtitle: M.subtitle, params: M.params, enter: M.enter, prepare: M.prepare,
                node: M.node, mark: M.mark || null, hold: 0, paletteRGB: rgb, accent: rgb.accent }
const views = { full: { sc: 1, ink: 1, ps: 1, bias: 0, halo: 1, drawEvery: 1, edges: true, spokes: true, trails: true, sparks: true,
                        extraArc: true, rays: true, streak: true, fullDetail: true, curves: true, maxEdges: 192, lineBoost: 1, dotBoost: 1, minW: 0.6, haloOn: true },
                orb: { sc: 44 / 360, ink: 1, ps: 1.3, bias: 0, halo: 0.3, drawEvery: 5, edges: false, spokes: false, trails: false, sparks: false,
                       extraArc: true, rays: false, streak: false, fullDetail: false, curves: false, maxEdges: 0, lineBoost: 2, dotBoost: 2.8, minW: 1, haloOn: true } }
function run(view, reduced, frames, hook) {
    const e = Engine.create({}); e.setReduced(reduced); e.select(entry, false)
    let tot = 0, max = 0, sig = [], maxR = 0
    for (let f = 0; f < frames; f++) {
        e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 })
        const t0 = process.hrtime.bigint(); const D = e.build(view); const ms = Number(process.hrtime.bigint() - t0) / 1e6
        tot += ms; max = Math.max(max, ms)
        const B = e.beads()
        for (let i = 0; i < 120; i++) {
            assert(Number.isFinite(B.px[i]) && Number.isFinite(B.py[i]) && Number.isFinite(B.br[i]))
            maxR = Math.max(maxR, Math.hypot(B.px[i] - 180, B.py[i] - 180))
        }
        for (let b = 0; b < D.nb; b++) for (let k = 0; k < D.buckets[b].n; k++) assert(Number.isFinite(D.buckets[b].pts[k]))
        if (f % 40 === 0) sig.push(Math.round(B.px[0] * 100) + ":" + Math.round(B.py[61] * 100))
        if (hook) hook(e, f)
    }
    return { avg: tot / frames, max, sig: sig.join(","), maxR }
}
// two full 6.6 s cycles (plus the morph), deterministic
const a = run(views.full, false, 900), b = run(views.full, false, 900)
assert.strictEqual(a.sig, b.sig, "not deterministic")
const o = run(views.orb, false, 900)
assert(a.maxR < 190, "full view radius " + a.maxR)
assert(o.maxR < 215, "orb radius " + o.maxR)
// reduced: frozen formation
const e = Engine.create({}); e.setReduced(true); e.select(entry, false); e.step(1 / 60, null); e.build(views.full)
const x0 = e.beads().px[7], y0 = e.beads().py[7]
for (let f = 0; f < 90; f++) e.step(1 / 60, null)
e.build(views.full)
assert.strictEqual(e.beads().px[7], x0, "reduced motion must be static"); assert.strictEqual(e.beads().py[7], y0)
// locked page: 4 corner brackets, the tips and apexes sit on indices that the orb draws (multiples of 5)
const B = e.beads(), xs = [], ys = []
for (let i = 0; i < 120; i++) { xs.push(B.x[i]); ys.push(B.y[i]) }
const w = Math.max(...xs) - Math.min(...xs), hgt = Math.max(...ys) - Math.min(...ys)
assert(Math.abs(w / hgt - 0.78) < 0.05, "page aspect " + w / hgt)
for (const i of [0, 30, 60, 90]) assert(B.br[i] > 0.8, "corner apex bead " + i + " dim")
// timeline: corner flash at the edge lock, finished page slid left
const cap = {}
run(views.full, false, 700, (en, f) => {
    const Bd = en.beads()
    const wd = Bd.x[30] - Bd.x[0]
    if (f >= 60 && f < 150) cap.search = (cap.search || 0) + wd / 90      // loose box, mean width
    if (f >= 200 && f < 250) cap.locked = (cap.locked || 0) + wd / 50     // locked
    if (f === 190) cap.flash = Bd.br[30]
    if (f === 300) cap.calm = Bd.br[30]
    if (f === 370) cap.slid = (Bd.x[0] + Bd.x[30]) / 2
})
assert(cap.flash > cap.calm * 1.2, "corner flash " + JSON.stringify(cap))
assert(cap.search > cap.locked, "lock tightens " + JSON.stringify(cap))
assert(cap.slid < -6, "page slides left " + cap.slid)
console.log(JSON.stringify({ full: a.avg, fullMax: a.max, orb: o.avg, cap }))
"""


def staged():
    """Copy shell/arc, tools and tests/arc loader to a temp tree and register doc-scan (shared files untouched)."""
    d = tempfile.mkdtemp(prefix="docscan_test_")
    shutil.copytree(os.path.join(ROOT, "shell"), os.path.join(d, "shell"))
    shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(d, "tools"))
    os.makedirs(os.path.join(d, "tests"))
    shutil.copytree(os.path.join(ROOT, "tests", "arc"), os.path.join(d, "tests", "arc"))
    reg = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/doc-scan.reg.js" as SD')
    s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    SD.register(entry, 26)")
    open(reg, "w").write(s)
    return d


def test_sim_contract_cost_reduced():
    d = staged()
    try:
        r = subprocess.run(["node", "-e", NODE, d], capture_output=True, text=True, timeout=180)
        assert r.returncode == 0, r.stdout + r.stderr
        m = json.loads(r.stdout.strip().splitlines()[-1])
        print("doc-scan build ms:", m)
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


def test_renders_orb_full_and_reduced_offscreen():
    d = staged()
    try:
        for size, floor, extra in ((44, 25, ()), (360, 300, ()), (360, 300, ("--reduced",)), (44, 25, ("--reduced",))):
            out = os.path.join(d, "o%d%s" % (size, "r" if extra else ""))
            r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "doc-scan", "--size", str(size),
                                "--seconds", "2", "--fps", "30", "--no-title", "--out", out, *extra], capture_output=True, text=True, timeout=120)
            assert r.returncode == 0, r.stdout + r.stderr
            assert "doc-scan" in r.stdout
            n = int(re.search(r"discs (\d+)", r.stdout).group(1)); assert n > 5
            assert lit(os.path.join(out, "frame_00055.png")) > floor
            m = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1)); assert m < 8, m
            print("doc-scan", size, "px", extra, "frame ms", m)
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    test_sim_contract_cost_reduced(); test_renders_orb_full_and_reduced_offscreen(); print("ok")
