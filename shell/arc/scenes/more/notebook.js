.pragma library
// New Nimbus scene, same visual language as the ported jarvis-arc scenes (MIT, see LICENSE-jarvis-arc.md).
//
// "notebook": a note was saved. One-shot, about 1.2 s plus a 0.26 s fade.
//   0 - 420 ms    a Lissajous scribble spirals inward, a pen-tip glow leads it
//   420 - 840 ms  the scribble unrolls into three stacked text lines (lengths 0.9 / 0.9 / 0.55, 40 / 40 / 22 nodes)
//   840 ms        OutBack pop (260 ms) with an ink flash (160 ms) and a quick write sweep along every line (no sparks: their jitter reads as stray lines)
//   to 1200 ms    dwell, then 260 ms fade (the controller returns to the prior scene at `hold`)
// Orb (44 px): no scribble, three solid dashes. Reduced motion: static three lines.
// Amber is the "notes" tone; the first line is a touch brighter and warmer-to-ink.

var id = "notebook"
var title = "NOTE SAVED"
var subtitle = "Added to your notes"
var mark = null

var params = {
    spin: 0, curve: 0.5, brightnessRate: 14, spring: 2.6, width: 3.0, stretch: 64,
    palette: { a: "amber", b: "ink", hot: "ink", deep: "amber", accent: "amber" },
    hold: 1460
}

var T_SCRIB = 0.42, T_MORPH = 0.84, T_POP = 0.26, T_FLASH = 0.16, T_DWELL = 1.2, T_FADE = 0.26

// bars: first bead, node count, y, length fraction, brightness
var BAR_X = 210          // width that "length 1.0" maps to (view units)
var BARS = [
    { i0: 0,  n: 40, y: -48, len: 0.9,  b: 1.3 },
    { i0: 40, n: 40, y: 0,   len: 0.9,  b: 1.0 },
    { i0: 80, n: 22, y: 48,  len: 0.55, b: 1.0 }
]
var N_BAR = 102          // beads 102..119 are not part of the lines, they fade out

function clamp(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function easeIO(x) { x = clamp(x); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
function easeOut(x) { var q = 1 - clamp(x); return 1 - q * q * q }
function outBack(x) { x = clamp(x); var c1 = 2.4, c3 = c1 + 1, q = x - 1; return 1 + c3 * q * q * q + c1 * q * q }

function scribTau(tl) { var x = clamp(tl / T_SCRIB); return 0.1 + 0.9 * x * x * (3 - 2 * x) }

function enter(S, ctx) {
    ctx.st.popped = false
    ctx.st.seen = false
}

// scribble point for bead i when the pen has drawn fraction tau of the path (writes into o, returns o)
function scrib(i, tau, tl, ctx, o) {
    var N = ctx.h.N
    var s = (i / (N - 1)) * tau
    var ph = 6.2832 * 1.12 * s
    var R = 118 - 84 * Math.pow(s, 0.85)
    var w = 1 + 0.06 * ctx.h.vnoise(7 * s + 2 * tl)
    o.x = R * w * Math.sin(2 * ph + 0.35)
    o.y = R * w * 0.9 * Math.sin(3 * ph + 0.9)
    o.z = 22 * Math.sin(3 * ph + 2.1)
    return o
}

function barPos(i, S, scale, orb, o) {
    var bar = i < 40 ? BARS[0] : (i < 80 ? BARS[1] : BARS[2])
    var j = i - bar.i0
    var u
    if (orb) {
        var span = Math.floor((bar.n - 1) / 5) * 5
        u = Math.min(1, j / span)
    } else {
        u = j / (bar.n - 1)
    }
    var len = bar.len * BAR_X
    o.x = (-BARS[0].len * BAR_X * 0.5 + 6 + len * u) * scale
    o.y = bar.y * scale
    o.z = 0
    return o
}

var _p = { x: 0, y: 0, z: 0 }, _q = { x: 0, y: 0, z: 0 }

function prepare(S, ctx, dt, audio) {
    var tl = S.reduced ? 3 : S.tl, st = ctx.st
    // first frame: the beads jump to the scribble start (the engine's slow spring ramp would otherwise
    // keep the scribble hidden for most of its 420 ms). Brightness restarts from 0, so it reads as a quick cut-in.
    st.tp = !st.seen; st.seen = true
    var orb = S.orb === true
    var tau = scribTau(tl)
    // pen tip glow while scribbling
    var pen = S.reduced || orb ? 0 : (1 - easeIO((tl - T_SCRIB) / 0.12)) * (tl < T_SCRIB + 0.14 ? 1 : 0)
    if (pen > 0.02) {
        var hn = ctx.h.N - 1
        ctx.core({ x: ctx.beadX(hn), y: ctx.beadY(hn), z: 0, r: 11, i: 0.75 * pen })
    } else {
        ctx.core({ x: 0, y: 0, z: 0, r: 22, i: 0 })
    }
    if (S.reduced) return
    if (!st.popped && tl >= T_MORPH) {
        st.popped = true
        ctx.flash(0.95, 0)
    }
}

function gauss(d) { return Math.exp(-d * d / 0.02) }

function node(i, S, ctx, out) {
    var h = ctx.h, tl = S.reduced ? 3 : S.tl, orb = S.orb === true
    var live = i < N_BAR
    var fade = S.reduced ? 0 : clamp((tl - T_DWELL) / T_FADE)
    var pop = clamp((tl - T_MORPH) / T_POP)
    var scale = S.reduced ? 1 : (tl < T_MORPH ? 0.8 : 0.8 + 0.2 * outBack(pop))
    scale *= 1 - 0.05 * easeIO(fade)
    var tau = scribTau(tl)
    var m = orb || S.reduced ? 1 : easeIO((tl - T_SCRIB) / (T_MORPH - T_SCRIB))
    var bp = barPos(live ? i : 0, S, scale, orb, _q)

    if (!live) {
        // spare beads ride the scribble, then slide into the left margin of the first line and vanish
        var sp = scrib(i, tau, tl, ctx, _p)
        out.x = sp.x + (bp.x - sp.x) * m; out.y = sp.y + (bp.y - sp.y) * m; out.z = sp.z * (1 - m)
        out.b = (m < 0.5 && !S.reduced && !orb) ? 0.7 * (1 - m * 2) : 0
        out.s = 0.8
        out.seg = (i < h.N - 1 && !orb && !S.reduced) ? 0.95 * (1 - m) : 0
        out.heat = 0.9 * (1 - m) * Math.exp(-((h.N - 1 - i) / 5) * ((h.N - 1 - i) / 5))
        out.mix = 0.18 * (i / (h.N - 1))
        out.tp = ctx.st.tp === true && !orb
        return
    }

    var bar = i < 40 ? BARS[0] : (i < 80 ? BARS[1] : BARS[2])
    var j = i - bar.i0
    var u = j / (bar.n - 1)
    var wr = 1 - m
    if (m < 1) {
        var sp2 = scrib(i, tau, tl, ctx, _p)
        out.x = sp2.x + (bp.x - sp2.x) * m
        out.y = sp2.y + (bp.y - sp2.y) * m
        out.z = sp2.z * (1 - m)
    } else {
        out.x = bp.x; out.y = bp.y; out.z = 0
    }

    // brightness: scribble ramps toward the pen, bars are steady with line 1 a little stronger
    var su = i / (h.N - 1)
    var scribB = 0.5 + 0.8 * su
    var barB = bar.b
    out.b = (scribB * wr + barB * (1 - wr)) * (1 - fade)
    out.s = 1.0 + 0.35 * (1 - wr) * (bar.b - 1) + 0.3 * wr * su
    if (orb) { out.b = barB * 1.5 * (1 - fade); out.s = 2.5 }

    // heat: pen tip, flash, write sweep
    var heat = 0.9 * wr * Math.exp(-((h.N - 1 - i) / 5) * ((h.N - 1 - i) / 5)) * (tl < T_MORPH ? 1 : 0)
    if (!S.reduced) {
        var fl = clamp(1 - (tl - T_MORPH) / T_FLASH)
        if (tl >= T_MORPH) heat += 0.9 * fl * fl
        var sw = (tl - T_MORPH - 0.02 - 0.05 * (i < 40 ? 0 : (i < 80 ? 1 : 2))) / 0.3
        if (sw > 0 && sw < 1.25) heat += 0.55 * gauss(u - sw * 1.1 + 0.05) * (1 - clamp(fade * 3))
    }
    out.heat = heat
    out.tp = ctx.st.tp === true && !orb
    out.mix = (bar === BARS[0] ? 0.16 : 0) * (1 - wr) + 0.18 * wr * su

    // links: continuous along each line, none between lines, no wrap
    var lastOfBar = (j === bar.n - 1)
    out.seg = (lastOfBar ? 0.95 * (1 - clamp(m * 4)) : 0.95) * (1 - fade)
    if (wr > 0.02 && i === h.N - 1) out.seg = 0
    if (orb) out.seg = 0
}
