.pragma library
// Absolute layout points (global compositor space) -> window-local points for one monitor's overlay.
// mon = { x, y, w, h, dpr }. Linux: layout points already, dpr 1. Windows: the daemon works in physical pixels,
// so local = (abs - origin) / dpr, with dpr re-read when the screen changes.
function local(mon, x, y) { return { x: (x - mon.x) / (mon.dpr || 1), y: (y - mon.y) / (mon.dpr || 1) } }
function size(mon, v) { return v / (mon.dpr || 1) }
function rect(mon, r) {
    const p = local(mon, r[0], r[1])
    return { x: p.x, y: p.y, width: size(mon, r[2]), height: size(mon, r[3]) }
}
// SVG-ish path strings carry absolute points: map every "x y" pair
function path(mon, d) {
    if (!d) return ""
    let i = 0
    return d.replace(/(-?\d+(?:\.\d+)?)[ ,](-?\d+(?:\.\d+)?)/g, function (m, a, b) {
        const p = local(mon, parseFloat(a), parseFloat(b))
        return p.x.toFixed(1) + " " + p.y.toFixed(1)
    })
}
