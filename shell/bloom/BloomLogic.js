.pragma library
// BloomLogic: the stage's geometry rules, pure so node can test them (tests/morph/bloom_logic.test.js).
// All numbers are logical px in stage coordinates; `wa` is the work area {x, y, w, h}.

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }

// the orb's default spot: bottom centre of the work area, 96 px above its lower edge
function defaultOrb(wa, D) { return { x: wa.x + wa.w / 2, y: wa.y + wa.h - D / 2 - 96 } }

// keep a whole orb inside the work area
function clampOrb(cx, cy, D, wa) {
    var h = D / 2
    return { x: clamp(cx, wa.x + h, Math.max(wa.x + h, wa.x + wa.w - h)), y: clamp(cy, wa.y + h, Math.max(wa.y + h, wa.y + wa.h - h)) }
}

// the orb's centre: the saved home (or the default), clamped
function orbCenter(home, D, wa) {
    var c = home && home.x >= 0 && home.y >= 0 ? home : defaultOrb(wa, D)
    return clampOrb(c.x, c.y, D, wa)
}

// the pill goes wherever the screen has room, in this order: right, left, top, bottom
function pickSide(cx, cy, r, wa, pw, ph) {
    var gap = Math.max(26, r * 0.42), m = 28
    if (wa.x + wa.w - (cx + r + gap) - m >= pw) return "right"
    if (cx - r - gap - m - wa.x >= pw) return "left"
    if (cy - r - gap - m - wa.y >= ph) return "top"
    return "bottom"
}

// is the orb's menu better opened below? (no room above)
function menuBelow(cy, r, wa) { return cy - wa.y < r + 150 }

// orb ellipse rect for hit-testing (a little smaller than the beads, like HeroOrb's 0.92)
function orbHit(cx, cy, D) { var d = D * 0.92; return [cx - d / 2, cy - d / 2, d, d, "e"] }

// pointer -> eye look vector, -1..1
function look(px, py, cx, cy) { return { x: clamp((px - cx) / 260, -1, 1), y: clamp((py - cy) / 200, -1, 1) } }

// how long a reply stays up: ~3 words a second plus a pause (mirrors shell.qml readMs)
function readMs(t) {
    var w = String(t || "").trim().split(/\s+/).filter(function (x) { return x }).length
    return clamp(2500 + w * 330, 6000, 15000)
}
