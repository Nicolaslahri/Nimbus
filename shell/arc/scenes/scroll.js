.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: enterScroll / preScroll / nodeScroll). Hardware parameters kept; colours come from the Nimbus palette slots.

var id = "scroll"
var title = "SCROLL"
var subtitle = "Scrolling"
var mark = "ScrollMark.qml"

var params = {
    spin: 0, curve: 0.5, brightnessRate: 14, spring: 1.5, width: 2.4, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 850
}

// Title shown by the full view: SCROLL UP / SCROLL DOWN / SCROLL (arc_ui.cpp, ArcScene::Scroll).
function titleFor(dir) { return dir < 0 ? "SCROLL UP" : (dir > 0 ? "SCROLL DOWN" : "SCROLL") }

function enter(S, ctx) {
    ctx.st.angle = 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, PI = h.PI
    var dir = S.inp.dir < 0 ? -1 : (S.inp.dir > 0 ? 1 : 0)
    var Tf = 0.5
    var f = (S.tl % Tf) / Tf
    st.dir = dir
    // ratchet: fast then settle each 0.5 s => one 60 degree notch per step
    st.angle = (st.angle || 0) + dir * (h.TAU / 6) / Tf * 4.26 * Math.exp(-4.2 * f) * dt
    st.ry = 0.25 * Math.sin(S.t * 0.5)

    // page edges
    ctx.beam(0, { x0: -106, y0: -90, z0: 0, x1: -106, y1: 90, z1: 0, a: 0.26 })
    ctx.beam(1, { x0: 106, y0: -90, z0: 0, x1: 106, y1: 90, z1: 0, a: 0.26 })
    if (!dir) return

    // scroll bar thumb on the right rail
    var th = (((S.tl * 0.12 * dir) % 1) + 1) % 1
    ctx.core({ x: 106, y: -74 + 148 * th, r: 10, i: 0.85 })

    var fp = (S.tl * 0.85) % 1, al = 0.75 * Math.sin(PI * fp), sp = 0.55
    var p0, p1, s0, s1
    if (dir > 0) {
        p0 = -PI / 2 + fp * PI - sp; s0 = sp
        p1 = -PI / 2 - fp * PI + sp; s1 = -sp
    } else {
        p0 = PI / 2 - fp * PI + sp; s0 = -sp
        p1 = PI / 2 + fp * PI - sp; s1 = sp
    }
    ctx.arc(0, true, { r: 164, pha: p0, span: s0, a: al, head: 1, rate: 20, w: 2 })
    ctx.arc(1, true, { r: 164, pha: p1, span: s1, a: al, head: 1, rate: 20, w: 2 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var k = Math.floor(i / 20), j = i % 20
    var jj = (k & 1) ? 19 - j : j
    var xw = jj / 19 * 2 - 1, ax = Math.abs(xw)
    var ang = k * h.TAU / 6 + (st.angle || 0) - (st.dir || 0) * ax * 0.4
    out.x = xw * 80
    out.y = 96 * Math.sin(ang)
    out.z = 96 * Math.cos(ang)
    var fr = Math.max(0, Math.min(1, out.z / 96 * 1.4 + 0.25))
    var ap = 1 - ax
    out.b = 0.08 + 1.05 * fr + 0.5 * ap * ap * fr
    out.heat = ap * ap * ap * fr * 0.85
    out.mix = ax
    out.seg = j < 19 ? 0.95 : 0
    out.s = 0.85 + 0.45 * ap * fr
    ctx.rY(out, st.ry || 0)
    ctx.rX(out, -0.08)
}
