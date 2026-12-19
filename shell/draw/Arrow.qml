import QtQuick
import "StrokeGeom.js" as G

// Arrow from (x1,y1) to (x2,y2). curve is the bend as a fraction of the length (0 = straight, +/- = which side).
// The shaft draws on first, then the head pops in at the tip.
StrokeShape {
    id: root
    property real x1: 0
    property real y1: 0
    property real x2: 100
    property real y2: 0
    property real curve: 0
    property real headSize: Math.max(12, lineWidth * 3.6)

    readonly property real dx: x2 - x1
    readonly property real dy: y2 - y1
    readonly property real span: Math.hypot(dx, dy)
    readonly property point ctrl: Qt.point((x1 + x2) / 2 - dy * curve, (y1 + y2) / 2 + dx * curve)
    // the head sits on the tip, pointing along the end of the curve
    readonly property real tipAngle: Math.atan2(y2 - (curve === 0 ? y1 : ctrl.y), x2 - (curve === 0 ? x1 : ctrl.x))
    readonly property real spread: 0.5          // rad, half-angle of the head
    readonly property var barbs: [
        { x: x2 - headSize * Math.cos(tipAngle - spread), y: y2 - headSize * Math.sin(tipAngle - spread) },
        { x: x2 - headSize * Math.cos(tipAngle + spread), y: y2 - headSize * Math.sin(tipAngle + spread) }]
    readonly property var shaft: curve === 0
        ? [{ x: x1, y: y1 }, { x: x2, y: y2 }]
        : G.quad({ x: x1, y: y1 }, { x: ctrl.x, y: ctrl.y }, { x: x2, y: y2 }, 24)

    pts: shaft
    svg: span < 0.5 ? "" : (curve === 0
        ? "M " + x1 + " " + y1 + " L " + x2 + " " + y2
        : "M " + x1 + " " + y1 + " Q " + ctrl.x + " " + ctrl.y + " " + x2 + " " + y2)
    // hits: shaft plus the head's three corners
    hits: G.hitsAlong(shaft, hitPad, maxHits).concat(
        G.hitsAlong([barbs[0], { x: x2, y: y2 }, barbs[1]], hitPad, 4))

    Item {
        id: head
        visible: root.span >= 0.5
        x: root.x2; y: root.y2
        opacity: root.animating ? 0 : 1
        scale: root.animating ? DrawTokens.popFrom : 1
        transformOrigin: Item.TopLeft
        Connections {
            target: root
            function onFinished() { if (root.animating) pop.start() }
        }
        ParallelAnimation {
            id: pop
            NumberAnimation { target: head; property: "opacity"; to: 1; duration: DrawTokens.popMs; easing.type: Easing.OutCubic }
            NumberAnimation { target: head; property: "scale"; to: 1; duration: DrawTokens.popMs; easing.type: Easing.OutCubic }
        }
        // two barbs as one open path, in the head item's own frame (origin = the tip)
        StrokeShape {
            animate: false
            color: root.color; lineWidth: root.lineWidth
            pts: [{ x: root.barbs[0].x - root.x2, y: root.barbs[0].y - root.y2 }, { x: 0, y: 0 },
                  { x: root.barbs[1].x - root.x2, y: root.barbs[1].y - root.y2 }]
            svg: "M " + pts[0].x + " " + pts[0].y + " L 0 0 L " + pts[2].x + " " + pts[2].y
        }
    }
}
