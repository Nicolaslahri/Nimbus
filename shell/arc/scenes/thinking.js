.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: Thinking formation). Reference scene for the Nimbus arc engine.
//
// Also reused for reconnecting and switching: those files .import this one and call build(). The firmware
// gives all three the same enter/prepare/node (Filament::enterThinking/preThinking/nodeThinking) and only
// the form row (spin, spring, palette) differs.

var id = "thinking"
var title = "THINKING"
var subtitle = "Working on it"
var mark = null

var params = {
    spin: 0.3, curve: 1, brightnessRate: 16, spring: 1, width: 2.4, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "violet" },
    hold: 0
}

function gauss(d) { return Math.exp(-d * d / 0.0011) }

// Factory: returns {enter, prepare, node} for the Thinking knot. opts.sparkGap overrides the 0.14 s spark period.
function build(opts) {
    var sparkGap = (opts && opts.sparkGap) || 0.14

    function enter(S, ctx) {
        ctx.st.sparkClock = 0
    }

    function prepare(S, ctx, dt, audio) {
        var h = ctx.h, st = ctx.st, t = S.t
        st.flow = 0.05 * t
        st.kz = 0.28 * t
        st.kx = 0.55 + 0.22 * Math.sin(0.43 * t)
        st.ky = 0.4 * Math.sin(0.31 * t)
        st.p0 = (0.31 * t) % 1
        st.p1 = 1 - (0.23 * t) % 1
        st.p2 = (0.17 * t + 0.4) % 1

        st.sparkClock = (st.sparkClock || 0) + dt
        if (st.sparkClock > sparkGap && S.tl > 0.7) {
            st.sparkClock = 0
            var i = ctx.rnd(h.N), j = (i + 60 + ctx.rnd(7) - 3 + h.N) % h.N
            // firmware measures the simulated (x, y) positions, not the projected ones
            var ddx = ctx.beadX(i) - ctx.beadX(j), ddy = ctx.beadY(i) - ctx.beadY(j)
            if (Math.sqrt(ddx * ddx + ddy * ddy) < 96) ctx.spark(i, j, 0.18)
        }

        ctx.core({ r: 24, i: 0.5 + 0.32 * h.vnoise(6 * t) })
        ctx.arc(0, false, { r: 146, tx: 1.05, tz: 0.6, spd: 1.5, span: 1.7, a: 0.62, head: 1, mix: 0.2, w: 2 })
        ctx.arc(1, false, { r: 154, tx: -0.95, tz: -0.9, spd: -1.15, span: 1.2, a: 0.52, head: 0.9, mix: 0.8, w: 2 })
        ctx.arc(2, true,  { r: 165, spd: 2.4, span: 0.8, a: 0.46, head: 0.8 })
    }

    function node(i, S, ctx, out) {
        var h = ctx.h, st = ctx.st, u = i / h.N
        var tt = h.TAU * (u + st.flow), c3 = Math.cos(3 * tt), r = 70 + 34 * c3
        out.x = r * Math.cos(2 * tt)
        out.y = r * Math.sin(2 * tt)
        out.z = 54 * Math.sin(3 * tt)
        ctx.rZ(out, st.kz); ctx.rX(out, st.kx); ctx.rY(out, st.ky)
        var p = Math.min(1.2, gauss(h.wrapd(u, st.p0)) + gauss(h.wrapd(u, st.p1)) + gauss(h.wrapd(u, st.p2)))
        out.b = 0.74 + 1.15 * p
        out.heat = p
        out.s = 0.9 + 0.6 * p
        out.mix = (0.5 - 0.5 * c3) * 0.85
        out.seg = 0.9
    }

    return { enter: enter, prepare: prepare, node: node }
}

var _knot = build()
var enter = _knot.enter
var prepare = _knot.prepare
var node = _knot.node
