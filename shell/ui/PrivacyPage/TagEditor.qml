import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// A short list of names as removable chips, with an add field. Enter adds. Duplicates and blanks are ignored.
ColumnLayout {
    id: ed
    property string label: ""
    property string placeholder: ""
    property string emptyText: ""
    property var items: []
    signal added(string value)
    signal removed(string value)
    spacing: Theme.sp.sm
    Accessible.role: Accessible.Grouping
    Accessible.name: label

    function _add() {
        var v = input.text.trim()
        if (v === "" || items.indexOf(v) >= 0) { input.text = ""; return }
        added(v)
        input.text = ""
    }

    Label { visible: ed.label !== ""; Layout.fillWidth: true; text: ed.label; role: "bodyStrong"; Accessible.ignored: true }
    Label { visible: ed.items.length === 0 && ed.emptyText !== ""; Layout.fillWidth: true; text: ed.emptyText; dim: true; role: "caption" }
    Flow {
        id: flow
        visible: ed.items.length > 0
        Layout.fillWidth: true
        spacing: Theme.sp.sm
        Repeater {
            model: ed.items
            delegate: Chip {
                required property string modelData
                text: modelData
                checkable: false
                removable: true
                Accessible.role: Accessible.Button
                Accessible.name: qsTr("%1, press Delete to remove").arg(modelData)
                onRemoved: ed.removed(modelData)
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.sp.sm
        TextField {
            id: input
            Layout.fillWidth: true
            placeholder: ed.placeholder
            label: ""
            clearable: false
            Accessible.name: ed.placeholder
            onAccepted: ed._add()
        }
        Button { text: qsTr("Add"); iconName: "add"; enabled: input.text.trim() !== ""; reason: qsTr("Type a name first"); onClicked: ed._add() }
    }
}
