import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Free text (v1 "text" shape): an outlined headline or a glass pill. Fonts ui/mono/serif/hand. The text shrinks to fit
// the screen instead of running off it. Pill text is the accent when it reads at >= 4.5:1 on the glass, else ink.
//   spec: { text, target: [x,y,w,h]?, color, size, font, box: bool, align: "left"|"center" }
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    property real margin: 24
    anchors.fill: parent

    readonly property bool pillMode: !!spec.box
    readonly property bool badge: spec.badge === true      // a number to say (voice click): a dark disc edged in the accent, the digits in white
    readonly property color accent: DrawTokens.color(spec.color, "ink")
    readonly property color textColor: badge ? "#ffffff" : pillMode && P.surfaceContrast(accent, DrawTokens.glass) < 4.5 ? DrawTokens.ink : accent
    readonly property real textContrast: pillMode ? P.surfaceContrast(textColor, DrawTokens.glass)
                                                  : P.contrast(textColor, P.over(DrawTokens.glass, { r: 0, g: 0, b: 0, a: 1 }))
    readonly property var scr: P.screenOf(mon)
    readonly property var tgt: spec.target ? P.toLocal(mon, spec.target) : null
    readonly property real wantPx: Math.max(8, DM.size(mon, spec.size || 56))
    readonly property real maxW: Math.max(40, scr.w - 2 * (margin + 16))
    readonly property real maxH: Math.max(20, scr.h - 2 * (margin + 16))
    readonly property string fam: spec.font === "mono" ? mono : spec.font === "serif" ? "serif" : spec.font === "hand" ? DrawTokens.handFont : family
    readonly property real fitPx: Math.max(8, fit.fontInfo.pixelSize || wantPx)   // what the text shrank to
    readonly property bool shrunk: fitPx < wantPx - 0.5
    readonly property real tw: Math.ceil(fit.contentWidth)
    readonly property real th: Math.ceil(fit.contentHeight)
    readonly property real pad: pillMode ? fitPx * 0.35 : 0
    readonly property real bw: tw + 2 * pad
    readonly property real bh: th + 2 * pad
    readonly property real midX: tgt ? tgt.x + tgt.w / 2 : scr.w / 2
    readonly property real bx: P.clamp(spec.align === "left" ? midX : midX - bw / 2, margin, scr.w - margin - bw)
    readonly property real by: P.clamp((tgt ? tgt.y + tgt.h / 2 : scr.h / 2) - bh / 2, margin, scr.h - margin - bh)
    readonly property var rect: ({ x: bx, y: by, w: bw, h: bh })
    readonly property var hits: [P.toAbs(mon, P.pad(rect, 8))]
    readonly property var box: P.toAbs(mon, rect)

    Text {   // fits the text to the screen: shrinks to 8px before it would wrap past the bottom
        id: fit
        visible: false
        width: root.maxW; height: root.maxH
        text: root.spec.text || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
        fontSizeMode: Text.Fit; minimumPixelSize: 8
        font.family: root.fam; font.pixelSize: root.wantPx; font.weight: Font.Bold
    }

    Item {
        id: body
        x: root.bx; y: root.by; width: root.bw; height: root.bh
        opacity: root.reduced ? 1 : 0
        scale: root.reduced ? 1 : DrawTokens.popFrom
        Component.onCompleted: if (!root.reduced) { opacity = 1; scale = 1 }
        Behavior on opacity { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
        Behavior on scale { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
        Rectangle {
            visible: root.pillMode
            anchors.fill: parent; radius: root.badge ? height / 2 : Math.min(24, height / 3)
            color: root.badge ? "#e30a0b10" : DrawTokens.glass
            border.width: root.badge ? 1 : 1.5; border.color: root.badge ? Qt.alpha(root.accent, 0.8) : root.accent
        }
        Text {
            x: root.pad; y: root.pad; width: root.tw + 1; height: root.th
            text: root.spec.text || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap
            horizontalAlignment: root.spec.align === "left" ? Text.AlignLeft : Text.AlignHCenter
            font.family: root.fam; font.pixelSize: root.fitPx; font.weight: Font.Bold
            color: root.textColor
            style: root.pillMode ? Text.Normal : Text.Outline
            styleColor: DrawTokens.glass
        }
    }
}
