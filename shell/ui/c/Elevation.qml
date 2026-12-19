import QtQuick
import ".."

// Soft shadow without shader effects (works in Quickshell and PySide6, software or GPU).
// level 1 = hairline only, 2 = popover/bar, 3 = modal. Off in high contrast / reduced transparency.
Item {
    id: root
    property int level: 2
    property real radius: Theme.r.md
    readonly property var spec: level >= 3 ? Theme.e3 : Theme.e2
    anchors.fill: parent
    visible: Theme.shadows && level >= 2
    z: -1
    Repeater {
        model: 6
        Rectangle {
            required property int index
            readonly property real t: (index + 1) / 6
            readonly property real grow: root.spec[0] * (1 - t) * 0.5
            x: -grow
            y: root.spec[1] * 0.5 - grow + root.spec[1] * (1 - t) * 0.4
            width: parent.width + grow * 2
            height: parent.height + grow * 2
            radius: root.radius + grow
            color: Qt.rgba(0, 0, 0, root.spec[2] * 0.22 * (0.4 + t * 0.6))
        }
    }
}
