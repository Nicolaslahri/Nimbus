import QtQuick
import QtQuick.Shapes

// A small ring that sits beside the pointer Nimbus has parked on the final button, draining with the review pause.
// Lives in the overlay layer next to CursorGuide (Linux pointer window, Windows overlay). Click-through, no text but
// the number. Draws nothing when the pause has no button to rest on (keyboard sends, commands).
//
// Contract: ui.review = {id, seconds, t0 (ms), rect [x,y,w,h] in this window's coordinates or null, ended,
// screenWidth, screenHeight}. A host whose coordinates differ from ui.review (the Linux pointer window is offset
// by its screen) passes the converted data through `info`.
Item {
    id: badge
    required property var ui
    property var info: ui.review
    readonly property var r: info
    readonly property bool shown: r !== null && r !== undefined && r.rect !== null && r.rect !== undefined && r.rect.length === 4
                                  && (r.ended === undefined || r.ended === "" || r.ended === null)
    readonly property real size: 38
    property real now: Date.now()
    readonly property real total: r ? Math.max(0.1, r.seconds) : 1
    readonly property real remaining: r ? Math.max(0, Math.min(total, total - (now - r.t0) / 1000)) : 0
    readonly property real fraction: remaining / total

    readonly property real areaW: r && r.screenWidth ? r.screenWidth : (parent ? parent.width : 0)
    readonly property real areaH: r && r.screenHeight ? r.screenHeight : (parent ? parent.height : 0)
    // Right of the button, 12 px away; on the left when that would leave the screen.
    readonly property real wantX: shown ? r.rect[0] + r.rect[2] + 12 : 0
    readonly property bool flip: areaW > 0 && wantX + size > areaW - 4
    x: shown ? (flip ? r.rect[0] - 12 - size : wantX) : 0
    y: shown ? Math.max(4, Math.min(areaH > 0 ? areaH - size - 4 : 100000, r.rect[1] + r.rect[3] / 2 - size / 2)) : 0
    width: size; height: size
    visible: opacity > 0
    opacity: shown ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: 160 } }
    onShownChanged: if (shown) now = Date.now()
    Timer {
        running: badge.shown; interval: 33; repeat: true
        onTriggered: badge.now = Date.now()
    }

    Rectangle {
        anchors.fill: parent; radius: width / 2
        color: "#f515182a"; border.width: 1; border.color: Qt.alpha(badge.ui.cyan, 0.55)
    }
    Shape {
        anchors.fill: parent; antialiasing: true
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: "#20ffffff"; strokeWidth: 2.5; fillColor: "transparent"
            PathAngleArc { centerX: 19; centerY: 19; radiusX: 16.5; radiusY: 16.5; startAngle: -90; sweepAngle: 359.9 }
        }
        ShapePath {
            strokeColor: badge.ui.cyan; strokeWidth: 2.5; fillColor: "transparent"; capStyle: ShapePath.RoundCap
            PathAngleArc { centerX: 19; centerY: 19; radiusX: 16.5; radiusY: 16.5; startAngle: -90; sweepAngle: Math.max(0.1, badge.fraction * 359.9) }
        }
    }
    Text {
        anchors.centerIn: parent
        text: Math.ceil(badge.remaining - 0.0001)
        color: badge.ui.ink; font.family: badge.ui.sans; font.pixelSize: 13; font.weight: Font.Medium
        font.features: { "tnum": 1 }
    }
}
