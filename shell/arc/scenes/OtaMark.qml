// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_ui / arc_gfx: the HUD adds an OTA progress arc on the rim and a big "NN%" value).
//
// Overlay for the "ota" scene (full and card presets only; the orb never loads marks).
// A faint track ring plus a cyan progress ring at the rim, and the percent above the title.
import QtQuick

Item {
    id: mark
    property var arc: null                       // set by ArcView's Loader
    readonly property real p: arc ? Math.max(0, Math.min(1, arc.progress)) : 0
    readonly property color ring: arc ? arc.accent : "#83e4fa"
    readonly property color dimInk: arc ? arc.textDim : "#b0b4ce"

    onPChanged: cv.requestPaint()
    onRingChanged: cv.requestPaint()

    Canvas {
        id: cv
        anchors.fill: parent
        renderTarget: Canvas.Image
        onPaint: {
            var c = getContext("2d"), w = width, h = height
            c.reset()
            if (w < 2) return
            var cx = w / 2, cy = h / 2, r = Math.min(w, h) / 2 * (170 / 180)
            var lw = Math.max(1, Math.min(w, h) * 0.0075)
            c.lineCap = "round"
            c.lineWidth = lw
            c.strokeStyle = Qt.rgba(mark.ring.r, mark.ring.g, mark.ring.b, 0.16)
            c.beginPath(); c.arc(cx, cy, r, 0, Math.PI * 2); c.stroke()
            if (mark.p > 0.002) {
                c.strokeStyle = Qt.rgba(mark.ring.r, mark.ring.g, mark.ring.b, 0.85)
                c.beginPath()
                c.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * mark.p)
                c.stroke()
            }
        }
    }

    Text {
        visible: mark.arc && mark.arc.showTitle
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height * 0.115
        text: Math.round(mark.p * 100) + "%"
        color: mark.ring
        font.pixelSize: Math.round(parent.height * 0.06)
        font.weight: Font.DemiBold
        font.family: mark.arc && mark.arc.titleFont !== "" ? mark.arc.titleFont : Qt.application.font.family
    }
}
