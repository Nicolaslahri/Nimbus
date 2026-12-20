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
    property bool hc: false
    property bool widgetsHidden: false   // all of them, from the orb's menu
    property real ox: 0
    property real oy: 0
    property real t: 0                  // seconds since this overlay came up
    opacity: kind !== "" ? 1 : 0
    visible: opacity > 0.01
    Behavior on opacity { NumberAnimation { duration: 320 } }
    property string shown: ""
    onKindChanged: if (kind !== "") shown = kind

    // a stand-in app window for the marks to point at
    Item {
        id: stage
        visible: ["pointer", "region", "badges", "annotate"].indexOf(ov.shown) >= 0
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
            else if (k === "airdraw") {
                // the stroke so far: a looping line of beads, the newest brightest, a fingertip at its head
                const p = Math.min(1, ov.t / 3.2), n = Math.round(150 * p), cx = width / 2, cy = 235
                let hx = 0, hy = 0
                for (let i = 0; i <= n; i++) {
                    const q = i / 150 * 2 * Math.PI
                    hx = cx + Math.sin(q * 2) * 190 * (0.55 + 0.45 * Math.cos(q)); hy = cy + Math.sin(q * 3 + 0.6) * 92
                    g.globalAlpha = 0.35 + 0.65 * (i / Math.max(1, n)); g.beginPath(); g.arc(hx, hy, 1.9, 0, 2 * Math.PI); g.fill()
                }
                g.globalAlpha = 1; g.fillStyle = "#ffffff"; g.beginPath(); g.arc(hx, hy, 4.5, 0, 2 * Math.PI); g.fill()
                g.fillStyle = col
                if (p >= 1) {                                   // holding still: a ring fills, then the stroke is kept
                    const h = Math.min(1, (ov.t - 3.2) / 1.2)
                    for (let i = 0; i < 20; i++) { g.globalAlpha = i / 20 < h ? 1 : 0.2; const q = -Math.PI / 2 + i / 20 * 2 * Math.PI
                        g.beginPath(); g.arc(hx + Math.cos(q) * 15, hy + Math.sin(q) * 15, 1.3, 0, 2 * Math.PI); g.fill() }
                }
            }
            else if (k === "annotate") {
                const e = v => Math.max(0, Math.min(1, (ov.t - v) / 0.5))
                // spotlight: everything dims but one card
                const sx0 = sx + 226 + 94, sy0 = sy + 56 + 48
                g.globalAlpha = 0.55 * e(0.2); g.fillStyle = "#05060a"
                g.beginPath(); g.rect(0, 0, width, sy + 345); g.arc(sx0, sy0, 78, 0, 2 * Math.PI, true); g.fill()
                g.fillStyle = col
                const ring = []; for (let a = 0; a < 48; a++) ring.push([sx0 + Math.cos(a / 48 * 6.283) * 78, sy0 + Math.sin(a / 48 * 6.283) * 78])
                g.save(); g.globalAlpha = e(0.2); beadsAlong(ring, true, (c * 0.3) % 1); g.restore()
                // a measure: a bead line with end ticks
                const mx0 = sx + 22, mx1 = sx + 210, my = sy + 188
                g.globalAlpha = e(1.2); beadsAlong([[mx0, my], [mx0 + (mx1 - mx0) * e(1.2), my]], false, 2)
                g.globalAlpha = e(1.2); g.fillStyle = "#ffffff"; g.fillRect(mx0 - 1, my - 7, 2, 14); g.fillRect(mx0 + (mx1 - mx0) * e(1.2) - 1, my - 7, 2, 14); g.fillStyle = col
                // a callout's leader, from its chip to the Export button
                g.globalAlpha = e(2.0); beadsAlong([[sx + 430, sy + 250], [sx + 430 + 52 * e(2.0), sy + 250 + 40 * e(2.0)]], false, 2)
                // highlighter over the title
                g.globalAlpha = 0.33 * e(2.8); g.fillStyle = "#ffe14a"; g.fillRect(sx + 16, sy + 12, 192 * e(2.8), 26)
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
    // ---- air draw: the pen toolbar
    Rectangle {
        visible: ov.shown === "airdraw"
        anchors.horizontalCenter: parent.horizontalCenter; y: 352; width: tb.implicitWidth + 20; height: 40; radius: 20; color: "#eb0a0b10"; border.width: 1; border.color: Qt.alpha(ov.tint, 0.3)
        Row { id: tb; anchors.centerIn: parent; spacing: 4
            Repeater { model: ["Undo", "Cancel", "Done"]
                Rectangle { required property string modelData; required property int index
                    width: tt.implicitWidth + 24; height: 28; radius: 14; color: index === 2 ? Qt.alpha(ov.tint, 0.18) : "transparent"
                    Text { id: tt; anchors.centerIn: parent; text: parent.modelData; color: parent.index === 2 ? Qt.lighter(ov.tint, 1.2) : "#c2c7d8"; font.family: ov.family; font.pixelSize: 14; font.weight: Font.Medium } } } }
    }
    // ---- marking up: the labelled pieces
    Item {
        visible: ov.shown === "annotate"; anchors.fill: parent
        Rectangle { x: stage.x + 84; y: stage.y + 198; width: mt.implicitWidth + 16; height: 22; radius: 11; color: "#e30a0b10"; opacity: Math.min(1, Math.max(0, ov.t - 1.4) * 3)
            Text { id: mt; anchors.centerIn: parent; text: "188 px"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 12; font.features: { "tnum": 1 } } }
        Rectangle { x: stage.x + 300; y: stage.y + 234; width: cr.implicitWidth + 16; height: 32; radius: 16; color: "#eb0a0b10"; border.width: 1; border.color: Qt.alpha(ov.tint, 0.5); opacity: Math.min(1, Math.max(0, ov.t - 1.9) * 3)
            Row { id: cr; anchors.centerIn: parent; spacing: 8
                Rectangle { width: 20; height: 20; radius: 10; color: ov.tint; Text { anchors.centerIn: parent; text: "1"; color: "#0a0b10"; font.family: ov.family; font.pixelSize: 12; font.weight: Font.Bold } }
                Text { text: "Press this to finish"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 13; anchors.verticalCenter: parent.verticalCenter } } }
        Rectangle {         // a blur patch over something private: a field of soft beads
            x: stage.x + 430; y: stage.y + 56; width: 188; height: 96; radius: 12; color: "#d914161f"; clip: true; opacity: Math.min(1, Math.max(0, ov.t - 3.4) * 3)
            Grid { anchors.centerIn: parent; columns: 16; spacing: 7
                Repeater { model: 112; Rectangle { required property int index; width: 4; height: 4; radius: 2; color: ov.tint; opacity: 0.12 + 0.2 * Math.abs(Math.sin(index * 1.7 + ov.clock)) } } }
            Text { anchors.centerIn: parent; text: "Hidden"; color: "#c2c7d8"; font.family: ov.family; font.pixelSize: 12 } }
    }
    // ---- widgets on the desktop: small glass tiles edged in beads, the same family as the pills
    component Tile: Item {
        id: tile
        property real delay: 0
        property string title: ""
        default property alias body: inner.data
        readonly property real k: Math.max(0, Math.min(1, (ov.t - delay) / 0.6))
        property bool gone: false           // hidden by its own cross; the menu's "Show widgets" brings all back
        property real on: gone || ov.widgetsHidden ? 0 : 1
        Behavior on on { NumberAnimation { duration: 280; easing.type: Easing.InOutCubic } }
        Connections { target: ov; function onWidgetsHiddenChanged() { if (!ov.widgetsHidden) tile.gone = false } }
        opacity: k * on; scale: (0.9 + 0.1 * k) * (0.8 + 0.2 * on) * (drag.active ? 1.03 : 1)
        Behavior on scale { NumberAnimation { duration: 140 } }
        enabled: on > 0.5
        z: drag.active ? 2 : 0
        DragHandler { id: drag; target: tile; cursorShape: Qt.ClosedHandCursor }       // anywhere: no grid, no slots
        HoverHandler { id: over; cursorShape: Qt.OpenHandCursor }
        Rectangle { anchors.fill: parent; radius: 22; color: ov.hc ? "#000000" : drag.active ? "#f2141624" : "#e30a0b10"; border.width: ov.hc ? 2 : 0; border.color: "#ffffff" }
        Rectangle {         // hide this one
            z: 3; x: parent.width - 30; y: 8; width: 22; height: 22; radius: 11
            opacity: over.hovered && !drag.active ? 1 : 0; Behavior on opacity { NumberAnimation { duration: 140 } }
            color: xh.containsMouse ? Qt.alpha(ov.tint, 0.3) : "#1fffffff"
            Text { anchors.centerIn: parent; text: "✕"; color: "#ffffff"; font.pixelSize: 11 }
            MouseArea { id: xh; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: tile.gone = true }
        }
        Canvas {
            anchors.fill: parent; anchors.margins: -3
            property real c: ov.clock
            onCChanged: if (ov.shown === "widgets") requestPaint()
            onPaint: {
                const g = getContext("2d"); g.reset(); g.fillStyle = String(ov.tint)
                const w = width - 6, h = height - 6, r = 22, per = 2 * (w + h - 4 * r) + 2 * Math.PI * r, n = Math.round(per / 7)
                for (let i = 0; i < n; i++) {
                    let d = i / n * per, x, y
                    const segs = [w - 2 * r, Math.PI * r / 2, h - 2 * r, Math.PI * r / 2, w - 2 * r, Math.PI * r / 2, h - 2 * r, Math.PI * r / 2]
                    let sIdx = 0; while (d > segs[sIdx]) { d -= segs[sIdx]; sIdx++ }
                    const f = d / segs[sIdx], qa = f * Math.PI / 2
                    if (sIdx === 0) { x = r + d; y = 0 } else if (sIdx === 1) { x = w - r + Math.sin(qa) * r; y = r - Math.cos(qa) * r }
                    else if (sIdx === 2) { x = w; y = r + d } else if (sIdx === 3) { x = w - r + Math.cos(qa) * r; y = h - r + Math.sin(qa) * r }
                    else if (sIdx === 4) { x = w - r - d; y = h } else if (sIdx === 5) { x = r - Math.sin(qa) * r; y = h - r + Math.cos(qa) * r }
                    else if (sIdx === 6) { x = 0; y = h - r - d } else { x = r - Math.cos(qa) * r; y = r - Math.sin(qa) * r }
                    const crest = Math.pow(Math.max(0, Math.cos((i / n - (c * 0.06 + tile.delay)) * 2 * Math.PI)), 20)
                    g.globalAlpha = 0.2 + 0.8 * crest; g.beginPath(); g.arc(x + 3, y + 3, 0.9 + 1.1 * crest, 0, 2 * Math.PI); g.fill()
                }
            }
        }
        Text { x: 18; y: 14; text: tile.title.toUpperCase(); color: ov.tint; font.family: ov.family; font.pixelSize: 10; font.letterSpacing: 2 }
        Item { id: inner; anchors.fill: parent; anchors.margins: 18; anchors.topMargin: 34 }
    }
    Item {
        visible: ov.shown === "widgets"; anchors.fill: parent
        Tile { x: 150; y: 70; width: 190; height: 190; title: "Pomodoro"; delay: 0.2
            Canvas { anchors.centerIn: parent; width: 118; height: 118; property real c: ov.clock; onCChanged: requestPaint()
                onPaint: { const g = getContext("2d"); g.reset(); g.fillStyle = String(ov.tint); const f = 0.62 - (c % 60) / 600
                    for (let i = 0; i < 44; i++) { const q = -Math.PI / 2 + i / 44 * 2 * Math.PI; g.globalAlpha = i / 44 < f ? 1 : 0.2; g.beginPath(); g.arc(59 + Math.cos(q) * 54, 59 + Math.sin(q) * 54, i / 44 < f ? 1.9 : 1.2, 0, 2 * Math.PI); g.fill() } } }
            Text { anchors.centerIn: parent; text: "15:32"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 30; font.weight: Font.Light; font.features: { "tnum": 1 } }
            Text { anchors.horizontalCenter: parent.horizontalCenter; y: 92; text: "round 2 of 4"; color: "#9aa1b8"; font.family: ov.family; font.pixelSize: 11 } }
        Tile { x: 362; y: 70; width: 250; height: 120; title: "Lisbon"; delay: 0.4
            Text { text: "22°"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 44; font.weight: Font.Light }
            Text { x: 96; y: 8; text: "Sunny spells"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 14 }
            Text { x: 96; y: 30; text: "high 24°  ·  low 15°"; color: "#9aa1b8"; font.family: ov.family; font.pixelSize: 12 } }
        Tile { x: 362; y: 208; width: 250; height: 132; title: "Today"; delay: 0.6
            Column { spacing: 9
                Repeater { model: [["Stand-up", "10:00", true], ["Send the invoice", "", true], ["Call the dentist", "16:30", false]]
                    Row { required property var modelData; spacing: 9
                        Rectangle { width: 12; height: 12; radius: 6; anchors.verticalCenter: parent.verticalCenter; color: parent.modelData[2] ? ov.tint : "transparent"; border.width: 1.5; border.color: ov.tint }
                        Text { text: parent.modelData[0]; color: parent.modelData[2] ? "#8b91a8" : "#ffffff"; font.family: ov.family; font.pixelSize: 14; font.strikeout: parent.modelData[2] }
                        Text { text: parent.modelData[1]; color: "#8b91a8"; font.family: ov.family; font.pixelSize: 12; anchors.verticalCenter: parent.verticalCenter } } } } }
        Tile { x: 634; y: 70; width: 210; height: 150; title: "Note"; delay: 0.8
            Text { width: parent.width; wrapMode: Text.WordWrap; text: "Ask Maya about the colour pass before Friday."; color: "#ffffff"; font.family: ov.family; font.pixelSize: 15; lineHeight: 1.25 } }
        Tile { x: 634; y: 238; width: 210; height: 102; title: "Water"; delay: 1.0
            Row { spacing: 7; y: 6
                Repeater { model: 8; Rectangle { required property int index; width: 15; height: 24; radius: 4; color: index < 5 ? Qt.alpha(ov.tint, 0.85) : "transparent"; border.width: 1.5; border.color: Qt.alpha(ov.tint, 0.7) } } }
            Text { y: 40; text: "5 of 8 glasses"; color: "#9aa1b8"; font.family: ov.family; font.pixelSize: 12 } }
        Tile { x: 866; y: 70; width: 264; height: 96; title: "A widget asks"; delay: 1.2
            Text { text: "Renew the domain today?"; color: "#ffffff"; font.family: ov.family; font.pixelSize: 14 }
            Row { y: 26; spacing: 6
                Repeater { model: ["No", "Yes"]; Rectangle { required property string modelData; required property int index; width: 54; height: 26; radius: 13; color: index ? Qt.alpha(ov.tint, 0.18) : "#12ffffff"
                    Text { anchors.centerIn: parent; text: parent.modelData; color: parent.index ? Qt.lighter(ov.tint, 1.2) : "#c2c7d8"; font.family: ov.family; font.pixelSize: 13 } } } } }
    }
    Text {
        visible: ov.shown === "widgets"; anchors.horizontalCenter: parent.horizontalCenter; y: 190
        opacity: ov.widgetsHidden ? 0.8 : 0; Behavior on opacity { NumberAnimation { duration: 300 } }
        text: "Widgets hidden  ·  the orb’s menu brings them back"; color: "#aab0c6"; font.family: ov.family; font.pixelSize: 14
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
