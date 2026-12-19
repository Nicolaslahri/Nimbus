import QtQuick
import QtQuick.Layouts
import ".."

// Placeholder rows while the daemon has not answered yet. Same height as real cards: no layout jump.
ColumnLayout {
    id: root
    property int rows: 3
    spacing: 8
    Accessible.role: Accessible.Indicator
    Accessible.name: qsTr("Loading")
    Repeater {
        model: root.rows
        Rectangle {
            Layout.fillWidth: true; implicitHeight: 60
            radius: Theme.r.md; color: Theme.surface; border.width: 1; border.color: Theme.stroke
            Rectangle { x: 16; y: 20; width: 20; height: 20; radius: 4; color: Theme.surfaceRaised }
            Rectangle { x: 52; y: 15; width: 150 + (index % 2) * 40; height: 12; radius: 3; color: Theme.surfaceRaised }
            Rectangle { x: 52; y: 34; width: 240; height: 10; radius: 3; color: Theme.surfaceRaised; opacity: 0.7 }
            Rectangle { anchors.right: parent.right; anchors.rightMargin: 16; anchors.verticalCenter: parent.verticalCenter
                width: 76; height: 12; radius: 3; color: Theme.surfaceRaised }
            SequentialAnimation on opacity {
                running: !Motion.reduced; loops: Animation.Infinite
                NumberAnimation { to: 0.6; duration: Motion.deliberate * 2 }
                NumberAnimation { to: 1; duration: Motion.deliberate * 2 }
            }
        }
    }
}
