.pragma library
// Hero orb layers for ArcView (hero mode): wallpaper-adaptive vignette, layered bloom, and one
// soft "signature" per scene so the states read apart at ~112 px. Everything here is additive light made of
// radial gradients that fade to zero alpha, so the orb never has an edge, a ring outline or a disc.
// Pure functions on a 2D context: tested in node with a recording mock (tests/arc/hero.test.js).

var TAU = Math.PI * 2
var ORB_D = 112            // default diameter in logical px
var FILL = 1.3             // the scene art spans orbD * FILL: the 360-unit scenes keep their globe at ~0.57 of the span, so this makes the visible orb ~0.74 orbD
var CANVAS_K = 1.75        // canvas edge = orbD * CANVAS_K, so light bleeds well past the beads

// scenes that rest at the idle frame rate (anything else runs at full rate)
var IDLE = { ready: 1, dormant: 1, paired: 1, muted: 1, offline: 1 }

var VIOLET = [189, 170, 255], DANGER = [255, 137, 156], INK = [245, 245, 255], AMBER = [255, 202, 137]

function clamp(x, a, b) { return x < a ? a : (x > b ? b : x) }
function frac(x) { return x - Math.floor(x) }
function easeOut(x) { x = clamp(x, 0, 1); return 1 - (1 - x) * (1 - x) * (1 - x) }
function easeIO(x) { x = clamp(x, 0, 1); return x * x * (3 - 2 * x) }
function hash(n) { var s = Math.sin(n * 127.1 + 311.7) * 43758.5453; return s - Math.floor(s) }
function mix(a, b, k) { return [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k, a[2] + (b[2] - a[2]) * k] }
function rgba(c, a) { return "rgba(" + Math.round(c[0]) + "," + Math.round(c[1]) + "," + Math.round(c[2]) + "," + (a < 0 ? 0 : (a > 1 ? 1 : a)).toFixed(4) + ")" }

// ---- policy (also used by ArcView and tested)

// Vignette strength from the luminance (0..1) of the wallpaper behind the orb: 0.30 dark, 0.40 mid, 0.50 bright.
function shadeForLuma(l) {
    if (!(l >= 0)) return 0.40
    l = clamp(l, 0, 1)
    if (l <= 0.30) return 0.30
    if (l <= 0.55) return 0.30 + 0.10 * (l - 0.30) / 0.25
    if (l <= 0.80) return 0.40 + 0.10 * (l - 0.55) / 0.25
    return 0.50
}

// Target paint rate. 0 = paint on change only (reduced motion).
function fpsFor(scene, hover, idleFps, reduced) {
    if (reduced) return 0
    if (hover) return 60
    if (IDLE[scene]) return scene === "dormant" ? Math.min(idleFps, 8) : idleFps
    return 60
}

function isIdleScene(scene) { return IDLE[scene] === 1 }

// ---- numeric export for the GPU renderer
// Every layer below (vignette, bloom, scene signatures) is a stack of radial light primitives. When `g` is a collector
// (makeCollector()) the painters push numbers instead of drawing, so the shader reproduces the Canvas layers from the same
// code path. One primitive is PRIM_STRIDE floats, fields:
//   0 type  1 cx  2 cy  3 rx  4 ry  5 r0  6 pk  7 a  8 R  9 G  10 B  11 a2        (colours 0..255, rounded like the canvas path)
// Profiles (t = normalised distance, light alpha = a * profile(t), colour straight, linear between stops):
//   PRIM_SOFT    rx = ry = radius; stops (0,1) (.3,.5) (.62,.12) (1,0)
//   PRIM_SOFTE   ellipse radii rx, ry; stops (0,1) (.35,.55) (.7,.12) (1,0)
//   PRIM_RING    t = (d - r0) / (rx - r0); stops (0,0) (pk/2,.3) (pk,1) (pk+(1-pk)/2,.3) (1,0)       (rx is the outer radius)
//   PRIM_GAUSS   radius rx; alpha at stop i/8 is a*exp(-4.6 (i/8)^2), last stop 0 (the accent bloom)
//   PRIM_HOT     radius rx; (0, INK, a) (.45, colour, a/2) (1, colour, 0): colour AND alpha interpolate
//   PRIM_VIOLET  t = (d - r0) / (rx - r0) from the centre (cx, cy): stops (0,a) (.5,a2) (1,0), d < r0 clamps to a
//   PRIM_VIGNETTE radius rx, colour (8,10,22), alpha at stop i/8 is a*exp(-4.2 t^2)*(1-.05 t^4), last stop 0; composited
//                 source-over BEFORE the additive prims, everything else adds (premultiplied RGB and alpha) on top.
// The consumer sums every primitive as premultiplied RGBA (alpha adds too, as with canvas "lighter") and clamps to 1.
var PRIM_STRIDE = 12, PRIM_MAX = 80       // most primitives one frame can need: 68 seen (countdown), so 80 rows is a safe fixed-size texture
var PRIM_SOFT = 0, PRIM_SOFTE = 1, PRIM_RING = 2, PRIM_GAUSS = 3, PRIM_HOT = 4, PRIM_VIOLET = 5, PRIM_VIGNETTE = 6
var INK_RGB = INK, VIGNETTE_RGB = [8, 10, 22]

function makeCollector() { return { isCollector: true, n: 0, data: [] } }
function _push(g, type, cx, cy, rx, ry, r0, pk, a, c, a2) {
    var d = g.data
    d.push(type, cx, cy, rx, ry, r0, pk, clamp(a, 0, 1), Math.round(c[0]), Math.round(c[1]), Math.round(c[2]), a2 === undefined ? 0 : clamp(a2, 0, 1))
    g.n++
}

// All layers of one hero frame as a flat number array (vignette first, then bloom, then the scene signature).
// c = canvas centre, R = orb radius in px, o as in ArcView, shade = vignette strength. Returns {n, data, stride}.
function collectAll(c, R, o, shade) {
    var col = makeCollector()
    paintVignette(col, c, R, shade)
    paintGlow(col, c, R, o, bloomFor(o))
    paintSignature(col, c, R, o)
    return { n: col.n, data: col.data, stride: PRIM_STRIDE }
}

// ---- primitives

function soft(g, x, y, r, c, a) {                      // round soft light, fades to 0 at r
    if (a <= 0.002 || r <= 0.3) return
    if (g.isCollector) { _push(g, PRIM_SOFT, x, y, r, r, 0, 0, a, c); return }
    var gr = g.createRadialGradient(x, y, 0, x, y, r)
    gr.addColorStop(0, rgba(c, a)); gr.addColorStop(0.3, rgba(c, a * 0.5)); gr.addColorStop(0.62, rgba(c, a * 0.12)); gr.addColorStop(1, rgba(c, 0))
    g.fillStyle = gr; g.fillRect(x - r, y - r, 2 * r, 2 * r)
}

function softE(g, x, y, rx, ry, c, a) {                 // soft elliptical light (scan lines, glitch slices)
    if (a <= 0.002 || rx <= 0.3 || ry <= 0.2) return
    if (g.isCollector) { _push(g, PRIM_SOFTE, x, y, rx, ry, 0, 0, a, c); return }
    g.save(); g.translate(x, y); g.scale(rx, ry)
    var gr = g.createRadialGradient(0, 0, 0, 0, 0, 1)
    gr.addColorStop(0, rgba(c, a)); gr.addColorStop(0.35, rgba(c, a * 0.55)); gr.addColorStop(0.7, rgba(c, a * 0.12)); gr.addColorStop(1, rgba(c, 0))
    g.fillStyle = gr; g.fillRect(-1, -1, 2, 2); g.restore()
}

function ring(g, x, y, r, w, c, a) {                   // soft annulus peaking at r, zero at r-w and r+w
    if (a <= 0.002 || r <= 0.5 || w <= 0.2) return
    var r0 = Math.max(0, r - w), r1 = r + w, pk = (r - r0) / (r1 - r0)
    if (g.isCollector) { _push(g, PRIM_RING, x, y, r1, r1, r0, pk, a, c); return }
    var gr = g.createRadialGradient(x, y, r0, x, y, r1)
    gr.addColorStop(0, rgba(c, 0)); gr.addColorStop(pk * 0.5, rgba(c, a * 0.3)); gr.addColorStop(pk, rgba(c, a))
    gr.addColorStop(pk + (1 - pk) * 0.5, rgba(c, a * 0.3)); gr.addColorStop(1, rgba(c, 0))
    g.fillStyle = gr; g.fillRect(x - r1, y - r1, 2 * r1, 2 * r1)
}

// ---- backdrop shade: gaussian falloff, never a disc

function paintVignette(g, c, R, shade) {
    if (!(shade > 0)) return
    if (g.isCollector) { _push(g, PRIM_VIGNETTE, c, c, R * 1.45, R * 1.45, 0, 0, (0.62 + 1.4 * Math.max(0, shade - 0.4)) * shade, VIGNETTE_RGB); return }
    var vg = g.createRadialGradient(c, c, 0, c, c, R * 1.45)
    var gain = 0.62 + 1.4 * Math.max(0, shade - 0.4)      // a bright wallpaper (shade 0.5) gets a deeper core so the additive light has something to shine on
    for (var i = 0; i <= 8; i++) { var t = i / 8; vg.addColorStop(t, "rgba(8,10,22," + (gain * shade * Math.exp(-t * t * 4.2) * (1 - t * t * t * t * 0.05)).toFixed(4) + ")") }
    // the last stop must be exactly 0 so there is no boundary at all
    vg.addColorStop(1, "rgba(8,10,22,0)")
    g.fillStyle = vg; g.fillRect(0, 0, 2 * c, 2 * c)
}

// ---- per scene bloom modulation (called before paintGlow): {pulse, tint, radius, gain}

function bloomFor(o) {
    var id = o.id, tl = o.tl, r = { pulse: 0, tint: null, radius: 1, gain: 1 }
    if (id === "listening" || id === "userspeaking") r.pulse = o.mic * 0.16
    else if (id === "speaking") r.pulse = o.speak * 0.2
    else if (id === "complete") { r.pulse = 0.30 * Math.exp(-tl * 2.2); r.radius = 1 + 0.18 * Math.exp(-tl * 2.6) }
    else if (id === "screenshot") { var f = clamp((tl - 1.0) / 0.35, 0, 1); r.pulse = f > 0 && f < 1 ? 0.34 * (1 - f) : 0 }
    else if (id === "click") { var u = o.cycle(1.1); r.pulse = u > 0.3 && u < 0.7 ? 0.26 * (1 - (u - 0.3) / 0.4) : 0 }
    else if (id === "fault") { r.tint = DANGER; r.pulse = 0.10 * (0.5 + 0.5 * Math.sin(o.t * 21) * Math.sin(o.t * 6.7)) + 0.22 * Math.exp(-tl * 3) }
    else if (id === "muted") r.gain = 0.5
    else if (id === "waking" || id === "ignition") r.pulse = 0.2 * Math.exp(-tl * 1.8)
    else if (id === "thinking") r.pulse = 0.03 * Math.sin(o.t * 2.4)
    return r
}

// ---- layered bloom: accent + hot core + drifting violet outer breath (all fade to 0)

function paintGlow(g, c, R, o, bf) {
    var glow = o.glow * bf.gain
    if (glow <= 0) return
    var hv = o.hover || 0
    var breath = o.reduced ? 0 : Math.sin(o.t * 1.6)
    var amp = (0.10 + 0.05 * breath + o.mic * 0.12 + o.speak * 0.12 + bf.pulse) * glow * (1 + 0.18 * hv)
    var rs = (o.radius || 1) * bf.radius * (1 + 0.04 * hv)
    var col = bf.tint || o.accent
    // accent bloom, gaussian-ish
    var gR = Math.min(R * 1.55 * rs, R * 1.72)
    if (g.isCollector) { _paintGlowPrims(g, c, R, o, bf, glow, hv, amp, rs, col, gR); return }
    var gg = g.createRadialGradient(c, c, 0, c, c, gR)
    for (var i = 0; i <= 8; i++) { var t = i / 8; gg.addColorStop(t, rgba(col, amp * 1.7 * Math.exp(-t * t * 4.6) * (i === 8 ? 0 : 1))) }
    g.fillStyle = gg; g.fillRect(0, 0, 2 * c, 2 * c)
    // hot core
    var hr = R * 0.52 * rs
    var hg = g.createRadialGradient(c, c, 0, c, c, hr)
    var hot = 0.20 * glow + o.speak * 0.18 + bf.pulse * 0.6
    hg.addColorStop(0, rgba(INK, hot)); hg.addColorStop(0.45, rgba(col, hot * 0.5)); hg.addColorStop(1, rgba(col, 0))
    g.fillStyle = hg; g.fillRect(c - hr, c - hr, 2 * hr, 2 * hr)
    // outer violet breath, drifting off centre for parallax depth
    var dx = R * 0.14 * Math.cos(o.t * 0.7), dy = R * 0.14 * Math.sin(o.t * 0.9)
    if (o.reduced) { dx = R * 0.1; dy = 0 }
    // never past the canvas (1.75 R) even with the drift: a clipped glow shows a hard straight edge
    var orad = Math.min(R * 1.7 * rs, R * 1.72 - Math.sqrt(dx * dx + dy * dy))
    var og = g.createRadialGradient(c + dx, c + dy, R * 0.3, c + dx, c + dy, orad)
    var oa = 0.11 * glow * (1 + 0.15 * hv)
    for (var k = 0; k <= 8; k++) { var u = k / 8; og.addColorStop(u, rgba(VIOLET, k === 8 ? 0 : oa * Math.exp(-u * u * 3.2) * (1 - u * u))) }
    g.fillStyle = og; g.fillRect(0, 0, 2 * c, 2 * c)
}

function _paintGlowPrims(g, c, R, o, bf, glow, hv, amp, rs, col, gR) {
    _push(g, PRIM_GAUSS, c, c, gR, gR, 0, 0, amp * 1.7, col)
    var hr = R * 0.52 * rs
    _push(g, PRIM_HOT, c, c, hr, hr, 0, 0, 0.20 * glow + o.speak * 0.18 + bf.pulse * 0.6, col)
    var dx = R * 0.14 * Math.cos(o.t * 0.7), dy = R * 0.14 * Math.sin(o.t * 0.9)
    if (o.reduced) { dx = R * 0.1; dy = 0 }
    var orad = Math.min(R * 1.7 * rs, R * 1.72)
    _push(g, PRIM_VIOLET, c + dx, c + dy, orad, orad, R * 0.3, 0, 0.11 * glow * (1 + 0.15 * hv), VIOLET, 0.04 * glow)
}

// ---- scene signatures (drawn after the engine layers, additive)

function listening(g, c, R, o) {
    var m = o.mic, i
    for (i = 0; i < 3; i++) {                           // light converges on the orb: it is receiving
        var ph = frac(o.t * 0.5 + i / 3)
        ring(g, c, c, R * (1.45 - 0.95 * ph), R * (0.20 + 0.10 * m), o.accent, Math.sin(Math.PI * ph) * (0.05 + 0.34 * m))
    }
    soft(g, c, c, R * (0.34 + 0.34 * m), INK, 0.10 + 0.40 * m)
}

function speaking(g, c, R, o) {
    var s = o.speak, i
    for (i = 0; i < 3; i++) {                           // waves leave the orb: it is talking
        var ph = frac(o.t * (0.55 + 0.9 * s) + i / 3)
        ring(g, c, c, R * (0.5 + 1.0 * ph), R * (0.16 + 0.14 * ph), mix(INK, VIOLET, ph), Math.pow(1 - ph, 1.4) * (0.05 + 0.40 * s))
    }
    soft(g, c, c, R * (0.32 + 0.28 * s), INK, 0.12 + 0.45 * s)
}

function thinking(g, c, R, o) {
    var cols = [VIOLET, o.accent, INK], k, j
    for (k = 0; k < 3; k++) {                           // three comets on tilted orbits
        var tilt = k * 1.05 + 0.4, ct = Math.cos(tilt), st = Math.sin(tilt)
        for (j = 0; j < 9; j++) {
            var a = o.t * (1.25 + k * 0.32) + k * 2.1 - j * 0.085
            var ex = R * 1.0 * Math.cos(a), ey = R * 0.46 * Math.sin(a)
            var x = c + ex * ct - ey * st, y = c + ex * st + ey * ct
            var f = 1 - j / 9
            soft(g, x, y, R * (0.05 + 0.07 * f), cols[k], 0.55 * f * f)
        }
    }
}

function screenshot(g, c, R, o) {
    var p = clamp(o.tl / 1.0, 0, 1), i
    if (o.tl < 1.4) {
        for (i = 0; i < 4; i++) {                       // a scan line sweeps the sphere, with echoes
            var pp = clamp(p - i * 0.06, 0, 1), dy = R * 0.98 * (-1 + 2 * easeIO(pp))
            var half = Math.sqrt(Math.max(0, R * R - dy * dy)) * 1.04 + R * 0.05
            softE(g, c, c + dy, half, R * 0.11, i === 0 ? INK : o.accent, (i === 0 ? 0.8 : 0.34 / i) * Math.sin(Math.PI * clamp(pp * 0.92 + 0.04, 0, 1)))
        }
    }
    var f = clamp((o.tl - 1.0) / 0.4, 0, 1)             // shutter flash at the end
    if (f > 0 && f < 1) soft(g, c, c, R * (0.9 + 0.7 * f), INK, 0.5 * (1 - f) * (1 - f))
}

function click(g, c, R, o) {
    var u = o.cycle(1.1)
    var ax = c + (o.aimX - 0.5) * R * 1.3, ay = c + (o.aimY - 0.5) * R * 1.3
    if (u < 0.32) {                                     // lock on: a ring collapses onto the target
        var q = easeOut(u / 0.32)
        ring(g, ax, ay, R * (0.8 - 0.68 * q), R * 0.12, o.accent, 0.12 + 0.45 * q)
        soft(g, ax, ay, R * 0.1, INK, 0.2 + 0.5 * q)
    } else if (u < 0.95) {                              // the click: hot point and a shock ring
        var s = (u - 0.32) / 0.63, e = easeOut(s)
        soft(g, ax, ay, R * (0.16 + 0.1 * (1 - s)), INK, 0.9 * Math.pow(1 - s, 1.5))
        ring(g, ax, ay, R * (0.1 + 0.95 * e), R * (0.12 + 0.12 * e), o.accent, 0.6 * Math.pow(1 - s, 1.4))
        ring(g, c, c, R * (0.4 + 0.8 * e), R * 0.18, VIOLET, 0.14 * (1 - s))
    }
}

function typing(g, c, R, o) {
    var rate = 12, step = Math.floor(o.t * rate), age0 = frac(o.t * rate), j
    for (j = 0; j < 7; j++) {                           // each keystroke pops a spark on the sphere and fades
        var kn = step - j, age = age0 + j
        var ang = hash(kn * 1.7) * TAU, rad = Math.sqrt(hash(kn * 2.9 + 4)) * R * 0.78
        var f = Math.exp(-age * 0.75)
        var x = c + Math.cos(ang) * rad, y = c + Math.sin(ang) * rad * 0.9
        soft(g, x, y, R * (0.20 - 0.015 * age), o.accent, 0.5 * f)
        soft(g, x, y, R * 0.075, INK, 0.95 * f)
    }
}

function scroll(g, c, R, o) {
    var dir = o.dir === 0 ? 1 : o.dir, i
    for (i = 0; i < 6; i++) {
        var ph = frac(o.t * 0.8 * dir + i / 6 + hash(i) * 0.1), x = c + (hash(i + 3) - 0.5) * R * 1.4
        var y = c + (ph * 2 - 1) * R * 0.95, half = Math.sqrt(Math.max(0, 1 - Math.pow((y - c) / R, 2))) * R
        if (Math.abs(x - c) > half) x = c + (x > c ? 1 : -1) * half * 0.8
        softE(g, x, y, R * 0.045, R * (0.14 + 0.1 * hash(i + 9)), i % 2 ? o.accent : INK, 0.5 * Math.sin(Math.PI * ph))
    }
}

function complete(g, c, R, o) {
    var tl = o.tl, q = clamp(tl / 0.95, 0, 1)
    if (q < 1) {
        ring(g, c, c, R * (0.4 + 0.95 * easeOut(q)), R * (0.15 + 0.12 * q), mix(o.accent, INK, 0.4), 0.62 * Math.pow(1 - q, 1.3))
        ring(g, c, c, R * (0.3 + 0.8 * easeOut(clamp(q * 1.2, 0, 1))), R * 0.14, VIOLET, 0.26 * (1 - q))
    }
    var p = clamp((tl - 0.22) / 0.5, 0, 1)              // a check mark drawn from light
    var fade = tl < 2.6 ? 1 : 1 - 0.65 * clamp((tl - 2.6) / 1.2, 0, 1)
    if (p > 0) {
        var P = [[-0.36, 0.02], [-0.12, 0.28], [0.38, -0.26]], seg = [Math.hypot(0.24, 0.26), Math.hypot(0.5, 0.54)]
        var L = seg[0] + seg[1], d = p * L, k, n = 30
        for (k = 0; k <= n; k++) {
            var s = k / n * L
            if (s > d) break
            var a = s < seg[0] ? 0 : 1, f = a === 0 ? s / seg[0] : (s - seg[0]) / seg[1]
            var x = P[a][0] + (P[a + 1][0] - P[a][0]) * f, y = P[a][1] + (P[a + 1][1] - P[a][1]) * f
            soft(g, c + x * R * 1.05, c + y * R * 1.05, R * 0.2, o.accent, 0.45 * fade)
            soft(g, c + x * R * 1.05, c + y * R * 1.05, R * 0.085, INK, 0.95 * fade)
        }
    }
}

function fault(g, c, R, o) {
    var t = o.t, tl = o.tl, i
    var fl = 0.5 + 0.5 * Math.sin(t * 23) * Math.sin(t * 6.7)
    var sl = Math.floor(t * 11)
    for (i = 0; i < 3; i++) {                           // glitch slices tear sideways
        if (hash(sl * 3 + i) < 0.35) continue
        var dy = (hash(sl * 7 + i * 5) * 2 - 1) * R * 0.85
        var half = Math.sqrt(Math.max(0, R * R - dy * dy)) * 1.05
        var sh = (hash(sl * 5 + i) - 0.5) * R * 0.5
        softE(g, c + sh, c + dy, half, R * (0.025 + 0.03 * hash(sl + i)), i === 0 ? INK : DANGER, 0.55)
    }
    soft(g, c, c, R * (0.9 + 0.08 * Math.sin(t * 9)), DANGER, 0.05 + 0.12 * fl)
    var q = clamp(tl / 0.7, 0, 1)
    if (q < 1) ring(g, c, c, R * (0.45 + 0.9 * easeOut(q)), R * 0.3, DANGER, 0.34 * Math.pow(1 - q, 1.5))   // a pulse of light, wide and faint so it never reads as an outline
}

function countdown(g, c, R, o) {
    var ex = o.extra || {}, total = ex.cdTotal > 0 ? ex.cdTotal : 60, left = ex.cdLeft !== undefined ? ex.cdLeft : total * 0.6
    var f = clamp(left / total, 0, 1), n = 56, i
    var col = f < 0.2 ? mix(o.accent, AMBER, clamp((0.2 - f) / 0.1, 0, 1)) : o.accent
    // a glowing heart that ticks once a second: each tick sends a soft ripple out from the core
    var u = o.reduced ? 0.3 : 1 - (left - Math.floor(left))
    soft(g, c, c, R * 0.62, col, 0.30 + 0.16 * (1 - u))
    soft(g, c, c, R * 0.26, INK, 0.55 + 0.25 * (1 - u))
    if (!o.reduced) ring(g, c, c, R * (0.25 + 0.5 * easeOut(u)), R * 0.2, col, 0.26 * (1 - u))
    for (i = 0; i < n; i++) {                           // a dotted rim of light that drains clockwise
        var u = i / n
        if (u > f) break
        var a = -Math.PI / 2 + u * TAU
        var head = f - u < 0.04
        soft(g, c + Math.cos(a) * R * 1.0, c + Math.sin(a) * R * 1.0, R * (head ? 0.1 : 0.05), head ? INK : col, head ? 0.9 : 0.5)
    }
}

function ready(g, c, R, o) {                            // one slow firefly, so idle is alive but quiet
    var a = o.t * 0.5, x = c + Math.cos(a) * R * 1.12, y = c + Math.sin(a * 1.0) * R * 0.5 * 1.12
    soft(g, x, y, R * 0.09, INK, 0.5); soft(g, x, y, R * 0.22, o.accent, 0.12)
}

function wake(g, c, R, o) {
    var q = clamp(o.tl / 1.1, 0, 1)
    if (q < 1) ring(g, c, c, R * (0.3 + 1.2 * easeOut(q)), R * 0.08, o.id === "ignition" ? AMBER : o.accent, 0.6 * (1 - q))
}

var SIGNATURE = {
    listening: listening, userspeaking: listening, speaking: speaking, thinking: thinking, screenshot: screenshot,
    click: click, type: typing, scroll: scroll, complete: complete, fault: fault,
    ready: ready, waking: wake, ignition: wake
}

function hasSignature(id) { return SIGNATURE[id] !== undefined }

function paintSignature(g, c, R, o) {
    var f = SIGNATURE[o.id]
    if (f) f(g, c, R, o)
}
