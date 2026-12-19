import QtQuick
import "StrokeGeom.js" as G

// Box / rounded box around a target. radius 0 is a plain box; fillColor adds a translucent wash that fades in after
// the outline. The inside is click-through unless solid is set.
StrokeShape {
    id: root
    property real bx: 0
    property real by: 0
    property real bw: 100
    property real bh: 60
    property real radius: 0
    property bool solid: false          // true: the whole rect is a hit region
    property alias fillColor: root.fill
    fillOpacity: 0.16
    closed: true
    pts: G.roundRectPts(bx, by, bw, bh, radius, 6)
    svg: G.roundRectSvg(bx, by, bw, bh, radius)
    hits: solid ? [{ x: bx - hitPad, y: by - hitPad, width: bw + 2 * hitPad, height: bh + 2 * hitPad }]
                : G.hitsAlong(pts, hitPad, maxHits)
}
