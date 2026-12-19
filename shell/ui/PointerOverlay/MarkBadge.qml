import QtQuick
import ".."
import "../c"

// One numbered element mark: tinted outline over the element plus a number badge on its top-left corner.
// `box` is the rect in overlay coordinates. `bounds` keeps the badge on screen.
Item {
    id: root
    property int n: 0
    property string label: ""
    property rect box: Qt.rect(0, 0, 0, 0)
    property size bounds: Qt.size(0, 0)
    property bool emphasized: false
    property bool dimmed: false
    x: box.x; y: box.y; width: box.width; height: box.height
    z: emphasized ? 10 : 0
    Accessible.ignored: true

    // two-tone outline so it reads on any backdrop; a dimmed mark fades its outline but keeps a readable number
    Item {
        anchors.fill: parent
        opacity: root.dimmed ? 0.55 : 1
        Behavior on opacity { NumberAnimation { duration: Motion.fast } }
    Rectangle {
        anchors.fill: parent; anchors.margins: -1
        radius: Theme.r.xs + 1
        color: "transparent"
        border.width: root.emphasized ? 4 : 3
        border.color: Theme.tint(Theme.surfaceBase, 0.7)
    }
    Rectangle {
        anchors.fill: parent
        radius: Theme.r.xs
        color: Theme.tint(Theme.accent, root.emphasized ? 0.18 : 0.08)
        border.width: root.emphasized ? 3 : 2
        border.color: Theme.accent
    }
    }
    Rectangle {
        id: badge
        readonly property int bh: Math.max(22, Type.oneLine("bodyStrong") + 4)
        readonly property bool tiny: root.width < 28 || root.height < 28
        height: bh
        width: Math.max(bh, num.implicitWidth + 12)
        radius: height / 2
        // sits across the top-left corner; tiny targets get it above-left instead so it does not cover them
        readonly property real wantX: tiny ? -width - 2 : -width / 3
        readonly property real wantY: tiny ? -height - 2 : -height / 3
        x: Math.max(-root.x, Math.min(root.bounds.width - root.x - width, wantX))
        y: Math.max(-root.y, Math.min(root.bounds.height - root.y - height, wantY))
        color: Theme.accentFill
        border.width: 2
        border.color: Theme.hc ? Theme.text : Theme.surfaceBase
        Label {
            id: num
            anchors.centerIn: parent
            text: root.n
            role: "bodyStrong"
            color: Theme.textOnAccent
            wrapMode: Text.NoWrap
            Accessible.ignored: true
        }
    }
    CaptionPill {
        visible: root.emphasized && root.label !== ""
        text: root.label
        maxTextWidth: 280
        maxLines: 2
        x: Math.max(-root.x, Math.min(root.bounds.width - root.x - width, 0))
        y: root.y - height - 12 < 0 ? root.height + 8 : -height - 12
    }
}
