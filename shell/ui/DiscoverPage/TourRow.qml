import QtQuick
import QtQuick.Layouts
import "../OnboardingWizard"

// Top row of Settings > Discover: opens the "What Nimbus can do" tour (the first-run wizard's last screen).
// Out  open()   host: ui.openWizard("tour")
FocusScope {
    id: root
    signal open()
    implicitWidth: 600
    implicitHeight: row.implicitHeight + 28
    Accessible.role: Accessible.ListItem
    Accessible.name: qsTr("What Nimbus can do")

    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; top: parent.top; topMargin: 14 }
        spacing: Look.gap
        Rectangle {
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: Look.tileSize; Layout.preferredHeight: Look.tileSize
            radius: Look.rTileSmall
            color: Look.tile
            border.width: 1; border.color: Look.tileLine
            Glyph { anchors.centerIn: parent; name: "tour"; size: 18; color: Look.cyan }
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: 2
            Txt { Layout.fillWidth: true; role: "step"; text: qsTr("What Nimbus can do") }
            Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("A short tour: camera, wallet, phone, meetings, widgets, routines and more.") }
        }
        Btn { objectName: "tourOpen"; Layout.alignment: Qt.AlignTop; selected: true; text: qsTr("Take the tour"); focus: true; onClicked: root.open() }
    }
    Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 1; color: Look.hairline }
}
