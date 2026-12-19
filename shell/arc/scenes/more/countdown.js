.pragma library
// New Nimbus scene (not from jarvis-arc): "countdown", for a pending Scheduler job or a running timer.
// Same engine and visual language as the ported scenes; written for Nimbus, MIT.
//
// What it shows: a ring of 120 beads at r = 0.62 of the round view. Beads u < f are lit, the rest
// are a dim track, so the ring drains clockwise from 12 o'clock. One arc (span 0.18 TAU) trails the
// bright head, the head pulses on a 900 ms loop, f is smoothed over 160 ms. Cyan, and under 60 s it
// crossfades to amber over 420 ms. In the last 10 s the ring shrinks 0.62 -> 0.54 and the heart beats
// once a second (+25% radius, 160 ms OutCubic up, 260 ms down). At 0: 260 ms flash, then the
// controller morphs to the alarm scene. The m:ss label is the mark overlay (360 px only).
//
// INPUTS (engine `inp`, plain properties, set by whoever wires this scene; see README note below)
//   inp.cdLeft   seconds left, a number. Fractional is best; whole seconds also work (the scene
//                interpolates between steps so the beat and the head still move smoothly; set
//                inp.cdPaused = true to stop that glide while a timer is paused).
//   inp.cdTotal  total seconds of the timer (> 0).
//   When either is missing the scene runs a self-playing demo (75 s timer at 5x speed, loops), so the
//   render tool and a gallery show the whole story without any wiring.
// OUTPUTS (written back to `inp` for the overlay): inp.cdLabel "m:ss", inp.cdAmber 0..1.
//
// WIRING (the only two shared edits an integrator needs, intentionally not made here):
//   ArcScenes.js:   .import "scenes/more/countdown.js" as M01      and      entry(26, M01)
//   ArcView.qml:    add `property real countdownLeft: -1`, `property real countdownTotal: 0` and in
//                   onPaint `inp.cdLeft = root.countdownLeft; inp.cdTotal = root.countdownTotal`.
//   ArcController:  scene "countdown" while a job is pending / a timer runs, "alarm" when it ends.
// Reduced motion: the engine freezes the clocks; bump `seq` once a second to re-draw the static ring.
//
// Note on `this`: the engine calls prepare/enter as methods of the registry entry, so `this.paletteRGB`
// is the live palette the engine eases toward. That is how the amber crossfade reaches the heart, the
// arcs and the beads with one writer. It is optional: without it the scene stays cyan.

.import "../../ArcPalette.js" as P

var id = "countdown"
var title = "COUNTDOWN"
var subtitle = "Timer running"
var mark = "more/countdownMark.qml"

var params = {
    spin: 0, curve: 0, brightnessRate: 16, spring: 1.35, width: 2.3, stretch: 64,
    palette: { a: "cyan", b: "cyan", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

// ---- spec numbers
var RING = 0.62, RING_END = 0.54          // fraction of the 180-unit view radius
var SPAN = 0.18                           // head arc, in turns
var HEAD_LOOP = 0.9                       // s
var SMOOTH = 0.16                         // s, time constant of f
var AMBER_BELOW = 60                      // s
var FADE_AMBER = 0.1                      // s ramp; the engine's own palette (200 ms) and bead (170 ms) easing make it ~0.42 s end to end
var LAST = 10                             // s, shrink + heartbeat window
var BEAT_UP = 0.16, BEAT_DOWN = 0.26, BEAT_GAIN = 0.25
var FLASH = 0.26
var ZR = 70                               // ring depth (brighter, same projected size)
var PROJ = 560 / (560 - ZR)
var DEMO_TOTAL = 75, DEMO_SPEED = 5, DEMO_HOLD = 1.4

var CYAN = P.rgb("cyan"), AMBER = P.rgb("amber")
var DCYAN = P.deepOf("cyan"), DAMBER = P.deepOf("amber")

function lerp(a, b, t) { return a + (b - a) * t }
function clamp(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function sstep(x) { x = clamp(x); return x * x * (3 - 2 * x) }

function paint(self, k) {
    var pr = self && self.paletteRGB
    if (!pr) return
    for (var j = 0; j < 3; j++) {
        var c = lerp(CYAN[j], AMBER[j], k)
        pr.a[j] = c; pr.b[j] = c; pr.accent[j] = c
        pr.deep[j] = lerp(DCYAN[j], DAMBER[j], k)
    }
}

function beat(d) {                         // 0..1, d = s since the second started
    if (d < 0) return 0
    if (d < BEAT_UP) { var q = 1 - d / BEAT_UP; return 1 - q * q * q }
    var y = (d - BEAT_UP) / BEAT_DOWN
    return y >= 1 ? 0 : 1 - sstep(y)
}

function label(left) {
    var s = Math.max(0, Math.ceil(left - 1e-6)), m = Math.floor(s / 60), r = s % 60
    return m + ":" + (r < 10 ? "0" : "") + r
}

// Resolve what the timer says right now: {left, total, demo}.
function readTimer(S, ctx) {
    var inp = ctx.inp, st = ctx.st
    if (typeof inp.cdLeft === "number" && inp.cdTotal > 0 && inp.cdLeft >= 0) {
        if (inp.cdLeft !== st.srcLeft) { st.srcLeft = inp.cdLeft; st.srcT = S.t }
        // whole-second sources glide within the step; fractional sources (and inp.cdPaused) are used as is
        var el = (st.srcLeft % 1 === 0 && !inp.cdPaused) ? Math.min(1, S.t - st.srcT) : 0
        return { left: Math.max(0, st.srcLeft - el), total: inp.cdTotal, demo: false }
    }
    if (S.reduced) return { left: 47, total: DEMO_TOTAL, demo: true }
    var cyc = DEMO_TOTAL / DEMO_SPEED + DEMO_HOLD, tt = S.tl % cyc
    return { left: Math.max(0, DEMO_TOTAL - tt * DEMO_SPEED), total: DEMO_TOTAL, demo: true }
}

function enter(S, ctx) {
    var st = ctx.st
    st.fs = -1; st.amb = -1; st.zeroAt = -1; st.prevLeft = 1e9
    var tm = readTimer(S, ctx)
    st.amb = tm.left < AMBER_BELOW ? 1 : 0
    paint(this, st.amb)
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, inp = ctx.inp, reduced = S.reduced
    var tm = readTimer(S, ctx), left = tm.left
    var f = clamp(left / tm.total)

    // restart (demo loop or a new timer): forget the zero event
    if (left > st.prevLeft + 0.5 && st.zeroAt >= 0) st.zeroAt = -1
    st.prevLeft = left

    // zero event
    var zt = -1
    if (left <= 0 && !reduced) {
        if (st.zeroAt < 0) {
            st.zeroAt = S.t
            ctx.flash(0.9, 0.8)
            ctx.kick(0, 0, 60)
        }
        zt = S.t - st.zeroAt
    }
    var zeroed = zt >= 0
    if (zeroed) f = 1                                     // ring completes as the alarm takes over
    if (st.fs < 0) st.fs = f
    st.fs += (f - st.fs) * h.follow(dt, zeroed ? 24 : 1 / SMOOTH)

    // colour: cyan -> amber under 60 s, linear ramp (the engine adds its own easing on top)
    var ambT = left < AMBER_BELOW ? 1 : 0
    if (reduced) st.amb = ambT
    else st.amb += Math.max(-1, Math.min(1, (ambT - st.amb) * 1e3)) * dt / FADE_AMBER
    st.amb = clamp(st.amb)
    paint(this, sstep(st.amb))

    // radius: 0.62, shrinking to 0.54 over the last 10 s, released outward at zero
    var rf = left >= LAST ? RING : lerp(RING_END, RING, left / LAST)
    if (zeroed) rf = lerp(RING_END, 0.68, h.easeOut(zt / FLASH))
    st.R = 180 * rf / PROJ
    st.phi0 = h.TAU * (1 - st.fs)                         // head, clockwise from 12 o'clock

    // pulse and beat
    var pulse = reduced ? 0.7 : 0.5 - 0.5 * Math.cos(h.TAU * ((S.t / HEAD_LOOP) % 1))
    var env = 0
    if (!reduced && left > 0 && left <= LAST) env = beat(Math.ceil(left) - left)
    st.env = env; st.pulse = pulse

    // outputs for the label overlay
    inp.cdLabel = label(left); inp.cdAmber = sstep(st.amb)

    // heart
    var ci = 0.5 + 0.06 * pulse + 0.6 * env
    var cr = 19 * (1 + BEAT_GAIN * env)
    if (zeroed && zt < FLASH) { ci = 0.4 + 1.1 * (1 - zt / FLASH); cr = 19 * (1 + 0.9 * (1 - zt / FLASH)) }
    ctx.core({ r: cr, i: ci, z: 0 })
    if (!reduced && S.tl > 0.6 && (env > 0 || zeroed)) { ctx.A.core.r = cr; ctx.A.core.i = ci }   // exact beat timing

    // arcs: head trail, lit fill, faint track
    var eHead = st.phi0 - h.PI / 2
    var span = h.TAU * Math.min(SPAN, st.fs)
    var a0 = 0.36 + 0.26 * pulse
    ctx.arc(0, false, { r: st.R, cz: ZR, ph: 0, pha: eHead + span, span: -span, a: a0 * sstep(st.fs * 40),
                        head: 0.95, mix: 0, w: 3, rate: 30 })
    ctx.arc(1, false, { r: st.R, cz: ZR, pha: eHead, span: h.TAU * st.fs, a: 0.26 * sstep(st.fs * 40),
                        head: 0, mix: 0, w: 4.2, rate: 30 })
    ctx.arc(2, false, { r: st.R, cz: ZR, pha: -h.PI / 2, span: h.TAU, a: 0.1, head: 0, mix: 0, w: 1.4, rate: 30 })

    // the bright head dot
    ctx.glint(0, { x: st.R * Math.sin(st.phi0), y: -st.R * Math.cos(st.phi0), z: ZR, r: 8 + 3 * pulse,
                   i: (0.62 + 0.55 * pulse) * sstep(st.fs * 40) })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N
    var phi = h.TAU * (1 - i / N)
    out.x = st.R * Math.sin(phi)
    out.y = -st.R * Math.cos(phi)
    out.z = ZR
    var d = st.fs * N - i                                  // beads behind the head are > 0
    var w = d <= 0 ? 0 : (d >= 1 ? 1 : d)
    var tick = i % 10 === 0
    var tail = d > 0 ? Math.exp(-d / 5) : 0
    out.b = 0.14 + 0.54 * w + (tick ? 0.2 * (1 - w) : 0) + 0.1 * st.env * w
    out.s = (tick ? 1.2 : 0.9) + 0.35 * tail
    out.heat = tail * (0.25 + 0.55 * st.pulse)
    out.mix = 0
    out.seg = 0.32 + 0.62 * w
}
