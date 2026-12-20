.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: enterShortcut / preShortcut / nodeShortcut).
//
// Two (or three) bead spheres are key caps: modifier groups rise first, then the last group (the key)
// is struck, pulls towards the others, bonds, and a flash plus lightning sparks fire. 1.9 s cycle.
// Overlay: ShortcutMark.qml (key chord pulse).

var id = "shortcut"
var title = "SHORTCUT"
var subtitle = "Pressing keys"
var mark = "ShortcutMark.qml"

var params = {
    spin: 0, curve: 1, brightnessRate: 12, spring: 1.2, width: 1.7, stretch: 240,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 850
}

var TT = 1.9

function enter(S, ctx) {
    ctx.st.flashCycle = -1
    ctx.st.flashTime = -9
}

// pick a close bead pair across adjacent groups (firmware sparkNear with a group-aware picker)
function groupSpark(ctx, K, n, tries, life) {
    var best = -1, bj = -1, bd = 1e30
    for (var k = 0; k < tries; k++) {
        var g = ctx.rnd(K)
        var a = g * n + ctx.rnd(n), b = ((g + 1) % K) * n + ctx.rnd(n)
        if (a === b) continue
        var dx = ctx.beadX(a) - ctx.beadX(b), dy = ctx.beadY(a) - ctx.beadY(b), dz = ctx.beadZ(a) - ctx.beadZ(b)
        var d = dx * dx + dy * dy + dz * dz
        if (d < bd) { bd = d; best = a; bj = b }
    }
    if (best >= 0) ctx.spark(best, bj, life)
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    var ph = (S.tl % TT) / TT
    var cyc = Math.floor(S.tl / TT)
    var K = S.inp.keys === 3 ? 3 : 2
    var n = Math.floor(h.N / K)
    st.K = K; st.n = n
    st.mod = h.sstep(0, 0.16, ph) - h.sstep(0.74, 0.9, ph)
    st.tap = h.sstep(0.26, 0.34, ph) - h.sstep(0.6, 0.78, ph)
    st.phase = ph

    if (ph >= 0.34 && st.flashCycle !== cyc) {
        st.flashCycle = cyc
        st.flashTime = S.tl
        ctx.flash(1.7, 0.8)
        ctx.kick(0, 0, 70)
        for (var q = 0; q < 3; q++) groupSpark(ctx, K, n, 8, 0.22)
    }
    if (st.tap > 0.9 && ctx.rand() < dt * 6) groupSpark(ctx, K, n, 8, 0.22)

    st.glow = Math.exp(-(S.tl - st.flashTime) * 4)
    st.bond = 0.16 + 0.95 * st.tap
    st.ry = 0.3 * Math.sin(S.t * 0.6)

    var c = st.centers || (st.centers = [[0, 0, 0], [0, 0, 0], [0, 0, 0]])
    var p = st.p || (st.p = { x: 0, y: 0, z: 0 })
    var ANG = [h.PI * 7 / 6, h.PI * 11 / 6, h.PI / 2]
    for (var g = 0; g < K; g++) {
        var key = g === K - 1
        var pr = key ? st.tap : st.mod
        var d = K === 2 ? 68 : 70
        if (K === 2) {
            p.x = (g ? 1 : -1) * (d - (key ? 16 * st.tap : 0))
            p.y = 0
        } else {
            var dd = d - (key ? 16 * st.tap : 0)
            p.x = Math.cos(ANG[g]) * dd
            p.y = Math.sin(ANG[g]) * dd + 2
        }
        p.z = -30 * pr
        ctx.rX(p, 0.22); ctx.rY(p, st.ry)
        c[g][0] = p.x; c[g][1] = p.y; c[g][2] = p.z
        ctx.glint(g, { x: p.x, y: p.y, z: p.z, r: key ? 22 : 24, i: 0.22 + 0.75 * pr + (key ? 0.6 * st.glow : 0) })
    }
    ctx.core({ r: 20, i: 0.1 + 0.6 * st.tap })
    ctx.arc(0, true, { r: 150, pha: -h.PI / 2 - h.PI * st.tap, span: h.TAU * st.tap + 0.01, a: 0.6 * st.tap, mix: 1, w: 2 })
    ctx.arc(1, true, { r: 168, spd: 0.15, a: 0.28, dash: 1 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var K = st.K, n = st.n
    var g = Math.floor(i / n)
    if (g >= K) {                      // leftover beads when N is not divisible by K: park them hidden
        out.x = 0; out.y = 0; out.z = 0; out.b = 0; out.s = 0.5; out.tp = true
        return
    }
    var li = i - g * n
    var key = g === K - 1
    var pr = key ? st.tap : st.mod
    var c = st.centers[g]
    var Rg = (key ? (K === 2 ? 41 : 33) : (K === 2 ? 48 : 38)) * (1 - 0.1 * pr)
    ctx.sph(out, Rg, h.TAU * li / 10 + S.t * ((g & 1) ? -0.9 : 0.9), -1.3 + 2.6 * (li + 0.5) / n)
    out.z *= 1 - 0.3 * pr
    ctx.rX(out, 0.22); ctx.rY(out, st.ry)
    out.x += c[0]; out.y += c[1]; out.z += c[2]
    out.b = 0.78 + 0.5 * pr + 0.5 * st.glow
    out.heat = st.glow * (key ? 1 : 0.4)
    out.mix = key ? 1 : 0
    out.s = 0.9
    out.seg = li < n - 1 ? 0.55 : (g < K - 1 ? st.bond : 0)
    if (li % 5 === 2 && (K === 3 || g === 0)) {
        out.xl = ((g + 1) % K) * n + li
        out.xa = st.bond * 0.5
    } else if (li + 10 < n) {
        out.xl = i + 10
        out.xa = 0.24
    }
}
