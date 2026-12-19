"""Vault scene (new Nimbus arc scene, Wallet secure input): contract, privacy, geometry, cost.

Run: python3 tests/test_arc_more_vault.py   (needs node; offscreen, no window)
The scene is loaded straight from shell/arc/scenes/more/vault.js through the node loader, so this
test does not depend on the shared registry.
"""
import json, os, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

JS = r"""
const path = require("path"), assert = require("assert")
const { load } = require(%(loader)s)
const root = %(root)s
const Engine = load(path.join(root, "ArcEngine.js"))
const P = load(path.join(root, "ArcPalette.js"))
const m = load(path.join(root, "scenes", "more", "vault.js"))
const rgb = P.resolve(m.params.palette)
const entry = { index: 99, id: m.id, title: m.title, subtitle: m.subtitle, params: m.params, enter: m.enter,
    prepare: m.prepare, node: m.node, mark: m.mark || null, hold: 0, paletteRGB: rgb, accent: rgb.accent }
const out = {}

// contract
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch"]) assert(k in m.params, k)
for (const s of ["a", "b", "hot", "deep", "accent"]) assert(rgb[s].length === 3, s)
assert(m.id === "vault" && m.title && m.subtitle && typeof m.enter === "function")

function run(frames, opt) {
    opt = opt || {}
    const e = Engine.create({})
    if (opt.reduced) e.setReduced(true)
    e.select(entry, false)
    const log = []
    for (let f = 0; f < frames; f++) {
        if (opt.hook) opt.hook(e, f)
        e.step(1 / 60, { rms: opt.audio || 0, bass: 0, mid: 0, high: 0 })
        e.build({ sc: 1, ink: 1, ps: 1, bias: 0, halo: 1, drawEvery: 1, edges: true, spokes: true, trails: true,
                  sparks: true, extraArc: true, rays: true, streak: true, fullDetail: true, curves: true, maxEdges: 192,
                  lineBoost: 1, dotBoost: 1, minW: 0.6, haloOn: true })
        log.push(opt.sample ? opt.sample(e, f) : null)
    }
    return { e: e, log: log }
}
const snap = e => Array.from(e.beads().x || []).slice(0)
function pos(e) { const o = []; for (let i = 0; i < 120; i++) o.push([e.ctx.beadX(i), e.ctx.beadY(i), e.ctx.beadZ(i)]); return o }
const ringR = e => { let s = 0; for (let i = 14; i < 120; i++) s += Math.hypot(e.ctx.beadX(i), e.ctx.beadY(i)); return s / 106 }

// geometry: ring settles at 0.6 of 162 (projected), keyhole inside it, nothing NaN
const a = run(60 * 6, { sample: e => ringR(e) })
const rw = a.log[a.log.length - 1]
const proj = r => r * 560 / (560 - 80)
const lo = Math.min.apply(null, a.log.slice(60 * 2)), hi = Math.max.apply(null, a.log.slice(60 * 2))
out.ringProj = [proj(lo), proj(hi)]
assert(proj(lo) > 0.6 * 162 - 0.015 * 162 - 1.5 && proj(hi) < 0.6 * 162 + 0.015 * 162 + 1.5, "ring radius " + proj(lo) + ".." + proj(hi))
assert(proj(hi) - proj(lo) > 0.02 * 162, "breathing visible")      // about 0.03 * 162 peak to peak
for (const p of pos(a.e)) for (const v of p) assert(isFinite(v))

// privacy: keystrokes, aim, scroll, mic, audio never change a bead, the arc or the core
function sig(e) { return JSON.stringify(pos(e)) + JSON.stringify(e.instruments().A.arc.map(x => x.a)) }
const calm = run(300, { sample: (e, f) => f === 299 ? sig(e) : null }).log[299]
const noisy = run(300, { audio: 0.9, hook: (e, f) => { const i = e.inp; i.keys = 2 + (f %% 2); i.mic = 0.9; i.x = (f %% 10) / 10; i.y = (f %% 7) / 7; i.dir = f %% 3 - 1; i.muted = f %% 5 === 0 } ,
    sample: (e, f) => f === 299 ? sig(e) : null }).log[299]
assert.strictEqual(calm, noisy, "scene reacted to input")

// no pulses, sparks, rays, beams
const r = run(240, { sample: e => { const I = e.instruments(); return [e.sparkCount(), I.A.ray.some(x => x.a > 0.02), I.A.beam.some(x => x.a > 0.02), I.A.arc.some(x => x.a > 0.02)] } })
assert(r.log.every(s => s[0] === 0 && !s[1] && !s[2] && !s[3]), "only the consent arc may exist")

// consent arc: 600 ms, amber, span 0.08 TAU
let seen = 0, first = -1, last = -1
const g = run(60 * 3, { hook: (e, f) => { if (f === 90) e.inp.ackAt = e.S.t }, sample: (e, f) => {
    const a0 = e.instruments().A.arc[0]; if (a0.a > 0.05) { seen++; if (first < 0) first = f; last = f }
    return a0.a } })
out.arcFrames = seen
assert(seen > 30 && seen < 48, "arc frames " + seen)
const iA = Math.max.apply(null, g.log)
assert(iA > 0.5, "arc strong enough")
assert(g.e.instruments().A.arc[0].a < 0.03, "arc gone afterwards")
assert(Math.abs(g.e.instruments().A.arc[0].span - 0.08 * 2 * Math.PI) < 0.02, "arc span")
// palette b is amber, ring colour a is violet
assert.deepStrictEqual(rgb.b, P.NAMED.amber); assert.deepStrictEqual(rgb.a, P.NAMED.violet); assert.deepStrictEqual(rgb.hot, P.NAMED.ink)

// reduced motion: frozen, identical frames, no arc even after ack
const q = run(120, { reduced: true, hook: (e, f) => { if (f === 30) e.inp.ackAt = e.S.t }, sample: (e, f) => f === 20 || f === 119 ? sig(e) : null })
assert.strictEqual(q.log[20], q.log[119], "reduced motion must be static")

// cost
const e2 = Engine.create({}); e2.select(entry, false)
const view = { sc: 1, ink: 1, ps: 1, bias: 0, halo: 1, drawEvery: 1, edges: true, spokes: true, trails: true, sparks: true, extraArc: true, rays: true, streak: true, fullDetail: true, curves: true, maxEdges: 192, lineBoost: 1, dotBoost: 1, minW: 0.6, haloOn: true }
const t0 = process.hrtime.bigint()
for (let f = 0; f < 600; f++) { e2.step(1 / 60, null); e2.build(view) }
out.msPerFrame = Number(process.hrtime.bigint() - t0) / 1e6 / 600
assert(out.msPerFrame < 3, "cost " + out.msPerFrame)
console.log(JSON.stringify(out))
"""


def test_vault():
    code = JS % {"loader": json.dumps(os.path.join(ROOT, "tests", "arc", "loader.js")),
                 "root": json.dumps(os.path.join(ROOT, "shell", "arc"))}
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(code)
    try:
        r = subprocess.run(["node", f.name], capture_output=True, text=True, timeout=120)
    finally:
        os.unlink(f.name)
    assert r.returncode == 0, r.stdout + r.stderr
    print(r.stdout.strip())


if __name__ == "__main__":
    test_vault(); print("ok")
