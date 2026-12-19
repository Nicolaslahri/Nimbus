import QtQuick
import "StrokeGeom.js" as G

// Measuring line: a line with end ticks and a "123 px" label on a glass pill. label overrides the text.
StrokeShape {
    id: root
    property real x1: 0
    property real y1: 0
    property real x2: 100
    property real y2: 0
    property string label: ""
    property string family: "sans-serif"
    property real tick: Math.max(8, lineWidth * 2.5)       // half-length of an end tick

    readonly property real span: Math.hypot(x2 - x1, y2 - y1)
    readonly property string text: label !== "" ? label : Math.round(span) + " px"
    readonly property real ux: span > 0 ? (x2 - x1) / span : 1
    readonly property real uy: span > 0 ? (y2 - y1) / span : 0
    readonly property point t1a: Qt.point(x1 - uy * tick, y1 + ux * tick)
    readonly property point t1b: Qt.point(x1 + uy * tick, y1 - ux * tick)
    readonly property point t2a: Qt.point(x2 - uy * tick, y2 + ux * tick)
    readonly property point t2b: Qt.point(x2 + uy * tick, y2 - ux * tick)
    readonly property real pillW: txt.implicitWidth + 20
    readonly property real pillH: txt.implicitHeight + 8
    readonly property real cx: (x1 + x2) / 2
    readonly property real cy: (y1 + y2) / 2

    pts: [{ x: x1, y: y1 }, { x: x2, y: y2 }]
    svg: span < 0.5 ? "" : "M " + x1 + " " + y1 + " L " + x2 + " " + y2
        + " M " + t1a.x + " " + t1a.y + " L " + t1b.x + " " + t1b.y
        + " M " + t2a.x + " " + t2a.y + " L " + t2b.x + " " + t2b.y
    len: span + 4 * tick
    hits: G.hitsAlong(pts, Math.max(hitPad, tick), maxHits).concat(
        [{ x: cx - pillW / 2, y: cy - pillH / 2, width: pillW, height: pillH }])

    Rectangle {
        x: root.cx - width / 2; y: root.cy - height / 2
        width: root.pillW; height: root.pillH; radius: height / 2
        color: DrawTokens.glass
        border.width: 1; border.color: DrawTokens.hairline
        visible: root.span >= 0.5
        opacity: root.animating ? (root.progress >= 1 ? 1 : 0) : 1
        Behavior on opacity { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
        Text {
            id: txt
            anchors.centerIn: parent
            text: root.text; textFormat: Text.PlainText
            font.family: root.family; font.pixelSize: 14; font.weight: Font.Medium
            color: DrawTokens.ink
        }
    }
}
