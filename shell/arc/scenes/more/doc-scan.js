.pragma library
// New Nimbus arc scene (not in the firmware): "doc-scan", a document / page capture in progress.
// Built on the jarvis-arc engine (MIT, Tomasz Kasperczyk, see LICENSE-jarvis-arc.md).
//
// Formation: a page (aspect 0.78 : 1, corner radius 0.04 of its height) drawn by the 120 beads.
// Four bright corner brackets (12 beads each, ink hot) and 18 dim cyan beads on every edge. A flat scan
// line (arc 0, plus glints at its ends and middle) sweeps top to bottom while
// three violet arcs trail behind it.
//
// Timeline, looping while the scene is on (tau = time in scene after the 420 ms ring to page morph):
//   0.00 - 2.40  searching   two sweeps of 1200 ms, linear. The page box is loose (+4 percent) and its
//                            corners wander a few units, as if the edges were still being found.
//   2.40         edge lock   corners snap inward, 160 ms corner flash, two sparks along the edges.
//   2.40 - 3.80  two passes  of 700 ms. The last one stops on the bottom edge.
//   3.80 - 4.06  lock pop    flash on all corners, 260 ms scale pop, the trail drains.
//   4.06 - 6.20  finished    page dims and slides left 0.08 of its width, a check ring draws on to the
//                            right with a core flash and a ray burst (the Complete-style lock).
//   6.20 - 6.60  reset       page slides back, loosens, and the cycle restarts.
// A real capture pipeline can later drive the same stages by replacing `tau` with its own clock.
//
// Reduced motion: locked brackets, the scan line fixed mid page, nothing moves (settleStatic freezes S.tl).
// 44 px orb: the engine draws every 5th bead only. The index layout puts the apex and both arm tips of
// each bracket on indices that are multiples of 5, so the orb shows 4 brackets and one sweep line.

var id = "doc-scan"
var title = "DOCUMENT SCAN"
var subtitle = "Capturing the page"
var mark = null

var params = {
    spin: 0, curve: 0.25, brightnessRate: 16, spring: 1.35, width: 2.1, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

// ---------------------------------------------------------------- geometry (module level, constant)
var PI = Math.PI, TAU = Math.PI * 2
var N = 120
var HH = 94, HW = 0.78 * HH                // half height, half width (aspect 0.78 : 1)
var RC = 0.04 * 2 * HH                     // corner radius
var NZ = 40                                // the page plane depth
var RING = 104                             // idle ring radius the page morphs from
var STEP = 3.4                             // bead spacing inside a corner bracket
var MORPH = 0.42

var Q = PI * RC / 2, LH = 2 * HW - 2 * RC, LV = 2 * HH - 2 * RC
var SEGS = [
    { l: Q / 2, t: 1, cx: -HW + RC, cy: -HH + RC, a0: 225 * PI / 180, da: PI / 4 },
    { l: LH, t: 0, x0: -HW + RC, y0: -HH, x1: HW - RC, y1: -HH },
    { l: Q, t: 1, cx: HW - RC, cy: -HH + RC, a0: -PI / 2, da: PI / 2 },
    { l: LV, t: 0, x0: HW, y0: -HH + RC, x1: HW, y1: HH - RC },
    { l: Q, t: 1, cx: HW - RC, cy: HH - RC, a0: 0, da: PI / 2 },
    { l: LH, t: 0, x0: HW - RC, y0: HH, x1: -HW + RC, y1: HH },
    { l: Q, t: 1, cx: -HW + RC, cy: HH - RC, a0: PI / 2, da: PI / 2 },
    { l: LV, t: 0, x0: -HW, y0: HH - RC, x1: -HW, y1: -HH + RC },
    { l: Q / 2, t: 1, cx: -HW + RC, cy: -HH + RC, a0: PI, da: PI / 4 }
]
var PL = 0
for (var qi = 0; qi < SEGS.length; qi++) PL += SEGS[qi].l
var SC = [0, Q + LH, 2 * Q + LH + LV, 3 * Q + 2 * LH + LV]   // apex of corners TL, TR, BR, BL along the perimeter

var pt = { x: 0, y: 0 }
function at(s) {
    s = ((s % PL) + PL) % PL
    for (var k = 0; k < SEGS.length; k++) {
        var g = SEGS[k]
        if (s <= g.l || k === SEGS.length - 1) {
            var u = Math.min(1, s / g.l)
            if (g.t === 1) { var a = g.a0 + g.da * u; pt.x = g.cx + RC * Math.cos(a); pt.y = g.cy + RC * Math.sin(a) }
            else { pt.x = g.x0 + (g.x1 - g.x0) * u; pt.y = g.y0 + (g.y1 - g.y0) * u }
            return pt
        }
        s -= g.l
    }
    return pt
}

var PX = new Float64Array(N), PY = new Float64Array(N), RX = new Float64Array(N), RY = new Float64Array(N)
var ROLE = new Int8Array(N)                // 1 corner bead, 0 edge bead
var ARM = new Float64Array(N)              // 0 at the apex .. 1 at the tip of the bracket
var INF = [new Float64Array(N), new Float64Array(N), new Float64Array(N), new Float64Array(N)]
;(function () {
    var armEnd = 5.4 * STEP
    for (var i = 0; i < N; i++) {
        var c = Math.floor((i + 6) / 30), j, s
        if (c >= 4) c = 0
        j = i - 30 * c
        if (i >= 114) j = i - 120
        var corner = j >= -6 && j <= 5
        if (corner) {
            var d = (j + 0.4) * STEP
            s = SC[c] + d
            ROLE[i] = 1; ARM[i] = Math.min(1, Math.abs(d) / armEnd)
        } else {
            var m = i - (30 * c + 6)                       // 0..17 on the edge after corner c
            var c2 = (c + 1) % 4, sa = SC[c] + armEnd, sb = (c2 === 0 ? PL : SC[c2]) - armEnd
            s = sa + (sb - sa) * (m + 0.5) / 18
            ROLE[i] = 0; ARM[i] = 1
        }
        var p = at(s)
        PX[i] = p.x; PY[i] = p.y
        var ang = Math.atan2(p.y, p.x)
        RX[i] = RING * Math.cos(ang); RY[i] = RING * Math.sin(ang)
        for (var k = 0; k < 4; k++) {
            var dd = Math.abs(s - SC[k]); dd = Math.min(dd, PL - dd)
            var w = Math.max(0, 1 - dd / 110)
            INF[k][i] = w * w
        }
    }
})()

// ---------------------------------------------------------------- timeline constants
var SWEEP = 1.2, SEARCH = 2 * SWEEP, PASS = 0.7, PASSES_END = SEARCH + 2 * PASS
var POP_END = PASSES_END + 0.26, SLIDE = 0.35, FIN_END = 6.2, CYC = 6.6
var LOCK_FLASH = 0.16, SLIDE_X = -0.08 * 2 * HW   // 0.08 of the page width, to the left
var RING_CX = 96, RING_R = 20
var BIG = 6000                                      // radius of the near-flat scan arcs
var TRAIL_OFF = [6, 14, 25], TRAIL_A = [0.46, 0.27, 0.13], TRAIL_W = [8, 11, 15]

function ss(a, b, x) { var t = (x - a) / (b - a); t = t < 0 ? 0 : (t > 1 ? 1 : t); return t * t * (3 - 2 * t) }
function cl(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function eo(x) { var q = 1 - cl(x); return 1 - q * q * q }
function eio(x) { x = cl(x); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
// steady-state lag of an exponential follower (rate k) chasing a moving target at speed v
function lead(v, k, dt) { var e = Math.exp(-k * dt); return v * dt * e / (1 - e) }

function enter(S, ctx) {
    var st = ctx.st
    st.ox = [0, 0, 0, 0]; st.oy = [0, 0, 0, 0]
    st.sc = 1.04; st.lw = 1; st.slide = 0; st.dim = 0; st.m = 0
    st.headY = -HH; st.env = 0; st.cf = 0; st.trailVis = 0
    st.ev1 = false; st.ev2 = false; st.ev3 = false
}

// A flat horizontal-ish line of length len centred on (mx,my), laid on a huge circle so it stays straight.
function lineArc(ctx, k, mx, my, len, rot, a, w, mix, rate, fillFrac) {
    var span = len / BIG, f = fillFrac === undefined ? 1 : fillFrac
    // the circle top sits on the line; centre is BIG away along the normal
    ctx.arc(k, false, { r: BIG, tx: 0, tz: rot, cx: mx - BIG * Math.sin(rot), cy: my + BIG * Math.cos(rot), cz: NZ,
                        spd: 0, pha: -PI / 2 - span / 2, span: span * f, a: a, head: 0, mix: mix, w: w, rate: rate })
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t, red = S.reduced
    var raw = Math.max(0, S.tl - MORPH), cyc = Math.floor(raw / CYC)
    var tau = raw % CYC
    if (cyc !== st.cyc) { st.cyc = cyc; st.ev1 = st.ev2 = st.ev3 = false }
    if (red) tau = -1                                          // locked brackets, line fixed mid page

    // ---- page state
    var lw = tau < 0 ? 0 : (tau < SEARCH ? 1 : (tau >= FIN_END ? eio((tau - FIN_END) / (CYC - FIN_END)) : 0))
    var pop = (tau >= PASSES_END && tau < POP_END) ? 0.04 * Math.sin(PI * (tau - PASSES_END) / 0.26) : 0
    st.sc = 1 + 0.04 * lw + pop
    st.lw = lw
    var fin = 0
    if (tau >= POP_END && tau < FIN_END) fin = eo((tau - POP_END) / SLIDE)
    else if (tau >= FIN_END) fin = 1 - eio((tau - FIN_END) / (CYC - FIN_END))
    st.slide = SLIDE_X * fin
    st.dim = 0.5 * fin
    st.m = eo(S.tl / MORPH)
    var k
    for (k = 0; k < 4; k++) {
        st.ox[k] = lw * 9 * (h.vnoise(1.9 * t + 11 * k) - 0.5)
        st.oy[k] = lw * 9 * (h.vnoise(1.5 * t + 5 + 7 * k) - 0.5)
    }
    // corner flash: edge lock (160 ms) and the final lock (260 ms)
    var cf = 0
    if (tau >= SEARCH && tau < SEARCH + LOCK_FLASH) cf = 1 - (tau - SEARCH) / LOCK_FLASH
    else if (tau >= PASSES_END && tau < POP_END) cf = 1.25 * (1 - (tau - PASSES_END) / 0.26)
    st.cf = cf

    // ---- the scan head
    var top = -HH * st.sc, bot = HH * st.sc, headY = 0, env = 0, speed = 0, final = false
    if (tau < 0) { headY = 0; env = 0.85 }
    else if (tau < SEARCH) {
        var f1 = (tau % SWEEP) / SWEEP
        headY = top + f1 * (bot - top); env = ss(0, 0.07, f1) * (1 - ss(0.93, 1, f1)); speed = (bot - top) / SWEEP
    } else if (tau < PASSES_END) {
        var pp = tau - SEARCH, last = pp >= PASS, f2 = (pp % PASS) / PASS
        headY = top + f2 * (bot - top)
        env = ss(0, 0.1, f2) * (last ? 1 : 1 - ss(0.92, 1, f2)); speed = (bot - top) / PASS; final = last
    } else if (tau < PASSES_END + 0.4) {
        headY = bot; env = 1 - ss(PASSES_END + 0.2, PASSES_END + 0.4, tau); final = true
    }
    st.headY = headY; st.env = env
    var trailVis = tau < 0 ? 1 : (tau < PASSES_END ? 1 : 1 - ss(PASSES_END, PASSES_END + 0.2, tau))
    st.trailVis = trailVis
    var hw = HW * st.sc + 5
    var boost = 1 + 0.7 * cf

    // head line and its glints
    lineArc(ctx, 0, 0, headY + lead(speed, 50, S.dt), 2 * hw, 0, 1.5 * env * boost, 2.6, 0.1, 50)
    for (k = 0; k < 3; k++) {
        var ty = headY - TRAIL_OFF[k]
        var vis = ss(top - 2, top + 12, ty) * env * trailVis
        if (final && tau >= PASSES_END) vis *= trailVis
        lineArc(ctx, k + 1, 0, ty + lead(speed, 50, S.dt), 2 * (hw - 1 - TRAIL_W[k] / 2), 0, 1.15 * TRAIL_A[k] * vis, TRAIL_W[k], 1, 50)
    }

    // ---- glints: four corners during the flashes, else the two ends of the head
    var gx = HW * st.sc, gy = HH * st.sc
    if (cf > 0.02) {
        var cxs = [-1, 1, 1, -1], cys = [-1, -1, 1, 1]
        for (k = 0; k < 4; k++) ctx.glint(k, { x: cxs[k] * gx, y: cys[k] * gy, z: NZ, r: 15, i: 1.1 * Math.min(1, cf) })
    } else if (env > 0.05) {
        var gyy = headY + lead(speed, 14, S.dt)
        ctx.glint(0, { x: -hw + 3, y: gyy, z: NZ, r: 8, i: 0.85 * env })
        ctx.glint(1, { x: hw - 3, y: gyy, z: NZ, r: 8, i: 0.85 * env })
        ctx.glint(2, { x: 0, y: gyy, z: NZ, r: 9, i: 0.35 * env })
    }

    // ---- one-shot events
    if (tau >= SEARCH && tau < SEARCH + 0.3 && !st.ev1) {
        st.ev1 = true
        for (k = 0; k < 4; k++) ctx.spark(30 * k - 5 + (k === 0 ? 120 : 0), 30 * k + 5, 0.16)
    }
    if (tau >= PASSES_END && tau < POP_END && !st.ev2) {
        st.ev2 = true
        for (k = 0; k < 4; k++) ctx.spark(30 * k - 4 + (k === 0 ? 120 : 0), 30 * k + 4, 0.2)
        ctx.flash(0.25, 0)
    }
    if (tau >= POP_END && tau < FIN_END && !st.ev3) { st.ev3 = true; ctx.flash(0.9, 0.35) }

    // ---- finished: check ring, check mark, core flash, ray burst (the Complete-style lock)
    var core = { x: 0, y: 0, z: NZ, r: 16, i: 0 }
    if (tau >= POP_END && tau < CYC) {
        var u = tau - POP_END, fade = tau < FIN_END - 0.2 ? 1 : 1 - eo((tau - (FIN_END - 0.2)) / 0.2)
        if (tau >= FIN_END) fade = 0
        var cx = RING_CX
        lineCheck(ctx, cx, 0, u, fade)
        core.x = cx; core.y = 0; core.r = 12; core.i = 0.3 * fade + 0.5 * (1 - eo(u / 0.5))
        if (u < 0.55) {
            var x = u / 0.55
            for (var j = 0; j < 24; j++) {
                var len = 18 + 26 * h.hash(j + 3)
                ctx.ray(j, RING_R + 4 + 6 * eo(x * 1.2), RING_R + 4 + len * eo(x), 0.75 * (1 - x) * (1 - x))
            }
        }
    } else if (tau < 0) {
        core.i = 0
    }
    ctx.core(core)
}

// check ring (arc 3) and the two strokes of the check mark (arcs 1, 2: free once the trail has drained)
function lineCheck(ctx, cx, cy, u, fade) {
    var ring = eo(u / 0.28)
    ctx.arc(3, false, { r: RING_R, tx: 0, tz: 0, cx: cx, cy: cy, cz: NZ, spd: 0, pha: -PI / 2, span: TAU * ring,
                        a: 1.2 * fade, head: 0, mix: 0.05, w: 2.2, rate: 40 })
    var f1 = eo((u - 0.12) / 0.14), f2 = eo((u - 0.24) / 0.2)
    stroke(ctx, 1, cx - 8, cy + 1, cx - 2.5, cy + 7, f1, fade)
    stroke(ctx, 2, cx - 2.5, cy + 7, cx + 8.5, cy - 7, f2, fade)
}

function stroke(ctx, k, x0, y0, x1, y1, frac, fade) {
    var dx = x1 - x0, dy = y1 - y0, len = Math.sqrt(dx * dx + dy * dy), phi = Math.atan2(dy, dx)
    var mx = (x0 + x1) / 2, my = (y0 + y1) / 2, span = len / BIG
    // the arc starts at (x0,y0) and draws on towards (x1,y1)
    ctx.arc(k, false, { r: BIG, tx: 0, tz: phi, cx: mx - BIG * Math.sin(phi), cy: my + BIG * Math.cos(phi), cz: NZ,
                        spd: 0, pha: -PI / 2 - span / 2, span: span * frac, a: 1.3 * fade * (frac > 0.02 ? 1 : 0), head: 0,
                        mix: 0.05, w: 2.6, rate: 60 })
}

function node(i, S, ctx, out) {
    var st = ctx.st, h = ctx.h
    var corner = ROLE[i] === 1, arm = ARM[i]
    var x = PX[i] * st.sc, y = PY[i] * st.sc, k
    if (st.lw > 0.001) {
        for (k = 0; k < 4; k++) { var w = INF[k][i]; if (w > 0) { x += st.ox[k] * w; y += st.oy[k] * w } }
    }
    if (st.m < 0.999) { x = RX[i] + (x - RX[i]) * st.m; y = RY[i] + (y - RY[i]) * st.m }
    out.x = x + st.slide; out.y = y; out.z = NZ

    var b, heat, s, seg
    if (corner) {
        b = 1.55 - 0.55 * arm; heat = 0.88 - 0.4 * arm; s = 1.3 - 0.2 * arm; seg = arm > 0.9 ? 0.55 : 1
    } else {
        b = 0.95; heat = 0; s = 0.45; seg = 0.85
    }
    // the scan light on the page: nodes just behind the line flare, the ones above it take the violet trail
    var mix = 0
    if (st.env > 0.01 || S.reduced) {
        var d = (st.headY - y), lit = Math.exp(-(d - 5) * (d - 5) / 160) * st.env
        b += 1.5 * lit; heat += 0.55 * lit; s += 0.5 * lit
        if (d > 0) mix = Math.min(0.85, 0.85 * (1 - d / 44)) * st.env * st.trailVis
        if (mix < 0) mix = 0
    }
    if (st.cf > 0) {
        if (corner) { b += 1.5 * st.cf * (1 - 0.5 * arm); heat = Math.min(1, heat + 0.35 * st.cf); s += 0.5 * st.cf }
        else b += 0.35 * st.cf
    }
    var dim = 1 - st.dim
    out.b = b * dim; out.heat = Math.min(1, heat); out.s = s; out.mix = mix; out.seg = seg
}
