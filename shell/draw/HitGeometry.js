.pragma library
// Click regions for the Linux overlay: turn a drawing's own geometry into small padded rects.
// The mask built from these rects is the ONLY place the overlay window takes clicks, so every rect must hug a
// stroke or a card. A hollow box is four edge rects (its inside passes clicks through), a diagonal is several small
// rects (never its bounding box), and the total per window is capped.
// Mirrors drawing/layout.py (polyline_rects, box_edge_rects, cap_hits) so a payload without `hits` still works.

var PAD = 8          // min click slack around a stroke, layout points
var CAP = 64         // rects per drawing
var WINDOW_CAP = 96  // rects per window

function _clean(rects) {
    const out = []
    for (const r of rects) {
        if (!(r[2] > 0 && r[3] > 0)) continue
        out.push([Math.round(r[0] * 10) / 10, Math.round(r[1] * 10) / 10, Math.round(r[2] * 10) / 10, Math.round(r[3] * 10) / 10])
    }
    return out
}

// pts: [[x,y],...] -> padded rects, one per axis-aligned segment, up to 5 small ones per diagonal
function polyline(pts, pad) {
    pad = pad === undefined ? PAD : pad
    const out = []
    for (let i = 0; i + 1 < pts.length; i++) {
        const a = pts[i], b = pts[i + 1]
        const dx = Math.abs(b[0] - a[0]), dy = Math.abs(b[1] - a[1])
        const n = Math.min(dx, dy) < pad ? 1 : Math.min(5, Math.max(2, Math.floor(Math.max(dx, dy) / (pad * 3)) + 1))
        for (let k = 0; k < n; k++) {
            const px = a[0] + (b[0] - a[0]) * k / n, py = a[1] + (b[1] - a[1]) * k / n
            const qx = a[0] + (b[0] - a[0]) * (k + 1) / n, qy = a[1] + (b[1] - a[1]) * (k + 1) / n
            out.push([Math.min(px, qx) - pad, Math.min(py, qy) - pad, Math.abs(qx - px) + 2 * pad, Math.abs(qy - py) + 2 * pad])
        }
    }
    if (pts.length === 1) out.push([pts[0][0] - pad, pts[0][1] - pad, 2 * pad, 2 * pad])
    return out
}

// hollow box: four edges
function boxEdges(x, y, w, h, pad) {
    pad = pad === undefined ? PAD : pad
    return [[x - pad, y - pad, w + 2 * pad, 2 * pad], [x - pad, y + h - pad, w + 2 * pad, 2 * pad],
            [x - pad, y - pad, 2 * pad, h + 2 * pad], [x + w - pad, y - pad, 2 * pad, h + 2 * pad]]
}

// merge neighbours pairwise until at most `cap` remain (a merged rect only covers its own stretch)
function cap(rects, limit) {
    limit = limit === undefined ? CAP : limit
    let r = _clean(rects)
    while (r.length > limit) {
        const m = []
        for (let i = 0; i < r.length; i += 2) {
            if (i + 1 >= r.length) { m.push(r[i]); continue }
            const a = r[i], b = r[i + 1]
            const x0 = Math.min(a[0], b[0]), y0 = Math.min(a[1], b[1])
            const x1 = Math.max(a[0] + a[2], b[0] + b[2]), y1 = Math.max(a[1] + a[3], b[1] + b[3])
            m.push([x0, y0, x1 - x0, y1 - y0])
        }
        r = m
    }
    return r
}

// flatten an SVG-ish path ("M x y L x y C c1 c2 p") to points, curves sampled at 8 steps
function flatten(d) {
    if (!d) return []
    const t = d.match(/[MLCZmlcz]|-?\d+(?:\.\d+)?/g) || []
    const pts = []
    let i = 0, cmd = "", cur = [0, 0]
    const num = () => parseFloat(t[i++])
    while (i < t.length) {
        if (/[A-Za-z]/.test(t[i])) cmd = t[i++]
        if (cmd === "M" || cmd === "L") { cur = [num(), num()]; pts.push(cur) }
        else if (cmd === "C") {
            const c1 = [num(), num()], c2 = [num(), num()], p = [num(), num()]
            for (let s = 1; s <= 8; s++) {
                const u = s / 8, v = 1 - u
                pts.push([v * v * v * cur[0] + 3 * v * v * u * c1[0] + 3 * v * u * u * c2[0] + u * u * u * p[0],
                          v * v * v * cur[1] + 3 * v * v * u * c1[1] + 3 * v * u * u * c2[1] + u * u * u * p[1]])
            }
            cur = p
        } else if (cmd === "Z" || cmd === "z") { /* closing segment: the path already returns to its start */ }
        else i++
    }
    return pts
}

// Rects for one drawing payload, absolute layout points. Prefers the daemon's `hits`; else derives them from prims.
// Spotlight / dim prims never produce a rect. The step chip is added as its own rect.
function forDrawing(d) {
    let rects = []
    if (d.hits && d.hits.length) rects = d.hits.slice()
    else {
        for (const p of (d.prims || [])) {
            if (p.k === "path" && p.role === "stroke") rects = rects.concat(polyline(flatten(p.d), Math.max(PAD, (p.w || 4) / 2 + 4)))
            else if (p.k === "rect" && p.role === "card") rects.push([p.x, p.y, p.w, p.h])
            else if (p.k === "disc") rects.push([p.x - p.r - 2, p.y - p.r - 2, 2 * p.r + 4, 2 * p.r + 4])
        }
    }
    return cap(rects, CAP)
}

function chipRect(d) {
    const r = d.chip && d.chip.rect
    return r && r[2] > 0 && r[3] > 0 ? r : null
}

// Flat list for one monitor: [{id, x, y, w, h, chip}] in absolute points, capped per window.
// Leaving / hidden drawings contribute nothing, so a fading drawing never eats clicks.
function forScreen(drawings, screenName, limit) {
    const out = []
    for (const d of drawings) {
        if (d.screen !== screenName || d.leaving) continue
        for (const h of forDrawing(d)) out.push({ id: d.id, x: h[0], y: h[1], w: h[2], h: h[3], chip: false })
        const c = chipRect(d)
        if (c) out.push({ id: d.id, x: c[0], y: c[1], w: c[2], h: c[3], chip: true })
    }
    return out.length > (limit || WINDOW_CAP) ? out.slice(0, limit || WINDOW_CAP) : out
}

// absolute -> window-local rects (Region wants window coordinates)
function toLocal(rects, mon) {
    const k = mon.dpr || 1
    return rects.map(r => ({ id: r.id, chip: r.chip, x: (r.x - mon.x) / k, y: (r.y - mon.y) / k, w: r.w / k, h: r.h / k }))
}

// topmost rect under a point (local coords), or null; used by tests and the hover label
function hitAt(rects, x, y) {
    for (let i = rects.length - 1; i >= 0; i--) {
        const r = rects[i]
        if (x >= r.x && x < r.x + r.w && y >= r.y && y < r.y + r.h) return r
    }
    return null
}
