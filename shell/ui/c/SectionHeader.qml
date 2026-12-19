import QtQuick
import QtQuick.Layouts
import ".."

RowLayout {
    id: root
    property string title: ""
    property string description: ""
    default property alias trailing: trail.data
    spacing: 12
    implicitWidth: 320
    Accessible.role: Accessible.Heading
    Accessible.name: title
    Accessible.description: description
    ColumnLayout {
        Layout.fillWidth: true
        spacing: 2
        Label { visible: root.title !== ""; Layout.fillWidth: true; text: root.title; role: "subtitle" }
        Label { visible: root.description !== ""; Layout.fillWidth: true; text: root.description; role: "caption"; dim: true }
    }
    Row { id: trail; spacing: 8; Layout.alignment: Qt.AlignVCenter }
}
