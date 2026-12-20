// BloomShotPad: the picture of a screenshot with room to mark it up (the "Marking up a screenshot" panel body).
// Notes are kept as 0..1 coordinates of the picture and exported as `ops` for screenshots.annotate_file, the same shape
// shell/ShotAnnotator.qml hands the daemon, so the saved file is never limited by this preview. The tools and colours are
// chosen by the panel (PanelBody), the pill's Undo / Done / Cancel call undo() and exportOps().
import QtQuick

Item {
    id: pad
    property string source: ""          // file:// url of the picture
    property string tool: "arrow"       // pen | arrow | rect | highlight | blur
    property color ink: "#ff4d4d"
    property var ops: []                // finished notes
    property var live: null             // the note being drawn

    function undo() { ops = ops.slice(0, -1); canvas.requestPaint() }
    function exportOps() {
        return pad.ops.map(o => {
            if (o.t === "pen") return { t: "pen", color: o.color, w: 4, pts: o.pts }
            const a = o.pts[0], b = o.pts[o.pts.length - 1]
            return { t: o.t, color: o.color, w: 4, x1: a[0], y1: a[1], x2: b[0], y2: b[1] }
        })
    }
    function norm(x, y) {
        const w = pic.paintedWidth, h = pic.paintedHeight
        const ox = (pic.width - w) / 2, oy = (pic.height - h) / 2
        return [Math.min(1, Math.max(0, (x - ox) / Math.max(1, w))), Math.min(1, Math.max(0, (y - oy) / Math.max(1, h)))]
    }

    Rectangle {
        anchors.fill: parent; radius: 16; color: "#10121c"; clip: true
        Image { id: pic; anchors.fill: parent; source: pad.source; fillMode: Image.PreserveAspectFit; asynchronous: true; sourceSize.width: 1200 }
        Canvas {
            id: canvas
            anchors.fill: parent
            function pt(o, i) { return [o.pts[i][0] * pic.paintedWidth + (pic.width - pic.paintedWidth) / 2, o.pts[i][1] * pic.paintedHeight + (pic.height - pic.paintedHeight) / 2] }
            onPaint: {
                const c = getContext("2d")
                c.clearRect(0, 0, width, height)
                const all = pad.live ? pad.ops.concat([pad.live]) : pad.ops
                for (const o of all) {
                    c.strokeStyle = o.color; c.fillStyle = o.color; c.lineWidth = 3; c.lineJoin = "round"; c.lineCap = "round"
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
                            c.globalAlpha = o.t === "blur" ? 0.9 : 0.35
                            c.fillStyle = o.t === "blur" ? "#0b1020" : o.color
                            c.fillRect(Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1]))
                            c.globalAlpha = 1
                        }
                    }
                }
            }
        }
        MouseArea {
            anchors.fill: parent
            cursorShape: Qt.CrossCursor
            onPressed: mouse => { pad.live = { t: pad.tool, color: "" + pad.ink, pts: [pad.norm(mouse.x, mouse.y)] }; canvas.requestPaint() }
            onPositionChanged: mouse => {
                if (!pad.live) return
                const p = pad.live.pts.slice(); p.push(pad.norm(mouse.x, mouse.y))
                pad.live = { t: pad.live.t, color: pad.live.color, pts: pad.live.t === "pen" ? p : [p[0], p[p.length - 1]] }
                canvas.requestPaint()
            }
            onReleased: {
                if (!pad.live) return
                const l = pad.live; pad.live = null
                if (l.pts.length >= 2) pad.ops = pad.ops.concat([l])
                canvas.requestPaint()
            }
        }
    }
}
