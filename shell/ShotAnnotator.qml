pragma ComponentBehavior: Bound
// Mark up a screenshot: pen, arrow, box, highlight, hide. Notes are kept as 0..1 coordinates of the picture and handed
// to the daemon as `ops` (screenshots.annotate_image draws them), so the saved file is never limited by this preview.
import QtQuick
import QtQuick.Layouts

Item {
    id: ed
    required property var ui          // the shell root: palette and fonts
    property string source: ""        // file:// url of the picture
    property var ops: []              // finished notes
    property string tool: "pen"
    property color ink: "#ff4d4d"
    property var live: null           // the note being drawn
    signal finished(var ops)
    signal cancelled()

    implicitWidth: 600
    implicitHeight: 330

    readonly property var tools: [
        { id: "pen", icon: "draw", tip: "Pen" }, { id: "arrow", icon: "north_east", tip: "Arrow" },
        { id: "rect", icon: "crop_square", tip: "Box" }, { id: "highlight", icon: "ink_highlighter", tip: "Highlight" },
        { id: "blur", icon: "blur_on", tip: "Hide" }
    ]
    readonly property var swatches: ["#ff4d4d", "#ffd84d", "#6ee7b7", "#ffffff"]

    function norm(x, y) {
        const w = pic.paintedWidth, h = pic.paintedHeight
        const ox = (pic.width - w) / 2, oy = (pic.height - h) / 2
        return [Math.min(1, Math.max(0, (x - ox) / Math.max(1, w))), Math.min(1, Math.max(0, (y - oy) / Math.max(1, h)))]
    }
    function undo() { ops = ops.slice(0, -1); canvas.requestPaint() }

    ColumnLayout {
        anchors.fill: parent
        spacing: 8
        RowLayout {
            spacing: 6
            Repeater {
                model: ed.tools
                delegate: Rectangle {
                    id: chip
                    required property var modelData
                    readonly property bool on: ed.tool === modelData.id
                    implicitWidth: 34; implicitHeight: 34; radius: 10
                    color: on ? Qt.alpha(ed.ui.cyan, 0.2) : chipHover.hovered ? "#19ffffff" : "transparent"
                    border.color: on ? ed.ui.cyan : "transparent"
                    Accessible.name: modelData.tip
                    Text {
                        anchors.centerIn: parent; text: chip.modelData.icon; font.family: "Material Symbols Rounded"
                        font.pixelSize: 19; color: chip.on ? ed.ui.cyan : ed.ui.ink
                    }
                    HoverHandler { id: chipHover; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: ed.tool = chip.modelData.id }
                }
            }
            Item { width: 8 }
            Repeater {
                model: ed.swatches
                delegate: Rectangle {
                    id: sw
                    required property string modelData
                    implicitWidth: 22; implicitHeight: 22; radius: 11; color: modelData
                    border.width: ed.ink == modelData ? 2 : 1
                    border.color: ed.ink == modelData ? ed.ui.ink : Qt.rgba(1, 1, 1, 0.25)
                    TapHandler { onTapped: ed.ink = sw.modelData }
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                }
            }
            Item { Layout.fillWidth: true }
            Text {
                text: "Undo"; color: ed.ops.length ? ed.ui.ink : ed.ui.dim; font.family: ed.ui.sans; font.pixelSize: 13
                TapHandler { enabled: ed.ops.length > 0; onTapped: ed.undo() }
            }
            Text {
                text: "Cancel"; color: ed.ui.dim; font.family: ed.ui.sans; font.pixelSize: 13
                TapHandler { onTapped: ed.cancelled() }
            }
            Rectangle {
                implicitWidth: doneLabel.implicitWidth + 24; implicitHeight: 32; radius: 16; color: ed.ui.cyan
                Text { id: doneLabel; anchors.centerIn: parent; text: "Done"; color: "#121929"; font.family: ed.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold }
                TapHandler { onTapped: ed.finished(ed.exportOps()) }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
            }
        }
        Rectangle {
            Layout.fillWidth: true; Layout.fillHeight: true; radius: 14; color: "#10121c"; border.color: Qt.rgba(1, 1, 1, 0.07)
            clip: true
            Image {
                id: pic
                anchors.fill: parent; anchors.margins: 6
                source: ed.source; fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 1400
            }
            Canvas {
                id: canvas
                anchors.fill: pic
                function pt(o, i) { return [o.pts[i][0] * pic.paintedWidth + (pic.width - pic.paintedWidth) / 2,
                                            o.pts[i][1] * pic.paintedHeight + (pic.height - pic.paintedHeight) / 2] }
                function px(v) { return v[0] * pic.paintedWidth + (pic.width - pic.paintedWidth) / 2 }
                function py(v) { return v[1] * pic.paintedHeight + (pic.height - pic.paintedHeight) / 2 }
                onPaint: {
                    const c = getContext("2d")
                    c.clearRect(0, 0, width, height)
                    const all = ed.live ? ed.ops.concat([ed.live]) : ed.ops
                    for (const o of all) {
                        c.strokeStyle = o.color; c.fillStyle = o.color; c.lineWidth = 3; c.lineJoin = "round"
                        const p = o.pts
                        if (o.t === "pen") {
                            c.beginPath()
                            for (let i = 0; i < p.length; i++) { const q = pt(o, i); i ? c.lineTo(q[0], q[1]) : c.moveTo(q[0], q[1]) }
                            c.stroke()
                        } else {
                            const a = pt(o, 0), b = pt(o, p.length - 1)
                            if (o.t === "arrow") {
                                const ang = Math.atan2(b[1] - a[1], b[0] - a[0])
                                c.beginPath(); c.moveTo(a[0], a[1]); c.lineTo(b[0], b[1])
                                for (const d of [2.7, -2.7]) { c.moveTo(b[0], b[1]); c.lineTo(b[0] + 14 * Math.cos(ang + d), b[1] + 14 * Math.sin(ang + d)) }
                                c.stroke()
                            } else if (o.t === "rect") {
                                c.strokeRect(Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]))
                            } else {
                                c.globalAlpha = o.t === "blur" ? 0.85 : 0.35
                                c.fillStyle = o.t === "blur" ? "#202636" : o.color
                                c.fillRect(Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]))
                                c.globalAlpha = 1
                            }
                        }
                    }
                }
            }
            MouseArea {
                anchors.fill: pic
                cursorShape: Qt.CrossCursor
                onPressed: mouse => { ed.live = { t: ed.tool, color: "" + ed.ink, pts: [ed.norm(mouse.x, mouse.y)] }; canvas.requestPaint() }
                onPositionChanged: mouse => {
                    if (!ed.live) return
                    const p = ed.live.pts.slice(); p.push(ed.norm(mouse.x, mouse.y))
                    ed.live = { t: ed.live.t, color: ed.live.color, pts: ed.live.t === "pen" ? p : [p[0], p[p.length - 1]] }
                    canvas.requestPaint()
                }
                onReleased: {
                    if (!ed.live) return
                    const l = ed.live; ed.live = null
                    if (l.pts.length >= 2) ed.ops = ed.ops.concat([l])
                    canvas.requestPaint()
                }
            }
        }
    }

    // What the daemon wants: {t, color, pts} -> screenshots.annotate_image shapes
    function exportOps() {
        return ed.ops.map(o => {
            if (o.t === "pen") return { t: "pen", color: o.color, w: 4, pts: o.pts }
            const a = o.pts[0], b = o.pts[o.pts.length - 1]
            return { t: o.t, color: o.color, w: 4, x1: a[0], y1: a[1], x2: b[0], y2: b[1] }
        })
    }
}
