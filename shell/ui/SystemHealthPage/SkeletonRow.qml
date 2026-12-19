import QtQuick
import QtQuick.Layouts
import ".."

// Loading placeholder for a check row. Pulses unless motion is reduced. Hidden from assistive tech.
Item {
    id: root
    property real lineWidth: 0.6
    implicitHeight: Theme.rowH + 8
    implicitWidth: 320
    Accessible.ignored: true
    opacity: 1
    SequentialAnimation on opacity {
        running: !Motion.reduced && root.visible
        loops: Animation.Infinite
        NumberAnimation { to: 0.5; duration: Motion.deliberate * 2; easing.type: Easing.InOutSine }
        NumberAnimation { to: 1.0; duration: Motion.deliberate * 2; easing.type: Easing.InOutSine }
    }
    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: Theme.sp.lg; anchors.rightMargin: Theme.sp.lg
        spacing: Theme.sp.md
        Rectangle { Layout.preferredWidth: 20; Layout.preferredHeight: 20; radius: 10; color: Theme.surfaceRaised }
        Rectangle { Layout.preferredWidth: root.width * root.lineWidth * 0.7; Layout.preferredHeight: 12; radius: 6; color: Theme.surfaceRaised }
        Item { Layout.fillWidth: true }
    }
}
