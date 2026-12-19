import QtQuick
import QtQuick.Shapes

// User pen mode ("let me draw"): the user draws with the mouse or a tablet pen (pressure -> width) in cyan ink with
// a dark casing. Finishes after a 1.2 s pause, on Enter, on the Done button or when the daemon says "done"; Esc
// cancels. Reports strokes in absolute layout points, [[x, y, pressure], ...] per stroke. Python decides the rest
// (drawing/pen.py, drawing/pen_region.py). The host window is full-screen only while this exists and takes
// keyboard focus on demand (Esc / Enter); clicks are taken while it lasts, so the stroke never reaches the app below.
Item {
    id: ink
    property var origin: ({ x: 0, y: 0 })
    property string screenName: ""
    property bool finishRequested: false
    property string family: "Inter"
    property var preset: []                 // strokes to show at start (tests, harness): window-local [[x, y, p], ...]
    readonly property int pauseMs: 1200
    signal finished(var strokes)
    signal cancelled()

    property var strokes: preset.slice()    // finished strokes, window-local
    property var current: []                // the stroke being drawn
    property bool drawingNow: false
    property bool done: false               // finished or cancelled: ignore further input while the host tears us down
    focus: true
    Component.onCompleted: { forceActiveFocus() }
    Keys.onEscapePressed: ink.cancel()
    Keys.onReturnPressed: ink.finish()
    Keys.onEnterPressed: ink.finish()
    Keys.onBackPressed: ink.undo()
    Keys.onPressed: (e) => { if (e.key === Qt.Key_Z && (e.modifiers & Qt.ControlModifier)) { ink.undo(); e.accepted = true } }
    onFinishRequestedChanged: ink.finish()

    function cancel() { if (done) return; done = true; pause.stop(); ink.cancelled() }
    function finish() {
        if (done) return
        if (ink.current.length > 0) endStroke(false)
        if (ink.strokes.length === 0) { cancel(); return }
        done = true; pause.stop(); pauseAnim.stop()
        ink.finished(ink.strokes.map(s => s.map(p => [p[0] + ink.origin.x, p[1] + ink.origin.y, p[2]])))
    }
    function undo() {
        if (done || ink.drawingNow || ink.strokes.length === 0) return
        ink.strokes = ink.strokes.slice(0, -1)
        if (ink.strokes.length) armPause(); else { pause.stop(); pauseAnim.stop(); bar.pauseProgress = 0 }
    }
    function endStroke(arm) {
        if (ink.current.length) { const s = ink.strokes.slice(); s.push(ink.current); ink.strokes = s }
        ink.current = []; ink.drawingNow = false
        if (arm !== false) armPause()
    }
    function armPause() { pause.restart(); pauseAnim.restart() }

    Timer { id: pause; interval: ink.pauseMs; onTriggered: ink.finish() }
    NumberAnimation { id: pauseAnim; target: bar; property: "pauseProgress"; from: 0; to: 1; duration: ink.pauseMs }

    // a faint cyan wash so the user sees the screen is in drawing mode
    Rectangle { anchors.fill: parent; color: Qt.alpha(DrawTokens.cyan, 0.04) }

    PenToolbar {
        id: bar
        anchors.horizontalCenter: parent.horizontalCenter; y: 28
        family: ink.family
        strokeCount: ink.strokes.length
        onUndo: ink.undo()
        onDone: ink.finish()
        onCancel: ink.cancel()
    }

    // ---- ink: a pressure ribbon (polygon) with a dark casing under a cyan fill
    function widthAt(p) { return 2.5 + 6.5 * Math.max(0, Math.min(1, p)) }   // a mouse reports 0.5 -> about 5.8 px
    function ribbon(pts) {
        const q = []
        for (const p of pts) {                                // drop repeats; they make zero-length normals
            const l = q[q.length - 1]
            if (!l || Math.abs(p[0] - l[0]) + Math.abs(p[1] - l[1]) >= 0.8) q.push(p)
        }
        if (q.length === 0) return []
        const n = q.length
        const s = q.map((p, i) => {                           // light smoothing of position and pressure (jitter)
            if (i === 0 || i === n - 1) return [p[0], p[1], p[2]]
            const a = q[i - 1], b = q[i + 1]
            return [(a[0] + 2 * p[0] + b[0]) / 4, (a[1] + 2 * p[1] + b[1]) / 4, (a[2] + 2 * p[2] + b[2]) / 4]
        })
        if (n > 2) {                                          // one Chaikin pass: fast strokes sampled sparsely stay round
            const c = [s[0]]
            for (let i = 0; i < n - 1; ++i) {
                const a = s[i], b = s[i + 1]
                c.push([.75 * a[0] + .25 * b[0], .75 * a[1] + .25 * b[1], .75 * a[2] + .25 * b[2]])
                c.push([.25 * a[0] + .75 * b[0], .25 * a[1] + .75 * b[1], .25 * a[2] + .75 * b[2]])
            }
            c.push(s[n - 1])
            return ribbonOf(c)
        }
        return ribbonOf(s)
    }
    function ribbonOf(s) {
        const n = s.length
        const r0 = widthAt(s[0][2]) / 2
        if (n === 1) {                                        // a dot
            const out = []
            for (let k = 0; k < 16; ++k) out.push(Qt.point(s[0][0] + r0 * Math.cos(k * Math.PI / 8), s[0][1] + r0 * Math.sin(k * Math.PI / 8)))
            return out
        }
        const L = [], R = []
        for (let i = 0; i < n; ++i) {
            const a = s[Math.max(0, i - 1)], b = s[Math.min(n - 1, i + 1)]
            let dx = b[0] - a[0], dy = b[1] - a[1]
            const len = Math.hypot(dx, dy) || 1
            dx /= len; dy /= len
            const w = widthAt(s[i][2]) / 2
            L.push(Qt.point(s[i][0] - dy * w, s[i][1] + dx * w))
            R.push(Qt.point(s[i][0] + dy * w, s[i][1] - dx * w))
        }
        const cap = (c, ang, r) => {                          // a round cap: half circle from `ang`
            const o = []
            for (let k = 1; k < 8; ++k) o.push(Qt.point(c[0] + r * Math.cos(ang + k * Math.PI / 8), c[1] + r * Math.sin(ang + k * Math.PI / 8)))
            return o
        }
        const ex = s[n - 1][0] - s[n - 2][0], ey = s[n - 1][1] - s[n - 2][1]
        const sx = s[0][0] - s[1][0], sy = s[0][1] - s[1][1]
        const endCap = cap(s[n - 1], Math.atan2(ey, ex) - Math.PI / 2, widthAt(s[n - 1][2]) / 2)
        const startCap = cap(s[0], Math.atan2(sy, sx) - Math.PI / 2, r0)
        return L.concat(endCap, R.reverse(), startCap)
    }
    readonly property var allStrokes: ink.current.length ? ink.strokes.concat([ink.current]) : ink.strokes
    Repeater {
        model: ink.allStrokes
        delegate: Shape {
            required property var modelData
            readonly property var poly: ink.ribbon(modelData || [])
            anchors.fill: parent
            preferredRendererType: Shape.CurveRenderer
            ShapePath {      // casing: the same ribbon grown by the casing width
                strokeColor: DrawTokens.casing; strokeWidth: DrawTokens.casingWidth * 2
                fillColor: DrawTokens.casing; joinStyle: ShapePath.RoundJoin
                PathPolyline { path: poly }
            }
            ShapePath {
                strokeColor: "transparent"; strokeWidth: 0; fillColor: DrawTokens.cyan
                PathPolyline { path: poly }
            }
        }
    }

    // mouse and tablet pen both arrive as pointer events; a mouse button press reports pressure 0 (use 0.5)
    PointHandler {
        acceptedDevices: PointerDevice.AllDevices
        acceptedButtons: Qt.LeftButton
        onActiveChanged: {
            if (ink.done) return
            if (active) {
                if (bar.contains(ink.mapToItem(bar, point.position))) return   // a toolbar click is not ink
                pause.stop(); pauseAnim.stop(); bar.pauseProgress = 0
                ink.drawingNow = true; ink.current = []
            } else if (ink.drawingNow) ink.endStroke()
        }
        onPointChanged: {
            if (!active || !ink.drawingNow || ink.done) return
            const pr = point.pressure > 0 && point.pressure < 1 ? point.pressure : 0.5
            const c = ink.current.slice(); c.push([point.position.x, point.position.y, pr]); ink.current = c
        }
    }
}
