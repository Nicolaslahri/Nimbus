import QtQuick
import QtQuick.Shapes
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Dim everything but the target: a scrim over the whole monitor with a rounded hole. The dim has NO hit region
// (`hits` is always empty) so clicks pass through it to the app below.
//   spec: { target: [x,y,w,h], color: scrim token, alpha, pad, radius }
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    anchors.fill: parent

    readonly property var scr: P.screenOf(mon)
    readonly property var tgt: P.toLocal(mon, spec.target || [0, 0, 0, 0])
    readonly property real padPt: DM.size(mon, spec.pad === undefined ? 12 : spec.pad)
    readonly property var hole: P.pad(tgt, padPt)
    readonly property real rad: Math.min(DM.size(mon, spec.radius === undefined ? 14 : spec.radius), hole.w / 2, hole.h / 2)
    readonly property color base: DrawTokens.color(spec.color, "scrim")
    readonly property color dim: Qt.alpha(base, base.a * (spec.alpha === undefined ? 1 : spec.alpha))   // token alpha, scaled
    readonly property var hits: []
    readonly property var box: P.toAbs(mon, hole)
    readonly property string pathD: "M 0 0 L " + scr.w + " 0 L " + scr.w + " " + scr.h + " L 0 " + scr.h + " Z "
                                    + P.roundRect(hole.x, hole.y, hole.w, hole.h, rad)

    Shape {
        id: dimShape
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        opacity: root.reduced ? 1 : 0
        NumberAnimation on opacity { running: !root.reduced; from: 0; to: 1; duration: DrawTokens.cardMs; easing.type: Easing.OutCubic }
        ShapePath {
            fillRule: ShapePath.OddEvenFill
            fillColor: root.dim   // the token's own alpha (60%): the page underneath stays readable
            strokeColor: "transparent"
            PathSvg { path: root.pathD }
        }
        ShapePath {   // a hairline ring so the edge of the hole is crisp on any content
            fillColor: "transparent"
            strokeColor: DrawTokens.hairline
            strokeWidth: 1
            PathSvg { path: P.roundRect(root.hole.x, root.hole.y, root.hole.w, root.hole.h, root.rad) }
        }
    }
}
