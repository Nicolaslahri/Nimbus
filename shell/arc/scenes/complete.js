.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: Complete formation). Ten petals light up one after another clockwise from the top while a
// progress ring closes (1.05 s), then the seal locks: flash, kick, shake, an expanding ring and 24 rays.
// Visible for 5 s (params.hold); the controller retriggers it with a new completion seq (select(scene, true)).
// Overlay: CompleteMark.qml (check ring drawn in at the lock).

var id = "complete"
var title = "COMPLETE"
var subtitle = "Done"
var mark = "CompleteMark.qml"

var params = {
    spin: 0, curve: 0.3, brightnessRate: 12, spring: 1.1, width: 2.2, stretch: 64,
    palette: { a: "cyan", b: "ink", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 5000
}

var LOCK_T = 1.05
var BURST = 0.9

function enter(S, ctx) {
    ctx.st.lock = false
    ctx.st.lockTime = 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t, tl = S.tl
    st.rot = 0.14 * t
    if (!st.lock && tl >= LOCK_T) {
        st.lock = true
        // reduced motion starts in the settled state (no burst)
        st.lockTime = S.reduced ? tl - 5 : tl
        ctx.flash(2.4, 1.2)
        ctx.kick(0, 0, 150)
        ctx.shake(2.5)
    }
    var lock = st.lock
    var since = lock ? tl - st.lockTime : -1
    var gain = 1 - h.sstep(0.9, 1.14, since)
    st.gl = (0.9 * t) % h.TAU
    st.wx = 0.15 * Math.sin(0.6 * t)
    st.wy = 0.15 * Math.cos(0.5 * t)

    var prog = Math.max(0.02, Math.min(1, tl / LOCK_T))
    ctx.core({ r: 34 + 4 * Math.sin(1.6 * t),
               i: lock ? 1 + 0.12 * Math.sin(1.6 * t) : 0.25 + 0.5 * Math.min(1, tl / LOCK_T),
               streak: lock ? 0.45 : 0 })
    ctx.arc(0, true, { r: 142, spd: 0.05, span: h.TAU, a: (lock ? 0.4 : 0.12) * gain, mix: 0.3, w: 1.4,
                       rate: since >= BURST ? 16 : 7 })
    ctx.arc(1, true, { r: 164, pha: -Math.PI / 2, span: h.TAU * prog, a: 0.7 * gain, head: lock ? 0 : 1, w: 2.4,
                       rate: since >= BURST ? 16 : 7 })
    if (since >= 0 && since < BURST) {
        var q = since / BURST
        ctx.arc(2, true, { r: 110 + 52 * h.easeOut(q), spd: 0, span: h.TAU, a: 0.85 * Math.pow(1 - q, 1.5), rate: 40, mix: 1, w: 2 })
        var r0 = 34 + 74 * q, len = 46 * (1 - q)
        for (var j = 0; j < 24; j++) ctx.ray(j, r0, r0 + len, (1 - q) * (1 - q) * ((j & 1) ? 0.5 : 0.9))
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N, tl = S.tl, rot = st.rot
    var ang, r, z, w, li
    out.s = 1
    if (i < 80) {
        // ring A: 10 petals x 8 beads, outer (r108) then inner (r88) arcs forming a closed chevron loop
        var c = (i / 8) | 0, j = i % 8, outer = j < 4, q = outer ? j : 7 - j
        var lit = Math.max(0, Math.min(1, (tl - 0.25 - 0.07 * c) / 0.12))
        ang = (c + (q - 1.5) * 0.2) * h.TAU / 10 + rot - Math.PI / 2
        r = outer ? 108 : 88; z = 0; w = 1
        out.b = 0.2 + 0.9 * lit
        out.heat = (lit > 0 && lit < 1) ? 1 : 0
        out.seg = j < 7 ? 0.9 : 0
        if (j === 7) { out.xl = c * 8; out.xa = 0.9 }
        out.mix = outer ? 0 : 0.5
    } else if (i < 110) {
        // ring B: 30 beads, counter-rotating
        li = i - 80
        ang = h.TAU * li / 30 - 1.6 * rot
        r = 57; z = 26; w = 0.5
        out.b = 0.85; out.s = 0.8; out.mix = 0.8
        out.seg = li < 29 ? 0.75 : 0
        if (li === 29) { out.xl = 80; out.xa = 0.75 }
        out.spoke = li % 3 === 0 ? 0.26 : 0
    } else {
        // ring C: 10 beads, fast spin, nearest the viewer
        li = i - 110
        ang = h.TAU * li / 10 + 3 * rot
        r = 19; z = 48; w = 0.3
        out.b = 1.1; out.s = 0.8; out.heat = 0.6; out.mix = 1
        out.seg = li < 9 ? 0.9 : 0
        if (li === 9) { out.xl = 110; out.xa = 0.9 }
    }
    out.x = r * Math.cos(ang); out.y = r * Math.sin(ang); out.z = z
    ctx.rX(out, st.wx); ctx.rY(out, st.wy)
    // highlight chasing around all rings
    var d = ang - st.gl
    d = d - h.TAU * Math.floor((d + Math.PI) / h.TAU)
    var g = Math.exp(-d * d / 0.06)
    out.b += 0.9 * g * w
    out.heat += 0.6 * g * w
}
