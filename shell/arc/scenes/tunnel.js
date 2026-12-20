.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preTunnel / nodeTunnel). Adapted: the WireGuard handshake becomes the bridge/extension handshake.

var id = "tunnel"
var title = "BRIDGE"
var subtitle = "Opening the bridge"
var mark = null

var params = {
    spin: 0.24, curve: 1, brightnessRate: 14, spring: 1.24, width: 1.85, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t
    var q = h.sstep(0.1, 2.1, S.tl)
    var cycle = 0.5 + 0.5 * Math.cos(t * 1.24)
    st.lock = q
    st.spread = 1 + (0.34 + 0.47 * cycle - 1) * q
    st.p = (t * 0.45) % 1
    ctx.core({ r: 29 + 7 * q, i: 0.43 + 0.42 * q, streak: 0.3 + 0.24 * q })
    ctx.arc(0, false, { r: 124, tx: 0.95, tz: 0.54, spd: 1.12, span: 2.1, head: 1.12, a: 0.62, mix: 0 })
    ctx.arc(1, false, { r: 132, tx: -0.82, tz: -0.58, spd: -1.12, span: 2.1, head: 1.12, a: 0.65, mix: 1 })
    ctx.arc(2, true, { r: 113, pha: -h.PI / 2, span: h.TAU * q, head: 0.8, a: 0.28 + 0.25 * q, w: 1.3 })
    for (var j = 0; j < 24; j++) {
        var hit = j % 4 === 0
        ctx.ray(j, 104, hit ? 118 : 107, hit ? 0.28 * q : 0.11)
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var half = i >= 60 ? 1 : 0, d = half ? -1 : 1
    var u = (i % 60) / 59
    var a = d * (u * h.TAU + S.t * 0.72)
    var blend = h.sstep(0, 0.085, u) * (1 - h.sstep(0.915, 1, u))
    var r = 59 + ((half ? 95 : 87) - 59) * blend
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = 14 * Math.sin(a * 2)
    ctx.rX(out, 0.84 * d * st.spread); ctx.rZ(out, 0.51 * d * st.spread)
    var g = h.pulse(u, st.p, 0.003)
    out.b = 0.75 + 1.2 * g
    out.heat = 0.73 * g
    out.mix = half ? 0.91 : 0.12
    out.s = 0.8 + 0.36 * g
    out.seg = 0.86
    out.spoke = i % 15 === 0 ? 0.16 + 0.18 * st.lock : 0
}
