.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preIgnition / nodeIgnition). A 3.35-turn spiral funnel with two travelling pulses.
// Nimbus use: loading the speech model / starting the daemon. Amber is reserved for Drive/consent (design language 1.5),
// so this scene runs cyan to violet.

var id = "ignition"
var title = "LOADING"
var subtitle = "Loading the speech model"
var mark = null

var params = {
    spin: 0.58, curve: 1, brightnessRate: 17, spring: 1.35, width: 2.04, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t
    st.p = (0.58 * t) % 1
    st.wave = 0.5 + 0.5 * Math.sin(t * 3.1)
    var w = st.wave
    ctx.core({ r: 40 + 6 * w, i: 0.96 + 0.5 * w, streak: 0.48 + 0.31 * w })
    ctx.arc(0, false, { r: 132, tx: 0.81, tz: 0.7, spd: 1.45, span: 3.4, a: 0.65, head: 1.14, mix: 0.2, w: 1.8 })
    ctx.arc(1, true,  { r: 109, spd: -1.15, span: 1.02, a: 0.58, head: 1.03, mix: 0.68, w: 1.45 })
    ctx.arc(2, false, { r: 113 + 20 * w, a: 0.15 + 0.25 * w, tx: 0.64, tz: -0.48, spd: 0.76, span: 3.8, head: 0.6 })
    var tick = Math.floor(t * 5)
    for (var j = 0; j < h.N && j < 24; j++)
        ctx.ray(j, 98, 105 + 20 * h.h2(j, tick), 0.13 + 0.44 * w * h.h2(j, 3))
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var u = i / (h.N - 1)
    var a = h.TAU * (u * 3.35) + S.yaw + S.t * 0.31
    var r = 8 + Math.pow(u, 0.76) * 102
    var g = h.pulse(u, st.p, 0.0022) + 0.55 * h.pulse(u, (st.p + 0.45) % 1, 0.004)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = (-74 + (55 + 74) * (1 - u)) + 12 * Math.sin(a * 1.3)
    ctx.rX(out, 0.75); ctx.rY(out, -0.54); ctx.rZ(out, -0.39)
    out.b = 0.73 + 1.32 * g
    out.s = 0.75 + 0.48 * g
    out.heat = 0.78 * g
    out.mix = u * 0.8
    out.seg = i < h.N - 1 ? 0.92 : 0
    out.xl = i + 35 < h.N ? i + 35 : -1
    out.xa = 0.12
    out.spoke = i % 14 === 0 ? 0.28 * g : 0
}
