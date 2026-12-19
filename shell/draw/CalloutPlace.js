.pragma library
// Shared geometry + contrast for the callout family (Callout, Label, Badge, DrawText, HoverLabel, Spotlight, BlurPatch).
// Rects are {x, y, w, h}. Everything here works in window-local points; absolute layout points only in toAbs().

function rectOf(a) { return a ? { x: a[0], y: a[1], w: a[2], h: a[3] } : { x: 0, y: 0, w: 0, h: 0 } }

// local rect (window points) -> absolute layout points [x,y,w,h] (what the host's click mask takes)
function toAbs(mon, r) {
    const k = mon.dpr || 1
    return [mon.x + r.x * k, mon.y + r.y * k, r.w * k, r.h * k]
}
// absolute [x,y,w,h] -> local rect {x,y,w,h}
function toLocal(mon, a) {
    const k = mon.dpr || 1
    return { x: (a[0] - mon.x) / k, y: (a[1] - mon.y) / k, w: a[2] / k, h: a[3] / k }
}
function screenOf(mon) { const k = mon.dpr || 1; return { x: 0, y: 0, w: mon.w / k, h: mon.h / k } }

function overlap(a, b) {
    const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x)
    const h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y)
    return w > 0 && h > 0 ? w * h : 0
}
function pad(r, p) { return { x: r.x - p, y: r.y - p, w: r.w + 2 * p, h: r.h + 2 * p } }
function clamp(v, lo, hi) { return Math.min(Math.max(v, lo), Math.max(lo, hi)) }

// Top-left of a w x h card beside the target: first side (right, below, above, left) that stays on screen, does not
// cover the target and does not hit an avoid rect. Falls back to the least-overflowing side, clamped on screen.
function card(w, h, t, scr, gap, margin, avoid) {
    const cx = t.x + t.w / 2, cy = t.y + t.h / 2
    const cands = [
        { side: "right", x: t.x + t.w + gap, y: cy - h / 2 },
        { side: "below", x: cx - w / 2, y: t.y + t.h + gap },
        { side: "above", x: cx - w / 2, y: t.y - gap - h },
        { side: "left", x: t.x - gap - w, y: cy - h / 2 }
    ]
    let best = null, bestScore = 1e18
    for (const c of cands) {
        const over = Math.max(0, scr.x + margin - c.x) + Math.max(0, c.x + w - (scr.x + scr.w - margin))
                   + Math.max(0, scr.y + margin - c.y) + Math.max(0, c.y + h - (scr.y + scr.h - margin))
        const r = { x: c.x, y: c.y, w: w, h: h }
        let hitAvoid = 0
        for (const a of avoid || []) hitAvoid += overlap(r, a)
        const onTarget = overlap(r, pad(t, 6))
        if (over === 0 && onTarget === 0 && hitAvoid === 0) return { x: c.x, y: c.y, side: c.side }
        const score = over + onTarget / 50 + hitAvoid / 50
        if (score < bestScore) { best = c; bestScore = score }
    }
    return {
        x: clamp(best.x, scr.x + margin, scr.x + scr.w - margin - w),
        y: clamp(best.y, scr.y + margin, scr.y + scr.h - margin - h),
        side: best.side
    }
}

// where a ray from the centre of r toward point p leaves r grown by padding
function edgePoint(r, p, padding) {
    const cx = r.x + r.w / 2, cy = r.y + r.h / 2
    const dx = p.x - cx, dy = p.y - cy
    if (r.w <= 0 && r.h <= 0) return { x: r.x, y: r.y }
    if (dx === 0 && dy === 0) return { x: cx, y: cy }
    const hw = r.w / 2 + (padding || 0), hh = r.h / 2 + (padding || 0)
    const t = Math.min(dx !== 0 ? hw / Math.abs(dx) : Infinity, dy !== 0 ? hh / Math.abs(dy) : Infinity)
    return { x: cx + dx * t, y: cy + dy * t }
}

// a segment as a few small hit squares (never one big bounding box: a diagonal leader must not eat clicks)
function segmentRects(a, b, half, maxN) {
    const len = Math.hypot(b.x - a.x, b.y - a.y)
    const n = Math.max(1, Math.min(maxN || 10, Math.ceil(len / (half * 2))))
    const out = []
    for (let i = 0; i < n; i++) {
        const t = n === 1 ? 0.5 : i / (n - 1)
        out.push({ x: a.x + (b.x - a.x) * t - half, y: a.y + (b.y - a.y) * t - half, w: half * 2, h: half * 2 })
    }
    return out
}

// ---- contrast (WCAG). Colours are QML colors: .r .g .b .a in 0..1
function lin(v) { return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }
function lum(c) { return 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b) }
function over(fg, bg) {   // fg (with alpha) on an opaque bg
    return { r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1 }
}
function contrast(a, b) {
    const x = lum(a), y = lum(b)
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
}
// worst case of a translucent surface over black and over white
function surfaceContrast(fg, surface) {
    const black = { r: 0, g: 0, b: 0, a: 1 }, white = { r: 1, g: 1, b: 1, a: 1 }
    return Math.min(contrast(fg, over(surface, black)), contrast(fg, over(surface, white)))
}
// text colour for a solid pill: ink if it reads at 4.5:1, else a dark navy that always does
function pillText(fill, ink, dark) { return contrast(ink, fill) >= 4.5 ? ink : dark }

// "M x y L ... A ..." rounded rectangle, clockwise
function roundRect(x, y, w, h, r) {
    r = Math.max(0, Math.min(r, w / 2, h / 2))
    const f = function (v) { return v.toFixed(1) }
    return "M " + f(x + r) + " " + f(y) + " L " + f(x + w - r) + " " + f(y)
        + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + w) + " " + f(y + r)
        + " L " + f(x + w) + " " + f(y + h - r)
        + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + w - r) + " " + f(y + h)
        + " L " + f(x + r) + " " + f(y + h)
        + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x) + " " + f(y + h - r)
        + " L " + f(x) + " " + f(y + r)
        + " A " + f(r) + " " + f(r) + " 0 0 1 " + f(x + r) + " " + f(y) + " Z"
}
