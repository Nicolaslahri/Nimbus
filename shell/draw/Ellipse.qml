import QtQuick
import "StrokeGeom.js" as G

// Circle / ellipse around a target: bx, by, bw, bh is the bounding box. Starts at the top and runs clockwise.
StrokeShape {
    id: root
    property real bx: 0
    property real by: 0
    property real bw: 100
    property real bh: 100
    readonly property real rx: Math.max(0.5, bw / 2)
    readonly property real ry: Math.max(0.5, bh / 2)
    closed: true
    pts: G.ellipsePts(bx + bw / 2, by + bh / 2, rx, ry, 64)
    // two arcs make the full turn (one arc to the same point would be empty)
    svg: "M " + (bx + bw / 2) + " " + by
        + " A " + rx + " " + ry + " 0 1 1 " + (bx + bw / 2) + " " + (by + bh)
        + " A " + rx + " " + ry + " 0 1 1 " + (bx + bw / 2) + " " + by
}
