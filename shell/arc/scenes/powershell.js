.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: PowerShell formation). Adapted in Nimbus to "running a command" (terminal
// step): a matrix-rain cylinder, 10 columns x 12 rows, with a moving scan disc and end caps.

var id = "powershell"
var title = "COMMAND"
var subtitle = "Running a command"
var mark = null

var params = {
    spin: 0.46, curve: 0, brightnessRate: 26, spring: 1, width: 2, stretch: 64,
    palette: { a: "violet", b: "cyan", hot: "ink", deep: "violet", accent: "violet" },
    hold: 850
}

function enter(S, ctx) { ctx.st.ip = 0 }

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, t = S.t
    var tilt = 0.3, ct = Math.cos(tilt), sn = Math.sin(tilt)
    var pp = (t * 0.55) % 1
    var H = 86, up = -12
    st.ip = pp * 2 * H - H
    ctx.core({ y: up, r: 34, i: 0.42 })
    // the two end caps of the cylinder
    ctx.arc(0, false, { r: 92, tx: Math.PI / 2 + tilt, cy: up - H * ct, cz: -H * sn, spd: 0.9, a: 0.62, dash: 0.55 })
    ctx.arc(1, false, { r: 92, tx: Math.PI / 2 + tilt, cy: up + H * ct, cz: H * sn, spd: 0.9, a: 0.62, dash: 0.55 })
    // the travelling disc, brightest mid-travel
    ctx.arc(2, false, { r: 92, tx: Math.PI / 2 + tilt, cy: up + st.ip * ct, cz: st.ip * sn,
                        spd: -1.4, a: 0.7 * Math.sqrt(Math.sin(Math.PI * pp)), mix: 0.25, rate: 60, w: 1.9 })
    ctx.arc(3, true, { r: 165, spd: 1.8, span: 1.2, a: 0.44, head: 0.9 })
    ctx.beam(0, { x0: 0, y0: up - H * ct, z0: -H * sn, x1: 0, y1: up + H * ct, z1: H * sn, a: 0.36 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st, t = S.t
    var c = Math.floor(i / 12), j = i % 12
    var row = (c & 1) ? 11 - j : j
    var ang = h.TAU * c / 10 + S.yaw
    out.x = 92 * Math.cos(ang)
    out.z = 92 * Math.sin(ang)
    out.y = (row - 5.5) * 14.4
    // each column has a falling head at its own speed and offset
    var hr = Math.floor((t * (8 + 9 * h.hash(c * 31 + 7)) + h.hash(c * 17 + 3) * 18) % 18)
    var dist = hr - row
    var b = dist === 0 ? 2 : (dist > 0 && dist < 10 ? 0.16 + 1.1 * Math.pow(1 - dist / 10, 1.2) : 0.16)
    b *= 0.78 + 0.44 * h.h2(i, Math.floor(t * 16))
    var ds = out.y - st.ip
    b += 0.7 * Math.exp(-ds * ds / 120)
    out.b = b
    out.heat = dist === 0 ? 1 : (dist === 1 ? 0.45 : 0)
    out.s = dist === 0 ? 1.6 : 1.05
    out.mix = Math.max(0, Math.min(1, dist / 10))
    out.seg = j < 11 ? 0.12 + 0.4 * Math.min(1, b) : 0
    ctx.rX(out, 0.3)
    out.y -= 12
}
