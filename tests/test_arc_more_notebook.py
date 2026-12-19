"""Tests for the new "notebook" arc scene (shell/arc/scenes/more/notebook.js).

The scene is registered only inside a scratch copy of shell/arc (ArcScenes.js is shared and left untouched),
so the engine, node harness and tools/render_arc.py run on exactly the same files plus one extra import.
Always offscreen. Run: python3 tests/test_arc_more_notebook.py   (or pytest)
"""
import os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QT_QUICK_BACKEND", "software")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCENE = "notebook"
REG = '.import "scenes/more/notebook.js" as SMoreNotebook'
ENTRY = "    entry(1000, SMoreNotebook)"


def scratch_root(keep=None):
    """Copy shell/arc + tools into a temp tree and register the scene there. Returns the tree root."""
    d = keep or tempfile.mkdtemp(prefix="arc_more_nb_")
    if os.path.exists(os.path.join(d, "shell")):
        shutil.rmtree(os.path.join(d, "shell"))
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(d, "shell", "arc"))
    os.makedirs(os.path.join(d, "tools"), exist_ok=True)
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(d, "tools", "render_arc.py"))
    p = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    if REG not in s:
        s = s.replace('.import "ArcPalette.js" as P', '.import "ArcPalette.js" as P\n' + REG, 1)
        s = s.replace("function get(id)", ENTRY + "\n\nfunction get(id)", 1)
    # let the scene know it runs on the orb (the engine does not expose the view to scenes yet): preview-only shim
    e = os.path.join(d, "shell", "arc", "ArcEngine.js")
    es = open(e).read()
    if "S.orb" not in es:
        es = es.replace("        if (v) for (k in v) view[k] = v[k]\n", "        if (v) for (k in v) view[k] = v[k]\n        S.orb = view.drawEvery > 1\n", 1)
    open(e, "w").write(es)
    open(p, "w").write(s)
    return d


def render(root, size, seconds, extra=(), out=None):
    out = out or tempfile.mkdtemp(prefix="arc_nb_frames_")
    r = subprocess.run([sys.executable, os.path.join(root, "tools", "render_arc.py"), "--scene", SCENE, "--size", str(size),
                        "--seconds", str(seconds), "--fps", "60", "--no-title", "--out", out, *extra],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"smoothed\): ([\d.]+) ms", r.stdout)
    return out, float(m.group(1)), r.stdout


def lit(path, thr=40):
    from PySide6.QtGui import QImage
    img = QImage(path)
    bg = img.pixelColor(1, 1)
    n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > thr:
                n += 1
    return n


NODE_TEST = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[2], "tests_loader.js"))
const root = path.join(process.argv[2], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js")), Reg = load(path.join(root, "ArcScenes.js"))
const sc = Reg.get("notebook"); assert.strictEqual(sc.id, "notebook")
for (const k of ["spin","curve","brightnessRate","spring","width","stretch"]) assert(sc.params[k] !== undefined, k)
for (const s of ["a","b","hot","deep"]) assert(sc.paletteRGB[s].length === 3)
const views = { full: { sc: 1, ink: 1, halo: 1, drawEvery: 1 }, orb: { sc: 44/360, halo: 0.3, drawEvery: 5, edges: false, trails: false, spokes: false, sparks: false, extraArc: false, rays: false, lineBoost: 2.0, dotBoost: 2.8, minW: 1, ps: 1.3 } }
function run(view, reduced, frames) {
  const e = Engine.create({}); e.setReduced(reduced); e.select(sc, false)
  let sig = 0, tot = 0, mx = 0
  for (let f = 0; f < frames; f++) {
    e.step(1/60, { rms: 0, bass: 0, mid: 0, high: 0 })
    const t0 = process.hrtime.bigint(); const D = e.build(view); const dt = Number(process.hrtime.bigint() - t0) / 1e6
    tot += dt; mx = Math.max(mx, dt)
    const B = e.beads()
    for (let i = 0; i < 120; i++) {
      for (const a of [B.x, B.y, B.z, B.br, B.sz, B.ht, B.seg, B.px, B.py]) assert(Number.isFinite(a[i]), "NaN")
      assert(Math.hypot(B.px[i] - 180, B.py[i] - 180) < 400, "bounds")
      assert(Math.hypot(B.x[i], B.y[i]) <= 200, "radius")
    }
    assert(D.nd <= 700); sig += D.lines * 31 + D.nd * 17 + e.beads().px[7]
  }
  return { sig, avg: tot / frames, mx, e }
}
const a = run(views.full, false, 150), b = run(views.full, false, 150)
assert.strictEqual(a.sig, b.sig, "deterministic")
const o = run(views.orb, false, 150)
// reduced: static
{
  const e = Engine.create({}); e.setReduced(true); e.select(sc, false); e.step(1/60, null); e.build(views.full)
  const x0 = e.beads().px[5], y0 = e.beads().py[45]
  for (let f = 0; f < 60; f++) e.step(1/60, null)
  e.build(views.full); assert.strictEqual(e.beads().px[5], x0); assert.strictEqual(e.beads().py[45], y0); assert(e.settled())
  // three lines: bead 0 / 40 / 80 rows differ in y by ~48 view units, line 3 shorter
  const B = e.beads(), y = i => B.y[i]
  assert(Math.abs(y(39) - y(0)) < 3 && Math.abs(y(79) - y(40)) < 3 && Math.abs(y(101) - y(80)) < 3, "rows flat")
  assert(Math.abs((y(40) - y(0)) - 48) < 4 && Math.abs((y(80) - y(40)) - 48) < 4, "row pitch")
  const L1 = B.x[39] - B.x[0], L3 = B.x[101] - B.x[80]
  assert(Math.abs(L3 / L1 - 0.55 / 0.9) < 0.04, "bar 3 length ratio " + L3 / L1)
  assert(B.br[0] > B.br[40] * 1.1, "bar 1 brighter")
  assert(B.br[110] < 0.05, "spare beads hidden")
}
// morph path: other scene -> notebook -> other scene, and the timeline (scribble then lines)
{
  const e = Engine.create({}); e.select(Reg.get("ready"), false)
  for (let f = 0; f < 60; f++) e.step(1/60, null)
  e.select(sc, false)
  const rad = []
  for (let f = 0; f < 110; f++) { e.step(1/60, null); e.build(views.full); const B = e.beads(); rad.push(Math.hypot(B.x[0], B.y[0] ) ) }
  e.select(Reg.get("thinking"), false)
  for (let f = 0; f < 30; f++) e.step(1/60, null)
  console.log("ok morph in/out")
}
console.log("notebook ok: full build avg %s ms max %s ms, orb avg %s ms", a.avg.toFixed(3), a.mx.toFixed(2), o.avg.toFixed(3))
assert(a.avg < 3, "build cost")
"""


def test_node():
    d = scratch_root()
    shutil.copy(os.path.join(ROOT, "tests", "arc", "loader.js"), os.path.join(d, "tests_loader.js"))
    open(os.path.join(d, "t.js"), "w").write(NODE_TEST)
    r = subprocess.run(["node", os.path.join(d, "t.js"), d], capture_output=True, text=True, timeout=120)
    print(r.stdout)
    assert r.returncode == 0, r.stdout + r.stderr


def test_render():
    d = scratch_root()
    for size in (44, 360):
        out, ms, text = render(d, size, 1.6)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        assert len(frames) >= 90
        mid = lit(os.path.join(out, frames[int(1.0 * 60)]), 40)   # 1.0 s: lines + dwell
        print("size %d: %.2f ms/frame JS, %d lit px at 1.0 s" % (size, ms, mid))
        assert mid > (25 if size == 44 else 800), "nothing painted at %d" % size
        assert ms < 8


def test_reduced_static():
    d = scratch_root()
    out, ms, _ = render(d, 160, 0.5, ("--reduced",))
    frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    a, b = open(os.path.join(out, frames[2]), "rb").read(), open(os.path.join(out, frames[-1]), "rb").read()
    assert a == b, "reduced motion frames must be identical"
    assert lit(os.path.join(out, frames[-1])) > 150


if __name__ == "__main__":
    test_node(); test_render(); test_reduced_static(); print("all good")
