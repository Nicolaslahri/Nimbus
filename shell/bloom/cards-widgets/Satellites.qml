// Things that keep running while the orb is busy with something else: a timer, music, a long job, a job that
// failed. Each is a small capsule held near the orb on a short strand, on the side away from the pill. It shows
// the one value worth a glance; hover names it, click hands it the orb.
// Port of design/orb-bloom/Satellites.qml: the items are real (cards_beats.js satellites(): ui.liveItems() timers and music,
// ui.bgJobs jobs), so a timer drains against the wall clock `nowS` and a job shows the percent the daemon reports.
import QtQuick

Item {
    id: sats
    property real cx: 0
    property real cy: 0
    property real r: 92
    property color tint: "#83e4fa"
    property string family: "sans-serif"
    property real clock: 0
    property bool mirrored: false       // the pill is on the left: sit on the right
    property bool hc: false
    property bool shown: true
    property bool offscreen: false      // stills: software canvases, no wall-clock animation
    property real nowS: 0               // wall clock in seconds (the Layer ticks it while something is on screen)
    readonly property int count: rep.count
    function capsules() { const l = []; for (let i = 0; i < rep.count; i++) { const it = rep.itemAt(i); if (it && it.visible) l.push(it) } return l }
    property var items: []              // [{ id, kind: "timer" | "music" | "job" | "failed", label, total, end | pct }]
    signal chosen(string id)
    readonly property var slots: [196, 172, 220, 148]       // degrees, screen sense (180 is straight left)

    // the tethers: a box round the orb (they are only as long as the capsules sit), and nothing at all while there are no capsules.
    // It used to cover the whole screen and repaint with every tick of the clock, even empty.
    Canvas {
        id: tethers
        readonly property real reach: sats.r + 70
        x: sats.cx - reach; y: sats.cy - reach; width: 2 * reach; height: width
        visible: rep.count > 0
        renderTarget: sats.offscreen ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: sats.offscreen ? Canvas.Cooperative : Canvas.Threaded
        property real t: sats.clock
        onTChanged: if (visible) requestPaint()
        onVisibleChanged: if (visible) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            g.translate(-tethers.x, -tethers.y)
            g.fillStyle = String(sats.tint)
            for (let i = 0; i < rep.count; i++) {
                const it = rep.itemAt(i); if (!it || it.k < 0.02) continue
                const a = it.a, x0 = sats.cx + Math.cos(a) * (sats.r + 3), y0 = sats.cy + Math.sin(a) * (sats.r + 3)
                const x1 = it.ax, y1 = it.ay, n = Math.max(2, Math.round(Math.hypot(x1 - x0, y1 - y0) / 5))
                for (let j = 1; j < n; j++) {
                    g.globalAlpha = (0.22 + 0.3 * Math.sin(j * 0.9 - t * 4)) * it.k
                    g.beginPath(); g.arc(x0 + (x1 - x0) * j / n, y0 + (y1 - y0) * j / n, 0.9, 0, 2 * Math.PI); g.fill()
                }
            }
        }
    }
    Repeater {
        id: rep
        model: sats.items
        Rectangle {
            id: cap
            required property var modelData
            required property int index
            property real k: sats.shown ? 1 : 0
            Behavior on k { enabled: !sats.offscreen; SequentialAnimation { PauseAnimation { duration: sats.shown ? 120 + cap.index * 70 : 0 }
                NumberAnimation { duration: sats.shown ? 460 : 220; easing.type: sats.shown ? Easing.OutBack : Easing.InCubic } } }
            readonly property real deg: sats.mirrored ? 180 - sats.slots[index % 4] : sats.slots[index % 4]
            readonly property real a: deg * Math.PI / 180
            readonly property real bob: Math.sin(sats.clock * 1.1 + index * 1.9) * 3
            // the point where its strand ends: the capsule's near edge
            readonly property real ax: sats.cx + Math.cos(a) * (sats.r + 6 + 26 * k)
            readonly property real ay: sats.cy + Math.sin(a) * (sats.r + 6 + 26 * k) + bob
            readonly property bool hot: hit.containsMouse
            readonly property bool bad: modelData.kind === "failed"
            readonly property color ink: bad ? "#ffb26b" : sats.tint
            width: row.implicitWidth + 22; height: 32; radius: 16
            Behavior on width { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
            x: sats.mirrored ? ax : ax - width; y: ay - 16
            opacity: Math.min(1, k * 1.5); scale: 0.5 + 0.5 * k
            transformOrigin: sats.mirrored ? Item.Left : Item.Right
            visible: k > 0.01
            color: sats.hc ? "#000000" : hot ? "#f2141624" : "#e30a0b10"
            border.width: sats.hc ? 2 : 1; border.color: sats.hc ? "#ffffff" : Qt.alpha(ink, hot ? 0.6 : 0.22)

            // live values
            readonly property real remain: Math.max(0, (modelData.end || 0) - sats.nowS)
            readonly property real pct: Math.min(0.99, modelData.pct || 0)
            readonly property real frac: modelData.kind === "timer" ? remain / (modelData.total || 1) : modelData.kind === "job" ? pct : 0
            readonly property string value: modelData.kind === "timer" ? Math.floor(remain / 60) + ":" + String(Math.floor(remain % 60)).padStart(2, "0")
                                          : modelData.kind === "job" ? Math.round(pct * 100) + "%" : modelData.kind === "failed" ? "Failed" : ""
            Row {
                id: row
                x: 8; anchors.verticalCenter: parent.verticalCenter; spacing: 7
                Canvas {            // the mark: a ring that drains or fills, a turning cover, a warning bead
                    width: 18; height: 18; anchors.verticalCenter: parent.verticalCenter
                    property real f: cap.frac
                    property real t: cap.modelData.kind === "music" ? sats.clock : 0
                    renderTarget: sats.offscreen ? Canvas.Image : Canvas.FramebufferObject
                    renderStrategy: sats.offscreen ? Canvas.Cooperative : Canvas.Threaded
                    onFChanged: requestPaint(); onTChanged: requestPaint()
                    onPaint: {
                        const g = getContext("2d"); g.reset()
                        const c = 9, col = String(cap.ink), kind = cap.modelData.kind
                        if (kind === "music") {
                            g.save(); g.translate(c, c); g.rotate(t * 0.9)
                            const gr = g.createLinearGradient(-8, -8, 8, 8); gr.addColorStop(0, "#ff7a1a"); gr.addColorStop(0.5, "#e0265f"); gr.addColorStop(1, "#7a1fd1")
                            g.fillStyle = gr; g.beginPath(); g.arc(0, 0, 8, 0, 2 * Math.PI); g.fill()
                            g.fillStyle = "#ffe1a3"; g.beginPath(); g.arc(3, -2.5, 2.4, 0, 2 * Math.PI); g.fill(); g.restore()
                            g.fillStyle = "#0a0b10"; g.beginPath(); g.arc(c, c, 1.4, 0, 2 * Math.PI); g.fill()
                        } else if (kind === "failed") {
                            g.strokeStyle = col; g.lineWidth = 1.7; g.lineCap = "round"
                            g.beginPath(); g.arc(c, c, 7, 0, 2 * Math.PI); g.stroke()
                            g.beginPath(); g.moveTo(c, 5); g.lineTo(c, 10); g.stroke(); g.fillStyle = col; g.beginPath(); g.arc(c, 13, 1.1, 0, 2 * Math.PI); g.fill()
                        } else {
                            g.fillStyle = col
                            for (let i = 0; i < 16; i++) {
                                const q = -Math.PI / 2 + i / 16 * 2 * Math.PI
                                g.globalAlpha = i / 16 < f ? 1 : 0.22
                                g.beginPath(); g.arc(c + Math.cos(q) * 7, c + Math.sin(q) * 7, 1.15, 0, 2 * Math.PI); g.fill()
                            }
                        }
                    }
                }
                Row {               // music: three bars that move with it
                    visible: cap.modelData.kind === "music"; spacing: 2; anchors.verticalCenter: parent.verticalCenter; height: 14
                    Repeater { model: 3; Rectangle { required property int index; width: 2.5; radius: 1.25; color: cap.ink
                        height: 4 + 9 * Math.abs(Math.sin(sats.clock * (5 + index * 1.7) + index)); anchors.bottom: parent.bottom } }
                }
                Text {
                    visible: cap.value !== ""; anchors.verticalCenter: parent.verticalCenter
                    text: cap.value; color: cap.bad ? "#ffca89" : "#ffffff"
                    font.family: sats.family; font.pixelSize: 14; font.weight: Font.Medium; font.features: { "tnum": 1 }
                }
                Text {              // hover: what it is
                    visible: cap.hot; anchors.verticalCenter: parent.verticalCenter
                    text: cap.modelData.label; color: sats.hc ? "#ffffff" : "#aab0c6"
                    font.family: sats.family; font.pixelSize: 13
                }
            }
            MouseArea { id: hit; anchors.fill: parent; anchors.margins: -4; hoverEnabled: true; enabled: sats.shown; cursorShape: Qt.PointingHandCursor; onClicked: sats.chosen(cap.modelData.id) }
        }
    }
}
