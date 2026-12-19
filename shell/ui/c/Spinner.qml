import QtQuick
import QtQuick.Shapes
import ".."

// Accent arc. Reduced motion = static arc (pair with a text label at the call site).
Item {
    id: root
    property int size: 16
    property color color: Theme.accentText
    property real thickness: size >= 20 ? 2.5 : 2
    implicitWidth: size
    implicitHeight: size
    Accessible.role: Accessible.Indicator
    Accessible.name: qsTr("Working")
    Shape {
        id: shape
        anchors.fill: parent
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            fillColor: "transparent"
            strokeColor: Theme.stroke
            strokeWidth: root.thickness
            PathAngleArc { centerX: root.size / 2; centerY: root.size / 2
                radiusX: root.size / 2 - root.thickness; radiusY: radiusX; startAngle: 0; sweepAngle: 360 }
        }
        ShapePath {
            fillColor: "transparent"
            strokeColor: root.color
            strokeWidth: root.thickness
            capStyle: ShapePath.RoundCap
            PathAngleArc { centerX: root.size / 2; centerY: root.size / 2
                radiusX: root.size / 2 - root.thickness; radiusY: radiusX; startAngle: -90; sweepAngle: 100 }
        }
        RotationAnimator on rotation {
            from: 0; to: 360; duration: 900; loops: Animation.Infinite
            running: root.visible && !Motion.reduced && root.opacity > 0
        }
    }
}
