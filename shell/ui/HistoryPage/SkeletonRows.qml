import QtQuick
import QtQuick.Layouts
import ".."

// Placeholder rows shown after 200 ms of loading. Same height as ListRow, so nothing jumps.
ColumnLayout {
    id: root
    property int count: 6
    spacing: 0
    Accessible.role: Accessible.ProgressBar
    Accessible.name: qsTr("Loading history")
    Repeater {
        model: root.count
        delegate: Item {
            required property int index
            Layout.fillWidth: true
            implicitHeight: Theme.rowH
            Accessible.ignored: true
            Rectangle { x: 12; anchors.verticalCenter: parent.verticalCenter; width: 20; height: 20; radius: 10; color: Theme.surfaceRaised }
            Rectangle { x: 44; anchors.verticalCenter: parent.verticalCenter; height: 10; radius: 5; color: Theme.surfaceRaised
                width: Math.max(120, (root.width - 160) * (0.35 + 0.1 * ((index * 5) % 6))) }
            Rectangle { anchors.right: parent.right; anchors.rightMargin: 12; anchors.verticalCenter: parent.verticalCenter
                width: 48; height: 10; radius: 5; color: Theme.surfaceRaised }
            opacity: 1 - index * 0.1
        }
    }
}
