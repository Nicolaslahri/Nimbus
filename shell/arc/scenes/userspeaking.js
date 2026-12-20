.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: UserSpeaking formation, renderer spec 6.19). Mic reactive: a vortex/funnel of beads that
// tightens and brightens with the user's voice, with two travelling pulses. Reads S.inp.mic (0..1, smoothed
// here at rate 10 like the firmware). No label, like the firmware.

var id = "userspeaking"
var title = "HEARING YOU"
var subtitle = "Go ahead"
var mark = null

var params = {
    spin: 0.25, curve: 1, brightnessRate: 19, spring: 1.31, width: 1.98, stretch: 64,
    palette: { a: "cyan", b: "ink", hot: "ink", deep: "violet", accent: "cyan" },
    hold: 0
}

function enter(S, ctx) {
    ctx.st.a = 0
    ctx.st.f = 0
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    st.a += ((S.inp.mic || 0) - st.a) * (1 - Math.exp(-10 * dt))
    st.f = (st.f + dt * (0.31 + 0.64 * st.a)) % 1
    var l = st.a
    st.l = l
    ctx.core({ r: 33 + 18 * l, i: 0.52 + 1.16 * l, streak: 0.15 + 0.58 * l })
    ctx.arc(0, false, { r: 110 + 14 * l, tx: 1.06, tz: -0.35, spd: -1.32, span: 4.8, a: 0.23 + 0.41 * l, head: 0.87, mix: 0.31, w: 1.55 })
    ctx.arc(1, false, { r: 133 + 11 * l, tx: 0.91, tz: -0.38, spd: 1.29, span: 3.4, a: 0.16 + 0.4 * l, head: 0.86, mix: 0.62, w: 1.45 })
    for (var j = 0; j < 24; j++) ctx.ray(j, 95 + 13 * l, 108 + 22 * l, 0.24 * l * h.h2(j, 4))
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, l = st.l || 0, N = h.N
    var u = i / (N - 1)
    var a = h.TAU * (4.1 * u) - 1.2 * S.yaw
    var g = h.pulse(u, st.f || 0, 0.0038) + 0.82 * h.pulse(u, ((st.f || 0) + 0.47) % 1, 0.0044)
    var r = 12 + (100 + 22 * l) * Math.pow(1 - u, 0.91 + 0.37 * l) + 5 * Math.sin(3 * a) * (1 - u)
    out.x = r * Math.cos(a)
    out.y = r * Math.sin(a)
    out.z = 62 - 90 * u + 12 * Math.sin(2 * a) * (1 - u)
    ctx.rX(out, 1.01); ctx.rY(out, 0.36); ctx.rZ(out, -0.43)
    out.b = 0.6 + 0.37 * l + (1.54 * l + 0.25) * g
    out.heat = 0.14 + 0.26 * u + 0.79 * l * g
    out.mix = 0.14 + 0.73 * (1 - u)
    out.s = 0.77 + 0.27 * l + 0.4 * g
    out.seg = i < N - 1 ? 0.89 : 0
    out.xl = (i % 3 === 0 && i + 29 < N) ? i + 29 : -1
    out.xa = 0.17 + 0.27 * l * g
    out.spoke = i % 12 === 0 ? 0.21 * l : 0
}
