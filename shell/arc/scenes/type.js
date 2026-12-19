.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (firmware/main/arc_filament.cpp: enterType / preType / nodeType).
//
// A simulated keystroke clock drops a 4-bead "rune" per key beside the pointer (14 slots, newest
// pops forward and brightest, older ones fade), 44 beads stream in along a 3D bezier from far
// behind the screen into the cursor, 6 beads form the text caret, 14 a baseline. Spring 2.6 keeps
// it snappy. Typed-text ticks on the bezel live in TypeMark.qml.

var id = "type"
var title = "TYPE"
var subtitle = "Typing"
var mark = "TypeMark.qml"

var params = {
    spin: 0, curve: 0.2, brightnessRate: 18, spring: 2.6, width: 2, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 850
}

function enter(S, ctx) {
    var st = ctx.st
    st.keystroke = 0
    st.next = 0.12
    st.kf = 0
    st.newKey = false
    st.runeDir = 1
    st.phases = []
    for (var j = 0; j < 44; j++) st.phases.push(0)
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    st.newKey = false
    while (S.tl >= st.next) {
        st.keystroke++
        st.newKey = true
        var gap = 0.08 + 0.09 * h.hash(st.keystroke * 13 + 1)
        if (h.hash(st.keystroke * 29 + 3) < 0.18) gap += 0.2
        st.next += gap
        st.kf = 1
        ctx.flash(0.55, 0)
    }
    st.kf *= Math.exp(-dt * 9)
    st.runeDir = S.px > 0 ? -1 : 1
    ctx.core({ x: S.px, y: S.py, r: 17, i: 0.36 })
    ctx.frame({ hw: h.SCR_HW, hh: h.SCR_HH, a: 0.56, rx: 0, ry: 0 })
    var pr = Math.sqrt(S.px * S.px + S.py * S.py)
    ctx.arc(1, true, { r: 163, pha: Math.atan2(S.py, S.px) - 0.2, span: 0.4,
                       a: 0.62 * Math.min(1, pr / 24), w: 2.4 })
    ctx.arc(2, true, { r: 168, spd: 0.25, a: 0.22, dash: 1, mix: 1 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var px = S.px, py = S.py, q, vis
    if (i < 56) {
        var grp = i >> 2
        q = i & 3
        var slot = (((st.keystroke - grp) % 14) + 14) % 14
        var g = st.keystroke - slot
        var cx = px + st.runeDir * (11 + slot * 13)
        var space = h.hash(g * 91 + 5) < 0.14
        vis = Math.abs(cx) < h.SCR_HW - 3 ? 1 : 0
        var hx = Math.floor(h.h2(g, q * 2) * 3) - 1
        var hy = q === 0 ? -1 : (q === 3 ? 1 : Math.floor(h.h2(g, q * 2 + 1) * 3) - 1)
        out.x = cx + hx * 4.3
        out.y = py + hy * 8.5
        out.z = slot === 0 ? 34 * st.kf : 0
        out.b = space ? 0 : vis * (slot === 0 ? 1.7 : 0.2 + 1.1 * Math.pow(1 - slot / 14, 0.8))
        out.heat = slot === 0 ? st.kf : 0
        out.seg = q < 3 && !space ? 0.95 * vis : 0
        out.tp = st.newKey && slot === 0
        out.s = 0.8
    } else if (i < 100) {
        var j = i - 56
        var ph = S.t * 0.45
        var s = (j / 44 + ph) % 1
        var sn = ((j + 1) / 44 + ph) % 1
        var sd = px > 0 ? -1 : 1
        out.x = h.bez(s, sd * 46, sd * 128, px - sd * 26, px + 1)
        out.y = h.bez(s, 52, -58, py - 84, py - 2)
        out.z = h.bez(s, -330, -210, -56, 0)
        out.b = h.sstep(0, 0.08, s) * (1 - h.sstep(0.94, 1, s)) * (1.3 + 0.5 * s)
        out.s = 1 + 0.5 * s
        out.mix = 1
        out.heat = 0.5 * s * s
        out.seg = j < 43 && sn > s ? 0.8 : 0
        out.tp = s < st.phases[j] - 0.5
        st.phases[j] = s
    } else if (i < 106) {
        q = i - 100
        out.x = px
        out.y = py - 14 + q * 5.6
        out.z = 0
        out.b = 1.1 + 0.8 * st.kf
        out.heat = 0.35 + 0.65 * st.kf
        out.seg = q < 5 ? 1 : 0
        out.s = 0.8
    } else {
        q = i - 106
        out.x = px + st.runeDir * (q * 15 - 8)
        out.y = py + 16
        out.z = 0
        vis = Math.abs(out.x) < h.SCR_HW - 3 ? 1 : 0
        out.b = 0.36 * vis
        out.s = 0.6
        out.seg = q < 13 && Math.abs(out.x + st.runeDir * 15) < h.SCR_HW - 3 ? 0.34 : 0
    }
}
