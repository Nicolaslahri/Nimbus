import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Numbered step disc that pops in on the corner of its target (or on a bare point).
//   spec: { num, target: [x,y,w,h], color, scale }
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    anchors.fill: parent

    readonly property color accent: DrawTokens.color(spec.color, "violet")
    readonly property color textColor: P.pillText(accent, DrawTokens.ink, DrawTokens.navy)
    readonly property real textContrast: P.contrast(textColor, accent)
    readonly property real rad: DM.size(mon, 13 * (spec.scale || 1))
    readonly property var scr: P.screenOf(mon)
    readonly property var tgt: P.toLocal(mon, spec.target || [0, 0, 0, 0])
    // centred on the target's top-left corner, kept fully on screen
    readonly property real cx: P.clamp(tgt.x - 2, scr.x + rad + 2, scr.x + scr.w - rad - 2)
    readonly property real cy: P.clamp(tgt.y - 2, scr.y + rad + 2, scr.y + scr.h - rad - 2)
    readonly property var disc: ({ x: cx - rad, y: cy - rad, w: rad * 2, h: rad * 2 })
    readonly property var hits: [P.toAbs(mon, P.pad(disc, 2))]
    readonly property var box: P.toAbs(mon, disc)

    Rectangle {
        id: d
        x: root.disc.x; y: root.disc.y; width: root.disc.w; height: root.disc.h; radius: width / 2
        color: root.accent
        border.width: DrawTokens.casingWidth; border.color: DrawTokens.casing
        opacity: root.reduced ? 1 : 0
        scale: root.reduced ? 1 : DrawTokens.popFrom
        Component.onCompleted: if (!root.reduced) { opacity = 1; scale = 1 }
        Behavior on opacity { NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Behavior on scale { NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Text {
            anchors.centerIn: parent
            text: String(root.spec.num === undefined ? 1 : root.spec.num)
            font.family: root.family; font.weight: Font.Bold; font.pixelSize: root.rad * 1.15
            color: root.textColor
        }
    }
}
