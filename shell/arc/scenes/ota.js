.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: enterOta / preOta / nodeOta, the OTA "UPDATING" formation).
//
// Nimbus mapping: the firmware shows over-the-air update progress; here it shows Nimbus updating
// itself (the "Update downloaded" card). A vertical helix (4.55 turns) fills from the bottom up as
// S.inp.ota (0..1) grows: beads above the progress front brighten and the helix swells (radius x
// .87..1.09), two stacked dashed rings and a rim arc grow with it. OtaMark.qml draws the progress
// ring and the percent text from ArcView.progress.

var id = "ota"
var title = "UPDATING"
var subtitle = "Updating Nimbus"
var mark = "OtaMark.qml"

var params = {
    spin: 0.32, curve: 1, brightnessRate: 15, spring: 1.28, width: 2, stretch: 64,
    palette: { a: "cyan", b: "ink", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {
    ctx.st.p = 0
}

function prepare(S, ctx, dt, audio) {
    var st = ctx.st
    // p chases inp.ota at rate 6.5 (firmware: p += (ota - p) * (1 - exp(-dt*6.5)))
    st.p += (S.inp.ota - st.p) * (1 - Math.exp(-dt * 6.5))
    var q = st.p
    ctx.core({ r: 25 + 19 * q, i: 0.38 + q, streak: 0.14 + 0.5 * q })
    ctx.arc(0, false, { r: 80 + 15 * q, cy: -40, cz: -12, tx: 1.22, tz: -0.34, spd: 0.63,
                        a: 0.24 + 0.42 * q, dash: 0.53, w: 1.28 })
    ctx.arc(1, false, { r: 80 + 15 * q, cy: 40, cz: 12, tx: 1.22, tz: -0.34, spd: 0.63,
                        a: 0.28 + 0.48 * q, dash: 0.63, w: 1.28 })
    ctx.arc(2, true,  { r: 137, spd: 1.2, span: 0.55 + 2.25 * q, a: 0.34 + 0.35 * q, head: 0.8, w: 1.33 })
    ctx.beam(0, { x0: -29, y0: -76, z0: -8, x1: 29, y1: 76, z1: 8, a: 0.15 + 0.17 * q })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N
    var u = i / (N - 1)
    var a = h.TAU * u * 4.55 + S.yaw + S.t * 0.46
    var edge = h.sstep(u - 0.1, u + 0.08, st.p)
    var g = h.pulse(u, (S.t * 0.56) % 1, 0.0026)
    var r = (53 + 18 * Math.sin(h.PI * u)) * (0.87 + 0.22 * st.p)
    out.x = r * Math.cos(a)
    out.y = 71 + (-71 - 71) * u
    out.z = r * Math.sin(a)
    ctx.rX(out, 0.44)
    ctx.rZ(out, -0.36)
    out.b = 0.46 + 0.64 * edge + g * (0.28 + 1.06 * edge)
    out.heat = 0.22 * edge + 0.7 * g * edge
    out.mix = 0.22 + 0.65 * edge
    out.s = 0.76 + 0.33 * edge + 0.33 * g
    out.seg = i < N - 1 ? 0.84 : 0
    out.xl = i + 26 < N ? i + 26 : -1
    out.xa = 0.19 + 0.12 * edge
}
