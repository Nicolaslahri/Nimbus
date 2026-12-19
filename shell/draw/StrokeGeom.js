.pragma library
// Pure geometry for the stroke shapes: sampling curves, measuring, and the hit rects along a stroke.
// Points are {x, y} in the shape's own coordinates.

function dist(a, b) { return Math.hypot(b.x - a.x, b.y - a.y) }

function polyLen(pts) {
    let s = 0
    for (let i = 1; i < pts.length; i++) s += dist(pts[i - 1], pts[i])
    return s
}

// quadratic bezier p0 -> p1 with control c, n+1 samples
function quad(p0, c, p1, n) {
    const out = []
    for (let i = 0; i <= n; i++) {
        const t = i / n, u = 1 - t
        out.push({ x: u * u * p0.x + 2 * u * t * c.x + t * t * p1.x, y: u * u * p0.y + 2 * u * t * c.y + t * t * p1.y })
    }
    return out
}

// Catmull-Rom through pts (tension 0.5) as cubic beziers. Returns { svg, pts } (pts = flattened samples).
function catmull(raw, per) {
    const p = []
    for (const q of raw) {                       // drop repeated points: they make zero-length tangents
        if (!p.length || dist(p[p.length - 1], q) > 0.01) p.push({ x: q.x, y: q.y })
    }
    if (p.length === 0) return { svg: "", pts: [] }
    if (p.length === 1) {                        // a dot
        const a = p[0], b = { x: a.x + 0.01, y: a.y }
        return { svg: "M " + f(a.x) + " " + f(a.y) + " L " + f(b.x) + " " + f(b.y), pts: [a, b] }
    }
    let svg = "M " + f(p[0].x) + " " + f(p[0].y)
    const pts = [p[0]]
    const steps = per || 8
    for (let i = 0; i < p.length - 1; i++) {
        const p0 = p[Math.max(0, i - 1)], p1 = p[i], p2 = p[i + 1], p3 = p[Math.min(p.length - 1, i + 2)]
        const c1 = { x: p1.x + (p2.x - p0.x) / 6, y: p1.y + (p2.y - p0.y) / 6 }
        const c2 = { x: p2.x - (p3.x - p1.x) / 6, y: p2.y - (p3.y - p1.y) / 6 }
        svg += " C " + f(c1.x) + " " + f(c1.y) + " " + f(c2.x) + " " + f(c2.y) + " " + f(p2.x) + " " + f(p2.y)
        for (let k = 1; k <= steps; k++) {
            const t = k / steps, u = 1 - t
            pts.push({
                x: u * u * u * p1.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t * t * t * p2.x,
                y: u * u * u * p1.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t * t * t * p2.y })
        }
    }
    return { svg: svg, pts: pts }
}

function f(v) { return (Math.round(v * 100) / 100).toString() }

// Rects (padded by pad) covering the stroke, at most maxRects of them. A click mask built from these leaves the
// inside of a ring or box click-through while the stroke itself is hit.
function hitsAlong(pts, pad, maxRects) {
    if (!pts || pts.length === 0) return []
    maxRects = maxRects || 40
    const total = polyLen(pts)
    const chunk = Math.max(pad * 3, total / maxRects)
    const out = []
    let x0 = pts[0].x, y0 = pts[0].y, x1 = x0, y1 = y0, acc = 0
    function flush() { out.push({ x: x0 - pad, y: y0 - pad, width: x1 - x0 + 2 * pad, height: y1 - y0 + 2 * pad }) }
    for (let i = 1; i < pts.length; i++) {
        acc += dist(pts[i - 1], pts[i])
        x0 = Math.min(x0, pts[i].x); y0 = Math.min(y0, pts[i].y)
        x1 = Math.max(x1, pts[i].x); y1 = Math.max(y1, pts[i].y)
        if (acc >= chunk) {
            flush()
            x0 = x1 = pts[i].x; y0 = y1 = pts[i].y; acc = 0
        }
    }
    if (acc > 0 || out.length === 0) flush()
    return out
}

function ellipsePts(cx, cy, rx, ry, n) {
    const out = []
    for (let i = 0; i <= n; i++) {
        const a = -Math.PI / 2 + 2 * Math.PI * i / n
        out.push({ x: cx + rx * Math.cos(a), y: cy + ry * Math.sin(a) })
    }
    return out
}

// rounded rect outline, clockwise from the top edge's start
function roundRectPts(x, y, w, h, r, arcN) {
    r = Math.max(0, Math.min(r, w / 2, h / 2))
    const n = arcN || 6, out = []
    function arc(cx, cy, a0) {
        for (let i = 0; i <= n; i++) {
            const a = a0 + (Math.PI / 2) * i / n
            out.push({ x: cx + r * Math.cos(a), y: cy + r * Math.sin(a) })
        }
    }
    arc(x + r, y + r, Math.PI)                       // top-left
    arc(x + w - r, y + r, -Math.PI / 2)              // top-right
    arc(x + w - r, y + h - r, 0)                     // bottom-right
    arc(x + r, y + h - r, Math.PI / 2)               // bottom-left
    out.push(out[0])
    return out
}

function roundRectSvg(x, y, w, h, r) {
    r = Math.max(0, Math.min(r, w / 2, h / 2))
    if (r <= 0.01)
        return "M " + f(x) + " " + f(y) + " L " + f(x + w) + " " + f(y) + " L " + f(x + w) + " " + f(y + h)
            + " L " + f(x) + " " + f(y + h) + " Z"
    return "M " + f(x + r) + " " + f(y)
        + " L " + f(x + w - r) + " " + f(y) + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + w) + " " + f(y + r)
        + " L " + f(x + w) + " " + f(y + h - r) + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + w - r) + " " + f(y + h)
        + " L " + f(x + r) + " " + f(y + h) + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x) + " " + f(y + h - r)
        + " L " + f(x) + " " + f(y + r) + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + r) + " " + f(y) + " Z"
}
