// ScreenOverlays: the small marks Nimbus draws over the screen, in the beads of design/orb-bloom/Overlays.qml: the subtitles (what was
// said above, what it means below, word by word, a line of beads filling under it), the ring round what it is about to press, the
// fingertip of air draw, and the hint that the widgets are hidden. Click-through: nothing here takes the mouse.
// The marks that need the mouse or their own windows (the circle-to-ask box, the numbers for voice click, the marked-up shapes) are
// drawn in their own windows (shell/RegionSelect.qml, shell/draw/*), restyled to match.
import QtQuick

Item {
    id: ov
    required property var scr                   // ScreenState
    property var kinds: []                      // screen_beats.overlays(): "subtitles" | "pointer" | "airdraw" | "widgets"
    property point origin: Qt.point(0, 0)       // the stage's top-left on the desktop (logical px)
    property string level: "normal"             // quiet | normal | detailed: how much of what Nimbus targets is ringed
    property color tint: "#83e4fa"
    property string family: "sans-serif"
    property real clock: 0
    property bool hc: false
    property real bottomMargin: 72
    property real maxWidth: Math.min(width * 0.7, 1100)
    property bool offscreen: false
    enabled: false

    function has(k) { return kinds.indexOf(k) >= 0 }

    // ---- subtitles
    readonly property var sub: scr.sub
    property real t0: 0                         // clock when the current line came up
    onSubChanged: t0 = clock
    readonly property real t: Math.max(0, clock - t0)
    readonly property var words: sub && sub.text ? String(sub.text).split(/\s+/).filter(w => w !== "") : []
    readonly property real step: Math.min(0.16, 1.6 / Math.max(1, words.length))
    Text { id: meas; visible: false; text: ov.sub ? ov.sub.text : ""; font.family: ov.family; font.pixelSize: 26 }
    Column {
        id: subs
        visible: ov.has("subtitles")
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height - ov.bottomMargin - height
        spacing: 6
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: text !== ""
            width: Math.min(implicitWidth, ov.maxWidth); elide: Text.ElideRight
            horizontalAlignment: Text.AlignHCenter
            text: ov.sub && ov.sub.original ? ov.sub.original : ""
            color: ov.hc ? "#ffffff" : "#aab0c6"; font.family: ov.family; font.pixelSize: 16
            opacity: Math.min(1, ov.t * 2)
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: flow.width + 56; height: flow.height + 34; radius: Math.min(29, height / 2)
            color: ov.hc ? "#000000" : "#e30a0b10"; border.width: ov.hc ? 2 : 0; border.color: "#ffffff"
            Flow {
                id: flow
                x: 28; y: 12; spacing: 8
                width: Math.min(ov.maxWidth - 56, meas.implicitWidth + 8 * ov.words.length)
                Repeater {
                    model: ov.words
                    Text {
                        required property string modelData
                        required property int index
                        readonly property real k: Math.max(0, Math.min(1, (ov.t - 0.3 - index * ov.step) * 4))
                        text: modelData; color: ov.sub && ov.sub.error ? "#ffb4b4" : "#ffffff"; font.family: ov.family; font.pixelSize: 26
                        opacity: ov.offscreen ? 1 : k
                        transform: Translate { y: ov.offscreen ? 0 : 8 * (1 - k) }
                    }
                }
            }
            Row {       // a line of beads under the words, filling as they are spoken
                anchors.horizontalCenter: parent.horizontalCenter; y: parent.height - 12; spacing: 5
                Repeater { model: 28; Rectangle { required property int index; width: 2; height: 2; radius: 1; color: ov.tint
                    opacity: index / 28 < (ov.offscreen ? 1 : ov.t / Math.max(0.6, 0.3 + ov.words.length * ov.step)) ? 0.9 : 0.2 } }
            }
        }
    }

    // ---- the ring round what it is about to press, and the fingertip of air draw
    Canvas {
        id: marks
        anchors.fill: parent
        visible: ov.has("pointer") || ov.has("airdraw") || ov.has("spot")
        renderTarget: ov.offscreen ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: ov.offscreen ? Canvas.Cooperative : Canvas.Threaded
        property real c: ov.clock
        onCChanged: if (visible) requestPaint()
        readonly property var ptr: ov.scr.ptr
        function allowed() {
            if (ov.level === "quiet") return false
            if (ov.level === "detailed" || !ptr) return true
            const a = ptr.action || "click"
            return a === "ads_click" || a === "keyboard" || a === "keyboard_command_key" || a === "click" || a === "type"
        }
        onPaint: {
            const g = getContext("2d"); g.reset()
            const col = String(ov.tint)
            const beadsAlong = (pts, closed, phase) => {          // beads along a polyline, a crest running round it
                let L = 0; const seg = []
                for (let i = 0; i < pts.length - (closed ? 0 : 1); i++) { const a = pts[i], b = pts[(i + 1) % pts.length], d = Math.hypot(b[0] - a[0], b[1] - a[1]); seg.push([a, b, d]); L += d }
                if (L <= 0) return
                const n = Math.max(8, Math.round(L / 6))
                for (let i = 0; i < n; i++) {
                    let d = i / n * L, s = 0
                    while (s < seg.length - 1 && d > seg[s][2]) { d -= seg[s][2]; s++ }
                    const f = seg[s][2] > 0 ? d / seg[s][2] : 0, x = seg[s][0][0] + (seg[s][1][0] - seg[s][0][0]) * f, y = seg[s][0][1] + (seg[s][1][1] - seg[s][0][1]) * f
                    const crest = Math.pow(Math.max(0, Math.cos((i / n - phase) * 2 * Math.PI)), 12)
                    g.globalAlpha = 0.5 + 0.5 * crest
                    g.beginPath(); g.arc(x, y, 1.1 + 1.3 * crest, 0, 2 * Math.PI); g.fill()
                }
            }
            g.fillStyle = col
            if (ov.has("pointer") && ptr && ptr.rect && allowed()) {
                const rc = ptr.rect, grow = 6 + (ov.offscreen ? 0 : 3 * Math.sin(ov.clock * 4))
                const x0 = rc[0] - ov.origin.x - grow, y0 = rc[1] - ov.origin.y - grow, w = rc[2] + 2 * grow, h = rc[3] + 2 * grow
                const r = Math.max(8, Math.min(16 + grow, Math.min(w, h) / 2))
                const ring = []
                const corner = (cx, cy, a0) => { for (let i = 0; i <= 6; i++) { const a = a0 + i / 6 * Math.PI / 2; ring.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]) } }
                corner(x0 + w - r, y0 + r, -Math.PI / 2); corner(x0 + w - r, y0 + h - r, 0); corner(x0 + r, y0 + h - r, Math.PI / 2); corner(x0 + r, y0 + r, Math.PI)
                beadsAlong(ring, true, (ov.clock * 0.5) % 1)
            }
            if (ov.has("spot") && ov.scr.spot && ov.level !== "quiet") {   // the thing the answer is about: the same beaded ring, drawn in
                const rc = ov.scr.spot.rect, grow = 8 + (ov.offscreen ? 0 : 3 * Math.sin(ov.clock * 3))
                const x0 = rc[0] - ov.origin.x - grow, y0 = rc[1] - ov.origin.y - grow, w = rc[2] + 2 * grow, h = rc[3] + 2 * grow
                const r = Math.max(10, Math.min(22 + grow, Math.min(w, h) / 2))
                const ring = []
                const corner = (cx, cy, a0) => { for (let i = 0; i <= 6; i++) { const a = a0 + i / 6 * Math.PI / 2; ring.push([cx + Math.cos(a) * r, cy + Math.sin(a) * r]) } }
                corner(x0 + w - r, y0 + r, -Math.PI / 2); corner(x0 + w - r, y0 + h - r, 0); corner(x0 + r, y0 + h - r, Math.PI / 2); corner(x0 + r, y0 + r, Math.PI)
                beadsAlong(ring, true, (ov.clock * 0.35) % 1)
                const lbl = ov.scr.spot.label
                if (lbl) {
                    g.globalAlpha = 0.92; g.font = "600 13px " + ov.family
                    const tw = g.measureText(lbl).width + 20, ly = y0 - 30 >= 4 ? y0 - 30 : y0 + h + 6
                    g.fillStyle = "rgba(14,18,34,0.86)"; g.beginPath(); g.roundedRect(x0, ly, tw, 24, 12, 12); g.fill()
                    g.fillStyle = "#e8f7ff"; g.fillText(lbl, x0 + 10, ly + 16); g.fillStyle = col
                }
            }
            if (ov.has("airdraw") && ov.scr.airX >= 0) {
                const px = ov.scr.airX, py = ov.scr.airY       // the fingertip is reported in this screen's coordinates
                const gl = g.createRadialGradient(px, py, 0, px, py, 26); gl.addColorStop(0, Qt.alpha(ov.tint, 0.35)); gl.addColorStop(1, "rgba(0,0,0,0)")
                g.globalAlpha = 1; g.fillStyle = gl; g.fillRect(px - 26, py - 26, 52, 52)
                g.fillStyle = "#ffffff"; g.beginPath(); g.arc(px, py, ov.scr.airDown ? 5.5 : 4.5, 0, 2 * Math.PI); g.fill()
                g.fillStyle = col
                for (let i = 0; i < 20; i++) { g.globalAlpha = ov.scr.airDown ? 0.9 : 0.35; const q = i / 20 * 2 * Math.PI + ov.clock; g.beginPath(); g.arc(px + Math.cos(q) * 15, py + Math.sin(q) * 15, 1.2, 0, 2 * Math.PI); g.fill() }
            }
        }
    }

    // ---- widgets hidden
    Text {
        visible: ov.has("widgets")
        anchors.horizontalCenter: parent.horizontalCenter; y: Math.round(parent.height * 0.18)
        text: "Widgets hidden  ·  the orb’s menu brings them back"; color: ov.hc ? "#ffffff" : "#aab0c6"; font.family: ov.family; font.pixelSize: 14
        opacity: 0.8
    }
}
