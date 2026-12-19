// node tests/arc/hero_prims.test.js : the numeric primitive export of ArcHero.js (what the GPU shader draws) stays in step
// with the Canvas painters: same number of light primitives as canvas fills, all finite, bounded, fade to nothing.
const path = require("path"), assert = require("assert")
const { load } = require("./loader")
const H = load(path.join(__dirname, "..", "..", "shell", "arc", "ArcHero.js"))
const Reg = load(path.join(__dirname, "..", "..", "shell", "arc", "ArcScenes.js"))

function fillCounter() {
    const c = { fills: 0 }
    c.g = { createRadialGradient() { return { addColorStop() {} } }, fillRect() { c.fills++ }, save() {}, restore() {}, translate() {}, scale() {}, set fillStyle(v) {} }
    return c
}
const S = H.PRIM_STRIDE, FIELDS = { type: 0, cx: 1, cy: 2, rx: 3, ry: 4, r0: 5, pk: 6, a: 7, R: 8, G: 9, B: 10, a2: 11 }
assert.strictEqual(S, 12)
let maxN = 0
for (const id of Reg.ids()) {
    const accent = Reg.get(id).accent
    for (const hover of [0, 0.7]) for (const lvl of [0, 0.6, 1]) for (const tl of [0, 0.3, 0.9, 1.2, 2.7, 4.5, 20]) for (const reduced of [false, true]) {
        const o = { id, t: 3.3 + tl, tl, mic: lvl, speak: lvl, aimX: 0.7, aimY: 0.3, dir: 1, extra: { cdLeft: 12, cdTotal: 60 }, accent, glow: 1, hover, radius: 1, reduced, cycle: p => tl % p }
        const { g, fills } = (() => { const c = fillCounter(); return { g: c.g, fills: () => c.fills } })()
        H.paintVignette(g, 98, 56, 0.4); H.paintGlow(g, 98, 56, o, H.bloomFor(o)); H.paintSignature(g, 98, 56, o)
        const r = H.collectAll(98, 56, o, 0.4)
        assert.strictEqual(r.stride, S); assert.strictEqual(r.data.length, r.n * S, id)
        assert.strictEqual(r.n, fills(), id + " primitive count differs from canvas fills")
        assert(r.data.every(Number.isFinite), id + " non-finite")
        for (let i = 0; i < r.n; i++) {
            const p = r.data.slice(i * S, i * S + S)
            assert(p[0] >= 0 && p[0] <= 6 && Number.isInteger(p[0]), id + " type")
            assert(p[7] >= 0 && p[7] <= 1 && p[11] >= 0 && p[11] <= 1, id + " alpha range")
            for (const k of [8, 9, 10]) assert(p[k] >= 0 && p[k] <= 255 && Number.isInteger(p[k]), id + " colour")
            assert(p[3] > 0 && p[4] > 0, id + " radius")
            if (p[0] === 2) assert(p[5] >= 0 && p[5] < p[3] && p[6] > 0 && p[6] <= 1, id + " ring geometry")
        }
        maxN = Math.max(maxN, r.n)
    }
}
// glow off => no bloom prims; shade 0 => no vignette prim
{
    const o = { id: "ready", t: 1, tl: 1, mic: 0, speak: 0, accent: [131, 228, 250], glow: 0, hover: 0, radius: 1, cycle: p => 1 % p }
    const r = H.collectAll(98, 56, o, 0)
    const types = []; for (let i = 0; i < r.n; i++) types.push(r.data[i * S])
    assert(!types.includes(6) && !types.includes(3) && !types.includes(4) && !types.includes(5))
}
// bloom + vignette exactly as the canvas computes them
{
    const o = { id: "ready", t: 1, tl: 1, mic: 0, speak: 0, accent: [131, 228, 250], glow: 1, hover: 0, radius: 1, cycle: p => 1 % p }
    const r = H.collectAll(98, 56, o, 0.5)
    const rows = []; for (let i = 0; i < r.n; i++) rows.push(r.data.slice(i * S, i * S + S))
    const v = rows.find(x => x[0] === 6); assert(Math.abs(v[7] - (0.62 + 1.4 * 0.1) * 0.5) < 1e-12); assert(Math.abs(v[3] - 56 * 1.45) < 1e-9)
    const gs = rows.find(x => x[0] === 3); assert(gs[3] <= 56 * 1.72 + 1e-9)
}
assert(maxN <= H.PRIM_MAX, "PRIM_MAX " + H.PRIM_MAX + " < observed " + maxN)
console.log("hero prims ok, max primitives per frame " + maxN)
