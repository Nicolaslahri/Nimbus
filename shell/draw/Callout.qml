import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Text card with a leader line to its target. Picks the side itself: right, below, above, left, whichever stays on
// screen, clears the target and clears `avoid` rects. Text is ink on the glass card (>= 4.5:1, checked in `textContrast`).
//   spec: { text, target: [x,y,w,h], color, size, font: ui|mono|serif|hand, avoid: [[x,y,w,h]...] }   (absolute layout points)
//   hits: absolute layout-point rects the host adds to the click mask (card + small squares along the leader)
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    property real gap: 34
    property real maxTextW: 300
    anchors.fill: parent

    readonly property color accent: DrawTokens.color(spec.color, "cyan")
    readonly property real fontPx: Math.max(8, DM.size(mon, spec.size || 17))
    readonly property var scr: P.screenOf(mon)
    readonly property var tgt: P.toLocal(mon, spec.target || [0, 0, 0, 0])
    readonly property var avoidLocal: (spec.avoid || []).map(function (a) { return P.rectOf(a) }).map(function (r) { return P.pad(P.toLocal(mon, [r.x, r.y, r.w, r.h]), 4) })
    readonly property real textW: Math.ceil(Math.min(maxTextW, meas.contentWidth)) + 1
    readonly property real textH: Math.ceil(meas.contentHeight)
    readonly property real cardW: textW + 28
    readonly property real cardH: textH + 20
    readonly property var place: P.card(cardW, cardH, tgt, scr, gap * (spec.scale || 1), 12, avoidLocal)
    readonly property var cardRect: ({ x: place.x, y: place.y, w: cardW, h: cardH })
    readonly property point leaderA: { const e = P.edgePoint(cardRect, { x: tgt.x + tgt.w / 2, y: tgt.y + tgt.h / 2 }, 0); return Qt.point(e.x, e.y) }
    readonly property point leaderB: {
        const e = (tgt.w > 0 || tgt.h > 0) ? P.edgePoint(tgt, { x: leaderA.x, y: leaderA.y }, 4) : { x: tgt.x, y: tgt.y }
        return Qt.point(e.x, e.y)
    }
    readonly property real textContrast: P.surfaceContrast(DrawTokens.ink, DrawTokens.glass)
    readonly property string side: place.side
    readonly property var hits: {
        const out = [P.toAbs(mon, cardRect)]
        for (const r of P.segmentRects({ x: leaderA.x, y: leaderA.y }, { x: leaderB.x, y: leaderB.y }, 8, 10)) out.push(P.toAbs(mon, r))
        return out
    }
    readonly property var box: P.toAbs(mon, cardRect)

    Text {   // measuring only: wraps at maxTextW, never shown
        id: meas
        visible: false
        width: root.maxTextW
        text: root.spec.text || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
        font.family: root.spec.font === "mono" ? root.mono : root.spec.font === "serif" ? "serif" : root.spec.font === "hand" ? DrawTokens.handFont : root.family
        font.pixelSize: root.fontPx; font.weight: Font.Medium
    }

    CalloutLeader {
        from: root.leaderA; to: root.leaderB; color: root.accent; reduced: root.reduced
        delay: root.reduced ? 0 : DrawTokens.popMs
    }

    Rectangle {
        id: card
        x: root.cardRect.x; y: root.cardRect.y; width: root.cardW; height: root.cardH
        radius: 14
        color: DrawTokens.glass
        border.width: 1; border.color: Qt.alpha(root.accent, 0.6)
        opacity: root.reduced ? 1 : 0
        scale: root.reduced ? 1 : DrawTokens.popFrom
        Component.onCompleted: if (!root.reduced) { opacity = 1; scale = 1 }
        Behavior on opacity { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
        Behavior on scale { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
        Text {
            x: 14; y: 10; width: root.textW; height: root.textH
            text: root.spec.text || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
            font.family: meas.font.family; font.pixelSize: root.fontPx; font.weight: Font.Medium
            color: DrawTokens.ink
        }
    }
}
