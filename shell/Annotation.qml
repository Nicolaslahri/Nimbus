import QtQuick
import QtQuick.Shapes

Item {
    id: dw
    required property var d
    required property string family
    property string mono: "monospace"
    property string serif: "serif"
    property real stroke: 6
    property real circleRadius: 60
    signal expired()
    // Where a click dismisses it (screen coordinates in this window), padded so thin lines are easy to hit
    readonly property rect hit: {
        const d = dw.d, a = d.at || [0, 0], p = 16
        if (d.passthrough) return Qt.rect(0, 0, 0, 0)   // voice-click badges and grid: clicks go through to the app
        if (d.shape === "text") return Qt.rect(tbox.x - p, tbox.y - p, tbox.width + 2 * p, tbox.height + 2 * p)
        if (d.shape === "circle") { const r = d.r || dw.circleRadius; return Qt.rect(a[0] - r - p, a[1] - r - p, 2 * (r + p), 2 * (r + p)) }
        if (d.shape === "box" && d.size2) return Qt.rect(a[0] - p, a[1] - p, d.size2[0] + 2 * p, d.size2[1] + 2 * p)
        if (d.shape === "path" && d.points && d.points.length > 0) {
            let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9
            for (const q of d.points) { x0 = Math.min(x0, q[0]); y0 = Math.min(y0, q[1]); x1 = Math.max(x1, q[0]); y1 = Math.max(y1, q[1]) }
            return Qt.rect(x0 - p, y0 - p, x1 - x0 + 2 * p, y1 - y0 + 2 * p)
        }
        if (d.to) {
            const x0 = Math.min(a[0], d.to[0]), y0 = Math.min(a[1], d.to[1])
            return Qt.rect(x0 - p, y0 - p, Math.abs(d.to[0] - a[0]) + 2 * p, Math.abs(d.to[1] - a[1]) + 2 * p)
        }
        return Qt.rect(0, 0, 0, 0)
    }
    anchors.fill: parent
    NumberAnimation on opacity { from: 0; to: 1; duration: 160 }
    Timer {
        running: (dw.d.seconds || 0) > 0
        interval: (dw.d.seconds || 30) * 1000
        onTriggered: dw.expired()
    }

    // text: wraps to the screen's width, shrinks if still too tall, stays on screen
    Rectangle {
        id: tbox
        visible: dw.d.shape === "text"
        readonly property real pad: dw.d.box ? (dw.d.size || 60) * 0.35 : 0
        readonly property real margin: 24
        readonly property real maxW: dw.width - 2 * margin - 2 * pad
        readonly property real maxH: dw.height - 2 * margin - pad
        width: txt.width + pad * 2; height: txt.height + pad
        radius: Math.min(24, height / 3)
        x: dw.d.at ? Math.max(margin, Math.min(dw.width - width - margin, dw.d.at[0] - (dw.d.align === "left" ? 0 : width / 2))) : 0
        y: dw.d.at ? Math.max(margin, Math.min(dw.height - height - margin, dw.d.at[1] - height / 2)) : 0
        color: dw.d.box ? "#f2141729" : "transparent"
        border.color: dw.d.box ? "#557bdfff" : "transparent"
        scale: 0.94
        Component.onCompleted: scale = 1
        Behavior on scale { NumberAnimation { duration: 420; easing.type: Easing.OutBack } }
        TextMetrics { id: tm; font: txt.font; text: dw.d.text || "" }
        Text {
            id: txt
            anchors.centerIn: parent
            text: dw.d.text || ""; textFormat: Text.PlainText
            width: Math.min(tm.advanceWidth + 4, tbox.maxW)
            height: Math.min(implicitHeight, tbox.maxH)
            wrapMode: Text.Wrap
            horizontalAlignment: dw.d.align === "left" ? Text.AlignLeft : Text.AlignHCenter
            fontSizeMode: Text.VerticalFit
            minimumPixelSize: 14
            color: dw.d.color || "white"
            font.family: dw.d.font === "serif" ? dw.serif : dw.d.font === "mono" ? dw.mono : dw.family
            font.pixelSize: Math.max(8, dw.d.size || 60)
            font.weight: Font.Bold
            style: dw.d.box ? Text.Normal : Text.Outline
            styleColor: Qt.rgba(0, 0, 0, 0.85)
        }
    }
    // arrow / line / circle / box
    Shape {
        visible: dw.d.shape !== "text"
        anchors.fill: parent
        id: drawing
        property real progress
        NumberAnimation on progress { from: 0; to: 1; duration: 250; easing.type: Easing.OutCubic }
        layer.enabled: true; layer.samples: 4
        ShapePath {
            strokeColor: dw.d.color || "#ff4d4d"
            strokeWidth: dw.d.width || dw.stroke
            capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            fillColor: dw.d.shape === "box" && dw.d.fill ? Qt.alpha(dw.d.color || "#ff4d4d", 0.22) : "transparent"
            PathSvg {
                path: {
                    const d = dw.d, a = d.at || [0, 0]
                    if ((d.shape === "line" || d.shape === "arrow") && d.to) {
                        const tx = a[0] + (d.to[0] - a[0]) * drawing.progress
                        const ty = a[1] + (d.to[1] - a[1]) * drawing.progress
                        let p = `M ${a[0]} ${a[1]} L ${tx} ${ty}`
                        if (d.shape === "arrow" && drawing.progress === 1) {
                            const ang = Math.atan2(d.to[1] - a[1], d.to[0] - a[0]), L = 16 + (d.width || dw.stroke) * 3
                            for (const s of [-0.5, 0.5])
                                p += ` M ${d.to[0]} ${d.to[1]} L ${d.to[0] - L * Math.cos(ang + s)} ${d.to[1] - L * Math.sin(ang + s)}`
                        }
                        return p
                    }
                    if (d.shape === "path" && d.points && d.points.length > 0) {   // a hand-drawn stroke (Air draw)
                        let s = `M ${d.points[0][0]} ${d.points[0][1]}`
                        for (let i = 1; i < d.points.length; i++) s += ` L ${d.points[i][0]} ${d.points[i][1]}`
                        return s
                    }
                    if (d.shape === "circle") {
                        const r = d.r || dw.circleRadius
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
    Rectangle {
        visible: (dw.d.shape === "arrow" || dw.d.shape === "line") && !!dw.d.text
        x: Math.max(4, Math.min(dw.width - width - 4, (dw.d.at || [0, 0])[0] - width / 2))
        y: Math.max(4, Math.min(dw.height - height - 4, (dw.d.at || [0, 0])[1] - height - 10))
        width: Math.min(dw.width - 8, tag.implicitWidth + 30)
        height: tag.implicitHeight + 16; radius: 14
        color: "#f215182a"; border.color: dw.d.color || "#83e4fa"
        Text {
            id: tag
            anchors.centerIn: parent; width: parent.width - 30
            text: dw.d.text || ""; textFormat: Text.PlainText
            font.family: dw.family; font.pixelSize: 19; font.weight: Font.DemiBold
            color: "#f5f5ff"; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
        }
    }
}
