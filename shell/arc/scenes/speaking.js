.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: Speaking formation, renderer spec 6.9). Audio reactive: S.au.{rms,bass,mid,high} are the
// engine-smoothed levels (rms attack 30 / release 9, bass 14, mid 20, high 28). Nimbus has no TTS audio tap, so the
// controller feeds a synthetic syllable envelope; real FFT bands can replace it without touching this file.
// Arc 3 (the r117 ripple) is left out: Nimbus uses the firmware "Overtake" view, which hides it.

var id = "speaking"
var title = "NIMBUS"
var subtitle = "Nimbus is speaking"
var mark = null

var params = {
    spin: 0.36, curve: 1, brightnessRate: 22, spring: 1.6, width: 1.9, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, t = S.t, au = S.au
    var rms = au.rms, bass = au.bass, mid = au.mid, high = au.high
    ctx.core({ r: 26 + 26 * rms, i: 0.8 + 1.4 * rms, streak: 0.22 + 0.9 * rms })
    // full-circle rim arcs whose radius ripples with a band (lobes 3/5/9 per the engine's WK table)
    ctx.arc(0, true, { r: 134, a: 0.18 + 0.6 * bass, amp: 1.5 + 9 * bass, wspd: 2.2,  mix: 0.1, w: 1.8, rate: 16 })
    ctx.arc(1, true, { r: 148, a: 0.13 + 0.55 * mid,  amp: 1 + 6.5 * mid,  wspd: -3.1, mix: 0.5, w: 1.5, rate: 16 })
    ctx.arc(2, true, { r: 161, a: 0.1 + 0.5 * high,   amp: 0.8 + 4.5 * high, wspd: 4.3, mix: 0.9, w: 1.3, rate: 16 })
    var lim = 100 + 10 * bass, bands = [bass, mid, high, rms]
    for (var j = 0; j < 24; j++) {
        var bd = bands[j & 3] * (0.5 + 0.9 * h.vnoise(9 * t + 3.1 * j))
        ctx.ray(j, lim, lim + 3 + 26 * bd, 0.1 + 0.75 * bd)
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, t = S.t, au = S.au
    var rms = au.rms, bass = au.bass, mid = au.mid, high = au.high
    if (i < 84) {
        // outer audio sphere: 12 meridians x 7 rows, radius wobbles with each band
        var th = h.TAU * i / 12 + S.yaw
        var ph = -1.33 + 2.66 * (i + 0.5) / 84
        var wv = Math.sin(4 * ph - 7.5 * t)
        ctx.sph(out, 88 * (1 + 0.12 * bass + 0.2 * mid * wv + 0.13 * high * Math.sin(5 * th + 12 * t)), th, ph)
        out.b = 0.66 + 0.9 * rms + 0.5 * mid * Math.max(0, wv)
        out.heat = 0.25 * rms + 0.5 * high * h.h2(i, Math.floor(20 * t))
        out.mix = 0.12
        out.seg = i < 83 ? 0.5 : 0
        out.xl = i + 12 < 84 ? i + 12 : -1
        out.xa = 0.24
        out.spoke = i % 6 === 0 ? 0.06 + 0.24 * rms : 0
    } else {
        // inner 36-bead core sphere, counter-rotating, swells with the voice
        var li = i - 84
        ctx.sph(out, 38 * (1 + 0.55 * rms + 0.2 * bass), h.TAU * li / 12 - 1.7 * S.yaw, -1.2 + 2.4 * (li + 0.5) / 36)
        out.b = 0.9 + rms
        out.heat = 0.45 + 0.5 * rms
        out.mix = 0.85
        out.s = 0.8
        out.seg = li < 35 ? 0.7 : 0
        out.xl = li + 12 < 36 ? i + 12 : -1
        out.xa = 0.3
        out.spoke = (li & 1) ? 0.22 + 0.5 * rms : 0
    }
    ctx.rX(out, 0.3)
}
