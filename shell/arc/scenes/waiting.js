.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preWaiting / nodeWaiting). Two open C-shaped bands, a pair of jaws that wait.
// Nimbus use: waiting for the user's confirmation (consent card, power countdown). Amber = consent tint.

var id = "waiting"
var title = "WAITING"
var subtitle = "Waiting for you"
var mark = "WaitingMark.qml"

var params = {
    spin: 0.22, curve: 0.85, brightnessRate: 12, spring: 1, width: 1.94, stretch: 64,
    palette: { a: "amber", b: "cyan", hot: "ink", deep: "amber", accent: "amber" },
    hold: 0
}

var DEG = Math.PI / 180

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, t = S.t
    st.p = (0.28 * t) % 1
    st.gap = 23 + 4 * Math.sin(1.46 * t)
    ctx.core({ r: 34, i: 0.75, streak: 0.26 })
    ctx.arc(0, false, { r: 110, tx: 1.04, tz: -0.26, spd: 0.56, span: 2.6, a: 0.49, head: 0.88, mix: 0.2, w: 1.37 })
    ctx.arc(1, false, { r: 119, tx: 1.04, tz: -0.26, spd: -0.43, span: 2.2, a: 0.36, head: 0.71, mix: 0.91, w: 1.37 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var side = i < 60 ? -1 : 1
    var v = (i % 60) / 59
    var g = h.pulse(v, (st.p + (side === 1 ? 0.44 : 0)) % 1, 0.007)
    var a = 32 * DEG + v * 296 * DEG + S.yaw + 0.14 * side
    var r = 86 + 5 * Math.cos(a * 6) + (side === 1 ? 7 : 0)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = 6 * Math.sin(a * 3)
    ctx.rX(out, 1.04)
    out.y += side * st.gap
    out.z += side * 15
    ctx.rZ(out, -0.27)
    var tip = Math.max(0, 1 - Math.min(v, 1 - v) * 10)
    out.b = 0.92 + 1.06 * g + 0.55 * tip
    out.heat = 0.71 * g + 0.32 * tip
    out.s = 0.92 + 0.37 * g + 0.18 * tip
    out.mix = side === 1 ? 0.87 : 0.1
    out.seg = i % 60 === 59 ? 0.1 : 0.91
    out.xl = (i < 60 && (i % 7 === 0 || i === 59)) ? i + 60 : -1
    out.xa = 0.37 + 0.3 * tip
    out.spoke = i % 14 === 0 ? 0.15 : 0
}
