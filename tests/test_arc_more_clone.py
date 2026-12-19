"""Nimbus original arc scene "clone" (repo setup): contract, bounds, determinism, hand-off, reduced motion, cost.

The scene is not in the shared registry yet, so the test registers it on a private copy of the registry
(Reg.entry(26, clone)); the node harness of tests/arc/loader.js evaluates the QML-flavoured JS libraries.
Run: python3 tests/test_arc_more_clone.py
"""
import json, os, subprocess, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JS = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[1], "tests", "arc", "loader.js"))
const root = path.join(process.argv[1], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js"))
const Reg = load(path.join(root, "ArcScenes.js"))
const M = load(path.join(root, "scenes", "more", "clone.js"))
const P = load(path.join(root, "ArcPalette.js"))
const entry = Reg.entry(Reg.scenes.length, M)
const views = {
  full: { sc: 1, ink: 1, halo: 1, ps: 1 },
  card: { sc: 160 / 360, halo: 0.6, maxEdges: 48, ps: 1 },
  orb: { sc: 44 / 360, halo: 0.3, drawEvery: 5, edges: false, trails: false, spokes: false, sparks: false, extraArc: false, rays: false, lineBoost: 2, dotBoost: 2.8, minW: 1, ps: 1.3 }
}
// contract
for (const k of ["id", "title", "subtitle", "params", "enter", "prepare", "node", "paletteRGB"]) assert(entry[k] !== undefined, "missing " + k)
assert.strictEqual(entry.id, "clone")
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch", "palette"]) assert(entry.params[k] !== undefined, "params." + k)
for (const slot of ["a", "b", "hot", "deep"]) assert(entry.paletteRGB[slot].length === 3, "palette " + slot)
const allowed = new Set(["cyan", "violet", "danger", "ink", "dim", "amber"])
for (const v of Object.values(entry.params.palette)) assert(allowed.has(v), "colour " + v)
assert(!Object.values(entry.params.palette).includes("amber"), "amber is for consent scenes only")

function run(view, frames, setup, tap) {
  const e = Engine.create({})
  e.select(entry, false)
  if (setup) setup(e)
  const out = { sig: 0, max: 0, tot: 0 }
  for (let f = 0; f < frames; f++) {
    if (tap) tap(e, f)
    e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 })
    const t0 = process.hrtime.bigint()
    const D = e.build(view)
    const dt = Number(process.hrtime.bigint() - t0) / 1e6
    out.tot += dt; out.max = Math.max(out.max, dt)
    const B = e.beads()
    for (let i = 0; i < 120; i++) {
      for (const a of [B.x, B.y, B.z, B.br, B.sz, B.ht, B.seg, B.px, B.py]) assert(Number.isFinite(a[i]), `NaN bead ${i} f${f}`)
      assert(Math.hypot(B.px[i] - 180, B.py[i] - 180) < 200, `bead ${i} out of view f${f}`)
    }
    assert(D.nd <= 700)
    for (let b = 0; b < D.nb; b++) { const bk = D.buckets[b]; for (let k = 0; k < bk.n; k++) assert(Number.isFinite(bk.pts[k])) }
    out.sig += D.lines * 31 + D.nd * 17 + B.px[7] + B.py[91]
  }
  out.avg = out.tot / frames
  out.e = e
  return out
}
const prog = f => e => { e.inp.fraction = f }
// ramp 0 -> 1 over 10 s then 4 s of ring, on every preset, twice for determinism
const ramp = (e, f) => { e.inp.fraction = Math.min(1, f / 600); e.inp.speed = 0.5 }
const res = {}
for (const [name, v] of Object.entries(views)) {
  const a = run(v, 840, null, ramp), b = run(v, 840, null, ramp)
  assert.strictEqual(a.sig, b.sig, name + " not deterministic")
  res[name] = { avgMs: +a.avg.toFixed(3), maxMs: +a.max.toFixed(3) }
}
// core grows with the fraction (r = 0.06 + 0.18 f)
const core = f => { const r = run(views.full, 200, prog(f)); return r.e.instruments().A.core.r }
const c0 = core(0), c5 = core(0.5), c9 = core(0.9)
assert(c0 < c5 && c5 < c9, `core grows ${c0} ${c5} ${c9}`)
assert(Math.abs(c0 - 0.06 * 162) < 1.2, "core r at 0: " + c0)
assert(Math.abs(c9 - (0.06 + 0.18 * 0.9) * 162) < 1.5, "core r at 0.9: " + c9)
// hand-off: at fraction 1 the arms stop and the beads settle on the idle ring r = 0.62 x 0.87 (layout fit factor for the 1.3x orb preset) = 87.4 projected in the full view
const done = run(views.full, 420, prog(1))
const B = done.e.beads()
for (let i = 0; i < 120; i++) {
  const r = Math.hypot(B.px[i] - 180, B.py[i] - 180)
  assert(Math.abs(r - 0.62 * 0.87 * 162) < 6, `bead ${i} not on the idle ring r=${r}`)
  assert(B.br[i] > 0.4, "ring bead dim " + i)
}
// the spiral: before completion beads sit between the core and the outer ring, three arms
const mid = run(views.full, 300, prog(0.5))
let inRange = 0
const Bm = mid.e.beads()
for (let i = 0; i < 120; i++) { const r = Math.hypot(Bm.px[i] - 180, Bm.py[i] - 180); if (r < 0.9 * 0.87 * 162 + 6) inRange++ }
assert.strictEqual(inRange, 120, "beads beyond the outer ring")
// resumes when the fraction drops again
const back = run(views.full, 420, (e) => { e.inp.fraction = 1 }, (e, f) => { if (f === 200) e.inp.fraction = 0.4 })
const Bb = back.e.beads()
let spread = 0
for (let i = 0; i < 120; i++) { const r = Math.hypot(Bb.px[i] - 180, Bb.py[i] - 180); if (Math.abs(r - 87.4) > 12) spread++ }
assert(spread > 30, "spiral did not resume " + spread)
// reduced motion: static spiral (frames identical), core sized to fraction; ring once complete
for (const f of [0.5, 1]) {
  const e = Engine.create({}); e.select(entry, false); e.inp.fraction = f
  e.setReduced(true)
  e.step(1 / 60, null); const s1 = Array.from(e.beads().x)
  for (let k = 0; k < 120; k++) e.step(1 / 60, null)
  const s2 = Array.from(e.beads().x)
  assert.deepStrictEqual(s1, s2, "reduced motion moves")
  assert(e.beads().br.every(x => Number.isFinite(x)))
  const rr = Array.from(e.beads().x).map((x, i) => Math.hypot(x, e.beads().y[i]))
  if (f === 1) assert(rr.every(r => Math.abs(r * 1.098 - 87.4) < 8), "reduced ring")
  else assert(Math.max(...rr) * 1.098 > 100, "reduced spiral spread")
}
// fraction fallback to inp.ota (what ArcView feeds from `progress`)
const eo = run(views.full, 200, e => { e.inp.ota = 0.9 })
assert(Math.abs(eo.e.instruments().A.core.r - (0.06 + 0.18 * 0.9) * 162) < 1.5, "ota fallback")
console.log(JSON.stringify(res))
"""

def main():
    p = subprocess.run(["node", "-e", JS, ROOT], capture_output=True, text=True, timeout=300)
    if p.returncode:
        print(p.stdout); print(p.stderr); sys.exit(1)
    cost = json.loads(p.stdout.strip().splitlines()[-1])
    for name, c in cost.items():
        print("clone %-4s build avg %.3f ms, max %.3f ms (node, 840 frames)" % (name, c["avgMs"], c["maxMs"]))
        assert c["avgMs"] < 3.0, "build too slow on %s" % name
    print("OK test_arc_more_clone")

if __name__ == "__main__":
    main()
