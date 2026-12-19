// Circle-ask: the dimmed screen you drag a rectangle on. Pure drawing and mouse: it reports the rectangle in its own
// coordinates (picked) or that you gave up (cancelled); the shell turns that into desktop coordinates.
import QtQuick

Item {
    id: sel
    required property var ui        // the shell root: palette and fonts
    property string hint: "Drag around what you want to ask about"
    signal picked(real x, real y, real w, real h)
    signal cancelled()

    property real x0: 0
    property real y0: 0
    property real x1: 0
    property real y1: 0
    property bool dragging: false
    readonly property real rx: Math.min(x0, x1)
    readonly property real ry: Math.min(y0, y1)
    readonly property real rw: Math.abs(x1 - x0)
    readonly property real rh: Math.abs(y1 - y0)

    focus: true
    Keys.onEscapePressed: sel.cancelled()

    // four dim strips around the hole, so the selected part stays at full brightness
    readonly property color dim: "#99080a14"
    Rectangle { color: sel.dim; x: 0; y: 0; width: sel.width; height: sel.dragging ? sel.ry : sel.height }
    Rectangle { color: sel.dim; visible: sel.dragging; x: 0; y: sel.ry; width: sel.rx; height: sel.rh }
    Rectangle { color: sel.dim; visible: sel.dragging; x: sel.rx + sel.rw; y: sel.ry; width: sel.width - sel.rx - sel.rw; height: sel.rh }
    Rectangle { color: sel.dim; visible: sel.dragging; x: 0; y: sel.ry + sel.rh; width: sel.width; height: sel.height - sel.ry - sel.rh }

    Rectangle {
        visible: sel.dragging
        x: sel.rx; y: sel.ry; width: sel.rw; height: sel.rh
        color: "transparent"; radius: 6
        border.color: sel.ui.cyan; border.width: 2
    }
    Rectangle {
        visible: sel.dragging && sel.rw > 40
        x: sel.rx; y: Math.max(0, sel.ry - 26); width: sizeLabel.implicitWidth + 14; height: 22; radius: 11
        color: "#e6121929"
        Text {
            id: sizeLabel
            anchors.centerIn: parent
            text: Math.round(sel.rw) + " × " + Math.round(sel.rh)
            color: sel.ui.ink; font.family: sel.ui.sans; font.pixelSize: 12
        }
    }
    Rectangle {
        visible: !sel.dragging
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height * 0.12
        width: hintText.implicitWidth + 36; height: 40; radius: 20
        color: "#e6121929"; border.color: sel.ui.hairline
        Text {
            id: hintText
            anchors.centerIn: parent
            text: sel.hint
            color: sel.ui.ink; font.family: sel.ui.sans; font.pixelSize: 14
        }
    }

    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.CrossCursor
        acceptedButtons: Qt.LeftButton | Qt.RightButton
        onPressed: mouse => {
            if (mouse.button === Qt.RightButton) { sel.cancelled(); return }
            sel.x0 = sel.x1 = mouse.x; sel.y0 = sel.y1 = mouse.y; sel.dragging = true
        }
        onPositionChanged: mouse => { if (sel.dragging) { sel.x1 = mouse.x; sel.y1 = mouse.y } }
        onReleased: mouse => {
            if (!sel.dragging) return
            sel.dragging = false
            if (sel.rw < 8 || sel.rh < 8) return          // a click, not a drag: keep waiting
            sel.picked(sel.rx, sel.ry, sel.rw, sel.rh)
        }
    }
}
