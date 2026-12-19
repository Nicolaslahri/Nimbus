import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Tooltip that appears 250 ms after the pointer rests inside the drawing's hit region, and only there. It sits above
// the region (below if there is no room) and disappears the moment the pointer leaves. The MouseArea only hovers: it
// takes no buttons, so a click still reaches the drawing's own handler.
//   spec: { text, region: [x,y,w,h], color }     hits: [region] (hover needs input there; the host merges it)
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    property int delayMs: 250
    anchors.fill: parent

    readonly property color accent: DrawTokens.color(spec.color, "cyan")
    readonly property var scr: P.screenOf(mon)
    readonly property var region: P.toLocal(mon, spec.region || [0, 0, 0, 0])
    readonly property real fontPx: Math.max(8, DM.size(mon, 14))
    readonly property real tipW: Math.min(scr.w - 24, Math.ceil(meas.implicitWidth) + 24)
    readonly property real tipH: Math.ceil(meas.implicitHeight) + 14
    readonly property real tipX: P.clamp(region.x + region.w / 2 - tipW / 2, 12, scr.w - 12 - tipW)
    readonly property real tipY: region.y - 10 - tipH >= 12 ? region.y - 10 - tipH : Math.min(scr.h - 12 - tipH, region.y + region.h + 10)
    readonly property real textContrast: P.surfaceContrast(DrawTokens.ink, DrawTokens.glass)
    property bool hovering: false          // the pointer is inside the region
    property bool shown: false             // the 250 ms have passed
    readonly property var hits: [P.toAbs(mon, region)]
    readonly property var box: P.toAbs(mon, { x: tipX, y: tipY, w: tipW, h: tipH })

    function setHover(on) { hovering = on; if (!on) shown = false }
    Timer { id: wait; interval: root.delayMs; running: root.hovering && !root.shown; onTriggered: root.shown = root.hovering }

    MouseArea {
        x: root.region.x; y: root.region.y; width: root.region.w; height: root.region.h
        hoverEnabled: true; acceptedButtons: Qt.NoButton
        onEntered: root.setHover(true)
        onExited: root.setHover(false)
    }

    Text {
        id: meas
        visible: false
        text: root.spec.text || ""; textFormat: Text.PlainText
        font.family: root.family; font.pixelSize: root.fontPx; font.weight: Font.Medium
    }

    Rectangle {
        x: root.tipX; y: root.tipY; width: root.tipW; height: root.tipH; radius: 10
        color: DrawTokens.glass
        border.width: 1; border.color: Qt.alpha(root.accent, 0.6)
        opacity: root.shown ? 1 : 0
        visible: opacity > 0
        scale: root.shown || root.reduced ? 1 : DrawTokens.popFrom
        Behavior on opacity { enabled: !root.reduced; NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Behavior on scale { enabled: !root.reduced; NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Text {
            anchors.centerIn: parent
            text: root.spec.text || ""; textFormat: Text.PlainText
            font.family: root.family; font.pixelSize: root.fontPx; font.weight: Font.Medium
            color: DrawTokens.ink
        }
    }
}
