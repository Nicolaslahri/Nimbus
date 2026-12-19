import QtQuick
import QtQuick.Layouts
import ".."

// Placeholder rows shown when a search takes longer than 200 ms. Same height as real rows, so
// nothing jumps when results arrive. Static under reduced motion.
Column {
    id: root
    property int rows: 5
    Accessible.role: Accessible.Indicator
    Accessible.name: qsTr("Searching")
    Repeater {
        model: root.rows
        Item {
            required property int index
            width: root.width; height: Theme.rowH
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 20; anchors.rightMargin: 16; spacing: 12
                Rectangle { implicitWidth: 20; implicitHeight: 20; radius: Theme.r.xs; color: Theme.surfaceRaised }
                Rectangle { implicitWidth: [180, 240, 150, 210, 170][index % 5]; implicitHeight: 10; radius: 5; color: Theme.surfaceRaised }
                Item { Layout.fillWidth: true }
                Rectangle { implicitWidth: [0, 56, 0, 40, 0][index % 5]; implicitHeight: 10; radius: 5; color: Theme.surfaceRaised
                    visible: implicitWidth > 0 }
            }
            opacity: 1
            SequentialAnimation on opacity {
                running: root.visible && !Motion.reduced
                loops: Animation.Infinite
                PauseAnimation { duration: index * 90 }
                NumberAnimation { to: 0.45; duration: 700; easing.type: Motion.idle }
                NumberAnimation { to: 1; duration: 700; easing.type: Motion.idle }
            }
        }
    }
}
