// Circle-ask: the dimmed screen you drag a rectangle on. Pure drawing and mouse: it reports the rectangle in its own
// coordinates (picked) or that you gave up (cancelled); the shell turns that into desktop coordinates.
import QtQuick

Item {
    id: sel
    required property var ui        // the shell root: palette and fonts
    property string hint: "Drag around what you want to ask about"
    property bool showHint: true            // false on the screen that has the orb: its pill says it
    signal picked(real x, real y, real w, real h)
    signal cancelled()

    property real x0: 0
    property real y0: 0
    property real x1: 0
    property real y1: 0
    property bool dragging: false
    readonly property real rx: Math.min(x0, x1)
    readonly property real ry: Math.min(y0, y1)
    readonly property real rw: Math.abs(x1 - x0)
    readonly property real rh: Math.abs(y1 - y0)

    focus: true
    Keys.onEscapePressed: sel.cancelled()

    // four dim strips around the hole, so the selected part stays at full brightness
    readonly property color dim: "#80050609"
    Rectangle { color: sel.dim; x: 0; y: 0; width: sel.width; height: sel.dragging ? sel.ry : sel.height }
    Rectangle { color: sel.dim; visible: sel.dragging; x: 0; y: sel.ry; width: sel.rx; height: sel.rh }
    Rectangle { color: sel.dim; visible: sel.dragging; x: sel.rx + sel.rw; y: sel.ry; width: sel.width - sel.rx - sel.rw; height: sel.rh }
    Rectangle { color: sel.dim; visible: sel.dragging; x: 0; y: sel.ry + sel.rh; width: sel.width; height: sel.height - sel.ry - sel.rh }

    // the box is a line of beads with a crest running round it, and a bright bead on each corner (design/orb-bloom/Overlays.qml "region")
    property real phase: 0
    NumberAnimation on phase { from: 0; to: 1; duration: 2900; loops: Animation.Infinite; running: sel.dragging }
    Canvas {
        id: beads
        anchors.fill: parent
        visible: sel.dragging
        property real p: sel.phase
        onPChanged: if (visible) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            const x0 = sel.rx, y0 = sel.ry, x1 = sel.rx + sel.rw, y1 = sel.ry + sel.rh
            const pts = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            let L = 0; const seg = []
            for (let i = 0; i < 4; i++) { const a = pts[i], b = pts[(i + 1) % 4], d = Math.hypot(b[0] - a[0], b[1] - a[1]); seg.push([a, b, d]); L += d }
            if (L <= 0) return
            g.fillStyle = String(sel.ui.cyan)
            const n = Math.max(8, Math.round(L / 6))
            for (let i = 0; i < n; i++) {
                let d = i / n * L, s = 0
                while (s < 3 && d > seg[s][2]) { d -= seg[s][2]; s++ }
                const f = seg[s][2] > 0 ? d / seg[s][2] : 0
                const x = seg[s][0][0] + (seg[s][1][0] - seg[s][0][0]) * f, y = seg[s][0][1] + (seg[s][1][1] - seg[s][0][1]) * f
                const crest = Math.pow(Math.max(0, Math.cos((i / n - sel.phase) * 2 * Math.PI)), 12)
                g.globalAlpha = 0.5 + 0.5 * crest
                g.beginPath(); g.arc(x, y, 1.1 + 1.3 * crest, 0, 2 * Math.PI); g.fill()
            }
            g.globalAlpha = 1; g.fillStyle = "#ffffff"
            for (const q of pts) { g.beginPath(); g.arc(q[0], q[1], 3, 0, 2 * Math.PI); g.fill() }
        }
    }
    Rectangle {          // the live size of the box
        visible: sel.dragging && sel.rw > 40
        x: Math.max(0, sel.rx + sel.rw - width); y: Math.min(sel.height - height, sel.ry + sel.rh + 10)
        width: sizeLabel.implicitWidth + 20; height: 26; radius: 13
        color: "#e30a0b10"
        Text {
            id: sizeLabel
            anchors.centerIn: parent
            text: Math.round(sel.rw) + " × " + Math.round(sel.rh)
            color: "#ffffff"; font.family: sel.ui.sans; font.pixelSize: 13; font.features: { "tnum": 1 }
        }
    }
    // the orb's pill says what to do ("Circle to ask: Drag around what you want to ask about."); this hint is only for screens without the orb
    Rectangle {
        visible: !sel.dragging && sel.showHint
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height * 0.12
        width: hintText.implicitWidth + 36; height: 40; radius: 20
        color: "#e6121929"; border.color: sel.ui.hairline
        Text {
            id: hintText
            anchors.centerIn: parent
            text: sel.hint
            color: sel.ui.ink; font.family: sel.ui.sans; font.pixelSize: 14
        }
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.CrossCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onPressed: mouse => {
            if (mouse.button === Qt.RightButton) { sel.cancelled(); return }
            sel.x0 = sel.x1 = mouse.x; sel.y0 = sel.y1 = mouse.y; sel.dragging = true
        }
        onPositionChanged: mouse => { if (sel.dragging) { sel.x1 = mouse.x; sel.y1 = mouse.y } }
        onReleased: mouse => {
            if (!sel.dragging) return
            sel.dragging = false
            if (sel.rw < 8 || sel.rh < 8) return          // a click, not a drag: keep waiting
            sel.picked(sel.rx, sel.ry, sel.rw, sel.rh)
        }
    }
}
