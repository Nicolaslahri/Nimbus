.pragma library
// Nimbus original scene (MIT), built on the arc engine ported from jarvis-arc (MIT, T. Kasperczyk).
//
// "learn": one-shot 1600 ms after a Step event "Learned:" (the text is never read).
//   0-300 ms     scatter to deterministic random points (r 0.3..0.95 of the view radius)
//   300-1100 ms  re-form into a five-point star outline (outer 0.70, inner 0.28, 12 nodes per edge),
//                10 cross-links fire one by one every 80 ms, a spark runs along each (360 view only)
//   1100-1600 ms star flash 160 ms + OutBack pop 260 ms, then the star dissolves to the idle ring (420 ms)
// Cyan nodes, violet links, ink flash. Reduced motion: the finished star, static, no flash.
//
// Registration (done by the shared registry, not here):
//   .import "scenes/more/learn.js" as M_learn   ...   entry(26, M_learn)
// ArcController: trigger "learn" on Step "Learned:" with hold = params.hold.

var id = "learn"
var title = "LEARNED"
var subtitle = "Remembered that"
var mark = null

var params = {
    spin: 0.12, curve: 0.2, brightnessRate: 16, spring: 2.1, width: 2.1, stretch: 80,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 1600
}

var R = 162                         // view radius the engine clamps to
var T_SCATTER = 0.30, T_STAR = 1.10, T_POP = 0.26, T_FLASH = 0.16
var T_DISSOLVE0 = 1.18, T_DISSOLVE = 0.42
var LINK0 = 0.40, LINK_DT = 0.08
var STAR_IN = 0.28, STAR_OUT = 0.70

// outer vertices sit on bead indices that are multiples of 5, so the 44 px orb (draws every 5th bead)
// always shows the five tips; the ten edges get 25/25/20/25/25 beads per outer pair (12-13 per edge).
var K = [0, 25, 50, 70, 95, 120]

// cross-links: pentagram chords between outer tips, then the inner pentagram between inner tips
var LINKS = []
;(function () {
    var k, a, b
    function inner(p) { return K[p] + ((K[p + 1] - K[p]) >> 1) }
    for (k = 0; k < 5; k++) LINKS.push([K[k], K[(k + 2) % 5]])
    for (k = 0; k < 5; k++) LINKS.push([inner(k), inner((k + 2) % 5)])
})()

function outBack(x) {
    x = x < 0 ? 0 : (x > 1 ? 1 : x)
    var c1 = 1.70158, c3 = c1 + 1, q = x - 1
    return 1 + c3 * q * q * q + c1 * q * q
}
function sst(a, b, x) { var t = (x - a) / (b - a); t = t < 0 ? 0 : (t > 1 ? 1 : t); return t * t * (3 - 2 * t) }

function enter(S, ctx) {
    ctx.st.link = 0
    ctx.st.popped = false
}

// star outline point for bead i (unit star radius 1 at the outer tips), angle starts at the top tip
function starPoint(i, h, pt) {
    var p = 0
    while (p < 4 && i >= K[p + 1]) p++
    var n = K[p + 1] - K[p], s = 2 * (i - K[p]) / n          // 0..2 edge units: tip -> inner -> next tip
    var e = Math.floor(s), f = s - e
    if (e > 1) { e = 1; f = 1 }
    var v0 = 2 * p + e, v1 = v0 + 1
    var r0 = (v0 & 1) ? STAR_IN : STAR_OUT, r1 = (v1 & 1) ? STAR_IN : STAR_OUT
    var a0 = -h.PI / 2 + v0 * h.PI / 5, a1 = -h.PI / 2 + v1 * h.PI / 5
    pt.x = (r0 * Math.cos(a0)) * (1 - f) + (r1 * Math.cos(a1)) * f
    pt.y = (r0 * Math.sin(a0)) * (1 - f) + (r1 * Math.sin(a1)) * f
    pt.tip = (i === K[p]) ? 1 : 0
    pt.inner = (i === K[p] + (n >> 1)) ? 1 : 0
}

var PT = { x: 0, y: 0, tip: 0, inner: 0 }

// true once bead i has reached (nearly) its star position, so sparks never fly across the scatter
function settled(ctx, i) {
    starPoint(i, ctx.h, PT)
    var dx = ctx.beadX(i) - PT.x * R * 0.9, dy = ctx.beadY(i) - PT.y * R * 0.9
    return dx * dx + dy * dy < 22 * 22
}

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, tl = S.tl, h = ctx.h
    if (S.reduced) {
        ctx.core({ r: 16, i: 0.35 })
        return
    }
    // cross-links: fire one at a time, a spark along each
    while (st.link < LINKS.length && tl >= LINK0 + LINK_DT * st.link && tl < T_STAR + 0.1) {
        if (settled(ctx, LINKS[st.link][0]) && settled(ctx, LINKS[st.link][1])) ctx.spark(LINKS[st.link][0], LINKS[st.link][1], 0.2)
        st.link++
    }
    if (!st.popped && tl >= T_STAR) {
        st.popped = true
        ctx.flash(0.85, 0.3)
        ctx.kick(0, 0, 14)
    }
    var pop = tl >= T_STAR ? Math.max(0, 1 - (tl - T_STAR) / T_FLASH) : 0
    var dis = sst(T_DISSOLVE0, T_DISSOLVE0 + T_DISSOLVE, tl)
    ctx.core({ r: 16 + 14 * pop, i: 0.3 + 0.5 * pop + 0.25 * sst(T_SCATTER, T_STAR, tl) * (1 - dis) })
    // a thin rim arc wakes during the dissolve and becomes the idle ring's glow
    ctx.arc(0, false, { r: 0.62 * R + 4, tx: 0, tz: 0, spd: 1.2, span: 3.0, a: 0.4 * dis, head: 0.9, mix: 0.5, w: 1.6 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, tl = S.reduced ? 3 : S.tl, u = i / h.N
    var a = h.hash(i * 3 + 11) * h.TAU, rr = (0.3 + 0.65 * h.hash(i * 7 + 5)) * R
    var z = (h.hash(i * 5 + 2) - 0.5) * 70

    var ring = 0.62 * R, ra = h.TAU * u + S.yaw
    starPoint(i, h, PT)
    var sc = 1, lit = 0
    if (S.reduced) { sc = 1 }
    else if (tl < T_STAR) sc = 0.9
    else sc = 0.9 + 0.1 * outBack((tl - T_STAR) / T_POP)
    var sx = PT.x * R * sc, sy = PT.y * R * sc

    var dis = S.reduced ? 0 : sst(T_DISSOLVE0, T_DISSOLVE0 + T_DISSOLVE, tl)
    var star = S.reduced ? 1 : sst(T_SCATTER, T_SCATTER + 0.12, tl)     // 0 scatter .. 1 star
    // scatter wobble so the cloud breathes while it waits
    var wob = tl < T_SCATTER ? 5 * Math.sin(tl * 30 + i) : 0
    var scx = rr * Math.cos(a) + wob, scy = rr * Math.sin(a) + wob
    var x = scx + (sx - scx) * star, y = scy + (sy - scy) * star
    x += (ring * Math.cos(ra) - x) * dis
    y += (ring * Math.sin(ra) - y) * dis
    out.x = x; out.y = y
    out.z = z * (1 - star) * (1 - dis) + 10 * Math.sin(ra * 2) * dis

    var flash = (!S.reduced && tl >= T_STAR && tl < T_STAR + T_FLASH) ? 1 - (tl - T_STAR) / T_FLASH : 0
    var flashK = flash * (1 - dis)
    var tipk = PT.tip, inner = PT.inner
    var base = tl < T_SCATTER ? 0.55 : 0.8
    out.b = (base + 0.9 * tipk + 0.3 * inner) * (1 - 0.35 * dis) + 1.1 * flashK
    out.s = (0.85 + 0.9 * tipk + 0.35 * inner) * (1 - 0.3 * dis) + 0.6 * flashK
    out.heat = flashK * 1
    out.mix = (1 - tipk) * 0.55 + 0.35 * inner * (1 - tipk) + 0.25 * dis
    // star outline lines (links between neighbours) are held open once re-formed, then released
    out.seg = S.reduced ? 0.9 : 0.85 * sst(T_SCATTER + 0.1, T_SCATTER + 0.45, tl) * (1 - 0.55 * dis) + 0.15 * dis
    if (!S.reduced && tl < T_SCATTER) out.seg = 0

    // cross-links
    var li, on = 0, tgt = -1
    for (li = 0; li < LINKS.length; li++) {
        if (LINKS[li][0] === i && (S.reduced || (tl >= LINK0 + LINK_DT * li && tl < T_STAR + T_FLASH + 0.05))) { tgt = LINKS[li][1]; on = 0.62 }
    }
    if (tgt >= 0) {
        out.xl = tgt
        // a link only shows once its two tips are close to the star (no long wires across the scatter)
        var dx = ctx.beadX(i) - ctx.beadX(tgt), dy = ctx.beadY(i) - ctx.beadY(tgt)
        out.xa = on * (1 - dis) * (1 - sst(150, 230, Math.sqrt(dx * dx + dy * dy)))
        if (S.reduced) out.xa = 0.5
    }
}
