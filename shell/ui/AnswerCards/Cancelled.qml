import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// cancelled: {text?, what?, undoable?}. Calm acknowledgement; optional Undo.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    signal action(string id)
    implicitWidth: 560
    implicitHeight: row.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: payload.what ? qsTr("Cancelled: %1").arg(payload.what) : qsTr("Cancelled")
    RowLayout {
        id: row
        width: parent.width
        spacing: Theme.sp.md
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Label { Layout.fillWidth: true; text: qsTr("Cancelled"); role: "bodyStrong" }
            Label { visible: text !== ""; Layout.fillWidth: true; text: root.payload.text || root.payload.what || ""; dim: true }
        }
        Button { visible: !!root.payload.undoable; text: qsTr("Undo"); iconName: "undo"; Layout.alignment: Qt.AlignTop; onClicked: root.action("undo") }
    }
}
