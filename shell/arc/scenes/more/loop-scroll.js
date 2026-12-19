.pragma library
// New Nimbus scene (not in jarvis-arc): "loop-scroll", a continuous loop is running (scroll, refresh, skip).
// Built on the arc engine in the jarvis-arc visual language (MIT, Tomasz Kasperczyk, see LICENSE-jarvis-arc.md).
//
// Formation: a stadium (two vertical rails at x = +/-0.3 of the scene unit, semicircle ends) closed into one
// 120-node loop, 60 nodes per side. Nodes sit still; the loop "scrolls" because a cyan pulse and a dash pattern travel
// along the curve at 0.25*speed laps/s. Rungs (cross-links between mirrored left/right rail nodes, every 4th node)
// glow as the pulse passes, and one rung flashes for 160 ms on every 1 Hz loops event.
//
// Inputs (all optional, read from ctx.inp):
//   inp.dir        +1 pulse runs down the left rail (scroll down), -1 up. 0/undefined counts as +1.
//   inp.loopSpeed  0.5 .. 2.0 (default 1)
//   inp.loopAt     time stamp of the last 1 Hz loops event; when absent the scene beats by itself at 1 Hz
//
// Wire-up (done by whoever owns the shared registry): ArcScenes.js
//   .import "scenes/more/loop-scroll.js" as M01   and   entry(<next index>, M01)

var id = "loop-scroll"
var title = "LOOP"
var subtitle = "Running on repeat"
var mark = null

var params = {
    spin: 0, curve: 0.8, brightnessRate: 13, spring: 1.7, width: 2.2, stretch: 110,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

// ---------------------------------------------------------------- geometry (module constants)
var N = 120
var TAU = Math.PI * 2
var HALF_W = 56                 // rails at x = +/-56, cap radius = 56
var HALF_H = 106                // top / bottom extent; stays above the host title (starts about 108 below centre)
var CC = HALF_H - HALF_W        // cap centres at y = +/-98
var RAIL = 2 * CC
var CAP = Math.PI * HALF_W      // one semicircle
var PERIM = 2 * RAIL + 2 * CAP
var RING_R = 100
var QA = (CAP / 2) / PERIM      // lap fraction where the left rail starts
var QB = QA + RAIL / PERIM      // ... and where it ends

var SX = [], SY = [], RX = [], RY = []   // stadium and ring target per node
var RUNGS = []                           // left-rail node indices that carry a rung
;(function () {
    var i, s, d, x, y
    for (i = 0; i < N; i++) {
        s = (i + 0.5) / N
        d = s * PERIM
        // path: bottom centre -> left quarter cap -> left rail up -> top cap -> right rail down -> right quarter cap
        if (d < CAP / 2) {
            var f = d / HALF_W
            x = -HALF_W * Math.sin(f); y = CC + HALF_W * Math.cos(f)
        } else if (d < CAP / 2 + RAIL) {
            x = -HALF_W; y = CC - (d - CAP / 2)
        } else if (d < CAP / 2 + RAIL + CAP) {
            var g = (d - CAP / 2 - RAIL) / HALF_W
            x = -HALF_W * Math.cos(g); y = -CC - HALF_W * Math.sin(g)
        } else if (d < CAP / 2 + 2 * RAIL + CAP) {
            x = HALF_W; y = -CC + (d - CAP / 2 - RAIL - CAP)
        } else {
            var q = (d - (CAP / 2 + 2 * RAIL + CAP)) / HALF_W
            x = HALF_W * Math.cos(q); y = CC + HALF_W * Math.sin(q)
        }
        SX.push(x); SY.push(y)
        RX.push(-RING_R * Math.sin(TAU * s)); RY.push(RING_R * Math.cos(TAU * s))
        if (i % 3 === 0 && s > QA + 0.012 && s < QB - 0.012) RUNGS.push(i)
    }
})()

// bright nodes of the reduced-motion still: three on the left rail
var REST = [RUNGS[Math.floor(RUNGS.length / 5)], RUNGS[Math.floor(RUNGS.length / 2)], RUNGS[Math.floor(RUNGS.length * 4 / 5)]]

function enter(S, ctx) {
    var st = ctx.st
    st.ph = 0            // laps
    st.v = 0             // signed laps/s along the path
    st.shape = 1         // +1: pulse head runs along increasing path index
    st.mode = 2          // 0 run, 1 decelerate, 2 accelerate
    st.mt = 0
    st.v0 = 0
    st.key = -1
    st.seq = 0
    st.rung = -1
    st.fl = 0
}

function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function outCubic(x) { var q = 1 - clamp01(x); return 1 - q * q * q }

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, inp = ctx.inp, h = ctx.h
    var spd = inp.loopSpeed !== undefined ? Math.max(0.5, Math.min(2, inp.loopSpeed)) : 1
    var want = (inp.dir < 0) ? 1 : -1       // path index direction: +1 clockwise; scroll "down" = counter-clockwise
    var target = 0.25 * spd * want

    if (S.reduced) {
        st.v = 0; st.fl = 0
        ctx.core({ r: 9, i: 0.34 })
        return
    }
    // ---- phase / reverse state machine
    st.mt += dt
    if (st.mode === 0 && want !== st.shape) { st.mode = 1; st.mt = 0; st.v0 = st.v }
    if (st.mode === 1) {
        var x = clamp01(st.mt / 0.16)
        st.v = st.v0 * (1 - x) * (1 - x)
        if (x >= 1) { st.v = 0; st.shape = want; st.mode = 2; st.mt = 0 }
    } else if (st.mode === 2) {
        st.v = target * outCubic(st.mt / 0.26)
        if (st.mt >= 0.26) st.mode = 0
    } else {
        st.v = target
    }
    st.ph = (st.ph + st.v * dt) % 1
    if (st.ph < 0) st.ph += 1

    // ---- 1 Hz beat flashes one rung for 160 ms
    var key = inp.loopAt !== undefined ? inp.loopAt : Math.floor(S.tl)
    if (key !== st.key) {
        if (st.key !== -1 && S.tl > 0.25) {
            st.rung = RUNGS[(st.seq * 5 + 2) % RUNGS.length]
            st.seq++
            st.fl = 1
        }
        st.key = key
    }
    if (st.fl > 0) st.fl = Math.max(0, st.fl - dt / 0.16)

    ctx.core({ r: 9, i: 0.34 + 0.1 * h.vnoise(3 * S.t) + 0.35 * st.fl })
}

function node(i, S, ctx, out) {
    var st = ctx.st, u = (i + 0.5) / N
    var m = S.reduced ? 1 : outCubic(S.tl / 0.42)
    out.x = RX[i] + (SX[i] - RX[i]) * m
    out.y = RY[i] + (SY[i] - RY[i]) * m
    out.z = 0
    out.seg = 0.95

    if (S.reduced) {
        var lit = (i === REST[0] || i === REST[1] || i === REST[2]) ? 1 : 0
        out.b = 0.42 + 1.0 * lit
        out.heat = 0.5 * lit; out.mix = 0.9 * lit; out.s = 1 + 0.5 * lit
        if (RUNGS.indexOf(i) >= 0) { out.xl = N - 1 - i; out.xa = 0.16 }
        return
    }

    // signed lap distance of this node ahead of the pulse head (positive = on the leading side)
    var sd = (u - st.ph) * st.shape
    sd = sd - Math.floor(sd + 0.5)
    var pulse = sd >= 0 ? Math.exp(-(sd * sd) / 0.0009)               // sharp leading edge (0.06 wide)
                        : 0.85 * Math.exp(sd / 0.085)                 // long soft tail behind
    pulse = pulse > 1 ? 1 : pulse

    // dash pattern: every third drawn node (drawEvery 5 at 44 px) lit, marching with the pulse
    var dv = 0.5 + 0.5 * Math.cos(TAU * (i / 15 - st.ph * N / 15))
    var q = clamp01((dv - 0.4) / 0.6)

    var fl = st.fl * ((i === st.rung || i === N - 1 - st.rung) ? 1 : 0)
    out.b = 0.72 + 0.7 * q + 1.3 * pulse + 0.9 * fl
    out.heat = Math.min(1, 0.45 * pulse * pulse * pulse + 0.7 * fl)
    out.mix = Math.min(1, pulse * 1.05 + fl)
    out.s = 0.92 + 0.5 * pulse + 0.4 * fl

    // rungs: left rail node i <-> mirrored right rail node, glow when the pulse passes
    if (i === st.rung || (i % 3 === 0 && u > QA + 0.012 && u < QB - 0.012)) {
        if (u > QA && u < QB) {
            var up = Math.exp(-(Math.abs(sd) * Math.abs(sd)) / 0.004)
            var ma = clamp01((m - 0.45) / 0.55)
            out.xl = N - 1 - i
            out.xa = ma * (0.45 + 0.6 * up + (i === st.rung ? 1.5 * st.fl : 0))
        }
    }
}
