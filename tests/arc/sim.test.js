// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// node tests/arc/sim.test.js : steps every scene 600 frames at dt 1/60, asserts no NaN,
// bead bounds, determinism, and the scene module contract. Logs build time per frame.
const path = require("path"), assert = require("assert")
const { load } = require("./loader")
const root = path.join(__dirname, "..", "..", "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js"))
const Reg = load(path.join(root, "ArcScenes.js"))
const EXPECT = ["paired", "thinking", "screenshot", "powershell", "click", "type", "shortcut", "scroll", "applaunch",
    "speaking", "fault", "complete", "wifi", "tunnel", "ready", "waiting", "ignition", "ota", "listening",
    "userspeaking", "muted", "dormant", "desktop", "reconnecting", "waking", "switching"]

function audioAt(t) {
    const e = 0.5 + 0.5 * Math.sin(t * 6.1)
    return { rms: 0.15 + 0.6 * e, bass: 0.7 * e, mid: 0.5 * Math.abs(Math.sin(t * 3)), high: 0.3 * Math.abs(Math.sin(t * 9)) }
}

function run(id, view, frames) {
    const e = Engine.create({})
    e.select(Reg.get(id), false)
    e.inp.mic = 0.4; e.inp.ota = 0.6; e.inp.dir = 1; e.inp.x = 0.7; e.inp.y = 0.3
    let sig = 0, maxBuild = 0, tot = 0
    for (let f = 0; f < frames; f++) {
        const t = f / 60
        e.step(1 / 60, audioAt(t))
        const t0 = process.hrtime.bigint()
        const D = e.build(view)
        const dt = Number(process.hrtime.bigint() - t0) / 1e6
        tot += dt; if (dt > maxBuild) maxBuild = dt
        const B = e.beads()
        for (let i = 0; i < 120; i++) {
            for (const a of [B.x, B.y, B.z, B.br, B.sz, B.ht, B.seg, B.px, B.py]) assert(Number.isFinite(a[i]), `${id} NaN bead ${i} f${f}`)
            const r = Math.hypot(B.px[i] - 180, B.py[i] - 180)
            assert(r < 400, `${id} bead ${i} out of bounds r=${r} f${f}`)
            assert(Math.hypot(B.x[i], B.y[i]) <= 200, `${id} bead radius f${f}`)
        }
        assert(D.nd <= 700, "disc overflow")
        for (let b = 0; b < D.nb; b++) { const bk = D.buckets[b]; for (let k = 0; k < bk.n; k++) assert(Number.isFinite(bk.pts[k]), `${id} NaN line pt`) }
        sig += D.lines * 31 + D.nd * 17 + B.px[7] + B.py[91]
    }
    return { sig, avg: tot / frames, max: maxBuild }
}

// registry + contract
assert.strictEqual(JSON.stringify(Reg.ids().slice(0, EXPECT.length)), JSON.stringify(EXPECT), "firmware scene order")
assert(Reg.ids().length >= EXPECT.length, "extra scenes only append")
for (const s of Reg.scenes) {
    for (const k of ["id", "title", "subtitle", "params", "enter", "prepare", "node", "paletteRGB"])
        assert(s[k] !== undefined, `${s.id} missing ${k}`)
    assert(typeof s.node === "function" && typeof s.prepare === "function", `${s.id} funcs`)
    for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch", "palette"])
        assert(s.params[k] !== undefined, `${s.id} params.${k}`)
    for (const slot of ["a", "b", "hot", "deep"]) assert(s.paletteRGB[slot].length === 3, `${s.id} palette ${slot}`)
}

const views = { full: { sc: 1, ink: 1, halo: 1 }, card: { sc: 160 / 360, halo: 0.6, maxEdges: 48 }, orb: { sc: 44 / 360, halo: 0.3, drawEvery: 5, edges: false, trails: false, spokes: false, sparks: false, extraArc: false, rays: false, lineBoost: 2.2, dotBoost: 3, minW: 1 } }
let worst = 0
for (const id of EXPECT) {
    const a = run(id, views.full, 600), b = run(id, views.full, 600)
    assert.strictEqual(a.sig, b.sig, `${id} not deterministic`)
    run(id, views.card, 120); run(id, views.orb, 120)
    worst = Math.max(worst, a.avg)
    console.log(`ok ${id.padEnd(13)} full build avg ${a.avg.toFixed(3)} ms  max ${a.max.toFixed(2)} ms`)
}

// morph path: cycle through every scene on one engine
{
    const e = Engine.create({})
    for (let k = 0; k < 3; k++) for (const id of EXPECT) {
        e.select(Reg.get(id), false)
        for (let f = 0; f < 20; f++) { e.step(1 / 60, audioAt(f / 60)); e.build(views.full) }
    }
    const B = e.beads()
    for (let i = 0; i < 120; i++) assert(Number.isFinite(B.px[i]) && Number.isFinite(B.py[i]), "morph NaN")
    console.log("ok morph cycle x3")
}
// reduced motion: static and cheap
{
    const e = Engine.create({}); e.setReduced(true)
    e.select(Reg.get("thinking"), false)
    e.step(1 / 60, null); e.build(views.full)
    const B = e.beads(), x0 = B.px[5]
    for (let f = 0; f < 60; f++) e.step(1 / 60, audioAt(f / 60))
    e.build(views.full)
    assert.strictEqual(e.beads().px[5], x0, "reduced motion must be static")
    assert(e.settled())
    console.log("ok reduced motion static")
}
console.log("all good, worst avg build " + worst.toFixed(3) + " ms")
