// The small things Nimbus draws over the screen, in the same beads: subtitles, the pointer it guides and the ring
// round what it is about to press, the box you drag to ask about something, and the numbers for clicking by voice.
// Stand-in screen content (the grey shapes) is only there so the marks have something to sit on.
import QtQuick

Item {
    id: ov
    property string kind: ""            // "subtitles" | "pointer" | "region" | "badges"
    property color tint: "#83e4fa"
    property string family: "sans-serif"
    property real clock: 0
    property real t: 0                  // seconds since this overlay came up
    opacity: kind !== "" ? 1 : 0
    visible: opacity > 0.01
    Behavior on opacity { NumberAnimation { duration: 320 } }
    property string shown: ""
    onKindChanged: if (kind !== "") shown = kind

    // a stand-in app window for the marks to point at
    Item {
        id: stage
        visible: ov.shown !== "subtitles"
        x: (parent.width - 640) / 2; y: 70; width: 640; height: 330
        Rectangle { anchors.fill: parent; radius: 18; color: "#14ffffff"; border.width: 1; border.color: "#14ffffff" }
        Rectangle { x: 22; y: 20; width: 180; height: 10; radius: 5; color: "#26ffffff" }
        Repeater { model: 6; Rectangle { required property int index; x: 22 + (index % 3) * 204; y: 56 + Math.floor(index / 3) * 112; width: 188; height: 96; radius: 12; color: "#0fffffff" } }
        Rectangle { id: target; x: 486; y: 284; width: 132; height: 32; radius: 16; color: "#1fffffff"
            Text { anchors.centerIn: parent; text: "Export"; color: "#c2c7d8"; font.family: ov.family; font.pixelSize: 14 } }
    }
    Canvas {
        anchors.fill: parent
        property real c: ov.clock
        onCChanged: if (ov.visible) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            const col = String(ov.tint), k = ov.shown, sx = stage.x, sy = stage.y
            g.fillStyle = col; g.strokeStyle = col
            const beadsAlong = (pts, closed, phase) => {          // beads along a polyline, a crest running round it
                let L = 0; const seg = []
                for (let i = 0; i < pts.length - (closed ? 0 : 1); i++) { const a = pts[i], b = pts[(i + 1) % pts.length], d = Math.hypot(b[0] - a[0], b[1] - a[1]); seg.push([a, b, d]); L += d }
                const n = Math.round(L / 6)
                for (let i = 0; i < n; i++) {
                    let d = i / n * L, s = 0
                    while (d > seg[s][2]) { d -= seg[s][2]; s++ }
                    const f = d / seg[s][2], x = seg[s][0][0] + (seg[s][1][0] - seg[s][0][0]) * f, y = seg[s][0][1] + (seg[s][1][1] - seg[s][0][1]) * f
                    const crest = Math.pow(Math.max(0, Math.cos((i / n - phase) * 2 * Math.PI)), 12)
                    g.globalAlpha = 0.5 + 0.5 * crest
                    g.beginPath(); g.arc(x, y, 1.1 + 1.3 * crest, 0, 2 * Math.PI); g.fill()
                }
            }
            if (k === "pointer") {
                // the ring round the button it is about to press
                const tx = sx + target.x, ty = sy + target.y, grow = 6 + 3 * Math.sin(c * 4)
                const r = 16 + grow, x0 = tx - grow, y0 = ty - grow, w = target.width + 2 * grow, h = target.height + 2 * grow
                const ring = []
                for (let a = 0; a < 40; a++) {
                    const q = a / 40 * 2 * Math.PI
                    const cx = x0 + w / 2 + Math.cos(q) * (w / 2 - r) * (Math.abs(Math.cos(q)) > 0 ? 1 : 0), cy = y0 + h / 2
                    ring.push([Math.max(x0 + r, Math.min(x0 + w - r, x0 + w / 2 + Math.cos(q) * w)) + Math.cos(q) * r, cy + Math.sin(q) * r])
                }
                beadsAlong(ring, true, (c * 0.5) % 1)
                // the pointer: it glides in along a soft curve and settles on the button
                const p = Math.min(1, ov.t / 1.4), e = 1 - Math.pow(1 - p, 3)
                const px = sx + 180 + (tx + 60 - sx - 180) * e, py = sy + 110 + (ty + 18 - sy - 110) * e - Math.sin(e * Math.PI) * 50
                for (let i = 1; i < 14; i++) {                   // its trail
                    const q = Math.max(0, e - i * 0.018), qx = sx + 180 + (tx + 60 - sx - 180) * q, qy = sy + 110 + (ty + 18 - sy - 110) * q - Math.sin(q * Math.PI) * 50
                    g.globalAlpha = 0.5 * (1 - i / 14); g.beginPath(); g.arc(qx, qy, 1.4, 0, 2 * Math.PI); g.fill()
                }
                g.globalAlpha = 1; g.fillStyle = "#ffffff"
                g.beginPath(); g.moveTo(px, py); g.lineTo(px + 15, py + 17); g.lineTo(px + 6.5, py + 16); g.lineTo(px + 2.5, py + 23); g.closePath(); g.fill()
                g.fillStyle = col
                const gl = g.createRadialGradient(px, py, 0, px, py, 26); gl.addColorStop(0, Qt.alpha(ov.tint, 0.35)); gl.addColorStop(1, "rgba(0,0,0,0)")
                g.fillStyle = gl; g.fillRect(px - 26, py - 26, 52, 52); g.fillStyle = col
            }
            else if (k === "region") {
                const p = Math.min(1, ov.t / 1.6), e = 1 - Math.pow(1 - p, 3)
                const x0 = sx + 30, y0 = sy + 48, x1 = x0 + 60 + 340 * e, y1 = y0 + 40 + 190 * e
                g.globalAlpha = 0.5; g.fillStyle = "#05060a"                               // dim everything but the box
                g.fillRect(0, 0, width, y0); g.fillRect(0, y1, width, height - y1); g.fillRect(0, y0, x0, y1 - y0); g.fillRect(x1, y0, width - x1, y1 - y0)
                g.fillStyle = col
                beadsAlong([[x0, y0], [x1, y0], [x1, y1], [x0, y1]], true, (c * 0.35) % 1)
                g.globalAlpha = 1; g.fillStyle = "#ffffff"
                for (const q of [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]) { g.beginPath(); g.arc(q[0], q[1], 3, 0, 2 * Math.PI); g.fill() }
            }
        }
    }
    // the size of the dragged box
    Rectangle {
        visible: ov.shown === "region"
        readonly property real e: 1 - Math.pow(1 - Math.min(1, ov.t / 1.6), 3)
        x: stage.x + 30 + 60 + 340 * e - width; y: stage.y + 48 + 40 + 190 * e + 10
        width: sz.implicitWidth + 20; height: 26; radius: 13; color: "#e30a0b10"
        Text { id: sz; anchors.centerIn: parent; text: Math.round(60 + 340 * parent.e) + " × " + Math.round(40 + 190 * parent.e); color: "#ffffff"; font.family: ov.family; font.pixelSize: 13; font.features: { "tnum": 1 } }
    }
    // numbers to say
    Repeater {
        model: ov.shown === "badges" ? 7 : 0
        Rectangle {
            id: bd
            required property int index
            readonly property var at: index < 6 ? [22 + (index % 3) * 204 + 8, 56 + Math.floor(index / 3) * 112 + 8] : [486 - 12, 284 - 10]
            x: stage.x + at[0]; y: stage.y + at[1]; width: 28; height: 28; radius: 14
            color: "#e30a0b10"; border.width: 1; border.color: Qt.alpha(ov.tint, 0.8)
            scale: 0; opacity: 0
            SequentialAnimation {
                running: true
                PauseAnimation { duration: 80 + bd.index * 60 }
                ParallelAnimation {
                    NumberAnimation { target: bd; property: "scale"; to: 1; duration: 320; easing.type: Easing.OutBack }
                    NumberAnimation { target: bd; property: "opacity"; to: 1; duration: 200 }
                }
            }
            Text { anchors.centerIn: parent; text: bd.index + 1; color: "#ffffff"; font.family: ov.family; font.pixelSize: 14; font.weight: Font.DemiBold }
        }
    }
    // subtitles: what was said, and under it what it means
    Column {
        visible: ov.shown === "subtitles"
        anchors.horizontalCenter: parent.horizontalCenter; y: 250; spacing: 6
        Text { anchors.horizontalCenter: parent.horizontalCenter; text: "Onde fica a farmácia mais próxima?"; color: "#aab0c6"; font.family: ov.family; font.pixelSize: 16
            opacity: Math.min(1, ov.t * 2) }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: st.implicitWidth + 56; height: 58; radius: 29; color: "#e30a0b10"
            Row {
                id: st
                anchors.centerIn: parent; spacing: 8
                Repeater {
                    model: "Where is the nearest pharmacy?".split(" ")
                    Text {
                        required property string modelData
                        required property int index
                        text: modelData; color: "#ffffff"; font.family: ov.family; font.pixelSize: 26
                        opacity: Math.max(0, Math.min(1, (ov.t - 0.3 - index * 0.16) * 4))
                        transform: Translate { y: 8 * (1 - Math.max(0, Math.min(1, (ov.t - 0.3 - index * 0.16) * 4))) }
                    }
                }
            }
            Row {       // a line of beads under the words, filling as they are spoken
                anchors.horizontalCenter: parent.horizontalCenter; y: parent.height - 9; spacing: 5
                Repeater { model: 28; Rectangle { required property int index; width: 2; height: 2; radius: 1; color: ov.tint; opacity: index / 28 < ov.t / 1.4 ? 0.9 : 0.2 } }
            }
        }
    }
}
