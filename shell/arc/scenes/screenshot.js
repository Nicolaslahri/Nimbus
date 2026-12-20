.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp: enterScreenshot / preScreenshot / nodeScreenshot).
//
// A 15 x 8 serpentine pixel grid is scanned top to bottom by a bright line (1.7 s cycle, 78% scan,
// 22% develop). Beads above the scan line keep a random per-pixel tint (the "captured image"),
// the flash at the end of the scan kicks the cloud and flares the core.
// Overlay: ScreenshotMark.qml (viewfinder corners + shutter flash).

var id = "screenshot"
var title = "SCREENSHOT"
var subtitle = "Looking at your screen"
var mark = "ScreenshotMark.qml"

var params = {
    spin: 0, curve: 0, brightnessRate: 14, spring: 1.2, width: 1.5, stretch: 64,
    palette: { a: "cyan", b: "ink", hot: "ink", deep: "cyan", accent: "cyan" },
    hold: 1450
}

var TS = 1.7        // cycle length (s)
var SCAN = 0.78     // fraction of the cycle spent scanning

function enter(S, ctx) {
    ctx.st.flashCycle = -1
}

function prepare(S, ctx, dt, audio) {
    var h = ctx.h, st = ctx.st
    var sp = (S.tl % TS) / TS
    var cyc = Math.floor(S.tl / TS)
    var q = Math.max(0, Math.min(1, sp / SCAN))
    st.sw = cyc
    st.on = sp < SCAN ? 1 : 0
    st.y = -80 + 160 * q
    st.rx = -0.4 + 0.05 * Math.sin(S.t * 0.9)
    st.ry = 0.26 * Math.sin(S.t * 0.55)
    if (sp >= SCAN && st.flashCycle !== cyc) {
        st.flashCycle = cyc
        ctx.flash(1.7, 1)
        ctx.kick(0, 0, 34)
    }
    st.develop = sp >= SCAN ? 1 - (sp - SCAN) / (1 - SCAN) : 0

    ctx.core({ r: 50, i: 0.16 })
    ctx.frame({ hw: 124, hh: 75, a: 0.95, rx: st.rx, ry: st.ry })

    // scan beam, rotated with the frame
    var p = st.p || (st.p = { x: 0, y: 0, z: 0 })
    p.x = -126; p.y = st.y; p.z = 16
    ctx.rX(p, st.rx); ctx.rY(p, st.ry)
    var ax = p.x, ay = p.y, az = p.z
    p.x = 126; p.y = st.y; p.z = 16
    ctx.rX(p, st.rx); ctx.rY(p, st.ry)
    ctx.beam(0, { x0: ax, y0: ay, z0: az, x1: p.x, y1: p.y, z1: p.z, a: st.on ? 1 : 0 })

    ctx.arc(0, true, { r: 157, spd: 0.1, a: 0.26, dash: 1 })
    ctx.arc(1, true, { r: 165, pha: -h.PI / 2, span: h.TAU * Math.max(0.02, q), a: 0.66, head: st.on ? 1 : 0, w: 2 })
}

function node(i, S, ctx, out) {
    var h = ctx.h, st = ctx.st
    var row = Math.floor(i / 15), c = i % 15
    var col = (row & 1) ? 14 - c : c
    out.x = (col - 7) * 16
    out.y = (row - 3.5) * 18
    var d = out.y - st.y
    var g = Math.exp(-d * d / 170) * st.on
    var cap = (!st.on || out.y < st.y) ? 1 : 0
    var pix = h.h2(i, st.sw)
    out.z = 32 * g
    out.b = cap ? 0.34 + pix + 0.5 * st.develop : 0.3
    out.b += 1.5 * g
    out.heat = g + 0.5 * st.develop * pix
    out.mix = cap ? pix * 0.85 : 0
    out.s = 1.05 + 0.45 * g
    out.seg = c === 14 ? 0.1 : 0.3
    if (row < 7) {
        out.xl = (row + 1) * 15 + (((row + 1) & 1) ? 14 - col : col)
        out.xa = 0.16
    }
    ctx.rX(out, st.rx)
    ctx.rY(out, st.ry)
}
