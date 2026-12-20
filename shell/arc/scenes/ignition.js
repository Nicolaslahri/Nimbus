.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// PLACEHOLDER formation for the "ignition" scene: params and palette are final, the node formula
// below is a generic bead sphere until the scene group replaces it with the firmware formation
// (arc-scenes-spec.md / arc-renderer-spec.md section 6).

var id = "ignition"
var title = "LOADING"
var subtitle = "Loading the speech model"
var mark = null

var params = {
    spin: 0.58, curve: 1, brightnessRate: 17, spring: 1.35, width: 2.04, stretch: 64,
    palette: { a: "amber", b: "violet", hot: "ink", deep: "amber", accent: "amber" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    ctx.core({ r: 30, i: 0.5 })
    ctx.arc(0, false, { r: 140, tx: 1.1, tz: 0.4, spd: 0.6, span: 4, a: 0.45, head: 0.8, mix: 0.5, w: 1.6 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, u = i / h.N
    ctx.sph(out, 88, h.TAU * i / 12 + S.yaw, -1.36 + 2.72 * (i + 0.5) / h.N)
    ctx.rX(out, 0.4)
    out.b = 0.8; out.mix = u * 0.7; out.seg = 0.6
    out.xl = i + 12 < h.N ? i + 12 : -1; out.xa = 0.22
}
