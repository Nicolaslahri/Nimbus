.pragma library
// Nimbus original scene (not from jarvis-arc): "lens", camera on / looking at a frame.
// Same visual language and engine as the ported scenes (MIT, Nimbus).
//
// Geometry (360-unit view, centre 180, R = 162):
//   * 6 iris blades, 20 beads each (beads 20k..20k+19). Blade k lies on the straight line tangent to the
//     aperture circle (inradius a = ra * R). Bead j=0 sits on the hexagon vertex, j=5 on the middle of
//     the hexagon side, j=6..19 run out along the blade tail. So the every-5th-bead orb draw still reads
//     as a hexagonal iris (6 vertices + 6 side midpoints) with a pinwheel of dots.
//   * outer ring r = 0.8 R: a thin solid arc (arc 0) plus 24 bright ticks (arc 2, the engine's 24-dash arc).
//   * scan line: one almost flat violet arc (arc 1) sweeping top to bottom; comet on the ring (arc 3).
//   * pupil: engine core at the centre.
// States: opening, idle (breathing 0.4 +/- 0.04, 3 s), analysing (loop 1.5 s: focus pull 0.4 -> 0.22 -> 0.46
// then settle, scan 0.9 s), capture (90 ms ink flash, blades snap to 0.12, reopen 260 ms).
//
// Inputs read from ctx.inp (all optional, safe defaults when the host does not set them):
//   inp.cam        false = camera not physically active (no danger dot, host overlay reads it too)
//   inp.analysing  false = idle breathing only; anything else = analysing loop
//   inp.ackAt      time (S.t) of a frame capture: signalAck() triggers the shutter
// The danger dot at the ring top is the QML overlay lens_mark.qml (card/full views; the engine draws
// no danger tint, and the host hides marks on the orb preset).

var id = "lens"
var title = "LENS"
var subtitle = "Looking at this"
var mark = "more/lens_mark.qml"

var params = {
    spin: 0, curve: 0, brightnessRate: 15, spring: 1.8, width: 1.9, stretch: 90,
    palette: { a: "cyan", b: "violet", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 0
}

var R = 162
var RING = 0.8 * R          // outer ring radius (129.6)
var TAIL_R = 112            // blade tails fade out here (orb view scales beads by 1.3)
var APERTURE_IDLE = 0.4
var TAU = 6.283185307179586

function clamp(x, lo, hi) { return x < lo ? lo : (x > hi ? hi : x) }
function easeIO(x) { x = clamp(x, 0, 1); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
function easeOut(x) { var q = 1 - clamp(x, 0, 1); return 1 - q * q * q }
function lerp(a, b, t) { return a + (b - a) * t }

function enter(S, ctx) {
    var st = ctx.st
    st.ack = ctx.inp.ackAt            // ignore a stale ack from before this scene
    st.capAt = -99
    st.ra = 0.12
    st.scanY = -RING
    st.scanA = 0
}

// aperture fraction for the analysing loop, p in seconds within the 1.5 s cycle
function loopAperture(p) {
    if (p < 0.42) return lerp(APERTURE_IDLE, 0.22, easeIO(p / 0.42))
    if (p < 0.68) return lerp(0.22, 0.46, easeOut((p - 0.42) / 0.26))
    return lerp(0.46, APERTURE_IDLE, easeIO((p - 0.68) / 0.82))
}

function prepare(S, ctx, dt, audio) {
    var st = ctx.st, inp = ctx.inp, t = S.t, tl = S.tl
    var ra, scanA = 0, lock = 0, flash = 0, anal = inp.analysing !== false

    if (S.reduced) {
        ra = APERTURE_IDLE
    } else {
        // shutter
        if (inp.ackAt !== st.ack) { st.ack = inp.ackAt; st.capAt = t; ctx.flash(1.1, 0); ctx.shake(0.02) }
        var ct = t - st.capAt
        var open = easeOut(tl / 0.5)                       // opens from the morph into the idle aperture
        var breathe = 0.04 * Math.sin(TAU * t / 3)
        if (anal) {
            var tp = tl - 0.45
            if (tp < 0) ra = lerp(0.12, APERTURE_IDLE, open)
            else {
                var p = tp % 1.5
                ra = loopAperture(p)
                // scan: 0.30 .. 1.20 s of the loop
                if (p >= 0.3 && p <= 1.2) {
                    var q = (p - 0.3) / 0.9
                    st.scanY = lerp(-RING * 0.97, RING * 0.97, easeIO(q))
                    scanA = Math.sin(Math.PI * Math.pow(q, 0.8)) * 0.95
                }
                lock = Math.exp(-Math.pow((p - 0.42) / 0.09, 2))          // pupil locks at the focus minimum
            }
        } else {
            ra = lerp(0.12, APERTURE_IDLE, open) + breathe * open
        }
        if (ct >= 0 && ct < 0.4) {
            // 90 ms hold shut, then reopen over 260 ms
            var shut = ct < 0.09 ? 0.12 : lerp(0.12, ra, easeOut((ct - 0.09) / 0.26))
            ra = ct < 0.35 ? shut : ra
            flash = ct < 0.09 ? 1 : Math.max(0, 1 - (ct - 0.09) / 0.12)
        }
    }
    st.ra = ra
    st.a = ra * R
    st.sv = st.a * 0.57735
    st.sOut = Math.sqrt(Math.max(1, TAIL_R * TAIL_R - st.a * st.a))
    st.tw = (APERTURE_IDLE - ra) * 0.9 + (S.reduced ? 0 : 0.05 * Math.sin(0.4 * t))
    st.scanBright = scanA
    st.flash = flash

    // pupil
    var ci = 0.8 + 0.12 * Math.sin(2.1 * t) + 0.5 * lock
    if (S.reduced) ci = 0.85
    ctx.core({ r: 6 + st.a * 0.34, i: ci, y: 0 })

    // outer ring + ticks + comet
    var camOn = inp.cam !== false
    ctx.arc(0, true, { r: RING, span: TAU, a: 0.30, mix: 0.0, w: 1.3, spd: 0, pha: 0 })
    ctx.arc(2, true, { r: RING, span: TAU, a: 0.55, mix: 0.1, w: 1.8, dash: 1, spd: S.reduced ? 0 : (anal ? 0.5 : 0.12) })
    if (!S.reduced && anal) {
        ctx.arc(3, true, { r: RING, span: 1.0, a: 0.85, head: 1, mix: 0.85, w: 2.0, spd: 1.9 })
    }

    // scan line (almost flat violet arc, ends trail upward, crosses the whole ring top to bottom)
    if (scanA > 0.02) {
        var Rs = 520, y = st.scanY
        var hc = Math.sqrt(Math.max(0, RING * RING - y * y)) * 0.94
        var span = 2 * Math.asin(Math.min(0.9, hc / Rs))
        ctx.arc(1, true, { r: Rs, cy: y - Rs, span: span, pha: Math.PI / 2 - span / 2, a: scanA,
                           head: 0, mix: 1, w: 2.0, rate: 60 })
    }
    if (lock > 0.05) ctx.glint(0, { x: 0, y: 0, z: 10, r: 26 + 18 * lock, i: 0.55 * lock })
    if (flash > 0) ctx.glint(1, { x: 0, y: 0, z: 10, r: 70, i: 0.9 * flash })
    st.camOn = camOn
}

function node(i, S, ctx, out) {
    var st = ctx.st, k = (i / 20) | 0, j = i - k * 20
    var psi = k * (TAU / 6) + st.tw
    var cs = Math.cos(psi), sn = Math.sin(psi)
    // s along the blade: vertex (+sv) -> side middle (0, j=5) -> tail end (-sOut, j=19)
    var s = j <= 5 ? st.sv * (1 - j / 5) : -st.sOut * (j - 5) / 14
    var nx = st.a, tx = s
    out.x = nx * cs - tx * sn
    out.y = nx * sn + tx * cs
    out.z = 0
    var tail = j <= 5 ? 0 : (j - 5) / 14
    var b = j === 0 ? 2.0 : (j <= 5 ? 1.3 : 1.3 - 0.8 * tail)
    // scan sweep brightens and tints the blade where the line is
    var sc = 0
    if (st.scanBright > 0.02) {
        var d = (out.y - st.scanY) / 15
        sc = Math.exp(-d * d) * st.scanBright
    }
    out.b = b + 0.5 * sc + 0.8 * st.flash
    out.s = (j === 0 ? 1.7 : (j === 5 ? 1.05 : 0.75)) + 0.35 * sc
    out.heat = Math.min(1, (j === 0 ? 0.35 : 0) + 0.6 * sc + st.flash)
    out.mix = Math.min(1, 0.12 * tail + 0.9 * sc)
    // outer blade edge: a faint strut from this blade's tail to the next blade's side
    if (j === 12) { out.xl = ((k + 1) % 6) * 20 + 6; out.xa = 0.3 }
    out.seg = j === 19 ? 0 : (0.85 - 0.35 * tail)
}
