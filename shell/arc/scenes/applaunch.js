.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: AppLaunch formation). Two rotating wireframe cubes, born half a cycle apart,
// each growing from the core to the rim while it fades in and out. Drawn with beads plus the edge
// pool only (12 edges x 5 beads per cube); no new primitives.

var id = "applaunch"
var title = "LAUNCH"
var subtitle = "Opening an app"
var mark = null

var params = {
    spin: 0, curve: 0, brightnessRate: 10, spring: 1.1, width: 2.1, stretch: 150,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "cyan", accent: "violet" },
    hold: 850
}

// Cube corners and the 12 edges (firmware VERT / EDGE tables): bottom square, one vertical,
// top square, then the other three verticals.
var VERT = [
    [-1, -1, -1], [1, -1, -1], [1, 1, -1], [-1, 1, -1],
    [-1, -1, 1], [1, -1, 1], [1, 1, 1], [-1, 1, 1]
]
var EDGE = [
    [0, 1], [1, 2], [2, 3], [3, 0],
    [0, 4], [4, 5], [5, 6], [6, 7], [7, 4],
    [1, 5], [2, 6], [3, 7]
]

var TC = 2.6

function enter(S, ctx) {
    ctx.st.born = -1
    ctx.st.base = 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    st.base = S.tl / TC
    var hb = st.base * 2
    var born = Math.floor(hb)
    var q = hb - born
    if (st.born !== born) {
        st.born = born
        ctx.flash(1.3, 0.5)
        ctx.kick(0, 0, 40)
    }
    ctx.core({ r: 28, i: 0.36 + 0.34 * (1 - q) })
    // shockwave leaving the core each time a cube is born
    ctx.arc(0, true, { r: 14 + 150 * h.easeOut(q), a: 0.75 * Math.pow(1 - q, 1.4), rate: 40, mix: 0.2, w: 2 })
    ctx.arc(1, false, { r: 152, tx: 1.1, tz: 0.5, spd: 1.3, span: 2.2, a: 0.36, head: 0.9, mix: 1 })
    ctx.arc(2, true, { r: 168, spd: -0.1, a: 0.24, dash: 1 })
    for (var j = 0; j < 24; j += 2)
        ctx.ray(j, 8 + 56 * q, 8 + 56 * q + 50 * (1 - q), 0.9 * (1 - q) * (1 - q))
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var cq = i < 60 ? 0 : 1
    var e = Math.floor((i % 60) / 5)
    var j = i % 5
    var ph = (st.base + cq * 0.5) % 1
    var half = 6 + 68 * Math.pow(ph, 0.85)
    var vis = h.sstep(0, 0.08, ph) * (1 - h.sstep(0.84, 0.99, ph))
    var va = VERT[EDGE[e][0]], vb = VERT[EDGE[e][1]]
    var tt = j / 4
    out.x = (va[0] + (vb[0] - va[0]) * tt) * half
    out.y = (va[1] + (vb[1] - va[1]) * tt) * half
    out.z = (va[2] + (vb[2] - va[2]) * tt) * half
    // spins fast right after birth and slows as it grows
    ctx.rY(out, S.t * 0.42 + (1 - ph) * (1 - ph) * 5 + cq * 0.8)
    ctx.rX(out, 0.58 + 0.18 * Math.sin(S.t * 0.4))
    ctx.rZ(out, 0.22)
    var corner = (j === 0 || j === 4)
    out.b = vis * (corner ? 1.2 : 0.8)
    out.heat = Math.pow(1 - ph, 3) * 0.9
    out.mix = h.sstep(0.1, 0.7, ph)
    out.s = corner ? 1.25 : 0.7
    out.seg = (j < 4 || e < 8) ? vis : 0
    out.spoke = (j === 0 && e !== 4 && e < 9) ? 0.55 * vis * Math.pow(1 - ph, 1.5) : 0
}
