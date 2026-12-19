.pragma library
// Absolute layout points (global compositor space) <-> window-local points for ONE monitor's overlay.
// mon = { x, y, w, h, dpr }: the monitor's origin and size in the daemon's units.
//   Linux:   layout points already (Hyprland scale applied), dpr 1.
//   Windows: the daemon works in physical pixels, so local = (abs - origin) / dpr. `origin` is the monitor's
//            ABSOLUTE physical origin, so a secondary monitor at x=2560 maps its own left edge to 0, not to 2560.
// dpr is re-read by the host on every screen change; these functions never cache it.
// Pure functions only (no QML types) so they can be tested with a bare QJSEngine.

function dprOf(mon) { return (mon && mon.dpr > 0) ? mon.dpr : 1 }

// absolute -> window-local
function local(mon, x, y) {
    const d = dprOf(mon)
    return { x: (x - mon.x) / d, y: (y - mon.y) / d }
}
// a length (width, radius, font size) from daemon units to window units
function size(mon, v) { return v / dprOf(mon) }
// [x, y, w, h] in absolute -> { x, y, width, height } window-local
function rect(mon, r) {
    const p = local(mon, r[0], r[1])
    return { x: p.x, y: p.y, width: size(mon, r[2]), height: size(mon, r[3]) }
}

// window-local -> absolute (pen strokes, pointer positions the overlay reports back to the daemon)
function abs(mon, x, y) {
    const d = dprOf(mon)
    return { x: x * d + mon.x, y: y * d + mon.y }
}
function absRect(mon, r) {
    const p = abs(mon, r.x, r.y)
    const d = dprOf(mon)
    return [p.x, p.y, r.width * d, r.height * d]
}

// is the absolute point on this monitor? (half-open, so a shared edge belongs to one monitor only)
function contains(mon, x, y) { return x >= mon.x && x < mon.x + mon.w && y >= mon.y && y < mon.y + mon.h }

// the monitor (from a list of mon objects) that holds the absolute point, or null
function monitorAt(mons, x, y) {
    for (let i = 0; i < mons.length; i++) if (contains(mons[i], x, y)) return mons[i]
    return null
}

// Intersection of an absolute rect [x,y,w,h] with the monitor, as [x,y,w,h] in absolute points, or null.
// A drawing that spans two monitors is drawn on each overlay clipped to that monitor.
function clipRect(mon, r) {
    const x0 = Math.max(r[0], mon.x), y0 = Math.max(r[1], mon.y)
    const x1 = Math.min(r[0] + r[2], mon.x + mon.w), y1 = Math.min(r[1] + r[3], mon.y + mon.h)
    return (x1 > x0 && y1 > y0) ? [x0, y0, x1 - x0, y1 - y0] : null
}

// Path strings (M L H V C S Q T A Z, upper or lower case) carry absolute points. Map every coordinate pair;
// relative commands are lengths, so they only scale by 1/dpr. Arc radii scale, its angle and flags pass through.
function fmt(v) { return (Math.round(v * 10) / 10).toFixed(1) }
function path(mon, d) {
    if (!d) return ""
    const toks = d.match(/[a-zA-Z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?/g)
    if (!toks) return ""
    const dp = dprOf(mon)
    const out = []
    let cmd = "", args = [], need = 0
    function flush() {
        if (!cmd) return
        const rel = cmd === cmd.toLowerCase()
        const c = cmd.toUpperCase()
        const a = args.map(parseFloat)
        const r = []
        for (let i = 0; i + need <= a.length && need > 0; i += need) {
            const g = a.slice(i, i + need)
            if (c === "H") r.push(fmt(rel ? g[0] / dp : (g[0] - mon.x) / dp))
            else if (c === "V") r.push(fmt(rel ? g[0] / dp : (g[0] - mon.y) / dp))
            else if (c === "A") {
                const p = rel ? { x: g[5] / dp, y: g[6] / dp } : local(mon, g[5], g[6])
                r.push(fmt(g[0] / dp), fmt(g[1] / dp), String(g[2]), String(g[3]), String(g[4]), fmt(p.x), fmt(p.y))
            } else {
                for (let k = 0; k < g.length; k += 2) {
                    const p = rel ? { x: g[k] / dp, y: g[k + 1] / dp } : local(mon, g[k], g[k + 1])
                    r.push(fmt(p.x), fmt(p.y))
                }
            }
        }
        out.push(cmd + (r.length ? " " + r.join(" ") : ""))
    }
    const NEED = { M: 2, L: 2, T: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, A: 7, Z: 0 }
    for (let i = 0; i < toks.length; i++) {
        const t = toks[i]
        if (/^[a-zA-Z]$/.test(t)) {
            flush()
            cmd = t; args = []; need = NEED[t.toUpperCase()] || 0
        } else args.push(t)
    }
    flush()
    return out.join(" ")
}
