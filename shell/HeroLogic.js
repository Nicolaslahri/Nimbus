.pragma library
// Pure logic behind the orb-only look (shell.qml): window geometry, wallpaper shade, auto-collapse rules.
// No QML objects in here so tests/morph/hero_logic.test.js can run it under plain node.

var WIN_W = 760
var WIN_H = 700           // the hero window is a fixed 700 high (the legacy bar keeps 620)
var LEGACY_H = 620
var ORB_MIN = 80, ORB_MAX = 160, ORB_STEP = 8, ORB_DEFAULT = 112

function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)) }

// 80..160 in steps of 8; anything unreadable falls back to 112.
function snapOrbSize(v) {
    var n = (v === null || v === undefined || v === "") ? NaN : Number(v)
    if (!isFinite(n)) return ORB_DEFAULT
    return clamp(Math.round(n / ORB_STEP) * ORB_STEP, ORB_MIN, ORB_MAX)
}

// Distance from the bar-side window edge to the orb centre: 84 for the default size, more for big orbs so the
// caption (which sits between the orb and the screen edge) still fits.
function orbInset(orbSize) { return Math.max(84, Math.round(orbSize / 2 + 28)) }

// Gap from the orb centre to the first card: orb radius plus 14.
function cardGap(orbSize) { return Math.round(orbSize / 2 + 14) }

// Default orb centre when none is saved: bottom middle, caption room below it.
function defaultCenter(sw, sh, orbSize) { return { x: sw / 2, y: sh - (orbSize / 2 + 44) } }

// Keep the whole orb on screen. It may go right up to the side edges: the window stays on screen and the orb moves off
// the window's middle instead (windowMargins().orbDX), so a corner drop really lands in the corner.
function clampOrbCenter(cx, cy, sw, sh, orbSize) {
    var r = orbSize / 2
    return {
        x: clamp(cx, r + 12, Math.max(r + 12, sw - r - 12)),
        y: clamp(cy, r + 12, Math.max(r + 12, sh - r - 12))
    }
}

// Where a dragged orb lands: its centre in window coordinates (cx, cy) plus the window's screen origin (winX, winY),
// kept on screen. The live drag copy and the final drop both use this, so the orb never jumps when the button goes up.
function dragLanding(winX, winY, cx, cy, sw, sh, orbSize) {
    if (!isFinite(cx) || !isFinite(cy)) return clampOrbCenter(winX + WIN_W / 2, winY, sw, sh, orbSize)
    return clampOrbCenter(winX + cx, winY + cy, sw, sh, orbSize)
}

// Margins of the 760-wide window so that the orb centre lands at (cx, cy). `inset` is the centre's distance from
// the bar-side edge; `top` says the window hangs from the top edge.
function windowMargins(cx, cy, sw, sh, inset, winH) {
    var top = cy < sh / 2
    var left = clamp(cx - WIN_W / 2, -60, sw - 700)
    var edge = top ? clamp(cy - inset, -16, sh - winH) : clamp(sh - cy - inset, -16, sh - winH)
    // orbDX: how far the orb sits from the window's middle when the window could not follow it to a side edge
    return { top: top, left: left, topMargin: top ? edge : 0, bottomMargin: top ? 0 : edge,
             orbDX: cx - (left + WIN_W / 2) }
}

// Wallpaper luminance 0..1 -> vignette strength. 0.30 on dark, 0.40 mid, 0.50 bright, smooth in between.
function shadeFromLuma(l) {
    if (!isFinite(l)) return 0.40
    var t = clamp((l - 0.15) / 0.60, 0, 1)
    t = t * t * (3 - 2 * t)
    return 0.30 + 0.20 * t
}

// Mean Rec.709 luma (0..1) of a flat [r,g,b,r,g,b...] 0..255 list, or NaN when it is empty.
function lumaOf(rgb) {
    var n = Math.floor(rgb.length / 3), s = 0
    if (n === 0) return NaN
    for (var i = 0; i < n; i++) s += 0.2126 * rgb[i * 3] + 0.7152 * rgb[i * 3 + 1] + 0.0722 * rgb[i * 3 + 2]
    return s / n / 255
}

// Screen rect (global points) to hand to grim for the wallpaper probe, plus the four sample points just outside
// the orb's canvas (1.75 R), clipped to the output. Points are relative to the rect's origin.
function probeRegion(cx, cy, sw, sh, orbSize) {
    var d = Math.round(orbSize * 0.98)           // 1.96 R
    var x0 = Math.max(0, Math.round(cx - d)), y0 = Math.max(0, Math.round(cy - d))
    var x1 = Math.min(sw, Math.round(cx + d)), y1 = Math.min(sh, Math.round(cy + d))
    var pts = [[cx - d, cy], [cx + d, cy], [cx, cy - d], [cx, cy + d]].filter(function (p) {
        return p[0] >= 1 && p[0] <= sw - 1 && p[1] >= 1 && p[1] <= sh - 1
    }).map(function (p) { return [Math.round(p[0] - x0), Math.round(p[1] - y0)] })
    return { x: x0, y: y0, w: Math.max(1, x1 - x0), h: Math.max(1, y1 - y0), points: pts }
}

// What Esc does. s: { busy, listening, expanded, settingsOpen, blocked }
//   "settings": close the settings card first; "voice": cancel recording; "task": the existing two-step stop;
//   "collapse": fold the bar; "none".
function escAction(s) {
    if (s.settingsOpen) return "settings"
    if (s.listening) return "voice"
    if (s.busy) return "task"
    if (s.expanded && !s.blocked) return "collapse"
    return "none"
}

// May the bar fold back to the orb right now? s: { input focused/non-empty, settings, pinned card, ... }
function mayCollapse(s) {
    if (!s.expanded) return false
    if (s.busy || s.listening || s.transcribing) return false
    if (s.inputFocus || s.inputDrafted) return false
    if (s.settingsOpen || s.card || s.confirm || s.askConsent || s.review || s.reviewSuggest) return false
    if (s.trayHasText) return false          // an answer or an error the user has not had time to read
    return true
}

// Click-away: the pointer has been outside the bar, the bar has no keyboard focus (and had it once), for >= 600 ms.
function clickAway(s, now) {
    if (!s.hadFocus || s.inputFocus || s.pointerInside) return { away: false, since: 0 }
    var since = s.since > 0 ? s.since : now
    return { away: now - since >= 600, since: since }
}

// The orb dims a little when nothing has happened for a while (it never vanishes: the big orb must stay findable).
function idleOpacity(dim, expanded) { return dim && !expanded ? 0.78 : 1 }

// Only replace a resting or narrating orb. Consent, voice input, active tools
// and faults retain their established priority. Both hosts use the same rules.
function dialKind(d) {
    if (!d || d.countdown) return ""
    if (d.type === "info") {
        return ({schedule:"clock", calendar_today:"date", event:"event",
                 mark_email_read:"inbox"})[d.icon] || ""
    }
    if (d.type === "answer") return String(d.text || "").trim().length <= 14 ? "answer" : ""
    if (d.type === "notes") {
        if (d.icon === "calendar_month") return "agenda"
        if (d.icon === "mail") return "mail"
    }
    return ["timer","media","weather","calc","convert","system","reminder","ring","notes","shot","job","agenda","mail","inbox"].includes(d.type) ? d.type : ""
}

function dialVisible(ui, arc, d) {
    return !!(ui && arc && ui.showResults && ui.heroCollapsed && !ui.busy &&
        !ui.listening && !ui.hearing && !ui.transcribing && !ui.confirm &&
        !ui.review && !ui.askConsent && !arc.demoCaption && dialKind(d) &&
        ["ready","paired","complete","eq","countdown","alarm","dormant","muted","speaking"].includes(arc.scene))
}

// Full details stay accessible outside the orb for small sizes or long text.
// Never hide a value that the layout might have to truncate.
function fitsDial(d, size) {
    if (!d || !(size >= 108)) return false
    const n = Math.floor(size / 13)
    const fits = (value, limit) => {
        const s = String(value ?? "")
        return s.length > 0 && s.length <= limit && !/[\r\n]/.test(s)
    }
    switch (dialKind(d)) {
    // The card additionally checks the rendered widths of both numeric lines.
    case "calc": return fits(d.expr,32) && fits(d.result,32)
    case "convert": return fits(d.from,32) && fits(d.to,32)
    case "media": return fits(d.title,n+1) && (!d.artist || fits(d.artist,n))
    case "clock": case "date": return fits(d.title,n+1) && fits(d.text,n+2)
    default: return false
    }
}

// The compact face is a preview only. Work from digits to avoid converting a
// high-precision string to a double, and never infer an unfamiliar grouping.
function compactDecimal(value) {
    const match = /^([+-]?)((?:\d{1,3}(?:,\d{3})+|\d+))(?:\.(\d+))?$/.exec(String(value))
    if (!match) return ""
    const whole = match[2].replace(/,/g, "")
    const digits = whole + (match[3] || "")
    const first = digits.search(/[1-9]/)
    if (first < 0) return "0"
    let exponent = whole.length - first - 1
    const sig = digits.slice(first)
    const approximate = /[1-9]/.test(sig.slice(3))
    let mantissa = Math.round(Number((sig + "000").slice(0,4)) / 10)
    if (mantissa === 1000) { mantissa = 100; exponent++ }
    const prefix = (approximate ? "≈" : "") + match[1]
    if (exponent >= 3 && exponent < 15) {
        const group = Math.floor(exponent / 3)
        return prefix + (mantissa / Math.pow(10, 2 - exponent % 3)) + ["", "K", "M", "B", "T"][group]
    }
    return prefix + (mantissa / 100) + "e" + exponent
}
