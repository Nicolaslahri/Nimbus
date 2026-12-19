import QtQuick
import "DrawMap.js" as DM
import "CalloutPlace.js" as P

// Privacy blur: shows the pixelated capture (drawing/blur_capture.py) of the target region. Real pixels, never a
// translucent veil. With no capture (or while it loads or if it fails) it shows an opaque glass card, so a secret is
// never visible even for a frame.
//   spec: { target: [x,y,w,h], src: "file:///...png", pad }
Item {
    id: root
    required property var spec
    required property var mon
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reduced: DrawTokens.reducedMotion
    anchors.fill: parent

    readonly property real padPt: DM.size(mon, spec.pad === undefined ? 2 : spec.pad)
    readonly property var rect: P.pad(P.toLocal(mon, spec.target || [0, 0, 0, 0]), padPt)
    readonly property bool imageReady: !!spec.src && img.status === Image.Ready
    readonly property var hits: [P.toAbs(mon, rect)]
    readonly property var box: hits[0]

    Rectangle {
        id: body
        x: root.rect.x; y: root.rect.y; width: root.rect.w; height: root.rect.h
        radius: 4
        color: Qt.rgba(DrawTokens.glass.r, DrawTokens.glass.g, DrawTokens.glass.b, 1)   // opaque underlay
        border.width: 1; border.color: DrawTokens.hairline
        opacity: root.reduced ? 1 : 0
        NumberAnimation on opacity { running: !root.reduced; from: 0; to: 1; duration: DrawTokens.fadeMs; easing.type: Easing.OutCubic }
        Image {
            id: img
            anchors.fill: parent; anchors.margins: 1
            source: root.spec.src || ""
            smooth: false; cache: false; asynchronous: false   // nearest neighbour keeps the mosaic blocks hard
            fillMode: Image.Stretch
            visible: status === Image.Ready
        }
    }
}
