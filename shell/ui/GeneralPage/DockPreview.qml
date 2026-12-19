import QtQuick
import ".."

// Tiny screen schematic: where running things (timers, jobs, cards) sit. Decorative; the chips carry the meaning.
Item {
    id: root
    property string dock: "top"
    implicitWidth: 96; implicitHeight: 62
    Accessible.ignored: true
    Rectangle {
        anchors.fill: parent; radius: Theme.r.xs
        color: Theme.surfaceInput
        border.width: 1; border.color: Theme.strokeStrong
        Rectangle {
            id: pill
            width: 28; height: 8; radius: 4
            color: Theme.accent
            x: root.dock === "top" ? (parent.width - width) / 2 : parent.width - width - 6
            y: root.dock === "bottom-right" ? parent.height - height - 6 : 6
            Behavior on x { NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }
            Behavior on y { NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }
        }
    }
}
