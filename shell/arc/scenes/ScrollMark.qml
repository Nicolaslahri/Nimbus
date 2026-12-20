// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// ScrollMark: direction chevrons beside the scroll drum (the firmware has none; this is the Nimbus
// replacement for the "SCROLL UP / SCROLL DOWN" title swap, which ArcView cannot do per frame).
// Loaded by ArcView for the scroll scene (card and full presets); `arc` is set to the owning ArcView.
import QtQuick
import QtQuick.Shapes

Item {
    id: mark
    property var arc: null
    readonly property int dir: arc ? arc.scrollDir : 0
    readonly property bool still: !arc || arc.reducedMotion || !arc.animate
    readonly property real sc: Math.min(width, height) / 360
    property real phase: 0
    property color tint: arc ? arc.accent : "#83e4fa"

    NumberAnimation on phase {
        from: 0; to: 1; duration: 1180; loops: Animation.Infinite
        running: mark.dir !== 0 && !mark.still && mark.visible
    }

    Repeater {
        model: 6                       // 3 chevrons on each side of the drum
        delegate: Shape {
            id: chev
            readonly property int side: index < 3 ? -1 : 1
            readonly property real q: mark.still ? (index % 3 + 0.5) / 3 : (mark.phase + (index % 3) / 3) % 1
            readonly property real d: mark.dir === 0 ? 1 : mark.dir
            // chevron travels with the page: down for SCROLL DOWN, up for SCROLL UP
            x: mark.width / 2 + side * 135 * mark.sc - width / 2
            y: mark.height / 2 + (d > 0 ? -58 + 116 * q : 58 - 116 * q) * mark.sc - height / 2
            width: 20 * mark.sc; height: 12 * mark.sc
            opacity: mark.dir === 0 ? 0 : Math.sin(Math.PI * q) * 0.7
            visible: opacity > 0.01
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: mark.tint
                strokeWidth: Math.max(1, 2 * mark.sc)
                fillColor: "transparent"
                capStyle: ShapePath.RoundCap
                joinStyle: ShapePath.RoundJoin
                startX: 0; startY: chev.d > 0 ? 0 : chev.height
                PathLine { x: chev.width / 2; y: chev.d > 0 ? chev.height : 0 }
                PathLine { x: chev.width; y: chev.d > 0 ? 0 : chev.height }
            }
        }
    }
}
