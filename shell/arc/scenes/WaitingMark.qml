// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// Overlay for the "waiting" scene: a thin consent ring that breathes slowly around the sculpture
// (the firmware's gate that waits). Amber is the consent tint (ArcPalette.amber). Static when
// reduced motion is on or the view is paused. Optional countdown: when arc.progress > 0 the ring's
// bright part shrinks with it (1 = full time left).
import QtQuick
import QtQuick.Shapes

Item {
    id: mark
    property var arc: null                     // the owning ArcView (set by its Loader)
    readonly property bool still: !arc || arc.reducedMotion || !arc.animate
    readonly property color tint: arc ? arc.accent : "#ffca89"
    readonly property real size: Math.min(width, height)
    readonly property real frac: arc && arc.progress > 0 ? Math.min(1, arc.progress) : 1
    property real breath: 0.5

    SequentialAnimation on breath {
        running: !mark.still && mark.visible
        loops: Animation.Infinite
        NumberAnimation { from: 0; to: 1; duration: 1100; easing.type: Easing.InOutSine }
        NumberAnimation { from: 1; to: 0; duration: 1100; easing.type: Easing.InOutSine }
    }

    Shape {
        anchors.centerIn: parent
        width: mark.size; height: mark.size
        antialiasing: true
        layer.enabled: false
        opacity: 0.22 + 0.4 * mark.breath
        ShapePath {
            strokeColor: mark.tint
            strokeWidth: Math.max(1, mark.size * 0.006)
            fillColor: "transparent"
            capStyle: ShapePath.RoundCap
            PathAngleArc {
                centerX: mark.size / 2; centerY: mark.size / 2
                radiusX: mark.size * 0.468; radiusY: mark.size * 0.468
                startAngle: -90; sweepAngle: 360 * mark.frac
            }
        }
    }
}
