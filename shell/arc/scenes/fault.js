.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: Fault formation). A sphere split into 3 sectors x 2 hemispheres: tension pulls the
// shards together over 80% of a 2.2 s cycle, then it snaps apart (flash, kick, shake, sparks) and repeats.
// Overlay: FaultMark.qml (crack lines + flash ring at the snap).

var id = "fault"
var title = "FAULT"
var subtitle = "Something went wrong"
var mark = "FaultMark.qml"

var params = {
    spin: 0.16, curve: 0.5, brightnessRate: 20, spring: 1.4, width: 2, stretch: 64,
    palette: { a: "danger", b: "violet", hot: "ink", deep: "danger", accent: "danger" },
    hold: 0
}

// Title per cause, chosen by the controller/view from ctx.faultKind
// ("fault" | "failed" | "retrying" | "cancelled"). The registry copies `title` once, so views
// that want the variants call titleFor(kind) / subtitleFor(kind).
var titles = {
    fault: "FAULT", failed: "FAILED", retrying: "RETRYING", cancelled: "CANCELLED"
}
var subtitles = {
    fault: "Something went wrong", failed: "It did not work", retrying: "Trying again", cancelled: "Stopped"
}
function titleFor(kind) { return titles[kind] || titles.fault }
function subtitleFor(kind) { return subtitles[kind] || subtitles.fault }

var CYCLE = 2.2

function enter(S, ctx) {
    ctx.st.snapCycle = -1
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st, t = S.t, tl = S.tl
    var ph = (tl % CYCLE) / CYCLE
    var cyc = Math.floor(tl / CYCLE)
    var ten = ph < 0.8 ? h.easeIO(ph / 0.8) : 0
    st.ph = ph; st.ten = ten
    st.gap = 32 - 28 * ten

    // snap: once per cycle at ph >= .8
    if (ph >= 0.8 && st.snapCycle !== cyc) {
        st.snapCycle = cyc
        ctx.flash(2.2, 0.9)
        ctx.kick(0, 0, 190)
        ctx.shake(7)
        for (var k = 0; k < 5; k++) ctx.sparkNear(k, k < 2 ? 1 : 4, 0.28)
    }
    // sparks while the tension is high (rate 6/s)
    if (ten > 0.5 && ctx.rnd(1000) / 1000 < dt * 6) {
        var i = ctx.rnd(h.N)
        ctx.spark(i, (i + 4) % h.N, 0.16)
    }

    // glitch band: every .29 s, p .65, a .24-fraction window shifts beads near glitchY sideways
    var gT = Math.floor(t / 0.29), gf = t / 0.29 - gT
    st.gl = gf < 0.24 && h.hash(3 * gT) < 0.65
    st.glY = (h.hash(5 * gT + 1) - 0.5) * 150
    st.glX = (h.hash(7 * gT + 2) > 0.5 ? 1 : -1) * (9 + 13 * h.hash(11 * gT + 3))
    st.fr = Math.floor(30 * t)
    st.dropFr = Math.floor(11 * t)
    st.spkFr = Math.floor(8 * t)

    ctx.core({ r: 22 + 24 * ten, i: 0.45 + 1.1 * ten + 0.2 * h.vnoise(17 * t) })
    ctx.arc(0, true, { r: 160, pha: -Math.PI / 2, span: h.TAU * Math.max(0.02, Math.min(1, ph / 0.8)),
                       a: 0.7, head: 1, mix: ten, w: 2 })
    ctx.arc(1, true, { r: 168, spd: (h.hash(Math.floor(5 * t)) - 0.5) * 7, span: h.TAU, a: 0.44, dash: 1, w: 1.5 })
    ctx.arc(2, true, { r: 150, spd: -2.6, span: 0.5, a: 0.36 * (h.hash(Math.floor(9 * t) + 50) < 0.6 ? 1 : 0.1), mix: 1 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, N = h.N
    var m = i % 12, sec = (m / 4) | 0, hemi = i >= 60
    var gap = st.gap, ten = st.ten
    var tw = gap / 32 * 0.22 * (hemi ? 1 : -1)
    ctx.sph(out, 88, h.TAU * m / 12 + S.yaw + tw, -1.36 + 2.72 * (i + 0.5) / N)
    var thc = h.TAU * (sec * 4 + 1.5) / 12 + S.yaw
    var phc = hemi ? 0.62 : -0.62
    var cc = Math.cos(phc), jit = 0.3 + 0.7 * (1 - ten), fr = st.fr
    out.x += cc * Math.cos(thc) * gap + (h.h2(i, fr) - 0.5) * 5 * jit
    out.y += -Math.sin(phc) * gap + (h.h2(i + 500, fr) - 0.5) * 5 * jit
    out.z += cc * Math.sin(thc) * gap
    ctx.rX(out, 0.35)
    if (st.gl && Math.abs(out.y - st.glY) < 13) out.x += st.glX
    out.b = h.h2(i, st.dropFr) < 0.1 ? 0.12 : 0.9
    out.heat = ten * 0.5
    out.mix = ten
    out.seg = m % 4 !== 3 ? 0.8 : 0
    out.xl = (hemi ? i + 12 < N : i + 12 < 60) ? i + 12 : -1
    out.xa = 0.4
    out.spoke = h.h2(i, st.spkFr) < 0.06 ? 0.5 : 0
}
