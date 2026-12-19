import QtQuick
import QtQuick.Shapes

// Leader line from a card to its target: dark casing under the stroke, drawn on from the card, a dot at the target.
Item {
    id: root
    property point from
    property point to
    property color color: DrawTokens.cyan
    property bool reduced: DrawTokens.reducedMotion
    property int delay: 0
    property real wid: 2
    readonly property real len: Math.hypot(to.x - from.x, to.y - from.y)
    readonly property real cw: wid + DrawTokens.casingWidth * 2
    property real prog: reduced ? 1 : 0
    anchors.fill: parent
    visible: len > 1

    SequentialAnimation on prog {
        running: !root.reduced
        PauseAnimation { duration: root.delay }
        NumberAnimation { to: 1; duration: Math.round(Math.max(DrawTokens.fadeMs, Math.min(DrawTokens.drawMsMax, 120 + root.len * 0.9))); easing.type: Easing.OutCubic }
    }

    Repeater {
        model: [{ w: root.cw, c: DrawTokens.casing }, { w: root.wid, c: root.color }]
        delegate: Shape {
            required property var modelData
            anchors.fill: root
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                readonly property real pat: Math.max(1, root.len / modelData.w) + 1
                strokeColor: modelData.c
                strokeWidth: modelData.w
                fillColor: "transparent"
                capStyle: ShapePath.RoundCap
                strokeStyle: root.prog >= 1 ? ShapePath.SolidLine : ShapePath.DashLine
                dashPattern: [pat, pat]
                dashOffset: (1 - root.prog) * pat
                startX: root.from.x; startY: root.from.y
                PathLine { x: root.to.x; y: root.to.y }
            }
        }
    }
    Rectangle {   // the dot that sits on the target edge
        width: 8; height: 8; radius: 4
        x: root.to.x - 4; y: root.to.y - 4
        color: root.color
        border.width: DrawTokens.casingWidth; border.color: DrawTokens.casing
        opacity: root.prog >= 1 ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
    }
}
