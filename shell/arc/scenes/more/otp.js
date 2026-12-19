.pragma library
// New Nimbus scene (not from the firmware): OTP, "the user must enter a code".
//
// Six pips (a centre bead and a ring of 8 each) on a ring at 0.58 of the safe radius, 60 degrees apart, joined by a dim
// connector ring. The next empty pip pulses (b 0.5..1.0, 900 ms up, 900 ms down) and every 2000 ms a
// ping ring runs from the pip's ring out to the rim (alpha 0.5 -> 0, 900 ms OutCubic), strongest on
// the active pip's side. Empty pips and the ping are amber (waiting on the user), filled pips are ink.
//
// Input: ctx.inp.filled (integer 0..6) is the only source for the filled count. The scene never sees
// digits or key events. Success is the Complete scene, cancel is idle; both are the controller's job.
// 44 px: bead stride 2 leaves a ring with the pulsing pip and the ping. Reduced: static, no ping.
//
// Beads: 10k = pip k centre, 10k+1..10k+4 and 10k+6..10k+9 = pip k ring, 10k+5 parked (k = 0..5), 60..119 connector ring. The ping is arc 0.

var id = "otp"
var title = "CODE"
var subtitle = "Enter the code"
var mark = null

var params = {
    spin: 0, curve: 1, brightnessRate: 14, spring: 1.15, width: 1.7, stretch: 64,
    palette: { a: "amber", b: "ink", hot: "ink", deep: "amber", accent: "amber" },
    hold: 0
}

var RING = 94            // 0.58 * 162
var RIM = 160
var PINGMS = 0.9, PERIOD = 2.0, PULSE = 1.8

function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function outCubic(x) { var q = 1 - x; return 1 - q * q * q }

function enter(S, ctx) {
    var st = ctx.st
    st.last = -1
    st.t0 = 0
    st.cycle = 0
}

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, h = ctx.h
    var f = Math.round(ctx.inp.filled || 0)
    st.filled = f < 0 ? 0 : (f > 6 ? 6 : f)
    if (st.filled !== st.last) {
        if (st.last >= 0 && st.filled > st.last) ctx.flash(0.28, 0)
        st.last = st.filled
        st.t0 = S.tl                 // ping and pulse restart on the new active pip
    }
    var el = Math.max(0, S.tl - st.t0)
    st.active = st.filled < 6 ? st.filled : -1
    st.pulse = S.reduced ? 1 : 0.75 - 0.25 * Math.cos(h.TAU * el / PULSE)
    var cyc = Math.floor(el / PERIOD), p = el - cyc * PERIOD
    st.pf = (S.reduced || st.active < 0 || p > PINGMS) ? -1 : p / PINGMS
    st.cycle = cyc
    if (st.pf >= 0) {
        // ping: a circle whose centre travels from the active pip to the origin while it grows to the rim
        var e = outCubic(st.pf), pa = -Math.PI / 2 + st.active * Math.PI / 3, k = 1 - e
        ctx.arc(0, false, { r: 13 + (RIM - 13) * e, span: h.TAU, head: 0, a: 0.8 * (1 - st.pf), w: 2.2,
                            cx: RING * Math.cos(pa) * k, cy: RING * Math.sin(pa) * k, rate: 60 })
    }
    ctx.core({ r: 5 + st.pulse, i: st.active < 0 ? 0.55 : 0.2 + 0.1 * st.pulse })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, T = h.TAU
    if (i < 60) {
        // pip k = beads 10k..10k+9: bead 10k is the pip centre (a multiple of 5, so the 44 px orb, which draws
        // every 5th bead, shows exactly six pips), 10k+1..10k+4 and 10k+6..10k+9 are the pip's little ring of 8,
        // 10k+5 is parked (it would otherwise be the one stray tick the orb draws beside each pip).
        var k = (i / 10) | 0, m = i % 10
        var ang = -Math.PI / 2 + k * Math.PI / 3
        var isAct = k === st.active, filled = k < st.filled
        var pu = (st.pulse - 0.5) / 0.5            // -1..1 around the resting pulse (0 in reduced motion)
        if (m === 0) {
            out.x = RING * Math.cos(ang); out.y = RING * Math.sin(ang); out.z = 0
            out.b = filled ? 1.5 : (isAct ? 1.1 + 1.0 * pu : 1.0)
            out.s = filled ? 1.9 : (isAct ? 1.8 + 0.8 * pu : 1.7)
            out.mix = filled ? 1 : 0; out.heat = filled ? 0.6 : (isAct ? 0.8 * pu : 0)
            out.seg = 0
            return
        }
        if (m === 5) { out.x = RING * Math.cos(ang); out.y = RING * Math.sin(ang); out.z = 0; out.b = 0; out.s = 0.5; out.seg = 0; return }
        var pr = (isAct && !S.reduced) ? 13 + 3.2 * pu : 13
        var a2 = T * (m < 5 ? m - 1 : m - 2) / 8 + ang
        out.x = RING * Math.cos(ang) + pr * Math.cos(a2)
        out.y = RING * Math.sin(ang) + pr * Math.sin(a2)
        out.z = 0
        out.b = filled ? 1.25 : (isAct ? 0.75 + 0.85 * pu : 0.75)
        out.s = filled ? 1.5 : (isAct ? 1.4 + 0.7 * pu : 1.2)
        out.mix = filled ? 1 : 0
        out.heat = filled ? 0.5 : (isAct ? 0.75 * pu : 0)
        out.seg = (m < 4 || (m > 5 && m < 9)) ? 0.75 : 0
        if (m === 4) { out.xl = i + 2; out.xa = 0.75 }          // gap in the index order, not in the ring
        if (m === 9) { out.xl = i - 8; out.xa = 0.75 }
    } else {
        // connector ring: 60 dim beads (every 5th is a faint dot at 44 px)
        var j = i - 60, an = -Math.PI / 2 + T * j / 60
        out.x = RING * Math.cos(an); out.y = RING * Math.sin(an); out.z = 0
        out.b = 0.3; out.s = 0.8; out.mix = 0; out.heat = 0
        out.seg = j < 59 ? 0.2 : 0
        if (j === 59) { out.xl = 60; out.xa = 0.2 }
    }
}
