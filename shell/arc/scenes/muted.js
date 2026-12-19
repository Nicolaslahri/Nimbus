.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preMuted / nodeMuted, the "MUTED" formation).
//
// Nimbus mapping: shown while Nimbus is quiet (do not disturb / voice muted). Two counter-rotating
// 6-lobed wavy bands (r 86 and 101), one slow pulse, two slow tilted arcs and a dashed rim.
// Quietest scene: dim ink, slowest spin. Nimbus addition: a single diagonal "mute" slash (a beam
// through the core) tinted violet via the palette hot slot. Not danger: muted is a calm state, and a
// pink core at orb size read as an error next to fault.

var id = "muted"
var title = "MUTED"
var subtitle = "Quiet mode"
var mark = null

var params = {
    spin: 0.18, curve: 1, brightnessRate: 11, spring: 1, width: 1.83, stretch: 64,
    palette: { a: "dim", b: "ink", hot: "violet", deep: "dim", accent: "dim" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    st.p = (S.t * 0.13) % 1
    ctx.core({ r: 34, i: 0.51, streak: 0.26 })
    ctx.arc(0, false, { r: 122, tx: 1.2, tz: 0.27, spd: 0.41, span: 5.35, a: 0.39, head: 0.52, mix: 0.8, w: 1.36 })
    ctx.arc(1, false, { r: 130, tx: 1.22, tz: -0.29, spd: -0.27, span: 5, a: 0.33, head: 0.42, mix: 0.25, w: 1.25 })
    ctx.arc(2, true,  { r: 158, spd: 0.12, a: 0.17, dash: 1, mix: 0.6, w: 1.1 })
    // the slash: fades in after the re-fold, breathes very slowly
    var on = h.sstep(0.25, 0.9, S.tl)
    ctx.beam(0, { x0: -86, y0: 86, z0: 0, x1: 86, y1: -86, z1: 0, a: on * (0.48 + 0.08 * Math.sin(S.t * 0.9)) })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var band = i < 60 ? -1 : 1
    var v = (i % 60) / 59
    var a = h.TAU * v + band * S.yaw
    var g = h.pulse(v, (st.p + (band > 0 ? 0.48 : 0)) % 1, 0.009)
    var r = (band > 0 ? 101 : 86) + 5 * Math.cos(6 * a)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = band * 9 + 5 * Math.sin(3 * a)
    ctx.rX(out, 1.13 + band * 0.12)
    ctx.rZ(out, 0.31 * band)
    out.b = 0.8 + 0.79 * g
    out.heat = 0.37 * g
    out.mix = band > 0 ? 0.12 : 0.71
    out.s = 0.86 + 0.32 * g
    out.seg = i % 60 === 59 ? 0.25 : 0.92
    out.xl = i < 60 && i % 7 === 0 ? i + 60 : -1
    out.xa = 0.22 + 0.23 * g
}
