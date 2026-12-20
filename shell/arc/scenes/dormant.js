.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// arc_filament.cpp: preDormant/nodeDormant. Small slow breathing sphere, two faint arcs, no rays.
// The slowest, dimmest idle: the engine runs it at 15 fps and the host fades the orb back to the disc.

var id = "dormant"
var title = "DORMANT"
var subtitle = "Asleep"
var mark = null

var params = {
    spin: 0.11, curve: 1, brightnessRate: 9, spring: 1, width: 1.75, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "dim", deep: "violet", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var b = 0.5 + 0.5 * Math.sin(S.t * 1.36)
    ctx.st.b = b
    ctx.core({ r: 30 + 9 * b, i: 0.71 + 0.47 * b, streak: 0.14 + 0.17 * b })
    ctx.arc(0, false, { r: 63 + 4 * b, tx: 0.84, tz: 0.21, spd: 0.22, span: 4.65, a: 0.36 + 0.12 * b, head: 0.64, mix: 0.45, w: 1.28 })
    ctx.arc(1, false, { r: 74 + 5 * b, tx: 1.07, tz: -0.6, spd: -0.19, span: 3.4, a: 0.28 + 0.09 * b, head: 0.55, mix: 0.25, w: 1.13 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N, u = i / N, b = st.b
    var a = h.TAU * i / 12 + S.yaw
    var p = -1.38 + 2.76 * u
    var g = h.pulse(u, (S.t * 0.12) % 1, 0.007)
    ctx.sph(out, (42 + 8 * b) * (1 + 0.065 * Math.cos(5 * a)), a, p)
    ctx.rX(out, 0.37)
    ctx.rZ(out, -0.23)
    out.b = 0.52 + 0.27 * b + 0.44 * g
    out.heat = 0.19 + 0.18 * b + 0.19 * g
    out.s = 0.72 + 0.21 * b
    out.mix = 0.19 + 0.58 * u
    out.seg = i < N - 1 ? 0.69 : 0
    out.xl = i + 12 < N ? i + 12 : -1
    out.xa = 0.16 + 0.09 * b
}
