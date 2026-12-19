import QtQuick

// Marker highlight over text: a translucent bar that sweeps on left to right..
// (Not a stroke: no casing, because the bar must not hide the words under it.)
Item {
    id: root
    property real bx: 0
    property real by: 0
    property real bw: 120
    property real bh: 24
    property var color: "amber"
    property real alpha: 0.5
    property real radius: 4
    property bool animate: true
    property bool reducedMotion: DrawTokens.reducedMotion
    readonly property bool animating: animate && !reducedMotion
    readonly property int duration: animating ? Math.round(Math.max(DrawTokens.drawMsMin, Math.min(DrawTokens.drawMsMax, DrawTokens.drawMsMin + bw * 0.9))) : 0
    property real progress: animating ? 0 : 1
    readonly property bool drawn: progress >= 1
    readonly property var hits: [{ x: bx, y: by, width: bw, height: bh }]   // the bar itself
    signal finished()
    function replay() { sweep.stop(); progress = animating ? 0 : 1; if (animating) sweep.start(); else finished() }

    NumberAnimation {
        id: sweep
        target: root; property: "progress"; from: 0; to: 1
        duration: root.duration; easing.type: Easing.OutCubic
        running: root.animating
        onFinished: root.finished()
    }
    Component.onCompleted: if (!animating) finished()

    Rectangle {
        x: root.bx; y: root.by; height: root.bh
        width: root.bw * root.progress
        radius: root.radius
        color: Qt.alpha(DrawTokens.color(root.color), root.alpha)
    }
}
