import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Name / value rows (environment variables, headers). Values are write-only: masked while typing, never read back.
ColumnLayout {
    id: root
    property string title: ""
    property string help: ""
    property string nameLabel: qsTr("Name")
    property string valueLabel: qsTr("Value")
    property string addText: qsTr("Add")
    property string namePlaceholder: ""
    property bool secretValues: true
    property var initial: []                 // [{name}] existing names, values stay on the daemon
    spacing: 8
    ListModel { id: rows }
    Component.onCompleted: { for (var i = 0; i < initial.length; i++) rows.append({ k: initial[i].name || initial[i], v: "" }) }
    function pairs() {
        var out = []
        for (var i = 0; i < rows.count; i++) if (rows.get(i).k.trim() !== "") out.push({ name: rows.get(i).k.trim(), value: rows.get(i).v })
        return out
    }
    function add() { rows.append({ k: "", v: "" }) }
    Label { visible: root.title !== ""; text: root.title; role: "bodyStrong"; Layout.fillWidth: true }
    Label { visible: root.help !== ""; text: root.help; role: "caption"; dim: true; Layout.fillWidth: true }
    Repeater {
        model: rows
        RowLayout {
            id: line
            required property int index
            required property string k
            required property string v
            Layout.fillWidth: true; spacing: 8
            TextField { Layout.preferredWidth: 1; Layout.fillWidth: true; label: root.nameLabel + " " + (line.index + 1); placeholder: root.namePlaceholder
                text: line.k; onTextChanged: if (line.index < rows.count) rows.setProperty(line.index, "k", text) }
            TextField { Layout.preferredWidth: 1; Layout.fillWidth: true; label: root.valueLabel + " " + (line.index + 1); secret: root.secretValues
                text: line.v; onTextChanged: if (line.index < rows.count) rows.setProperty(line.index, "v", text) }
            IconButton { iconName: "delete"; tip: qsTr("Remove row %1").arg(line.index + 1); tone: "danger"; Layout.alignment: Qt.AlignTop; onClicked: rows.remove(line.index) }
        }
    }
    Button { text: root.addText; iconName: "add"; variant: "subtle"; onClicked: root.add() }
}
