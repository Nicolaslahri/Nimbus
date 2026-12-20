.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// arc_filament.cpp: prePaired/nodePaired. A 12-meridian bead globe with a heartbeat highlight
// travelling along the bead chain (4.5 s cycle) and one tilted 3D arc. Bridge connected, idle.

var id = "paired"
var title = "PAIRED"
var subtitle = "Connected"
var mark = null

var params = {
    spin: 0.24, curve: 1, brightnessRate: 9, spring: 1, width: 1.9, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var t = S.t, st = ctx.st
    st.radius = 98 + 3 * Math.sin(t * 1.4)
    st.beat = (t * 0.3) % 1.35
    ctx.core({ r: 48, i: 0.44 + 0.1 * Math.sin(t * 1.4) })
    ctx.arc(0, false, { r: 142, tx: 1.16, tz: -0.38 + 0.12 * Math.sin(t * 0.21), spd: 0.62,
                        span: ctx.h.TAU * 0.82, a: 0.66, head: 1.4, mix: 0.6, w: 2 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N, u = i / N
    ctx.sph(out, st.radius, h.TAU * i / 12 + S.yaw, -1.36 + 2.72 * (i + 0.5) / N)
    ctx.rX(out, 0.4)
    ctx.rZ(out, 0.18)
    var d = u - st.beat + 0.17, g = Math.exp(-d * d / 0.0034)
    out.b = 0.82 + 1.1 * g
    out.heat = 0.7 * g
    out.s = 1 + 0.35 * g
    out.seg = 0.62
    out.xl = i + 12 < N ? i + 12 : -1
    out.xa = 0.3
    out.mix = u * 0.7
}
