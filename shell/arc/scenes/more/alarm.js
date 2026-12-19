.pragma library
// Nimbus original (MIT), built on the arc engine ported from jarvis-arc (MIT) by Tomasz Kasperczyk.
//
// "alarm": a reminder or alarm fires. A ring (r = 0.5 of the view) is struck like a bell: it rings
// with a damped oscillation while three echo rings expand outward and fade, repeating every 1.5 s.
// Amber ring, ink core. 44 px orb: ring + first echo + core flash (arcs 2 and 3 are not drawn there).
//
// Inputs (all optional, set by the controller):
//   enter from the countdown scene   -> the engine's scene switch; ring snaps in over 160 ms + flash
//   inp.ackAt (engine clock, > enter) -> acknowledged. inp.dir >= 0: dismiss, relax to idle in 420 ms.
//                                       inp.dir < 0: snooze, ring shrinks back toward the countdown.
//   S.reduced                        -> static amber ring with 3 ticks at 0/120/240 degrees.
//
// Registration (one line each, in ArcScenes.js or any loader that calls entry()):
//   .import "scenes/more/alarm.js" as SmAlarm       entry(<index>, SmAlarm)

var id = "alarm"
var title = "ALARM"
var subtitle = "Reminder"
var mark = null

var params = {
    spin: 0, curve: 0.6, brightnessRate: 24, spring: 3.2, width: 2.3, stretch: 92,
    palette: { a: "amber", b: "amber", hot: "ink", deep: "amber", accent: "amber" },
    hold: 0
}

var R0 = 79            // ring radius = 0.5 of the 158-unit view radius
var U = 158            // full view radius, echoes end here
var PERIOD = 1.5       // seconds between strikes
var ECHO_GAP = 0.22
var ECHO_LIFE = 0.9
var NMAIN = 48, NECHO = 24, NTICK = 5

function enter(S, ctx) {
    ctx.st.cyc = 0
    ctx.flash(1.0, 0)
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, inp = ctx.inp
    var k

    if (S.reduced) {
        st.rm = R0
        ctx.core({ r: 12, i: 0.7 })
        ctx.arc(0, false, { r: R0, tx: 0, tz: 0, spd: 0, span: h.TAU, a: 1.1, head: 0, mix: 0, w: 2.4, rate: 60 })
        return
    }

    // acknowledgement: dismiss (relax) or snooze (shrink); the strike clock freezes while it plays
    var tl = S.tl
    var acked = inp.ackAt > S.t - tl + 0.001 && inp.ackAt <= S.t
    var rel = acked ? h.clamp((S.t - inp.ackAt) / 0.42) : 0
    var snooze = acked && inp.dir < 0
    if (acked) tl = inp.ackAt - (S.t - S.tl)
    st.rel = rel

    var c = Math.floor(tl / PERIOD), tc = tl - c * PERIOD
    if (c !== st.cyc) {
        st.cyc = c
        ctx.flash(0.8, 0)
        ctx.kick(0, 0, 16)
    }
    st.tc = tc

    // ring: snap-in on enter, then damped oscillation after every strike
    var sn = h.easeOut(S.tl / 0.16)
    var wob = 0.07 * Math.exp(-tc / 0.38) * Math.sin(h.TAU * tc / 0.11) * (1 - rel)
    var shrink = snooze ? 1 - 0.58 * h.easeIO(rel) : 1
    st.rm = R0 * (0.6 + 0.4 * sn) * (1 + wob) * shrink
    st.pk = Math.exp(-tc / 0.25) * (1 - rel)

    var fade = 1 - rel * (snooze ? 0.55 : 0.4)
    ctx.arc(0, false, { r: st.rm, tx: 0, tz: 0, spd: 0, span: h.TAU, a: (0.3 + 0.7 * sn) * 1.25 * fade, head: 0, mix: 0, w: 2.4, rate: 60 })

    // echoes
    if (!st.e) st.e = [{}, {}, {}]
    for (k = 0; k < 3; k++) {
        var te = tc - ECHO_GAP * k, e = st.e[k]
        if (te >= 0 && te < ECHO_LIFE && rel < 1) {
            var p = te / ECHO_LIFE
            var al = (1 - p) * Math.min(1, te / 0.03) * (1 - rel)
            e.on = true; e.p = p; e.a = al
            e.r = (R0 + (U - R0) * h.easeOut(p)) * (snooze ? shrink : 1)
            ctx.arc(1 + k, false, { r: e.r, tx: 0, tz: 0, spd: 0, span: h.TAU, a: 1.5 * al, head: 0, mix: 0.25, w: 2.2 - 0.9 * p, rate: 60 })
        } else {
            e.on = false; e.a = 0; e.p = 1; e.r = R0
        }
    }

    // core flash on every strike
    ctx.core({ r: 13 + 9 * Math.exp(-tc / 0.2), i: 0.45 + 0.5 * Math.exp(-tc / 0.2) })

    // 24 rays burst at the start of each strike (view only draws them at full size)
    if (tc < 0.3) {
        var q = tc / 0.3, ra = 1.15 * (1 - q) * (1 - rel)
        for (k = 0; k < 24; k++) {
            var len = (k % 2 ? 18 : 40) * h.easeOut(q)
            ctx.ray(k, R0 + 8 + 10 * q, R0 + 8 + 10 * q + len, ra)
        }
    }
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, a, r

    if (S.reduced) {
        if (i < NMAIN) {
            a = h.TAU * i / (NMAIN - 1) - h.PI / 2
            out.x = R0 * Math.cos(a); out.y = R0 * Math.sin(a)
            out.b = 0.85; out.s = 1; out.seg = i < NMAIN - 1 ? 0.85 : 0
        } else if (i < NMAIN + 3 * NTICK) {
            var g = Math.floor((i - NMAIN) / NTICK), q = ((i - NMAIN) % NTICK) / (NTICK - 1)
            a = g * h.TAU / 3 - h.PI / 2
            r = R0 - 14 + 30 * q
            out.x = r * Math.cos(a); out.y = r * Math.sin(a)
            out.b = 1.3; out.s = 1.15; out.heat = 0.8; out.seg = q < 1 ? 0.9 : 0
        } else {
            out.x = R0; out.y = 0; out.b = 0; out.seg = 0
        }
        return
    }

    var rm = st.rm !== undefined ? st.rm : R0
    if (i < NMAIN) {
        var u = i / (NMAIN - 1)
        a = h.TAU * u - h.PI / 2
        out.x = rm * Math.cos(a); out.y = rm * Math.sin(a)
        var pk = st.pk || 0
        var run = 0.35 * h.pulse(u, (0.55 * S.tl) % 1, 0.004)
        out.b = (0.7 + 0.95 * pk + run) * (1 - 0.35 * (st.rel || 0))
        out.heat = Math.min(1, 0.85 * pk + run)
        out.s = 0.95 + 0.4 * pk
        out.seg = i < NMAIN - 1 ? 0.85 : 0
        return
    }
    var gi = Math.floor((i - NMAIN) / NECHO)
    if (gi > 2) { out.x = rm; out.y = 0; out.b = 0; out.seg = 0; return }
    var j = (i - NMAIN) % NECHO
    var e = st.e ? st.e[gi] : null
    a = h.TAU * j / (NECHO - 1) - h.PI / 2 + gi * 0.45
    r = e ? e.r : R0
    out.x = r * Math.cos(a); out.y = r * Math.sin(a)
    if (e && e.on) {
        out.b = 1.3 * Math.pow(e.a, 1.0)
        out.s = 0.9 + 0.2 * (1 - e.p)
        out.heat = 0.3 * e.a
        out.seg = j < NECHO - 1 ? 0.75 * e.a : 0
    } else {
        out.b = 0; out.seg = 0
    }
}
