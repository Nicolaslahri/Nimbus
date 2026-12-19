// node tests/arc/hero.test.js : hero orb policy (shade, fps) and signature painting with a recording mock context.
const path = require("path"), assert = require("assert")
const { load } = require("./loader")
const H = load(path.join(__dirname, "..", "..", "shell", "arc", "ArcHero.js"))
const Reg = load(path.join(__dirname, "..", "..", "shell", "arc", "ArcScenes.js"))

assert.strictEqual(H.shadeForLuma(0.05), 0.30); assert.strictEqual(H.shadeForLuma(0.92), 0.50)
assert(Math.abs(H.shadeForLuma(0.425) - 0.35) < 1e-9); assert.strictEqual(H.shadeForLuma(-1), 0.40); assert.strictEqual(H.shadeForLuma(NaN), 0.40)
let prev = 0; for (let l = 0; l <= 1; l += 0.01) { const s = H.shadeForLuma(l); assert(s >= prev - 1e-12); prev = s }

assert.strictEqual(H.fpsFor("ready", false, 12, false), 12); assert.strictEqual(H.fpsFor("dormant", false, 12, false), 8)
assert.strictEqual(H.fpsFor("ready", true, 12, false), 60); assert.strictEqual(H.fpsFor("thinking", false, 12, false), 60)
assert.strictEqual(H.fpsFor("thinking", false, 12, true), 0)

function mock() {
    const calls = { grads: 0, fills: 0, bad: 0 }
    const g = {
        createRadialGradient(x0, y0, r0, x1, y1, r1) {
            calls.grads++
            const gr = { stops: [], addColorStop(p, c) { assert(p >= 0 && p <= 1, "stop pos " + p); this.stops.push([p, c]) } }
            if (![x0, y0, r0, x1, y1, r1].every(Number.isFinite)) calls.bad++
            gr.r1 = r1; return gr
        },
        fillRect(x, y, w, h) { calls.fills++; if (![x, y, w, h].every(Number.isFinite)) calls.bad++ },
        save() {}, restore() {}, translate() {}, scale() {}, set fillStyle(v) { this._f = v }
    }
    return { g, calls }
}
const accent = [131, 228, 250]
for (const id of Reg.ids()) {
    for (const tl of [0, 0.3, 1.2, 4]) {
        const { g, calls } = mock()
        const o = { id, t: 3.3 + tl, tl, mic: 0.5, speak: 0.5, aimX: 0.7, aimY: 0.3, dir: 1, extra: { cdLeft: 12, cdTotal: 60 }, accent, glow: 1, hover: 0.5, radius: 1, reduced: false, cycle: p => tl % p }
        const bf = H.bloomFor(o)
        H.paintVignette(g, 98, 56, 0.4); H.paintGlow(g, 98, 56, o, bf); H.paintSignature(g, 98, 56, o)
        assert.strictEqual(calls.bad, 0, id + " non-finite gradient/rect"); assert(calls.fills >= (H.hasSignature(id) ? 4 : 3), id)
        assert(calls.grads < 90, id + " too many gradients " + calls.grads)
    }
}
for (const id of ["listening", "speaking", "thinking", "screenshot", "click", "type", "complete", "fault", "ready"]) assert(H.hasSignature(id), id)
// every gradient must end at zero alpha (no edge): glow and vignette last stops
{
    const { g } = mock(); const gs = []; const orig = g.createRadialGradient; g.createRadialGradient = (...a) => { const r = orig.apply(g, a); gs.push(r); return r }
    H.paintVignette(g, 98, 56, 0.5); H.paintGlow(g, 98, 56, { glow: 1, hover: 0, t: 1, mic: 0, speak: 0, accent, radius: 1 }, H.bloomFor({ id: "ready", tl: 1, t: 1, mic: 0, cycle: p => 1 % p }))
    for (const r of gs) assert(/,0(\.0+)?\)$/.test(r.stops[r.stops.length - 1][1]), "gradient ends non-zero: " + r.stops[r.stops.length - 1][1])
}
// glow scales with mic; hover boosts; muted halves
{
    const amp = (o) => { const { g } = mock(); let first; g.createRadialGradient = function (...a) { const r = { stops: [], addColorStop(p, c) { this.stops.push(c) } }; first = first || r; return r }; H.paintGlow(g, 98, 56, o, H.bloomFor(o)); return parseFloat(first.stops[0].split(",")[3]) }
    const b = { id: "listening", tl: 1, t: 1, speak: 0, accent, glow: 1, hover: 0, radius: 1, cycle: p => 1 % p }
    assert(amp({ ...b, mic: 0.9 }) > amp({ ...b, mic: 0 })); assert(amp({ ...b, mic: 0, hover: 1 }) > amp({ ...b, mic: 0 }))
    assert(amp({ ...b, id: "muted", mic: 0 }) < amp({ ...b, id: "ready", mic: 0 }))
}
console.log("hero ok")
