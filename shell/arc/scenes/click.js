.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (firmware/main/arc_filament.cpp: enterClick / preClick / nodeClick).
//
// Three concentric bead rings (48 / 40 / 32 beads) funnel in from a wide, tilted, perspective
// state onto the pointer, lock on (flash, kick, shake), then re-ping every 1.5 s. Crosshair beams
// run through the pointer, a shockwave ripples out at lock, a bearing tick on the bezel points at
// the target. The pointer target comes from inp.x / inp.y (0..1, centred when never set).

var id = "click"
var title = "CLICK"
var subtitle = "Clicking"
var mark = "ClickMark.qml"

var params = {
    spin: 0, curve: 1, brightnessRate: 14, spring: 1.3, width: 2.1, stretch: 64,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 850
}

function enter(S, ctx) {
    var st = ctx.st
    st.t0 = 0
    st.locked = false
    st.lockAt = -9
    st.tx = ctx.inp.x
    st.ty = ctx.inp.y
    st.acquire = 0; st.glow = 0; st.k = 1; st.wobble = 0; st.cx = 0; st.cy = 0
    // pointer restarts near the centre so the flight onto the target is visible
    S.px *= 0.12
    S.py *= 0.12
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, inp = ctx.inp
    if (st.tx !== inp.x || st.ty !== inp.y) {
        st.tx = inp.x; st.ty = inp.y
        st.t0 = S.tl
        st.locked = false
    }
    var el = S.tl - st.t0
    st.acquire = h.easeIO(el / 0.6)
    st.cx = S.px; st.cy = S.py
    var pr = Math.sqrt(st.cx * st.cx + st.cy * st.cy)
    if (!st.locked && el >= 0.62) {
        st.locked = true
        st.lockAt = S.tl
        ctx.flash(2.2, 1)
        ctx.kick(st.cx, st.cy, 120)
        ctx.shake(1.4)
    } else if (st.locked && S.tl - st.lockAt > 1.5) {
        st.lockAt = S.tl
        ctx.flash(1, 0.4)
        ctx.kick(st.cx, st.cy, 60)
    }
    var since = S.tl - st.lockAt
    st.since = since
    st.glow = Math.exp(-since * 4)
    st.k = 1 + 1.05 * (1 - st.acquire) + 0.14 * st.glow
    st.wobble = 0.34 * (1 - st.acquire)

    ctx.core({ x: st.cx, y: st.cy, r: 15, i: 0.6 })
    ctx.frame({ hw: h.SCR_HW, hh: h.SCR_HH, a: 0.62, rx: 0, ry: 0 })
    ctx.beam(0, { x0: -h.SCR_HW, y0: st.cy, z0: 0, x1: h.SCR_HW, y1: st.cy, z1: 0, a: 0.42 })
    ctx.beam(1, { x0: st.cx, y0: -h.SCR_HH, z0: 0, x1: st.cx, y1: h.SCR_HH, z1: 0, a: 0.42 })
    if (since < 0.6) {
        var q = since / 0.6
        ctx.arc(0, false, { cx: st.cx, cy: st.cy, r: 12 + Math.min(52, 160 - pr) * h.easeOut(q),
                            a: 0.95 * Math.pow(1 - q, 1.4), rate: 40, w: 2 })
    }
    ctx.arc(1, true, { r: 163, pha: Math.atan2(st.cy, st.cx) - 0.26, span: 0.52,
                       a: 0.8 * Math.min(1, pr / 24), w: 2.4 })
    ctx.arc(2, true, { r: 168, spd: -0.3, a: 0.22, dash: 1, mix: 1 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var n, rr, zz, rot, li, ring
    if (i < 48)      { ring = 0; li = i;      n = 48; rr = 40; zz = -56; rot = S.t }
    else if (i < 88) { ring = 1; li = i - 48; n = 40; rr = 26; zz = 0;   rot = -S.t * 1.6 }
    else             { ring = 2; li = i - 88; n = 32; rr = 12; zz = 56;  rot = S.t * 2.4 }
    var a = h.TAU * li / n + rot
    out.x = rr * st.k * Math.cos(a)
    out.y = rr * st.k * Math.sin(a)
    out.z = zz * (0.1 + 1.15 * (1 - st.acquire))
    ctx.rX(out, st.wobble * Math.sin(S.t * 2.9))
    ctx.rY(out, st.wobble * Math.cos(S.t * 2.2))
    out.x += st.cx
    out.y += st.cy
    var m = ring === 0 ? li % 12 : li % 10
    var gap = ring === 0 ? (m === 0 || m === 11) : (ring === 1 ? m === 0 : false)
    out.seg = li < n - 1 && !gap ? 0.9 : 0
    if (li === n - 1 && !gap) { out.xl = i - li; out.xa = 0.9 }
    out.b = 0.8 + 0.22 * ring + 0.7 * st.glow
    out.heat = st.glow * (0.4 + 0.3 * ring)
    out.mix = ring === 1 ? 0.7 : 0
    out.s = ring === 2 ? 0.7 : 0.9
}
