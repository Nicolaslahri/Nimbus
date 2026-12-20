.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preDesktop / nodeDesktop (and the error burst in arc_gfx.cpp, drawn by the engine)). Hardware parameters kept; colours come from the Nimbus palette slots.

// Voice-to-desktop direct mode. inp.ackAt / inp.errorAt carry the result of the last direct action:
// ack pulses a ripple ring, error scatters the shards and tints the palette danger (done in the engine).

var id = "desktop"
var title = "DIRECT"
var subtitle = "Voice to your computer"
var mark = null

var params = {
    spin: 0.39, curve: 1, brightnessRate: 16, spring: 1.22, width: 1.8, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, inp = S.inp
    st.err = 1 - ctx.phaseAt(inp.errorAt, 0.88)
    st.ack = 1 - ctx.phaseAt(inp.ackAt, 0.92)
    st.p = (S.t * 0.41) % 1
    var e = st.err, g = st.ack
    ctx.core({ r: 39 + 10 * g, i: 0.79 + 0.65 * g + 0.38 * e, streak: 0.24 + 0.34 * g + 0.32 * e })
    ctx.arc(0, false, { r: 119, tx: 0.79, tz: 0.58, spd: 0.78, span: 5.14, a: 0.49, head: 0.91, mix: 0.65, w: 1.4 })
    ctx.arc(1, false, { r: 129, tx: -0.98, tz: -0.55, spd: -0.65, span: 4.5, a: 0.42, head: 0.8, mix: 0.1, w: 1.4 })
    ctx.arc(2, true, { r: 150, spd: 0.12, a: 0.36, dash: 0.95, mix: 0.35, w: 1.25 })
    ctx.arc(3, true, { r: 102 + 64 * (1 - g), a: g * 0.81, span: h.TAU, head: 0, w: 1.8, mix: 0, rate: 22 })
    for (var j = 0; j < 24; j++) {
        var long_ = j % 6 === 0
        ctx.ray(j, long_ ? 122 : 128, long_ ? 146 : 128 + 6, (long_ ? 0.63 : 0.26) + 0.23 * g)
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N
    var u = i / N
    var g = h.pulse(u, st.p || 0, 0.006)
    var e = st.err || 0, ack = st.ack || 0
    var v = i < 48 ? i / 47 : ((i - 48) % 36) / 35
    var shard = Math.floor(v * 4)
    var gap = e * (20 + 9 * h.h2(shard, 1))
    if (i < 48) {
        ctx.sph(out, 60 + gap, h.TAU * i / 12 + S.yaw, -1.29 + 2.58 * v)
        ctx.rX(out, 0.48); ctx.rZ(out, -0.3)
        out.seg = i === 47 ? 0.16 : 0.71
        out.xl = i + 12 < 48 ? i + 12 : -1
        out.xa = 0.29
        out.mix = 0.63
    } else {
        var band = i < 84 ? -1 : 1
        var a = h.TAU * v + band * S.yaw
        var r = (band > 0 ? 99 : 87) + gap + 4 * Math.cos(a * 4)
        out.x = r * Math.cos(a)
        out.y = r * Math.sin(a)
        out.z = 9 * Math.sin(a * 2) + gap * 0.5
        ctx.rX(out, 1.03 + band * 0.18); ctx.rZ(out, band * 0.57)
        out.seg = (i - 48) % 36 === 35 ? 0.18 : 0.9
        out.xl = (i < 84 && i % 6 === 0) ? i + 36 : -1
        out.xa = 0.28
        out.mix = band > 0 ? 0.07 : 0.31
    }
    out.seg *= 1 - e * 0.78
    out.b = 0.84 + 0.94 * g + 0.65 * ack + 0.55 * e
    out.heat = 0.47 * g + 0.48 * ack
    out.s = 0.81 + 0.37 * g
    out.spoke = i % 12 === 0 ? 0.21 : 0
}
