.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: preWifi / nodeWifi). Adapted: the Wi-Fi radar becomes "linking the browser extension"; the hotspot/BLE satellite fades in after 2.4 s (extension found, pairing).

var id = "wifi"
var title = "EXTENSION"
var subtitle = "Linking the browser extension"
var mark = null

var params = {
    spin: 0.35, curve: 1, brightnessRate: 15, spring: 1, width: 1.75, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t
    st.scan = (t * 0.38) % 1
    st.bearing = t * 1.35
    ctx.core({ r: 38, i: 0.62, streak: 0.23 })
    ctx.arc(0, false, { r: 101, tx: 0.96, tz: -0.32, pha: st.bearing - 1.54, span: 1.54, a: 0.86, head: 1.16, mix: 0.76, w: 1.6 })
    ctx.arc(1, false, { r: 118, tx: 0.96, tz: -0.32, spd: -0.21, span: 5.7, a: 0.29, dash: 0.88, mix: 0.34, w: 1.2 })
    // radar needle: (105cos b, 105 sin b, 0) through rX(.96) then rZ(-.32), written out
    var x = 105 * Math.cos(st.bearing), y = 105 * Math.sin(st.bearing)
    var c32 = Math.cos(0.32), s32 = Math.sin(0.32), c96 = Math.cos(0.96), s96 = Math.sin(0.96)
    ctx.beam(0, { x0: 0, y0: 0, z0: 0, x1: x * c32 + y * c96 * s32, y1: -x * s32 + y * c96 * c32, z1: y * s96, a: 0.31 })
    // the satellite (hotspot/BLE in the firmware): extension answered, pairing in progress
    var sat = h.sstep(2.4, 3.2, S.tl)
    if (sat > 0.001) {
        var ang = -t * 1.62, R = 120, tilt = 0.68, rot = 0.72
        ctx.arc(2, false, { r: R, tx: tilt, tz: rot, pha: ang - 1.7, span: 1.7, a: 0.84 * sat, head: 1.26, mix: 1, w: 1.36 })
        var bx = R * Math.cos(ang), by = R * Math.sin(ang) * Math.cos(tilt)
        ctx.glint(0, { x: bx * Math.cos(rot) - by * Math.sin(rot), y: bx * Math.sin(rot) + by * Math.cos(rot),
                       z: R * Math.sin(ang) * Math.sin(tilt), r: 14, i: 1.08 * sat })
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var layer = Math.floor(i / 30), u = (i % 30) / 29
    var a = h.TAU * u + layer * 0.26 + S.yaw * 0.4
    var sweep = h.pulse(u, (((st.bearing / h.TAU) % 1) + 1) % 1, 0.007)
    var wave = h.pulse(layer / 4, st.scan, 0.024)
    var r = 31 + layer * 25 + 2.5 * Math.sin(S.t * 2 - layer)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = (layer - 1.5) * 15 + 5 * Math.sin(a * 4)
    ctx.rX(out, 0.96); ctx.rZ(out, -0.32)
    out.b = 0.55 + 0.47 * wave + sweep
    out.s = 0.76 + 0.29 * wave + 0.19 * sweep
    out.heat = 0.36 * wave + 0.68 * sweep
    out.mix = 0.26 + 0.5 * wave
    out.seg = i % 30 === 29 ? 0.16 : 0.86
    out.xl = (i % 6 === 0 && i + 30 < h.N) ? i + 30 : -1
    out.xa = 0.2 + 0.21 * sweep
}
