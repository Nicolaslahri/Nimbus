// Take-over: an amber ring of beads turns round the orb for as long as Nimbus holds the mouse and keyboard.
// Prototype: design/orb-bloom/Bloom.qml ("take-over" Canvas).
import QtQuick

Canvas {
    id: ring
    property bool on: false
    property real cx: 0
    property real cy: 0
    property real r: 92                 // the pill's radius: the ring sits 13 px outside it
    property real clock: 0
    property bool offscreen: false
    property real k: on ? 1 : 0
    Behavior on k { enabled: !ring.offscreen; NumberAnimation { duration: 400 } }
    onOnChanged: if (offscreen) k = on ? 1 : 0
    readonly property real reach: r + 30
    x: cx - reach; y: cy - reach; width: 2 * reach; height: width       // a box round the orb, not the whole screen
    visible: k > 0.01
    renderTarget: offscreen ? Canvas.Image : Canvas.FramebufferObject
    renderStrategy: offscreen ? Canvas.Cooperative : Canvas.Threaded
    onClockChanged: if (visible) requestPaint()
    onKChanged: requestPaint()
    onPaint: {
        const g = getContext("2d"); g.reset(); g.translate(-x, -y); g.fillStyle = "#ffb26b"
        const R = ring.r + 13, n = 54
        for (let i = 0; i < n; i++) {
            const a = i / n * 2 * Math.PI + clock * 0.5, crest = Math.pow(Math.max(0, Math.cos(a * 2 - clock * 3)), 6)
            g.globalAlpha = (0.3 + 0.7 * crest) * k
            g.beginPath(); g.arc(cx + Math.cos(a) * R, cy + Math.sin(a) * R, 1.1 + 1.2 * crest, 0, 2 * Math.PI); g.fill()
        }
    }
}
