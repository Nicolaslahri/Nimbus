import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// Inline detail under a list row: full text, where it came from, how far Nimbus trusts it.
// Edit swaps the text for a field; Save emits edited(text).
Item {
    id: root
    property var item: ({})
    property bool editing: false
    signal editRequested()
    signal edited(string text)
    signal cancelled()
    signal forget()
    readonly property var kindInfo: Meta.kind(item.kind)
    readonly property var statusInfo: Meta.status(item.status)
    implicitWidth: 480
    implicitHeight: box.implicitHeight
    function focusEditor() { field.inputField.forceActiveFocus() }
    onEditingChanged: if (editing) { field.text = item.text || ""; Qt.callLater(focusEditor) }
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Details for %1").arg(item.text || "")

    Rectangle {
        id: box
        anchors.left: parent.left; anchors.right: parent.right
        anchors.leftMargin: Theme.sp.md; anchors.rightMargin: Theme.sp.xs
        implicitHeight: col.implicitHeight + 2 * Theme.cardPad
        radius: Theme.r.md
        color: Theme.surface
        border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke
        ColumnLayout {
            id: col
            anchors.fill: parent; anchors.margins: Theme.cardPad
            spacing: Theme.sp.md

            Label { visible: !root.editing; Layout.fillWidth: true; text: root.item.text || ""; role: "bodyLg" }
            TextField {
                id: field
                visible: root.editing
                Layout.fillWidth: true
                label: qsTr("What Nimbus remembers")
                multiline: true; lines: 3
                inputField.Keys.onEscapePressed: root.cancelled()
            }
            Label {
                visible: !root.editing && !!root.item.source
                Layout.fillWidth: true
                text: qsTr("Source: %1").arg(root.item.source || "")
                role: "caption"; dim: true
            }
            Label { visible: !root.editing; Layout.fillWidth: true; text: root.kindInfo.hint + ". " + root.statusInfo.hint; role: "caption"; dim: true }
            Flow {
                visible: !root.editing
                Layout.fillWidth: true
                spacing: Theme.sp.xl
                Meter { label: qsTr("Trust"); percent: Meta.pct(root.item.trust); tone: Meta.pct(root.item.trust) < 40 ? "warning" : "accent" }
                Meter { label: qsTr("Confidence"); percent: Meta.pct(root.item.confidence); tone: Meta.pct(root.item.confidence) < 40 ? "warning" : "accent" }
            }
            RowLayout {
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                Button { visible: root.editing; text: qsTr("Save"); variant: "primary"; enabled: field.text.trim() !== "" && field.text.trim() !== (root.item.text || "")
                    onClicked: root.edited(field.text.trim()) }
                Button { visible: root.editing; text: qsTr("Cancel"); onClicked: root.cancelled() }
                Button { visible: !root.editing; text: qsTr("Edit"); iconName: "edit"; onClicked: root.editRequested() }
                Item { Layout.fillWidth: true }
                Button { visible: !root.editing; text: qsTr("Forget"); variant: "danger"; iconName: "delete"; onClicked: root.forget()
                    Accessible.description: qsTr("Remove this. You can undo for a few seconds.") }
            }
        }
    }
}
