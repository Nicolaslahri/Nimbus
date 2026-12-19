import QtQuick
import "StrokeGeom.js" as G

// Underline from (x1,y1) to (x2,y2): straight, or wavy (a hand-drawn squiggle) with amp / period in px.
StrokeShape {
    id: root
    property real x1: 0
    property real y1: 0
    property real x2: 100
    property real y2: 0
    property bool wavy: false
    property real amp: Math.max(2.5, lineWidth * 0.9)
    property real period: Math.max(22, lineWidth * 8)

    readonly property real span: Math.hypot(x2 - x1, y2 - y1)
    readonly property var shape: build(x1, y1, x2, y2, wavy, amp, period)
    function build(ax, ay, bx, by, wv, am, pe) {
        const L = Math.hypot(bx - ax, by - ay)
        if (!wv || L < pe) return { svg: L < 0.5 ? "" : "M " + ax + " " + ay + " L " + bx + " " + by,
                                    pts: [{ x: ax, y: ay }, { x: bx, y: by }] }
        const ux = (bx - ax) / L, uy = (by - ay) / L, nx = -uy, ny = ux
        const n = Math.max(2, Math.round(L / (pe / 2)))     // half-waves
        let svg = "M " + ax + " " + ay, pts = [{ x: ax, y: ay }]
        let cur = { x: ax, y: ay }
        for (let i = 1; i <= n; i++) {
            const t0 = (i - 0.5) / n, t1 = i / n, s = i % 2 ? 1 : -1
            const c = { x: ax + (bx - ax) * t0 + nx * am * 2 * s, y: ay + (by - ay) * t0 + ny * am * 2 * s }
            const e = { x: ax + (bx - ax) * t1, y: ay + (by - ay) * t1 }
            svg += " Q " + c.x.toFixed(2) + " " + c.y.toFixed(2) + " " + e.x.toFixed(2) + " " + e.y.toFixed(2)
            pts = pts.concat(G.quad(cur, c, e, 6).slice(1))
            cur = e
        }
        return { svg: svg, pts: pts }
    }
    svg: shape.svg
    pts: shape.pts
}
