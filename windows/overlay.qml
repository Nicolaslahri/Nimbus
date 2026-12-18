// Windows: what the Linux shell draws over the screen (shell/shell.qml "pointer companion"): the flying pointer that
// shows where Nimbus is about to click, and the drawings (text, arrows, lines, circles, boxes) it puts on screen.
// One click-through window per monitor (windows/bar.py, class Overlay); `ov` is that monitor: ov.local(x, y) turns
// Nimbus's coordinates (physical pixels on the whole desktop) into this window's, with .on = false off this monitor.
import QtQuick
import QtQuick.Shapes

Item {
    id: root
    readonly property color accent: "#5fe3ff"
    readonly property color accentInk: "#06212b"

    property real px: 0
    property real py: 0
    property bool pointerOn: false        // the pointer is on this monitor
    property bool pointerShown: false
    property string pointerLabel: ""
    property int ripple: 0
    property bool busy: false

    readonly property bool active: (busy && pointerOn) || (pointerShown && pointerOn) || drawings.count > 0
    onActiveChanged: ov.setActive(active)

    ListModel { id: drawings }   // {did, json} for drawings whose anchor is on this monitor
    function removeDrawing(id) {
        for (let i = 0; i < drawings.count; i++) if (drawings.get(i).did === id) { drawings.remove(i); return }
    }
    // Nimbus's coordinates -> this window's; sizes scale with the monitor's DPI.
    function loc(p) { return p ? ov.local(p[0], p[1]) : { x: 0, y: 0, on: false } }
    function sz(v) { return v / ov.dpr }

    Connections {
        target: bridge
        function onClient(line) {
            let o
            try { o = JSON.parse(line) } catch (e) { return }
            const d = o.data || {}
            if (o.ev === "status") {
                root.busy = true
            } else if (o.ev === "step") {
                const pts = d.points || []
                if (pts.length > 0) {
                    const p = loc(pts[0])
                    root.pointerOn = p.on
                    root.pointerLabel = d.label
                    root.pointerShown = true
                    pointerHide.stop()
                    root.px = p.x; root.py = p.y
                    if (d.icon === "ads_click") rippleTimer.restart()
                }
            } else if (o.ev === "result") {
                pointerHide.restart()
            } else if (o.ev === "draw") {
                if (d.clear) { drawings.clear(); return }
                if (!loc(d.at).on) return            // another monitor's window draws it
                // into this window's coordinates once, so the delegates stay simple
                const t = Object.assign({}, d)
                const a = loc(d.at); t.at = [a.x, a.y]
                if (d.to) { const b = loc(d.to); t.to = [b.x, b.y] }
                if (d.r) t.r = sz(d.r)
                if (d.size2) t.size2 = [sz(d.size2[0]), sz(d.size2[1])]
                if (d.size) t.size = sz(d.size)
                if (d.width) t.width = Math.max(2, sz(d.width))
                drawings.append({ did: d.id, json: JSON.stringify(t) })
            } else if (o.ev === "exit") {
                root.busy = false
                pointerHide.restart()
            }
        }
    }

    Timer { id: rippleTimer; interval: 480; onTriggered: root.ripple++ }
    Timer { id: pointerHide; interval: 1600; onTriggered: root.pointerShown = false }

    // ---- drawings
    Repeater {
        model: drawings
        delegate: Item {
            id: dw
            required property var model
            readonly property var d: JSON.parse(model.json)
            anchors.fill: parent
            opacity: 0
            Component.onCompleted: opacity = 1
            Behavior on opacity { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }

            // text: wraps to the screen's width, shrinks if still too tall, stays on screen
            Rectangle {
                id: tbox
                visible: dw.d.shape === "text"
                readonly property real pad: dw.d.box ? (dw.d.size || 60) * 0.35 : 0
                readonly property real margin: 24
                readonly property real maxW: dw.width - 2 * margin - 2 * pad
                readonly property real maxH: dw.height - 2 * margin - pad
                width: txt.width + pad * 2; height: txt.height + pad
                radius: Math.min(height / 2, (dw.d.size || 60) * 0.6)
                x: dw.d.at ? Math.max(margin, Math.min(dw.width - width - margin, dw.d.at[0] - (dw.d.align === "left" ? 0 : width / 2))) : 0
                y: dw.d.at ? Math.max(margin, Math.min(dw.height - height - margin, dw.d.at[1] - height / 2)) : 0
                color: dw.d.box ? Qt.rgba(0, 0, 0, 0.72) : "transparent"
                scale: 0.85
                Component.onCompleted: scale = 1
                Behavior on scale { NumberAnimation { duration: 420; easing.type: Easing.OutBack } }
                TextMetrics { id: tm; font: txt.font; text: dw.d.text || "" }
                Text {
                    id: txt
                    anchors.centerIn: parent
                    text: dw.d.text || ""
                    width: Math.min(tm.advanceWidth + 4, tbox.maxW)
                    height: Math.min(implicitHeight, tbox.maxH)
                    wrapMode: Text.WordWrap
                    horizontalAlignment: dw.d.align === "left" ? Text.AlignLeft : Text.AlignHCenter
                    fontSizeMode: Text.VerticalFit
                    minimumPixelSize: 14
                    color: dw.d.color || "white"
                    font.family: dw.d.font === "serif" ? "Georgia" : dw.d.font === "mono" ? "Consolas" : "Segoe UI"
                    font.pixelSize: Math.max(8, dw.d.size || 60)
                    font.weight: Font.Black
                    style: dw.d.box ? Text.Normal : Text.Outline
                    styleColor: Qt.rgba(0, 0, 0, 0.85)
                }
            }
            // arrow / line / circle / box
            Shape {
                visible: dw.d.shape !== "text"
                anchors.fill: parent
                layer.enabled: true; layer.samples: 4
                ShapePath {
                    strokeColor: dw.d.color || "#ff4d4d"
                    strokeWidth: dw.d.width || 4
                    capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                    fillColor: dw.d.shape === "box" && dw.d.fill ? Qt.alpha(dw.d.color || "#ff4d4d", 0.22) : "transparent"
                    PathSvg {
                        path: {
                            const d = dw.d, a = d.at || [0, 0]
                            if ((d.shape === "line" || d.shape === "arrow") && d.to) {
                                let p = `M ${a[0]} ${a[1]} L ${d.to[0]} ${d.to[1]}`
                                if (d.shape === "arrow") {
                                    const ang = Math.atan2(d.to[1] - a[1], d.to[0] - a[0]), L = 16 + (d.width || 4) * 3
                                    for (const s of [-0.5, 0.5])
                                        p += ` M ${d.to[0]} ${d.to[1]} L ${d.to[0] - L * Math.cos(ang + s)} ${d.to[1] - L * Math.sin(ang + s)}`
                                }
                                return p
                            }
                            if (d.shape === "circle") {
                                const r = d.r || 40
                                return `M ${a[0] - r} ${a[1]} A ${r} ${r} 0 1 0 ${a[0] + r} ${a[1]} A ${r} ${r} 0 1 0 ${a[0] - r} ${a[1]}`
                            }
                            if (d.shape === "box" && d.size2) {
                                const w = d.size2[0], h = d.size2[1]
                                return `M ${a[0]} ${a[1]} h ${w} v ${h} h ${-w} Z`
                            }
                            return ""
                        }
                    }
                }
            }
            // a label at the arrow's tail
            Text {
                visible: (dw.d.shape === "arrow" || dw.d.shape === "line") && (dw.d.text || "") !== ""
                x: dw.d.at ? dw.d.at[0] - implicitWidth / 2 : 0
                y: dw.d.at ? dw.d.at[1] - implicitHeight - 6 : 0
                text: dw.d.text || ""; color: dw.d.color || "white"
                font.family: "Segoe UI"; font.pixelSize: 26; font.weight: Font.Bold
                style: Text.Outline; styleColor: Qt.rgba(0, 0, 0, 0.85)
            }
            Timer {
                running: (dw.d.seconds || 0) > 0
                interval: (dw.d.seconds || 30) * 1000
                onTriggered: root.removeDrawing(dw.d.id)
            }
        }
    }

    // ---- the pointer companion, tip at (px, py)
    Item {
        id: companion
        x: root.px; y: root.py
        opacity: root.pointerShown && root.pointerOn ? 1 : 0
        Behavior on x { NumberAnimation { duration: 460; easing.type: Easing.OutCubic } }
        Behavior on y { NumberAnimation { duration: 460; easing.type: Easing.OutCubic } }
        Behavior on opacity { NumberAnimation { duration: 220 } }

        Rectangle {   // click ripple
            property real s: 0
            width: 64 * s; height: width; radius: width / 2
            x: -width / 2; y: -height / 2
            color: "transparent"
            border.color: root.accent; border.width: 3
            opacity: 1 - s
            Connections { target: root; function onRippleChanged() { ripAnim.restart() } }
            NumberAnimation on s { id: ripAnim; from: 0; to: 1; duration: 520; easing.type: Easing.OutCubic; running: false }
        }
        Rectangle {   // soft glow
            width: 46; height: 46; radius: 23
            x: -23; y: -23
            color: root.accent
            opacity: 0.22
            SequentialAnimation on scale {
                loops: Animation.Infinite; running: companion.opacity > 0
                NumberAnimation { from: 0.85; to: 1.15; duration: 700; easing.type: Easing.InOutSine }
                NumberAnimation { from: 1.15; to: 0.85; duration: 700; easing.type: Easing.InOutSine }
            }
        }
        Shape {       // the arrow
            layer.enabled: true; layer.samples: 4
            ShapePath {
                fillColor: root.accent
                strokeColor: root.accentInk; strokeWidth: 1.5
                joinStyle: ShapePath.RoundJoin
                startX: 0; startY: 0
                PathLine { x: 0; y: 22 }
                PathLine { x: 6; y: 16.5 }
                PathLine { x: 10.5; y: 26 }
                PathLine { x: 14.5; y: 24 }
                PathLine { x: 10; y: 15 }
                PathLine { x: 17.5; y: 15 }
                PathLine { x: 0; y: 0 }
            }
        }
        Rectangle {   // what it is about to do
            visible: root.pointerLabel !== ""
            x: 22; y: 22
            width: Math.min(lbl.implicitWidth + 20, 380); height: 28; radius: 14
            color: root.accent
            Text {
                id: lbl
                anchors.centerIn: parent; width: parent.width - 20
                text: root.pointerLabel; elide: Text.ElideRight; horizontalAlignment: Text.AlignHCenter
                font.family: "Segoe UI"; font.pixelSize: 13; font.weight: Font.Medium
                color: root.accentInk
            }
        }
    }
}
