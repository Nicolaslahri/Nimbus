import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One sound cue: name, when it plays, whether current settings let it play, and a Test button.
Item {
    id: row
    property string cue: ""
    property string title: ""
    property string description: ""
    property bool allowed: true
    property bool divider: true
    signal test(string cue)
    implicitWidth: 480
    implicitHeight: Math.max(Theme.rowH, grid.implicitHeight + Theme.sp.md * 2)

    RowLayout {
        id: grid
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        spacing: Theme.sp.lg
        ColumnLayout {
            Layout.fillWidth: true; Layout.preferredWidth: 1
            spacing: 2
            RowLayout {
                spacing: Theme.sp.sm
                Label { text: row.title; role: "bodyStrong"; Layout.fillWidth: false }
                Badge {
                    text: row.allowed ? qsTr("Plays") : qsTr("Muted")
                    tone: row.allowed ? "success" : "neutral"
                    Layout.alignment: Qt.AlignVCenter
                }
            }
            Label { Layout.fillWidth: true; text: row.description; role: "caption"; dim: true }
        }
        Button {
            text: qsTr("Test")
            iconName: "play_arrow"
            Layout.alignment: Qt.AlignVCenter
            Accessible.name: qsTr("Test %1 sound").arg(row.title)
            Accessible.description: row.allowed ? "" : qsTr("This sound is muted by your current settings, so the test is silent")
            onClicked: row.test(row.cue)
        }
    }
    Rectangle {
        visible: row.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1; color: Theme.stroke
    }
}
