import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// "Your turn": Nimbus is paused (you moved the mouse, said pause, or pressed pause). Resume hands control back.
Rectangle {
    id: root
    property string reason: ""
    property bool busy: false
    signal resumeClicked()
    signal stopClicked()

    implicitHeight: row.implicitHeight + 24
    radius: Theme.r.md
    color: Theme.surface
    border.width: Theme.hc ? 2 : 1
    border.color: Theme.hc ? Theme.text : Theme.tint(Theme.warning, 0.55)
    Accessible.role: Accessible.AlertMessage
    Accessible.name: qsTr("Your turn")
    Accessible.description: root.reason !== "" ? qsTr("Nimbus is paused. %1").arg(root.reason) : qsTr("Nimbus is paused.")

    Elevation { level: 2; radius: root.radius; visible: Theme.shadows; z: -1 }
    Rectangle {   // start-edge bar, status carried by icon + text as well
        anchors.left: parent.left; anchors.top: parent.top; anchors.bottom: parent.bottom
        anchors.topMargin: 10; anchors.bottomMargin: 10
        width: 3; radius: 1.5; color: Theme.warning
    }
    RowLayout {
        id: row
        anchors.fill: parent; anchors.margins: 12; anchors.leftMargin: 16
        spacing: 12
        Icon { name: "front_hand"; size: 24; color: Theme.warning; Layout.alignment: Qt.AlignTop; Layout.topMargin: 2 }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Label { Layout.fillWidth: true; text: qsTr("Your turn"); role: "bodyLg"; Accessible.ignored: true
                font.weight: Font.DemiBold }
            Label { Layout.fillWidth: true; dim: true; Accessible.ignored: true
                text: root.reason !== "" ? qsTr("%1. Nimbus waits until you resume.").arg(root.reason.replace(/[.!]+$/, ""))
                                         : qsTr("Nimbus is paused until you resume.") }
        }
        Button { variant: "subtle"; text: qsTr("Stop"); onClicked: root.stopClicked(); Layout.alignment: Qt.AlignVCenter
            KeyNavigation.left: resume }
        Button {
            id: resume
            variant: "primary"; text: qsTr("Resume"); iconName: "play_arrow"
            focus: true
            Layout.alignment: Qt.AlignVCenter
            onClicked: root.resumeClicked()
        }
    }
}
