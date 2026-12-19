.pragma library
// Nimbus original scene (not from jarvis-arc): "clone", repo setup / cloning.
//
// Three clockwise spiral arms (1.25 turns, 40 beads each) run from an outer ring into the core. Beads flow
// inward along the arms, fade into the core and respawn on the ring, so the picture reads as "pulling things in".
// Inputs (all optional):
//   inp.fraction  0..1 clone progress (falls back to inp.ota, which ArcView fills from `progress`)
//   inp.speed     0..1 throughput (default 0.5), sets the flow rate: 0.2 + 0.5 * speed laps per second
// The core grows with the fraction (r = 0.06 + 0.18 * fraction of the view radius). At fraction 1 the arms stop,
// the core flashes for ~160 ms and the beads burst outward into the idle ring at r = 0.62, the hand-off to
// install or idle. Dropping below 1 again resumes the spiral.
// Reduced motion: a static spiral with the core sized to the fraction (static ring once complete).
//
// Colours: cyan arms and ring marks, violet core and inner beads, ink for arrival flashes.

var id = "clone"
var title = "CLONE"
var subtitle = "Setting up the repo"
var mark = null

var params = {
    spin: 0, curve: 1, brightnessRate: 14, spring: 1, width: 2.2, stretch: 64,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

var NARM = 3, PER = 40
var VIEW = 162            // projected view radius of 1.0
var ZP = 50               // the sheet sits slightly in front: brighter beads, pretty perspective
// World radius of 1.0. The 44 px orb preset magnifies everything by 1.3 (ArcView ps), so the layout is sized to
// fit the orb (projected 0.9 -> 164 there) and reads as 0.78 in the 360 px view; the outer ring arc is drawn with
// the same projection so ring, dots and arms always agree.
var RU = 147.5 * 0.87
var R_OUT = 0.9           // arms start here
var R_RING = 0.62         // idle ring
var TURNS = 1.25
var LAG = 0.113           // spring lag in seconds (follow-through, compensated in node)

function enter(S, ctx) {
    var st = ctx.st
    st.ph = 0.0           // flow phase (laps)
    st.pc = 0.0           // pulse clock
    st.done = -1          // S.tl at which the fraction reached 1 (-1 = not yet)
    st.flashed = false
    st.rot = 0            // slow idle ring rotation
    st.last = []
    for (var i = 0; i < 120; i++) st.last.push(-1)
}

function frac(ctx) {
    var inp = ctx.inp
    var f = typeof inp.fraction === "number" ? inp.fraction : inp.ota
    return f < 0 ? 0 : (f > 1 ? 1 : f)
}

function armBase(k) { return -Math.PI / 2 + k * 2 * Math.PI / NARM }

// polar position of a spiral point, rho in view fractions
function rhoAt(s, rc) { return R_OUT + (rc - R_OUT) * s }

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, TAU = h.TAU
    var f = frac(ctx)
    var sp = typeof ctx.inp.speed === "number" ? ctx.inp.speed : 0.5
    sp = sp < 0 ? 0 : (sp > 1 ? 1 : sp)
    var rc = 0.06 + 0.18 * f
    var reduced = S.reduced

    // hand-off state
    if (f >= 0.999) {
        if (st.done < 0) st.done = S.tl
    } else {
        st.done = -1; st.flashed = false
    }
    var d = st.done >= 0 ? S.tl - st.done : -1
    if (reduced) d = f >= 0.999 ? 5 : -1
    var frz = d < 0 ? 0 : h.sstep(0, 0.16, d)
    st.frz = frz
    var rate = (0.2 + 0.5 * sp) * (1 - frz)
    st.rate = rate
    if (reduced) { st.ph = 0.37; st.pc = 0.2 }
    else {
        st.ph = (st.ph + dt * rate) % 1
        st.pc = (st.pc + dt * (0.25 + 0.6 * sp) * (1 - frz)) % 1
    }
    st.rc = rc
    st.d = d
    // expansion progress used by the beads and the ring instruments
    var m = d < 0 ? 0 : h.sstep(0.1, 0.95, d)
    st.m = m
    if (d >= 0 && !st.flashed) { st.flashed = true; ctx.flash(1.1, 0.5) }
    if (!st.rot) st.rot = 0
    if (!reduced) st.rot += dt * 0.16 * m

    // packets: one per arm, staggered by 1/3
    var pk = st.pk || (st.pk = [0, 0, 0])
    var arr = 0
    for (var k = 0; k < NARM; k++) {
        pk[k] = (st.pc + k / NARM) % 1
        var da = pk[k] - 0.93
        arr += Math.exp(-da * da / 0.0012)
    }
    if (reduced) arr = 0

    // core: violet heart sized by the fraction, ink on arrivals, back to idle size on hand-off
    var cr = rc * VIEW + (24 - rc * VIEW) * m
    var ci = (0.5 + 0.3 * f) * (1 - m * 0.2) + 0.5 * Math.min(1, arr) * (1 - frz)
    ctx.core({ r: cr, i: ci })

    // outer ring: the source the beads are pulled from, fades as the ring forms
    var orA = (reduced ? 0.2 : 0.2 + 0.05 * Math.sin(S.t * 2)) * (1 - m)
    ctx.arc(0, false, { r: R_OUT * RU, cz: ZP, tx: 0, tz: 0, spd: 0, span: 6.283, a: orA, head: 0, mix: 1, w: 1.1 })
    // idle ring (hand-off target)
    ctx.arc(1, false, { r: R_RING * RU, cz: ZP, tx: 0, tz: 0, spd: 0.25, span: 6.283, a: 0.28 * m, head: 0, mix: 1, w: 1.2 })

    // three source dots on the ring (arm starts)
    var gi = (0.5 + (reduced ? 0 : 0.12 * Math.sin(S.t * 3))) * (1 - m)
    for (k = 0; k < NARM; k++) {
        var th = armBase(k), rr = R_OUT * RU
        ctx.glint(k, { x: rr * Math.cos(th), y: rr * Math.sin(th), z: ZP, r: 8, i: gi })
    }
    // one inward pulse runner on arm 0 (the only pulse the 44 px orb needs)
    if (!reduced) {
        var s0 = Math.min(1, pk[0] + LAG * 0.55 * (0.2 + 0.5 * sp))
        var rho0 = rhoAt(s0, rc) * RU, th0 = armBase(0) + TAU * TURNS * s0
        var env0 = h.sstep(0.02, 0.14, s0) * (1 - h.sstep(0.82, 0.97, s0))
        ctx.glint(3, { x: rho0 * Math.cos(th0), y: rho0 * Math.sin(th0), z: ZP, r: 7, i: 0.95 * env0 * (1 - frz) })
    }
    // burst rays on the hand-off flash
    if (d >= 0 && d < 0.36) {
        var ra = 0.5 * (1 - h.sstep(0.04, 0.36, d))
        for (var j = 0; j < 24; j += 2) ctx.ray(j, 20, 24 + 110 * h.easeOut(d / 0.36), ra)
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, TAU = h.TAU
    var k = (i / PER) | 0, j = i - k * PER
    var p = (j / PER + st.ph) % 1                 // 0 at the ring, 1 at the core
    var wrapped = st.last[i] >= 0 && p < st.last[i] - 0.5
    st.last[i] = p
    var sT = Math.min(1, p + LAG * st.rate)       // lead the target so the spring-lagged bead sits on the curve
    var rc = st.rc
    var rho = rhoAt(sT, rc)
    var th = armBase(k) + TAU * TURNS * sT
    var m = st.m, mi = 0
    var ringTh = th
    if (m > 0) {
        // beads leave the spiral inner ones first, swirling to their own 120 degree sector of the ring
        mi = h.easeOut(Math.max(0, Math.min(1, (st.d - 0.08 - 0.2 * p) / 0.62)))
        var slot = -Math.PI / 2 + TAU * (PER * k + j) / 120 + st.rot
        ringTh = th + h.wrapPi(slot - th) * mi
        var rr = R_RING + 0.005 * Math.sin(3 * ringTh + S.t * 1.3)
        rho = rho + (rr - rho) * mi
    }
    var R = rho * RU
    out.x = R * Math.cos(ringTh)
    out.y = R * Math.sin(ringTh)
    out.z = ZP
    if (wrapped && mi <= 0) out.tp = true

    // brightness: fade in at the ring, fade out into the core, pulse packets bring ink
    var env = h.sstep(0.0, 0.1, p) * (1 - h.sstep(0.8, 0.96, p))
    var pk = st.pk, g = 0
    for (var q = 0; q < NARM; q++) {
        if (q !== k) continue
        var dd = p - pk[q]
        g = Math.exp(-dd * dd / 0.004)
    }
    var bs = env * (0.6 + 0.85 * g)
    var ru = (j / PER) * 0.0
    // idle ring: calm shimmer and one slow bright sweep
    var sweep = Math.exp(-Math.pow(h.wrapd((ringTh / TAU) % 1, (S.t * 0.12) % 1), 2) / 0.006)
    var bi = 0.72 + 0.2 * Math.sin(S.t * 1.7 + i * 0.5) + 0.5 * sweep
    out.b = bs + (bi - bs) * mi
    out.heat = Math.min(1, (g * 1.05) * env) * (1 - mi) + 0.7 * sweep * mi
    out.s = (0.9 + 0.4 * g) * (1 - mi) + 1.0 * mi
    out.mix = (1 - h.sstep(0.55, 1, p)) * (1 - mi) + 1 * mi   // cyan outside, violet at the core
    out.seg = j < PER - 1 ? 0.9 : 0.9 * mi        // the last bead of an arm joins the next arm once on the ring
}
