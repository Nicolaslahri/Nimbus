import QtQuick
import QtQuick.Shapes
import "StrokeGeom.js" as G

// Base of every stroked drawing: a path with a dark casing (so it reads on any background) that draws itself on
// with a dash offset (240-620 ms, longer for longer strokes) or just appears when motion is reduced.
// Subclasses set svg / pts / len; everything else (colour, width, hits) is shared.
Item {
    id: root
    property string svg: ""                 // path in this item's coordinates
    property var pts: []                    // the same path as sampled points; hit rects and length come from it
    property real len: G.polyLen(pts)
    property var color: "cyan"              // token name or hex string
    property real lineWidth: 4
    property bool casing: true
    property var fill: "transparent"        // fill colour; fades in once the stroke is drawn
    property bool closed: false
    property string cap: "round"
    property bool animate: true
    property bool reducedMotion: DrawTokens.reducedMotion
    property real hitPad: Math.max(6, lineWidth)
    property int maxHits: 40
    property var hits: G.hitsAlong(pts, hitPad, maxHits)    // rects along the stroke, in this item's coordinates
    readonly property bool animating: animate && !reducedMotion
    readonly property int duration: animating ? DrawTokens.drawMs(len) : 0
    property real progress: animating ? 0 : 1
    readonly property bool drawn: progress >= 1
    signal finished()

    readonly property color strokeColor: DrawTokens.color(color)
    readonly property real casingW: lineWidth + DrawTokens.casingWidth * 2
    readonly property real pat: Math.max(1, len / Math.max(lineWidth, 1)) + 1     // dash units are stroke widths
    readonly property real patC: Math.max(1, len / Math.max(casingW, 1)) + 1

    function replay() {
        anim.stop()
        progress = animating ? 0 : 1
        if (animating) anim.start(); else finished()
    }

    NumberAnimation {
        id: anim
        target: root; property: "progress"; from: 0; to: 1
        duration: root.duration; easing.type: Easing.OutCubic
        running: root.animating && root.len > 0
        onFinished: root.finished()
    }
    Component.onCompleted: if (!animating) finished()

    Shape {
        visible: root.casing && root.svg !== ""
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: DrawTokens.casing
            strokeWidth: root.casingW
            fillColor: "transparent"
            capStyle: root.cap === "round" ? ShapePath.RoundCap : ShapePath.FlatCap
            joinStyle: ShapePath.RoundJoin
            strokeStyle: root.drawn ? ShapePath.SolidLine : ShapePath.DashLine
            dashPattern: [root.patC, root.patC]
            dashOffset: (1 - root.progress) * root.patC
            PathSvg { path: root.svg }
        }
    }
    Shape {
        visible: root.svg !== ""
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: root.strokeColor
            strokeWidth: root.lineWidth
            fillColor: root.fill === "transparent" ? "transparent" : Qt.alpha(DrawTokens.color(root.fill), root.fillAlpha)
            capStyle: root.cap === "round" ? ShapePath.RoundCap : ShapePath.FlatCap
            joinStyle: ShapePath.RoundJoin
            strokeStyle: root.drawn ? ShapePath.SolidLine : ShapePath.DashLine
            dashPattern: [root.pat, root.pat]
            dashOffset: (1 - root.progress) * root.pat
            PathSvg { path: root.svg }
        }
    }
    // the fill follows the stroke: nothing until the last third, then in
    readonly property real fillAlpha: Math.max(0, Math.min(1, (progress - 0.66) / 0.34)) * fillOpacity
    property real fillOpacity: 1
}
