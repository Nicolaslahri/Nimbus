import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Persistent "Nimbus is controlling input" chip. Stop KeyCap shows the global stop hotkey.
// The pause/stop buttons here are for the mouse; the hotkey itself is handled by the host and works without focus.
FocusScope {
    id: root
    property bool controlling: false
    property bool paused: false
    property bool stepMode: false
    property var hotkey: []
    signal pauseClicked()
    signal stopClicked()
    signal stepModeToggled(bool on)

    implicitHeight: Math.max(40, Theme.hit + 8)
    implicitWidth: row.implicitWidth + 24
    Accessible.role: Accessible.Grouping
    Accessible.name: paused ? qsTr("Nimbus is paused") : qsTr("Nimbus is controlling your mouse and keyboard")

    Elevation { level: 2; radius: height / 2; visible: Theme.shadows }
    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: Theme.surface
        border.width: Theme.hc ? 2 : 1
        border.color: Theme.hc ? Theme.text : Theme.tint(Theme.accent, 0.6)
    }
    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: 16; anchors.rightMargin: 6
        spacing: 8

        // Live dot: ring pulse is the only motion; static when reduced.
        Item {
            implicitWidth: 12; implicitHeight: 12
            Layout.alignment: Qt.AlignVCenter
            Accessible.ignored: true
            Rectangle {
                id: pulse
                anchors.centerIn: parent
                width: 12; height: 12; radius: 6
                color: "transparent"; border.width: 1; border.color: Theme.accent
                opacity: Motion.reduced ? 0.5 : 0
                scale: 1
                SequentialAnimation {
                    running: root.controlling && !root.paused && !Motion.reduced
                    loops: Animation.Infinite
                    ParallelAnimation {
                        NumberAnimation { target: pulse; property: "scale"; from: 1; to: 2.2; duration: 1400; easing.type: Easing.OutCubic }
                        NumberAnimation { target: pulse; property: "opacity"; from: 0.7; to: 0; duration: 1400; easing.type: Easing.OutCubic }
                    }
                    PauseAnimation { duration: 400 }
                }
            }
            Rectangle { anchors.centerIn: parent; width: 8; height: 8; radius: root.paused ? 1 : 4; color: root.paused ? Theme.warning : Theme.accent }
        }
        Label {
            Layout.fillWidth: true
            Layout.maximumWidth: 320
            text: root.paused ? qsTr("Nimbus is paused") : qsTr("Nimbus is controlling input")
            role: "bodyStrong"
            wrapMode: Text.NoWrap
            elide: Text.ElideRight
            Accessible.ignored: true
        }
        Chip {
            id: stepChip
            text: qsTr("Step by step")
            checked: root.stepMode
            onToggled: root.stepModeToggled(checked)
            Accessible.name: qsTr("Step by step mode")
            KeyNavigation.right: pauseBtn
        }
        IconButton {
            id: pauseBtn
            iconName: root.paused ? "play_arrow" : "pause"
            tip: root.paused ? qsTr("Resume") : qsTr("Pause and take over")
            onClicked: root.pauseClicked()
            KeyNavigation.right: stopBtn
        }
        Button {
            id: stopBtn
            variant: "danger"
            text: qsTr("Stop")
            iconName: "stop_circle"
            onClicked: root.stopClicked()
            Accessible.description: root.hotkey.length ? qsTr("Global shortcut: %1").arg(root.hotkey.join(qsTr(" plus "))) : ""
            KeyNavigation.left: pauseBtn
        }
        KeyCap { visible: root.hotkey.length > 0; keys: root.hotkey; dim: true; Layout.alignment: Qt.AlignVCenter; Layout.rightMargin: 8 }
    }
}
