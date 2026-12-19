import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Small pill label with a short leader to its target. Pill is the accent colour, text is ink or dark navy,
// whichever reads at >= 4.5:1 on that fill (`textContrast`).
//   spec: { text, target: [x,y,w,h], color, size, font, avoid }
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    property real gap: 22
    anchors.fill: parent

    readonly property color accent: DrawTokens.color(spec.color, "cyan")
    readonly property color navy: DrawTokens.navy
    readonly property color textColor: P.pillText(accent, DrawTokens.ink, navy)
    readonly property real textContrast: P.contrast(textColor, accent)
    readonly property real fontPx: Math.max(8, DM.size(mon, spec.size || 14))
    readonly property var scr: P.screenOf(mon)
    readonly property var tgt: P.toLocal(mon, spec.target || [0, 0, 0, 0])
    readonly property var avoidLocal: (spec.avoid || []).map(function (a) { return P.pad(P.toLocal(mon, a), 4) })
    readonly property real pillW: Math.min(scr.w - 24, Math.ceil(meas.implicitWidth) + 24)
    readonly property real pillH: Math.ceil(meas.implicitHeight) + 12
    readonly property var place: P.card(pillW, pillH, tgt, scr, gap * (spec.scale || 1), 12, avoidLocal)
    readonly property var pill: ({ x: place.x, y: place.y, w: pillW, h: pillH })
    readonly property point leaderA: { const e = P.edgePoint(pill, { x: tgt.x + tgt.w / 2, y: tgt.y + tgt.h / 2 }, 0); return Qt.point(e.x, e.y) }
    readonly property point leaderB: {
        const e = (tgt.w > 0 || tgt.h > 0) ? P.edgePoint(tgt, { x: leaderA.x, y: leaderA.y }, 4) : { x: tgt.x, y: tgt.y }
        return Qt.point(e.x, e.y)
    }
    readonly property var hits: {
        const out = [P.toAbs(mon, pill)]
        for (const r of P.segmentRects({ x: leaderA.x, y: leaderA.y }, { x: leaderB.x, y: leaderB.y }, 8, 8)) out.push(P.toAbs(mon, r))
        return out
    }
    readonly property var box: P.toAbs(mon, pill)

    Text {
        id: meas
        visible: false
        text: root.spec.text || ""; textFormat: Text.PlainText; wrapMode: Text.NoWrap
        font.family: root.spec.font === "mono" ? root.mono : root.spec.font === "serif" ? "serif" : root.spec.font === "hand" ? DrawTokens.handFont : root.family
        font.pixelSize: root.fontPx; font.weight: Font.DemiBold
    }

    CalloutLeader {
        from: root.leaderA; to: root.leaderB; color: root.accent; reduced: root.reduced
        wid: 1.75; delay: root.reduced ? 0 : DrawTokens.popMs
    }

    Rectangle {
        x: root.pill.x; y: root.pill.y; width: root.pillW; height: root.pillH; radius: height / 2
        color: root.accent
        border.width: DrawTokens.casingWidth; border.color: DrawTokens.casing
        opacity: root.reduced ? 1 : 0
        scale: root.reduced ? 1 : DrawTokens.popFrom
        Component.onCompleted: if (!root.reduced) { opacity = 1; scale = 1 }
        Behavior on opacity { NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Behavior on scale { NumberAnimation { duration: DrawTokens.popMs; easing.type: Easing.OutCubic } }
        Text {
            anchors.centerIn: parent
            text: root.spec.text || ""; textFormat: Text.PlainText
            font.family: meas.font.family; font.pixelSize: root.fontPx; font.weight: Font.DemiBold
            color: root.textColor
        }
    }
}
