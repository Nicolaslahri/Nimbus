.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// arc_filament.cpp: preReady/nodeReady. 72-bead fluted sphere (6-fold) around a 48-bead counter-rotating
// three-ring turbine, two arcs and 24 short rays. Default idle look.

var id = "ready"
var title = "READY"
var subtitle = "Ready"
var mark = null

var params = {
    spin: 0.23, curve: 0.95, brightnessRate: 11, spring: 1.04, width: 1.86, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var t = S.t, st = ctx.st
    st.breath = 0.5 + 0.5 * Math.sin(t * 1.56)
    st.p = (t * 0.2) % 1
    ctx.core({ r: 45, i: 1.15 + 0.25 * st.breath, streak: 0.39 })
    ctx.arc(0, false, { r: 108, tx: 0.76, tz: 0.28, spd: 0.4, span: 5.64, a: 0.46, head: 0.74, mix: 0.62, w: 1.35 })
    ctx.arc(1, false, { r: 68, tx: 0.43, tz: -0.18, spd: -0.49, span: 4.7, a: 0.42, head: 0.72, mix: 0.1, w: 1.3 })
    for (var j = 0; j < 24; j++) ctx.ray(j, 99, j % 4 ? 103 : 111, j % 4 ? 0.1 : 0.31)
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N, u = i / N
    var g = h.pulse(u, st.p, 0.0042)
    if (i < 72) {
        var lat = -1.38 + 2.76 * (i + 0.5) / 72
        var a = h.TAU * i / 12 + S.yaw
        ctx.sph(out, (97 + 3 * st.breath) * (1 + 0.036 * Math.cos(a * 6)), a, lat)
        ctx.rX(out, 0.46)
        ctx.rZ(out, -0.19)
        out.b = 0.77 + 0.88 * g
        out.heat = 0.48 * g
        out.mix = 0.66 + 0.24 * Math.sin(2 * lat)
        out.xl = i + 12 < 72 ? i + 12 : -1
        out.xa = 0.22
        out.seg = i === 71 ? 0.15 : 0.77
    } else {
        var layer = Math.floor((i - 72) / 16)           // integer division, as in the C++
        var v = ((i - 72) % 16) / 15
        var a2 = h.TAU * v - S.yaw * 1.35 + layer * 0.24
        var r = 20 + 17 * layer + 2.6 * Math.cos(a2 * 6)
        out.x = r * Math.cos(a2)
        out.y = r * Math.sin(a2)
        out.z = (layer - 1) * 11 + 3 * Math.sin(a2 * 6)
        ctx.rX(out, 0.38 + 0.07 * layer)
        ctx.rZ(out, 0.16)
        var hh = h.pulse(v, st.p * 1.58 + layer * 0.2, 0.015)
        out.b = 1.19 + 0.65 * hh
        out.heat = 0.4 + 0.53 * hh
        out.mix = 0.06 + 0.18 * layer
        out.seg = i % 16 === 7 ? 0.24 : 0.91
        out.xl = (i + 16 < N && i % 4 === 0) ? i + 16 : -1
        out.xa = 0.34
        out.spoke = i % 8 === 0 ? 0.34 : 0
    }
}
