// The skin of a desktop widget: a small glass tile edged in beads, the same family as the pills, with a cross that shows on
// hover. Port of the Tile in design/orb-bloom/Overlays.qml. It draws only the chrome; the widget's own picture sits above it
// (shell/WidgetView.qml). Hosted in a separate window per widget, so it keeps its own slow clock.
import QtQuick

Item {
    id: tile
    property color tint: "#83e4fa"
    property bool hc: false
    property bool hovered: false
    property bool dragging: false
    property bool bare: false           // a widget with no background of its own ("none"): no glass, no beads
    property real radius: 22
    property bool still: false          // reduced motion / stills: the beads do not run
    property real delay: 0              // each tile's crest starts somewhere else
    property real clock: 0
    signal hideRequested()

    Timer { interval: 200; repeat: true; running: tile.visible && !tile.bare && !tile.still && tile.hovered; onTriggered: tile.clock += 0.2 * 6 }
    Timer { interval: 1000; repeat: true; running: tile.visible && !tile.bare && !tile.still && !tile.hovered; onTriggered: tile.clock += 1 * 6 }

    Rectangle {
        anchors.fill: parent; radius: tile.radius; visible: !tile.bare
        color: tile.hc ? "#000000" : tile.dragging ? "#f2141624" : "#e30a0b10"
        border.width: tile.hc ? 2 : 0; border.color: "#ffffff"
    }
    Canvas {
        anchors.fill: parent; anchors.margins: -3; visible: !tile.bare
        property real c: tile.clock
        property color ink: tile.tint
        onCChanged: if (tile.visible) requestPaint()
        onInkChanged: requestPaint()
        onWidthChanged: requestPaint()
        onHeightChanged: requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset(); g.fillStyle = String(ink)
            const w = width - 6, h = height - 6, r = Math.min(tile.radius, w / 2, h / 2)
            if (w < 8 || h < 8) return
            const per = 2 * (w + h - 4 * r) + 2 * Math.PI * r, n = Math.round(per / 7)
            const segs = [w - 2 * r, Math.PI * r / 2, h - 2 * r, Math.PI * r / 2, w - 2 * r, Math.PI * r / 2, h - 2 * r, Math.PI * r / 2]
            for (let i = 0; i < n; i++) {
                let d = i / n * per, x, y, s = 0
                while (d > segs[s]) { d -= segs[s]; s++ }
                const f = d / segs[s], qa = f * Math.PI / 2
                if (s === 0) { x = r + d; y = 0 } else if (s === 1) { x = w - r + Math.sin(qa) * r; y = r - Math.cos(qa) * r }
                else if (s === 2) { x = w; y = r + d } else if (s === 3) { x = w - r + Math.cos(qa) * r; y = h - r + Math.sin(qa) * r }
                else if (s === 4) { x = w - r - d; y = h } else if (s === 5) { x = r - Math.sin(qa) * r; y = h - r + Math.cos(qa) * r }
                else if (s === 6) { x = 0; y = h - r - d } else { x = r - Math.cos(qa) * r; y = r - Math.sin(qa) * r }
                const crest = Math.pow(Math.max(0, Math.cos((i / n - (c * 0.06 + tile.delay)) * 2 * Math.PI)), 20)
                g.globalAlpha = 0.2 + 0.8 * crest; g.beginPath(); g.arc(x + 3, y + 3, 0.9 + 1.1 * crest, 0, 2 * Math.PI); g.fill()
            }
        }
    }
    Rectangle {         // hide this one
        z: 3; x: parent.width - 30; y: 8; width: 22; height: 22; radius: 11
        opacity: tile.hovered && !tile.dragging ? 1 : 0; visible: opacity > 0.01
        Behavior on opacity { NumberAnimation { duration: 140 } }
        color: xh.containsMouse ? Qt.alpha(tile.tint, 0.3) : "#1fffffff"
        Accessible.role: Accessible.Button; Accessible.name: "Hide this widget"
        Text { anchors.centerIn: parent; text: "✕"; color: "#ffffff"; font.pixelSize: 11 }
        MouseArea { id: xh; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: tile.hideRequested() }
    }
}
