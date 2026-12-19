.pragma library
// Nimbus original scene (not part of jarvis-arc), built on the arc engine. MIT.
//
// "offline": the bridge is disconnected or the network is down, and Nimbus keeps trying to reconnect.
// The ring is broken into 3 arcs of 40 nodes with small gaps. Every 4 s an attempt pulls the arcs together
// (420 ms, OutCubic, with a cyan ripple); while offline it fails and they spring apart (260 ms).
// The first break tints the arc ends danger for 160 ms, fading to dim over 600 ms.
// Reconnected is signalled with inp.ackAt (ArcView.signalAck()): the ring locks, flashes cyan, and stays closed.
//
// Colour: a = cyan (locked ring, ripples), hot = dim (the offline ring is cyan pulled toward dim by heat),
// b = danger (break tint on the arc ends via mix). No other hues.
//
// Wiring (done by the controller, not here): select this scene while the bridge is offline, call signalAck()
// when the connection comes back.

var id = "offline"
var title = "OFFLINE"
var subtitle = "Trying to reconnect"
var mark = null

var params = {
    spin: 0, curve: 1, brightnessRate: 14, spring: 1.15, width: 2.5, stretch: 64,
    palette: { a: "cyan", b: "danger", hot: "dim", deep: "dim", accent: "cyan" },
    hold: 0
}

var TAU = Math.PI * 2
var PER = 40                          // nodes per arc
var R = 104                           // ring radius (0.6 of the 180 half size, minus perspective)
var Z = 50                            // ring depth, keeps beads bright and the ring slightly larger
var GAP = 0.11 * TAU                  // gap between arcs (spec 0.06 TAU; the 44 px orb draws 8 beads per arc, so a gap needs ~2.5 beads to read)
var DRIFT = [0, 0.05, -0.05]          // radial drift amplitude (fraction of R)
var RATE = [0.04, -0.03, 0.02]        // peak arc rotation, laps per second
var AMP = 0.02                        // angular excursion (laps), so the gaps always stay visible
var ATTEMPT = 4.0                     // seconds between reconnect attempts
var PULL = 0.42, HOLD = 0.04, APART = 0.26
var TINT_AT = 0.3                     // beads need ~0.3 s to reach the ring, the break shows after that
var TINT_UP = 0.16, TINT_DOWN = 0.6   // first break tint
var LOCK_FLASH = 0.16

function clamp(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function sstep(a, b, x) { var t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t) }
function easeOut(x) { var q = 1 - clamp(x); return 1 - q * q * q }
function easeIO(x) { x = clamp(x); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
function gauss(d, w) { return Math.exp(-d * d / w) }

function enter(S, ctx) {
    var st = ctx.st
    st.t0 = S.t
    st.attAt = -99          // start of the current/last attempt (scene time)
    st.nextAtt = ATTEMPT
    st.lockAt = -1
    st.pAtLock = 0
    st.sparkClock = 0.6
    st.p = 0
    st.swell = 0
    st.L = 0
}

// Pull amount 0 (apart) .. 1 (closed) for the current attempt.
function pullAt(d) {
    if (d < 0) return 0
    if (d < PULL) return easeOut(d / PULL)
    if (d < PULL + HOLD) return 1
    if (d < PULL + HOLD + APART) return 1 - easeIO((d - PULL - HOLD) / APART)
    return 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, tl = S.tl, inp = ctx.inp
    var reduced = S.reduced
    if (reduced) {
        st.p = 0; st.swell = 0; st.L = 0; st.tint = 0; st.t = 1
        ctx.core({ r: 9, i: 0.2 })
        return
    }
    // reconnected: ack stamped after this scene started
    if (st.lockAt < 0 && inp.ackAt > st.t0) {
        st.lockAt = tl; st.pAtLock = st.p
        ctx.flash(0.85, 0.35)
    }
    var locked = st.lockAt >= 0
    var p, swell = 0
    if (!locked) {
        if (tl >= st.nextAtt) { st.attAt = st.nextAtt; st.nextAtt += ATTEMPT }
        var d = tl - st.attAt
        p = pullAt(d)
        swell = d < 0 ? 0 : Math.sin(Math.PI * clamp(d / (PULL + HOLD + APART))) * (d < PULL + HOLD + APART ? 1 : 0)
        st.d = d
    } else {
        var lk = tl - st.lockAt
        p = st.pAtLock + (1 - st.pAtLock) * easeOut(lk / LOCK_FLASH)
        st.d = -1
    }
    st.p = p; st.swell = swell
    st.L = locked ? sstep(0, 0.16, tl - st.lockAt) : 0
    st.flashL = locked ? 1 - clamp((tl - st.lockAt) / LOCK_FLASH) : 0
    var q = tl - TINT_AT
    st.tint = q < 0 ? 0 : (q < TINT_UP ? q / TINT_UP : 1 - clamp((q - TINT_UP) / TINT_DOWN))
    st.t = S.t

    // core: small and dim, a little restless; lifts on an attempt, steady cyan when locked
    var core = 0.15 + 0.06 * h.vnoise(5 * S.t) + 0.34 * swell + (locked ? 0.3 * st.L : 0)
    ctx.core({ r: 9 + 5 * swell + 4 * st.L, i: core })

    // reconnect-attempt ripple: a faint cyan ring leaves the ring after contact (arc 2 is not drawn on the orb)
    if (!locked && st.d > PULL - 0.02 && st.d < PULL + 0.36) {
        var rp = clamp((st.d - PULL + 0.02) / 0.38)
        ctx.arc(2, false, { r: R + 4 + 18 * easeOut(rp), cz: Z, span: TAU, a: 0.5 * (1 - rp) * (1 - rp), head: 0, w: 1.3, rate: 14 })
    }
    // lock ripple, a bit stronger and wider
    if (locked) {
        var lp = clamp((tl - st.lockAt) / 0.55)
        if (lp < 1) ctx.arc(3, false, { r: R + 4 + 34 * easeOut(lp), cz: Z, span: TAU, a: 0.7 * (1 - lp) * (1 - lp), head: 0, w: 1.6, rate: 14 })
    }

    // sparks try to jump the gaps, never during a pull
    if (!locked && st.p < 0.05) {
        st.sparkClock -= dt
        if (st.sparkClock <= 0) {
            st.sparkClock = 0.8 + 0.9 * ctx.rand()
            var k = ctx.rnd(3)
            ctx.spark(k * PER + PER - 1, ((k + 1) % 3) * PER, 0.13)
        }
    }
}

function node(i, S, ctx, out) {
    var st = ctx.st
    var k = (i / PER) | 0, j = i - k * PER
    var p = st.p || 0, t = S.reduced ? 1 : S.t
    var tl = S.reduced ? 3 : S.tl
    var free = 1 - p

    // angle: arc k occupies a third of the ring minus the gap; gap closes with the pull
    var g = GAP * free
    var span = TAU / 3 - g
    var w = RATE[k] / AMP
    var psi = S.reduced ? 0 : free * TAU * AMP * Math.sin(w * t + 1.7 * k)
    var common = S.reduced ? 0 : TAU * 0.01 * tl
    var th = k * TAU / 3 + g / 2 + span * (j + 0.5) / PER + psi + common
    var rr = R * (1 + (S.reduced ? 0 : DRIFT[k] * Math.sin(0.8 * t + 2.1 * k) * free))
    out.x = rr * Math.cos(th); out.y = rr * Math.sin(th); out.z = Z

    var e = Math.min(j, PER - 1 - j)                       // distance from the nearest arc end
    var endW = Math.exp(-(e * e) / 30)
    var taper = 0.8 + 0.2 * sstep(0, 5, e)
    var L = st.L || 0, swell = st.swell || 0
    var breath = 0.72 + 0.1 * Math.sin(1.3 * t + 2 * k)
    var b = breath * (1 - (1 - taper) * free) + 0.3 * swell
    var heat = 0.86 * (1 - L)
    // first break: arc ends flash danger, then fade to dim
    var tint = S.reduced ? 0 : (st.tint || 0)
    var mix = tint * endW
    heat *= 1 - 0.95 * mix
    b += 1.1 * mix
    if (L > 0 || (st.lockAt >= 0)) {
        var c = gauss(ctx.h.wrapd(i / 120, (0.22 * tl) % 1), 0.004)
        b += 0.45 * L * c + (0.45 + 1.1 * (st.flashL || 0))
        out.s = 1.15 + 0.35 * c * L + 0.5 * (st.flashL || 0)
    } else {
        out.s = 1.15 + 0.25 * swell
    }
    out.b = b
    out.heat = Math.max(0, Math.min(1, heat))
    out.mix = mix
    var closing = sstep(0.85, 1, p)
    out.seg = j === PER - 1 ? 0.85 * closing : 0.85
}
