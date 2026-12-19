import QtQuick
import QtQuick.Shapes
import ".."

// The identity mark: one accent pointer arrow whose tip sits exactly at (0,0) of this item,
// with a ring around the tip. Ring pulses; under reduced motion it is a static halo.
Item {
    id: root
    property real arrowScale: 1.5 * Math.max(1, Type.scale)
    property int ringSize: 36
    width: 0; height: 0
    Accessible.ignored: true

    Rectangle {
        id: ring
        width: root.ringSize; height: root.ringSize; radius: width / 2
        x: -width / 2; y: -height / 2
        color: Theme.tint(Theme.accent, 0.12)
        border.width: 2
        border.color: Theme.accent
        scale: Motion.reduced ? 1 : root.pulse * 0.95 + 0.55
        opacity: Motion.reduced ? 0.7 : 0.9 * (1 - root.pulse)
    }
    property real pulse: 0
    SequentialAnimation on pulse {
        running: !Motion.reduced && root.visible
        loops: Animation.Infinite
        NumberAnimation { from: 0; to: 1; duration: 1400; easing.type: Motion.enter }
        PauseAnimation { duration: 300 }
    }
    Shape {
        id: arrow
        antialiasing: true
        scale: root.arrowScale
        transformOrigin: Item.TopLeft
        ShapePath {
            fillColor: Theme.accent
            strokeColor: Theme.hc ? Theme.text : Theme.surfaceBase
            strokeWidth: 1.25
            joinStyle: ShapePath.RoundJoin
            PathSvg { path: "M 0 0 L 0 17 L 4.4 13.2 L 7.6 20.4 L 10.6 19 L 7.4 11.9 L 13 11.9 Z" }
        }
    }
}
