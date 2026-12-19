import QtQuick
// Mask region stand-in: rects() lists what the window would let clicks through to, in scene coordinates.
QtObject {
    default property list<QtObject> regions
    property Item item: null
    property int shape: 0
    property real x: 0
    property real y: 0
    property real width: 0
    property real height: 0
    function rects() {
        const out = []
        if (item && item.width > 0 && item.height > 0) {
            const p = item.mapToItem(null, 0, 0)
            out.push({ x: p.x, y: p.y, w: item.width, h: item.height, ellipse: shape === 1 })
        }
        for (let i = 0; i < regions.length; i++) for (const r of regions[i].rects()) out.push(r)
        return out
    }
    function hits(px, py) {
        for (const r of rects()) {
            if (r.ellipse) { const rx = r.w / 2, ry = r.h / 2, dx = (px - r.x - rx) / rx, dy = (py - r.y - ry) / ry; if (dx * dx + dy * dy <= 1) return true }
            else if (px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h) return true
        }
        return false
    }
}
