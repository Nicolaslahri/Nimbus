.pragma library
// Nimbus original scene (not from jarvis-arc): "eq", music is playing.
// A ring of 120 beads, 12 spectrum bands around it. Each band pushes its beads outward
// (attack 140 ms, release 260 ms), a kick pops the whole ring and flashes the core.
//
// Audio in:  prepare()'s `audio` is {rms, bass, mid, high}. Optional extras a caller may add:
//   audio.bands  array of 12 floats 0..1 (real spectrum, used as is)
//   audio.kick   true on the frame a beat lands (otherwise detected from a bass onset)
//   audio.paused true while paused or seeking (ring relaxes to rest over 420 ms)
// No audio at all: a slow synthetic travelling wave (peak 0.34) keeps the ring alive.
// Small view: if the caller sets S.orb = true (44 px orb) the 12 bands collapse to 4.

var id = "eq"
var title = "MUSIC"
var subtitle = "Music is playing"
var mark = null

var params = {
    spin: 0.1, curve: 1, brightnessRate: 22, spring: 2.6, width: 2.8, stretch: 64,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

var NB = 12
var R0 = 0.55            // rest radius (fraction of RING)
var RSPAN = 0.28         // extra radius at full band
var RING = 150           // view units for fraction 1.0 (RSAFE is 162)
var KICK_SCALE = 0.06
var KICK_DECAY = 0.26
var KICK_FLASH = 0.09
var TAU_ATTACK = 0.140 / 3
var TAU_RELEASE = 0.260 / 3
var TAU_RELAX = 0.420 / 3

function enter(S, ctx) {
    var st = ctx.st
    st.B = []; st.T = []
    for (var k = 0; k < NB; k++) { st.B.push(0); st.T.push(0) }
    st.level = 0; st.kickT = 9; st.cool = 0; st.avgBass = 0; st.liveHold = 0; st.rot = 0
    st.prevPaused = false; st.rest = 0
}

function lerp(a, b, t) { return a + (b - a) * t }

function targetBands(S, ctx, st, audio, t) {
    var h = ctx.h, k, f, base, T = st.T
    if (audio && audio.bands && audio.bands.length >= NB) {
        for (k = 0; k < NB; k++) T[k] = Math.max(0, Math.min(1, audio.bands[k]))
        return true
    }
    var live = audio && (audio.rms > 0.02 || audio.bass > 0.02 || audio.mid > 0.02 || audio.high > 0.02)
    if (live) st.liveHold = 0.5
    var bass, mid, high, gain
    if (st.liveHold <= 0 || !audio) {
        // no audio: a slow synthetic travelling wave (about 0.34 peak, 2 to 3 lobes) so the ring reads as music, not as a still ring
        for (k = 0; k < NB; k++)
            T[k] = 0.34 * (0.5 + 0.5 * Math.sin(1.4 * t + k * 1.05)) * (0.6 + 0.4 * Math.sin(2.1 * t + k * 2.3 + 1))
        return false
    }
    bass = audio.bass; mid = audio.mid; high = audio.high; gain = 1.3
    for (k = 0; k < NB; k++) {
        f = k / (NB - 1)
        base = f < 0.5 ? lerp(bass, mid, f * 2) : lerp(mid, high, (f - 0.5) * 2)
        var det = 0.25 + 1.5 * h.vnoise(k * 2.3 + t * 6.5)       // per-band detail: the bass/mid/high split alone gives a nearly round ring
        T[k] = Math.max(0, Math.min(1, base * gain * det))
    }
    return st.liveHold > 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t, k
    if (!st.B) enter(S, ctx)
    if (st.liveHold > 0) st.liveHold -= dt
    var paused = !!(audio && audio.paused)
    var live = targetBands(S, ctx, st, audio, t)

    // band envelopes: 140 ms attack, 260 ms release, 420 ms relax when paused/seeking
    var aA = 1 - Math.exp(-dt / TAU_ATTACK), aR = 1 - Math.exp(-dt / TAU_RELEASE), aP = 1 - Math.exp(-dt / TAU_RELAX)
    var sum = 0
    for (k = 0; k < NB; k++) {
        var tg = paused ? 0 : st.T[k], c = st.B[k]
        c += (tg - c) * (paused ? aP : (tg > c ? aA : aR))
        st.B[k] = c; sum += c
    }
    st.level = sum / NB

    // kick: external flag, or a bass onset over its slow average
    st.kickT += dt; st.cool -= dt
    var bass = audio ? audio.bass : 0
    st.avgBass += (bass - st.avgBass) * (1 - Math.exp(-dt / 0.3))
    var hit = !paused && ((audio && audio.kick) || (live && bass > 0.3 && bass > st.avgBass + 0.14))
    if (hit && st.cool <= 0) {
        st.cool = 0.18; st.kickT = 0
        ctx.flash(0.9, 0.15)
    }
    st.kickEnv = Math.max(0, 1 - st.kickT / KICK_DECAY)
    st.kickEnv *= st.kickEnv                                  // eased decay of the +0.06 ring scale
    st.flash = Math.max(0, 1 - st.kickT / KICK_FLASH)         // 90 ms core flash

    st.rot += dt * (0.05 + 0.12 * st.level)

    var rm = RING * (R0 + RSPAN * st.level + KICK_SCALE * st.kickEnv)
    ctx.core({ r: 12 + 16 * st.level + 8 * st.flash, i: 0.25 + 0.55 * st.level + 0.7 * st.flash })
    // thin halo ring just outside the beads, rides the same radius
    ctx.arc(0, true, { r: Math.min(164, rm + 14 + 8 * st.kickEnv), spd: 0.5, span: h.TAU, a: 0.16 + 0.22 * st.level + 0.3 * st.kickEnv, head: 0, mix: 0.35, w: 1.2 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, u = i / h.N
    var a = h.TAU * u - h.PI / 2 + st.rot
    var kf = NB * u, k = Math.floor(kf), fr = kf - k, B = st.B
    var bv
    if (S.reduced) {
        out.x = RING * (R0 + 0.05 * Math.cos(3 * h.TAU * u)) * Math.cos(a)
        out.y = RING * (R0 + 0.05 * Math.cos(3 * h.TAU * u)) * Math.sin(a)
        out.z = 0; out.b = 0.8; out.s = 1; out.heat = 0; out.mix = 0.15 + 0.15 * Math.cos(3 * h.TAU * u); out.seg = 0.9
        return
    }
    if (S.orb) {
        // 4 coarse bands: average each group of 3, smooth across group edges
        var g = 4 * u, gi = Math.floor(g) % 4, gf = g - Math.floor(g)
        var v0 = (B[3 * gi] + B[3 * gi + 1] + B[3 * gi + 2]) / 3
        var pj = (gi + 3) % 4, nj = (gi + 1) % 4
        var vp = (B[3 * pj] + B[3 * pj + 1] + B[3 * pj + 2]) / 3, vn = (B[3 * nj] + B[3 * nj + 1] + B[3 * nj + 2]) / 3
        bv = v0 + (vp - v0) * 0.5 * h.sstep(0.35, 0, gf) + (vn - v0) * 0.5 * h.sstep(0.65, 1, gf)
    } else {
        k = k % NB
        bv = B[k]
        // soften the step between neighbouring bands near the edges
        bv += (B[(k + NB - 1) % NB] - bv) * 0.5 * h.sstep(0.3, 0, fr)
        bv += (B[(k + 1) % NB] - bv) * 0.5 * h.sstep(0.7, 1, fr)
    }
    var r = RING * (R0 + RSPAN * bv + KICK_SCALE * st.kickEnv)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = 9 * bv * Math.sin(3 * a + S.t * 1.3)
    out.b = (0.5 + 0.5 * bv) * 1.35 * (1 + 0.5 * st.kickEnv)
    out.s = 1.1 + 0.8 * bv
    out.heat = 0.9 * st.kickEnv
    out.mix = h.sstep(0.45, 0.9, bv)
    out.seg = 0.9
    if (S.orb) { out.b *= 1.4; out.s *= 1.25 }
}
