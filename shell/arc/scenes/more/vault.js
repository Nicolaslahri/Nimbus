.pragma library
// New Nimbus scene (not from jarvis-arc). Trigger: Wallet secure input active (card / PIN entry).
//
// A tight violet ring with an ink keyhole at its centre, breathing slowly. Nothing else.
// PRIVACY: this scene deliberately reads NO input. It never looks at keystrokes, digits, focus,
// field length, mic or audio, so the picture cannot leak anything about what is being typed.
// The only event it reacts to is the consent grant, signalled through ArcView.signalAck()
// (inp.ackAt): one amber arc over the ring for 600 ms, then calm again.
//
// Layout (120 beads): 0..13 keyhole outline (circle over trapezoid), 14..119 the ring (106 beads).
// Orb preset draws every 5th bead and no segments: ring dots + keyhole dots (bead 0, 5, 10) + core dot.

var id = "vault"
var title = "SECURE INPUT"
var subtitle = "Private, nothing is read"
var mark = null

var params = {
    spin: 0, curve: 0, brightnessRate: 9, spring: 1.1, width: 1.7, stretch: 64,
    palette: { a: "violet", b: "amber", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

// geometry, in 360-space units (0.6 of the 162 safe radius, see ArcEngine RSAFE)
var BASE = 162
var Z = 80                          // lifts the plane toward the camera: brighter, no tilt
var CAM = 560
var KEY_N = 14
var RING_N = 106
var BREATHE_PERIOD = 4
var GRANT_LEN = 0.6                 // seconds, consent arc
var GRANT_SPAN = 0.08               // fraction of TAU

// keyhole outline: circle r 0.09, trapezoid h 0.16 below it
var KR = 0.09 * BASE
var KH = 0.16 * BASE
var KCY = -0.075 * BASE             // circle centre y, so the whole keyhole is centred vertically
var JUNC = 38 * Math.PI / 180       // angle from straight down where the trapezoid meets the circle
var KEYHOLE = (function () {
    var pts = [], k
    var jx = KR * Math.sin(JUNC), jy = KCY + KR * Math.cos(JUNC)
    var bx = jx * 1.55, by = jy + KH
    // 9 nodes around the circle, over the top, from the right junction to the left junction
    var a0 = Math.PI / 2 - JUNC, a1 = a0 - (2 * Math.PI - 2 * JUNC)
    for (k = 0; k < 9; k++) {
        var a = a0 + (a1 - a0) * k / 8
        pts.push([KR * Math.cos(a), KCY + KR * Math.sin(a)])
    }
    // left side mid, bottom left, bottom mid, bottom right, right side mid
    pts.push([-(jx + (bx - jx) * 0.5), jy + KH * 0.5])
    pts.push([-bx, by])
    pts.push([0, by])
    pts.push([bx, by])
    pts.push([jx + (bx - jx) * 0.5, jy + KH * 0.5])
    return pts
})()

function enter(S, ctx) {}

function ease3(x) { var q = 1 - Math.min(1, Math.max(0, x)); return 1 - q * q * q }

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    // slow breathe, -1..1. Reduced motion: no breathing at all (static ring and keyhole).
    var br = S.reduced ? 0 : Math.sin(h.TAU * S.t / BREATHE_PERIOD)
    st.br = br
    // ring tightens 0.8 -> 0.6 in 420 ms, OutCubic, then breathes +/- 0.015
    var rn = 0.8 + (0.6 - 0.8) * ease3(S.tl / 0.42)
    var ringR = (rn + 0.015 * br) * BASE
    st.rw = ringR * (CAM - Z) / CAM                   // world radius that projects to ringR
    st.kb = 0.8 + 0.1 * br                            // keyhole brightness 0.7..0.9
    st.kw = (CAM - Z) / CAM
    // while the consent arc shows, the ring under it steps back so the amber reads as amber
    var gAge = S.t - ctx.inp.ackAt
    st.gAge = (!S.reduced && gAge >= 0 && gAge < GRANT_LEN) ? gAge : -1
    st.gEnv = st.gAge >= 0 ? Math.sin(Math.PI * st.gAge / GRANT_LEN) : 0

    // soft ink glow behind the keyhole, the "dot" at 44 px; no streak, no flash
    ctx.core({ r: 13, i: 0.42 + 0.1 * br, z: Z })

    // consent grant (only event): one amber arc, 29 degrees, 600 ms, fades in and out
    if (st.gAge >= 0) {
        var env = st.gEnv
        ctx.arc(0, false, {
            r: st.rw, tx: 0, tz: 0, cz: Z, span: GRANT_SPAN * h.TAU,
            pha: -Math.PI / 2 - GRANT_SPAN * h.TAU / 2,
            a: 1.0 * env, head: 0.25, mix: 1, w: 3.2, rate: 30
        })
    }
}

function node(i, S, ctx, out) {
    var st = ctx.st, h = ctx.h
    out.z = Z
    out.tp = false
    if (i < KEY_N) {
        var p = KEYHOLE[i]
        out.x = p[0] * st.kw
        out.y = p[1] * st.kw
        out.b = st.kb
        out.s = 0.62
        out.heat = 1
        out.mix = 0
        out.seg = i === KEY_N - 1 ? 0 : 0.85
        if (i === KEY_N - 1) { out.xl = 0; out.xa = 0.85 }   // close the outline
        return
    }
    var j = i - KEY_N
    var ang = h.TAU * j / RING_N - Math.PI / 2
    out.x = st.rw * Math.cos(ang)
    out.y = st.rw * Math.sin(ang)
    var dim = 0
    if (st.gEnv > 0) {
        var d = Math.abs(h.wrapd(j / RING_N, 0))          // distance from the top, in turns
        dim = st.gEnv * Math.max(0, 1 - Math.max(0, d - GRANT_SPAN * 0.5) / 0.03)
    }
    out.b = 0.7 * (1 - 0.85 * dim)
    out.s = 0.55
    out.heat = 0
    out.mix = 0
    out.seg = j === RING_N - 1 ? 0 : 0.85
    if (j === RING_N - 1) { out.xl = KEY_N; out.xa = 0.85 }   // close the ring
}
