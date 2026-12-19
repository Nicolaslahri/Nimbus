.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preListening / nodeListening). 84-bead fluted sphere + 36 inner beads in 3 rings,
// breathing, one travelling pulse. Shared with waking.js through the exported enter/prepare/node.

var id = "listening"
var title = "LISTENING"
var subtitle = "Listening"
var mark = null

var params = {
    spin: 0.25, curve: 1, brightnessRate: 11, spring: 1, width: 1.88, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t
    st.open = 1 + 0.073 * Math.sin(t * 1.63)
    st.p = (t * 0.23) % 1
    st.sy = 0.2 * Math.sin(t * 0.35)
    ctx.core({ r: 47, i: 0.94 + 0.2 * Math.sin(t * 1.66), streak: 0.23 })
    ctx.arc(0, false, { r: 125, tx: 0.99, tz: 0.26, spd: 0.46, span: 4, a: 0.35, head: 0.72, mix: 0.82, w: 1.35 })
    ctx.arc(1, false, { r: 134, tx: 1.04, tz: -0.43, spd: -0.25, span: 2.7, a: 0.39, head: 0.76, mix: 0.2, w: 1.35 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, u = i / h.N
    var g = h.pulse(u, st.p, 0.005)
    if (i < 84) {
        var lat = -1.4 + 2.8 * (i + 0.5) / 84
        var az = h.TAU * i / 12 + S.yaw
        var flutes = 1 + 0.13 * Math.cos(az * 5 - lat * 2) * Math.cos(lat)
        ctx.sph(out, 97 * st.open * flutes, az, lat)
        ctx.rX(out, 0.62); ctx.rY(out, st.sy); ctx.rZ(out, -0.26)
        out.b = 0.74 + 0.91 * g
        out.heat = 0.52 * g
        out.mix = 0.52 + 0.28 * Math.sin(lat * 3)
        out.s = 0.83 + 0.36 * g
        out.seg = i === 83 ? 0.17 : 0.75
        out.xl = i + 12 < 84 ? i + 12 : -1
        out.xa = 0.24
    } else {
        var layer = Math.floor((i - 84) / 12)
        var v = ((i - 84) % 12) / 11
        var a = h.TAU * v - S.yaw * 0.88 + layer * 0.28
        var r = (28 + layer * 14) * st.open * (1 + 0.13 * Math.cos(a * 6))
        out.x = r * Math.cos(a)
        out.y = r * Math.sin(a)
        out.z = (layer - 1) * 17 + 8 * Math.sin(a * 3)
        ctx.rX(out, 0.63); ctx.rZ(out, 0.2)
        var hh = h.pulse(v, st.p + 0.21 * layer, 0.012)
        out.b = 1.05 + 0.71 * hh
        out.heat = 0.44 + 0.48 * hh
        out.mix = 0.14 + 0.16 * layer
        out.s = 0.94 + 0.24 * hh
        out.seg = i % 12 === 11 ? 0.4 : 0.9
        out.spoke = i % 6 === 0 ? 0.27 : 0
    }
}
