import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// Thin 6 px scrollbar, visible on hover/scroll. Use: ScrollBar.vertical: Scroller {}
T.ScrollBar {
    id: bar
    implicitWidth: 6
    implicitHeight: 6
    padding: 2
    minimumSize: 0.1
    policy: T.ScrollBar.AsNeeded
    opacity: active || hovered || pressed ? 1 : 0
    Behavior on opacity { NumberAnimation { duration: Motion.base } }
    contentItem: Rectangle {
        implicitWidth: 6
        implicitHeight: 6
        radius: 3
        color: Theme.hc ? Theme.text : Theme.strokeStrong
        opacity: bar.pressed ? 1 : 0.75
    }
    background: null
    Accessible.ignored: true
}
