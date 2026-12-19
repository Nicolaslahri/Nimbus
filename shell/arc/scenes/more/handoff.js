.pragma library
// New Nimbus scene (not from the firmware): "handoff" - your turn.
// Nimbus has done what it can and needs the user: a takeover, a pause, an answer, an awaited step.
//
// Formation: a cyan ring (r = 0.6) with a gap at the bottom. One bead detaches through the gap and
// hangs outside the ring at (0, -0.85) in an amber pulse; the two gap edges glow amber and reach
// toward it. When the user acts (ArcView.signalAck) the bead returns and the gap closes.
//
// Bead layout (N = 120):  0..110 ring, from one gap edge round to the other (both edge beads sit on
//                                 multiples of 5, so the 44 px orb, which draws every 5th bead, keeps a
//                                 symmetric gap)
//                         115     the detached node (also a multiple of 5)
//                         116..119 ember halo that trails the node on its way out and orbits it
//                         111..114 unused, parked invisible at the core
//
// Timings (seconds): gap opens 0.42 OutCubic, node leaves 0.60 OutCubic, node pulse 1.4 loop,
// gap breathes +/-6 deg over 3 s. On ack: node returns 0.42, gap closes during the last 0.26.
// Reduced motion: static gap, node outside, no pulse, no breathing, no halo orbit.

var id = "handoff"
var title = "YOUR TURN"
var subtitle = "Over to you"
var mark = null

var params = {
    spin: 0, curve: 0.5, brightnessRate: 12, spring: 1.45, width: 2.3, stretch: 64,
    palette: { a: "cyan", b: "amber", hot: "ink", deep: "cyan", accent: "amber" },
    hold: 0
}

var NR = 111                       // ring beads (0..110)
var NODE = 115                     // detached node bead
var R0 = 86                        // ring radius: 0.6 of a 146 unit (the orb preset scales x1.3, so the node must stay inside 162/1.3)
var ROUT = 112                     // node radius while handed over (0.77; the spec's 0.85 clips at 44 px)
var TAU = Math.PI * 2
var SLOT = TAU / 112               // one ring slot (111 ring beads + the node)
var GCLOSED = 2 * SLOT             // gap that exactly fits the node at home
var GOPEN = 48 * Math.PI / 180
var BREATHE = 6 * Math.PI / 180
var Z = 20

function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
function outCubic(x) { x = clamp01(x); var u = 1 - x; return 1 - u * u * u }

function enter(S, ctx) {
    var st = ctx.st
    st.t0 = S.t
    st.ack = -1
    st.done = false
}

// gap (radians) and node radius as functions of time in the scene, ignoring any ack
function openGap(u, reduced) {
    if (reduced) return GOPEN
    var e = outCubic(u / 0.42)
    return GCLOSED + (GOPEN - GCLOSED) * e + BREATHE * Math.sin(TAU * u / 3) * e
}
function openNode(u, reduced) {
    if (reduced) return ROUT
    return R0 + (ROUT - R0) * outCubic(u / 0.6)
}

// node radius at absolute time T, with the return after an ack taken into account
function nodeRAt(st, T, reduced) {
    if (st.ack >= 0 && T >= st.ack) return R0 + (st.nr0 - R0) * (1 - outCubic((T - st.ack) / 0.42))
    return openNode(T - st.t0, reduced)
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, red = S.reduced
    var u = red ? 99 : S.t - st.t0
    if (st.t0 === undefined) { st.t0 = S.t - S.tl; st.ack = -1 }

    if (st.ack < 0 && !red && ctx.inp.ackAt >= st.t0 && ctx.inp.ackAt <= S.t) {
        st.ack = ctx.inp.ackAt
        var ua = st.ack - st.t0
        st.g0 = openGap(ua, false)
        st.nr0 = openNode(ua, false)
    }

    var G, nodeR, ta = -1
    if (st.ack >= 0) {
        ta = S.t - st.ack
        G = GCLOSED + (st.g0 - GCLOSED) * (1 - outCubic((ta - 0.16) / 0.26))
        nodeR = nodeRAt(st, S.t, red)
    } else {
        G = openGap(u, red)
        nodeR = openNode(u, red)
    }
    st.G = G
    st.nodeR = nodeR
    st.ta = ta
    st.open = clamp01((G - GCLOSED) / (GOPEN * 0.5 - GCLOSED))
    st.out = clamp01((nodeR - R0) / (ROUT - R0))
    st.pulse = (red || st.ack >= 0) ? 0.5 : 0.5 - 0.5 * Math.cos(TAU * u / 1.4)
    st.u = u

    if (st.ack >= 0 && ta >= 0.42 && !st.done) { st.done = true; ctx.flash(0.55, 0) }

    // core: ink heart, breathes with the gap
    var br = (red || st.ack >= 0) ? 0 : Math.sin(TAU * u / 3)
    ctx.core({ r: 14, i: 0.5 + 0.08 * br + (st.done ? 0.08 : 0), z: Z })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, red = S.reduced
    var G = st.G, nodeR = st.nodeR, open = st.open, ret = st.ack >= 0

    if (i < NR) {
        var d = Math.min(i, NR - 1 - i)
        var a = Math.PI / 2 + G / 2 + (TAU - G) * i / (NR - 1)
        out.x = R0 * Math.cos(a); out.y = R0 * Math.sin(a); out.z = Z
        var edge = Math.exp(-d / 2.4) * open
        var shimmer = red ? 0 : 0.07 * Math.sin(TAU * (i / (NR - 1) * 2 - 0.2 * S.t))
        out.b = 1.0 + shimmer + 0.7 * edge
        out.s = 0.95 + 0.7 * edge
        out.mix = clamp(edge * 1.15)
        out.heat = 0.35 * edge
        out.seg = i < NR - 1 ? 0.9 : 0
        // the two gap edges reach for the node (also closes the ring when the node is home)
        if (i === 0 || i === NR - 1) { out.xl = NODE; out.xa = 0.85 }
        return
    }
    if (i === NODE) {
        var bob = (red || ret) ? 0 : 1.4 * Math.sin(TAU * st.u / 3) * st.out
        out.x = 0; out.y = nodeR + bob; out.z = Z
        // pulse 0.6 -> 1.0 of the node's nominal level
        var away = Math.min(1, st.out * 3)           // 0 while home in the ring, 1 once it has left
        out.b = 1.0 + ((0.6 + 0.4 * st.pulse) * 1.8 * (0.55 + 0.45 * away) - 1.0) * away
        out.s = 0.95 + (0.55 + 0.6 * st.pulse * st.out + 0.5 * st.out) * away
        out.mix = clamp(st.out * 4)
        out.heat = 0.08 + 0.2 * st.pulse * st.out
        out.seg = 0
        return
    }
    if (i < 116) { out.x = 0; out.y = 0; out.z = 0; out.b = 0; out.s = 0.5; out.seg = 0; return }
    // ember halo 116..119: trails the node out, then orbits it
    var k = i - 116
    var T = S.t - 0.05 * (k + 1)
    var rr = red ? nodeR : nodeRAt(st, T, red)
    var amp = 4 * st.out * (ret ? Math.max(0, 1 - st.ta / 0.3) : 1)
    var ang = k * TAU / 4 + (red ? 0.4 : 1.1 * S.t)
    out.x = amp * Math.cos(ang); out.y = rr + amp * Math.sin(ang); out.z = Z
    var vis = ret ? Math.max(0, 1 - st.ta / 0.3) : 1
    out.b = (0.05 + 0.5 * st.out * (0.6 + 0.4 * st.pulse)) * vis
    out.s = 0.7
    out.mix = 1
    out.seg = 0
}

function clamp(x) { return x < 0 ? 0 : (x > 1 ? 1 : x) }
