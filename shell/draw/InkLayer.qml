import QtQuick
import QtQuick.Shapes

// User pen mode ("let me draw"): the user draws with the mouse or a tablet pen (pressure -> width).
// Finishes after a 1.2 s pause, on Enter or when the daemon says "done"; Esc cancels. Reports strokes in absolute
// layout points: [[x, y, pressure], ...] per stroke. Python decides the rest (drawing/pen.py).
Item {
    id: layer
    property var origin: ({ x: 0, y: 0 })
    property string screenName: ""
    property bool finishRequested: false
    signal finished(var strokes)
    signal cancelled()

    property var strokes: []        // finished strokes, window-local [[x, y, p], ...]
    property var current: []        // the stroke being drawn
    property bool drawingNow: false
    focus: true
    Keys.onEscapePressed: layer.cancelled()
    Keys.onReturnPressed: layer.finish()
    Keys.onEnterPressed: layer.finish()
    onFinishRequestedChanged: layer.finish()

    function finish() {
        if (layer.current.length > 0) endStroke()
        if (layer.strokes.length === 0) { layer.cancelled(); return }
        pause.stop()
        layer.finished(layer.strokes.map(s => s.map(p => [p[0] + layer.origin.x, p[1] + layer.origin.y, p[2]])))
    }
    function endStroke() {
        if (layer.current.length) { const s = layer.strokes.slice(); s.push(layer.current); layer.strokes = s }
        layer.current = []; layer.drawingNow = false
        pause.restart()
    }

    Timer { id: pause; interval: 1200; onTriggered: layer.finish() }

    // a faint wash so the user sees the screen is in drawing mode; clicks anywhere are taken while it lasts
    Rectangle { anchors.fill: parent; color: Qt.alpha(DrawTokens.cyan, 0.04) }
    Rectangle {
        anchors.horizontalCenter: parent.horizontalCenter; y: 28
        width: hint.implicitWidth + 32; height: 36; radius: 18
        color: DrawTokens.glass; border.width: 1; border.color: DrawTokens.hairline
        Text { id: hint; anchors.centerIn: parent; font.pixelSize: 14; color: DrawTokens.dim
               text: "Draw on the screen. Pause, press Enter or say done to finish. Esc cancels." }
    }

    Repeater {
        model: layer.strokes
        delegate: Shape {
            required property var modelData
            anchors.fill: parent
            preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeColor: DrawTokens.cyan; strokeWidth: layer.widthOf(modelData); fillColor: "transparent"
                capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                PathPolyline { path: modelData.map(p => Qt.point(p[0], p[1])) }
            }
        }
    }
    Shape {
        anchors.fill: parent
        visible: layer.current.length > 1
        preferredRendererType: Shape.CurveRenderer
        ShapePath {
            strokeColor: DrawTokens.cyan; strokeWidth: layer.widthOf(layer.current); fillColor: "transparent"
            capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
            PathPolyline { path: layer.current.map(p => Qt.point(p[0], p[1])) }
        }
    }
    function widthOf(pts) {
        if (!pts.length) return 4
        let s = 0; for (const p of pts) s += p[2]
        return 3 + 6 * (s / pts.length)       // tablet pressure -> width; a mouse reports 0.5
    }

    // mouse and tablet pen both arrive as pointer events; pressure is 0 for a mouse button press (use 0.5)
    PointHandler {
        id: pen
        acceptedDevices: PointerDevice.AllDevices
        acceptedButtons: Qt.LeftButton
        onActiveChanged: {
            if (active) { pause.stop(); layer.drawingNow = true; layer.current = [] }
            else layer.endStroke()
        }
        onPointChanged: {
            if (!active) return
            const pr = point.pressure > 0 && point.pressure < 1 ? point.pressure : 0.5
            const c = layer.current.slice(); c.push([point.position.x, point.position.y, pr]); layer.current = c
        }
    }
}
