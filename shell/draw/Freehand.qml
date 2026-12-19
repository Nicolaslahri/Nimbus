import QtQuick
import "StrokeGeom.js" as G

// Ink: a Catmull-Rom smoothed stroke through points ([{x,y}...], or flat [x0,y0,x1,y1,...]). Used for the model's
// freehand sketches and for replaying what the user circled.
StrokeShape {
    id: root
    property var points: []
    property int samples: 8            // samples per segment
    readonly property var norm: normalise(points)
    readonly property var curve: G.catmull(norm, samples)
    function normalise(p) {
        if (!p || p.length === 0) return []
        if (typeof p[0] === "number") {
            const out = []
            for (let i = 0; i + 1 < p.length; i += 2) out.push({ x: p[i], y: p[i + 1] })
            return out
        }
        return p
    }
    svg: curve.svg
    pts: curve.pts
}
