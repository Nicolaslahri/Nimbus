.pragma library
.import "../../ArcPalette.js" as P
// New Nimbus scene (MIT, Nimbus), written in the visual language of the jarvis-arc scenes
// (Tomasz Kasperczyk, MIT, see LICENSE-jarvis-arc.md). Not in the firmware.
//
// PAY: checkout / payment processing. A rounded card (40 beads + a 3 bead chip) floats inside a
// dim outer ring (77 beads, 120 in total). Two short arcs, cyan clockwise and violet counter
// clockwise, orbit the card on one ellipse: 0.4 + 0.25 * stage laps per second.
//
// Inputs (all optional, read from ctx.inp):
//   inp.stage     0..3   processing stage            (absent: self running demo cycle)
//   inp.fraction  0..1   progress inside the stage
//   inp.ackAt            S.t timestamp of success    (arcs close, lock, flash, rays)
//   inp.errorAt          S.t timestamp of failure    (arcs split, jitter, danger ring)
// The scene never reads keys, mic, card numbers, amounts or any typed text.
//
// Danger colour: the engine only blends toward danger for "desktop", so on failure this scene
// moves its own palette slot b (violet) toward danger through the entry's paletteRGB, captured
// from `this` in enter() (the engine calls sc.enter(...) as a method of the registry entry).

var id = "pay"
var title = "PAYING"
var subtitle = "Processing payment"
var mark = null

var params = {
    spin: 0, curve: 0.7, brightnessRate: 12, spring: 1.08, width: 1.7, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

var TAU = Math.PI * 2
var CARD_N = 40, CHIP0 = 40, RING0 = 43, RING_N = 77
var CARD_W = 200, CARD_H = CARD_W / 1.58, CARD_R = 0.12 * CARD_W
var RING_R = 0.74 * 162                       // dim outer ring (spec 0.82; the 44 px orb magnifies by 1.3 and clips at 162, so 0.82 sat on the edge)
var ORBIT_R = 128, ORBIT_TX = 0.927, ORBIT_TZ = -0.2   // ellipse 128 x 77, tilted a little
var ARC_SPAN = 0.1 * TAU
var DEMO_CYCLE = 10.8, DEMO_PROC = 5.6        // demo: 4 stages of 1.4 s, then outcome (ok, fail, ok...)
var LOCK_AT = 0.42                            // arcs closed, lock, flash

var VIOLET = P.NAMED.violet, DANGER = P.NAMED.danger
var PAL = null

// ---------------------------------------------------------------- tables (built once)
var cardX = [], cardY = [], ringC = [], ringS = []
var CHIP = [[-66, -14], [-50, -14], [-34, -14]]

;(function build() {
    var hw = CARD_W / 2, hh = CARD_H / 2, r = CARD_R, hp = Math.PI / 2
    var pc = [
        { len: hw - r, f: function (t) { return [t * (hw - r), -hh] } },
        { len: r * hp, f: function (t) { var a = -hp + t * hp; return [hw - r + r * Math.cos(a), -hh + r + r * Math.sin(a)] } },
        { len: 2 * hh - 2 * r, f: function (t) { return [hw, -hh + r + t * (2 * hh - 2 * r)] } },
        { len: r * hp, f: function (t) { var a = t * hp; return [hw - r + r * Math.cos(a), hh - r + r * Math.sin(a)] } },
        { len: 2 * hw - 2 * r, f: function (t) { return [hw - r - t * (2 * hw - 2 * r), hh] } },
        { len: r * hp, f: function (t) { var a = hp + t * hp; return [-hw + r + r * Math.cos(a), hh - r + r * Math.sin(a)] } },
        { len: 2 * hh - 2 * r, f: function (t) { return [-hw, hh - r - t * (2 * hh - 2 * r)] } },
        { len: r * hp, f: function (t) { var a = Math.PI + t * hp; return [-hw + r + r * Math.cos(a), -hh + r + r * Math.sin(a)] } },
        { len: hw - r, f: function (t) { return [-hw + r + t * (hw - r), -hh] } }
    ]
    var cum = [0], k
    for (k = 0; k < pc.length; k++) cum.push(cum[k] + pc[k].len)
    var L = cum[pc.length]
    function at(s) {
        s = ((s % L) + L) % L
        for (var q = 0; q < pc.length; q++)
            if (s <= cum[q + 1] || q === pc.length - 1) return pc[q].f(Math.min(1, (s - cum[q]) / pc[q].len))
        return [0, -hh]
    }
    // 8 anchors (top centre, TR corner, right mid, BR corner, bottom mid, BL corner, left mid, TL corner)
    // sit on every 5th bead so the 44 px orb (which draws every 5th) still shows a symmetric card.
    var anc = [0, cum[1] + pc[1].len / 2, cum[2] + pc[2].len / 2, cum[3] + pc[3].len / 2,
               cum[4] + pc[4].len / 2, cum[5] + pc[5].len / 2, cum[6] + pc[6].len / 2, cum[7] + pc[7].len / 2, L]
    for (k = 0; k < CARD_N; k++) {
        var m = Math.floor(k / 5), q2 = (k % 5) / 5
        var p = at(anc[m] + (anc[m + 1] - anc[m]) * q2)
        cardX.push(p[0]); cardY.push(p[1])
    }
    for (k = 0; k < RING_N; k++) {
        var a = -Math.PI / 2 + TAU * k / (RING_N - 1)
        ringC.push(Math.cos(a)); ringS.push(Math.sin(a))
    }
})()

// ---------------------------------------------------------------- helpers
function cl(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function ss(a, b, x) { var t = cl((x - a) / (b - a)); return t * t * (3 - 2 * t) }
function eo(x) { var q = 1 - cl(x); return 1 - q * q * q }
function eio(x) { x = cl(x); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
// ellipse parameter whose on-screen direction (after the tz tilt) is `theta` (0 = 3 o'clock, clockwise)
function paramAt(theta) {
    var phi = theta - ORBIT_TZ, ry = ORBIT_R * Math.cos(ORBIT_TX)
    return Math.atan2(ORBIT_R * Math.sin(phi), ry * Math.cos(phi))
}
function setB(d) {
    if (!PAL) return
    PAL.b[0] = VIOLET[0] + (DANGER[0] - VIOLET[0]) * d
    PAL.b[1] = VIOLET[1] + (DANGER[1] - VIOLET[1]) * d
    PAL.b[2] = VIOLET[2] + (DANGER[2] - VIOLET[2]) * d
}

function enter(S, ctx) {
    PAL = (typeof this === "object" && this && this.paletteRGB) ? this.paletteRGB : null
    var st = ctx.st
    st.t0 = S.t
    st.stageS = 0; st.Ps = 0; st.lastStage = 0; st.stageAt = -99
    st.okDone = false; st.failInit = false; st.ph0 = 0; st.ph1 = 0
    setB(0)
}

// stage, fraction, seconds since success (te) / failure (tf), -1 when not happened
var TM = { stage: 0, frac: 0, te: -1, tf: -1 }      // reused every frame
function timeline(S, ctx, st) {
    var inp = ctx.inp, r = TM
    r.stage = 0; r.frac = 0; r.te = -1; r.tf = -1
    if (S.reduced) { r.stage = 1; r.frac = 0.5; return r }
    var hasAck = inp.ackAt >= st.t0, hasErr = inp.errorAt >= st.t0
    if (typeof inp.stage === "number" || hasAck || hasErr) {
        r.stage = typeof inp.stage === "number" ? Math.max(0, Math.min(3, Math.round(inp.stage))) : 3
        r.frac = typeof inp.fraction === "number" ? cl(inp.fraction) : 0
        if (hasAck && (!hasErr || inp.ackAt >= inp.errorAt)) r.te = S.t - inp.ackAt
        else if (hasErr) r.tf = S.t - inp.errorAt
        if (r.te >= 0 || r.tf >= 0) { r.stage = 3; r.frac = 1 }
        return r
    }
    var n = Math.floor(S.tl / DEMO_CYCLE), c = S.tl - n * DEMO_CYCLE
    st.cyc = n
    if (c < DEMO_PROC) {
        var sp = DEMO_PROC / 4
        r.stage = Math.min(3, Math.floor(c / sp)); r.frac = (c - r.stage * sp) / sp
    } else {
        r.stage = 3; r.frac = 1
        if (n % 2 === 0) r.te = c - DEMO_PROC; else r.tf = c - DEMO_PROC
    }
    return r
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t, red = S.reduced
    var tm = timeline(S, ctx, st)
    var te = tm.te, tf = tm.tf
    if (te < 0 && tf < 0) { st.okDone = false; st.failInit = false }

    // smooth stage and progress
    st.stageS += (tm.stage - st.stageS) * h.follow(dt, red ? 60 : 3)
    var Pt = (tm.stage + tm.frac) / 4
    if (te >= 0) Pt = 1
    var rate = (te >= 0 ? 7 : 9)
    st.Ps += (Pt - st.Ps) * h.follow(dt, red ? 60 : rate)
    if (te >= 0 && te > 0.5) st.Ps = 1
    if (tf >= 0) st.Ps = Math.min(st.Ps, 0.999)

    // stage change: ring ripple + a short spark from the frontier to the card
    if (!red && tm.stage > st.lastStage && te < 0 && tf < 0) {
        st.stageAt = t
        ctx.flash(0.16, 0)
        var fj = Math.min(RING_N - 8, Math.floor(st.Ps * RING_N)); ctx.spark(RING0 + fj, RING0 + fj + 7, 0.2)
    }
    st.lastStage = tm.stage
    st.rip = (t - st.stageAt) * 0.9
    st.ripA = red ? 0 : (1 - cl((t - st.stageAt) / 1.1))

    // camera-ish drift of the whole formation (tiny: the card must stay readable at 44 px)
    st.yaw = red ? 0 : 0.10 * Math.sin(0.7 * t)
    st.pit = red ? 0 : 0.06 * Math.sin(0.53 * t + 1)
    st.scan = (t * (0.18 + 0.07 * st.stageS)) % 1

    // outcome envelopes
    var q = te >= 0 ? cl((te - LOCK_AT) / 0.26) : 0                 // lock phase 0..1
    st.lockPulse = te >= LOCK_AT ? Math.exp(-(te - LOCK_AT) / 0.38) : 0
    st.lockGleam = te >= LOCK_AT ? (te - LOCK_AT) * 1.5 : -9
    st.lockOn = te >= LOCK_AT ? 1 : 0
    st.cardScale = 1 - 0.05 * (te >= 0 ? Math.sin(Math.PI * cl(te / (LOCK_AT + 0.3))) : 0)
    st.ringShrink = te >= LOCK_AT ? 6 * Math.exp(-(te - LOCK_AT) / 0.3) * Math.cos((te - LOCK_AT) * 14) : 0
    var dang = 0
    if (tf >= 0) dang = tf < 0.8 ? ss(0, 0.08, tf) : 1 - ss(0.8, 1.5, tf)
    st.dang = dang
    st.rest = tf >= 0 ? ss(0.8, 1.4, tf) : 0                        // declined: dim afterwards
    st.jit = (tf >= 0 && tf < 0.16 && !red) ? 0.02 * 162 * 1.5 : 0
    setB(dang)

    // arcs: cyan clockwise, violet counter clockwise, one ellipse
    var w = TAU * (0.4 + 0.25 * st.stageS)
    var base = { r: ORBIT_R, tx: ORBIT_TX, tz: ORBIT_TZ, rate: 40, w: 3 }
    var a0 = { r: base.r, tx: base.tx, tz: base.tz, rate: 40, w: 3, spd: w, span: ARC_SPAN, a: 0.95, head: 1, mix: 0 }
    var a1 = { r: base.r, tx: base.tx, tz: base.tz, rate: 40, w: 3, spd: -w, span: -ARC_SPAN, a: 0.85, head: 1, mix: 1 }
    if (red) {
        a0.pha = paramAt(-150 * Math.PI / 180) - ARC_SPAN / 2
        a1.pha = paramAt(30 * Math.PI / 180) + ARC_SPAN / 2
        ctx.arc(0, true, a0); ctx.arc(1, true, a1)
    } else if (te >= 0) {
        var ce = eio(te / LOCK_AT), fade = 1 - 0.45 * ss(0.6, 1.8, te)
        a0.span = ARC_SPAN + (TAU - ARC_SPAN) * ce; a1.span = -a0.span
        a0.head = a1.head = 1 - 0.8 * ce
        a0.spd = w * (1 - 0.7 * ce); a1.spd = -a0.spd
        a0.a = 0.95 * fade; a1.a = 0.85 * fade
        a1.mix = 1 - 0.5 * ce
        ctx.arc(0, true, a0); ctx.arc(1, true, a1)
    } else if (tf >= 0) {
        if (!st.failInit) {
            st.failInit = true
            st.ph0 = ctx.A.arc[0].ph; st.ph1 = ctx.A.arc[1].ph
            if (st.jit > 0) ctx.shake(0.25)
        }
        var sp = 2.0 * eo(tf / 0.6), af = 1 - ss(0.2, 0.75, tf), spn = ARC_SPAN * (1 - 0.5 * ss(0, 0.4, tf))
        a0.pha = st.ph0 + sp; a0.span = spn; a0.a = 0.95 * af
        a1.pha = st.ph1 - sp; a1.span = -spn; a1.a = 0.85 * af
        var a2 = { r: base.r, tx: base.tx, tz: base.tz, rate: 40, w: 3, pha: st.ph0 - sp, span: spn, a: 0.7 * af, head: 1, mix: 0 }
        var a3 = { r: base.r, tx: base.tx, tz: base.tz, rate: 40, w: 3, pha: st.ph1 + sp, span: -spn, a: 0.6 * af, head: 1, mix: 1 }
        ctx.arc(0, true, a0); ctx.arc(1, true, a1); ctx.arc(2, true, a2); ctx.arc(3, true, a3)
    } else {
        ctx.arc(0, true, a0); ctx.arc(1, true, a1)
    }

    // heart at the card centre
    var ci = 0.16 + 0.12 * h.vnoise(5 * t) + 0.3 * st.Ps
    if (red) ci = 0.4
    if (tf >= 0) ci *= 1 - 0.6 * st.rest
    ctx.core({ r: 11 + 4 * st.Ps, i: ci })

    if (te >= 0) {
        // success: lock reticle and 24 rays, 260 ms flash
        if (te >= LOCK_AT && !st.okDone) {
            st.okDone = true
            ctx.flash(1.05, 0.7)
            ctx.kick(0, 0, 55)
        }
        if (te >= LOCK_AT) {
            var lo = eo(q), fa = (0.9 - 0.45 * ss(0.5, 1.8, te - LOCK_AT)) * cl((te - LOCK_AT) / 0.08)
            ctx.frame({ hw: 104 + 30 * (1 - lo), hh: 67 + 20 * (1 - lo), a: fa, rx: 0, ry: 0 })
            if (q < 1) {
                var ra = 0.85 * (1 - q)
                for (var j = 0; j < 24; j++) ctx.ray(j, 20 + 22 * lo, (j % 2 ? 62 : 92) + 62 * lo, ra)
            }
        }
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, red = S.reduced
    if (i < CARD_N) {
        var u = i / CARD_N
        out.x = cardX[i] * st.cardScale; out.y = cardY[i] * st.cardScale; out.z = 0
        var pu = red ? 0.25 * (u < 0.1 ? 1 : 0) : h.pulse(u, st.scan, 0.0045)
        var gl = st.lockOn ? h.pulse(u, st.lockGleam, 0.004) : 0
        var an = (i % 5 === 0) ? 1 : 0           // anchors: the only beads the 44 px orb draws
        out.b = 0.92 + 0.3 * an + 0.5 * pu + 0.35 * st.lockPulse + 0.5 * gl - 0.4 * st.rest
        out.s = 1.0 + 0.45 * an + 0.3 * pu + 0.2 * gl
        out.heat = Math.min(1, 0.85 * pu + 0.9 * gl + 0.4 * st.lockPulse)
        out.mix = 0.2 + 0.4 * pu
        out.seg = 0.95
        if (i === CARD_N - 1) { out.seg = 0; out.xl = 0; out.xa = 0.95 }
    } else if (i < RING0) {
        var c = i - CHIP0
        out.x = CHIP[c][0] * st.cardScale; out.y = CHIP[c][1] * st.cardScale; out.z = 0
        out.b = 1.15 + 0.4 * st.lockPulse - 0.35 * st.rest
        out.s = 1.35
        out.heat = 0.45 + 0.5 * st.lockPulse
        out.mix = 0.1
        out.seg = c < 2 ? 0.95 : 0
    } else {
        var j = i - RING0, ju = j / (RING_N - 1)
        var r = RING_R - st.ringShrink
        out.x = r * ringC[j]; out.y = r * ringS[j]; out.z = 0
        var lit = 1 - ss(0, 0.04, ju - st.Ps)
        var fr = (st.Ps < 0.985 && !red) ? h.pulse(ju, st.Ps, 0.0007) : 0
        var rp = h.pulse(ju, st.rip, 0.004) * st.ripA
        var d = st.dang
        out.b = 0.4 + 0.5 * lit + 0.8 * fr + 0.55 * rp + 0.5 * st.lockPulse + 1.4 * d - 0.15 * st.rest * (1 - d)
        out.s = 0.7 + 0.32 * lit + 0.45 * fr + 0.6 * d
        out.heat = Math.min(1, 0.75 * fr + 0.5 * rp + 0.4 * st.lockPulse + 0.15 * lit)
        var mx = (1 - lit) * 0.55
        out.mix = mx + (1 - mx) * d
        out.seg = j < RING_N - 1 ? 0.85 : 0
        if (j === RING_N - 1) { out.xl = RING0; out.xa = 0.85 }
    }
    ctx.rY(out, st.yaw); ctx.rX(out, st.pit)
    if (st.jit > 0) {
        out.x += (ctx.rand() - 0.5) * 2 * st.jit
        out.y += (ctx.rand() - 0.5) * 2 * st.jit
    }
}
