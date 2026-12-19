import QtQuick
import QtQuick.Shapes
import ".."

// Auto-deny countdown. Ring drains clockwise; seconds shown inside. Ink turns warning at <=10 s.
// The number is the meaning-bearing part, the ring only a visual aid, so the whole item is a11y-ignored
// (ConfirmSheet announces 30 s and 10 s through its Announcer).
Item {
    id: root
    property int total: 60
    property int remaining: 60
    property int size: 36
    readonly property bool urgent: remaining <= 10
    readonly property color ink: urgent ? Theme.warning : Theme.accentText
    implicitWidth: size
    implicitHeight: size
    Accessible.ignored: true
    Shape {
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            fillColor: "transparent"; strokeColor: Theme.hc ? Theme.textDim : Theme.stroke; strokeWidth: 3
            PathAngleArc { centerX: root.size / 2; centerY: root.size / 2; radiusX: root.size / 2 - 3; radiusY: root.size / 2 - 3; startAngle: 0; sweepAngle: 360 }
        }
        ShapePath {
            fillColor: "transparent"; strokeColor: root.ink; strokeWidth: 3; capStyle: ShapePath.RoundCap
            PathAngleArc {
                centerX: root.size / 2; centerY: root.size / 2; radiusX: root.size / 2 - 3; radiusY: root.size / 2 - 3
                startAngle: -90
                sweepAngle: root.total > 0 ? 359.9 * Math.max(0, Math.min(1, root.remaining / root.total)) : 0
            }
        }
    }
    Text {
        anchors.centerIn: parent
        text: root.remaining
        color: root.urgent ? Theme.warning : Theme.text
        font: Type.font("caption")
        renderType: Text.NativeRendering
        Accessible.ignored: true
    }
}
