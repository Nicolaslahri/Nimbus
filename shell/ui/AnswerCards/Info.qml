import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// info: {text, detail?, icon?, actions[{id,label,primary?}]}. One icon, one message, up to two actions.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    signal action(string id)
    readonly property var acts: (payload.actions || []).slice(0, 2)
    implicitWidth: 560
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.Grouping
    Accessible.name: payload.text || ""
    Accessible.description: payload.detail || ""
    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.md
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.md
            ColumnLayout {
                Layout.fillWidth: true; spacing: 2
                Label { Layout.fillWidth: true; text: root.payload.text || ""; role: "bodyLg" }
                Label { visible: !!root.payload.detail; Layout.fillWidth: true; text: root.payload.detail || ""; dim: true }
            }
        }
        RowLayout {
            visible: root.acts.length > 0
            spacing: Theme.sp.sm
            Repeater {
                model: root.acts
                Button {
                    required property var modelData
                    text: modelData.label
                    variant: modelData.primary ? "primary" : "secondary"
                    onClicked: root.action(modelData.id)
                }
            }
        }
    }
}
