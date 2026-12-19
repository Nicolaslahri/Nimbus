import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Add a provider by URL: OpenAI-compatible, Anthropic-compatible or Gemini.
// Emits submitted({kind,name,url,key,models}); the key field is cleared as soon as it is sent.
Rectangle {
    id: root
    property bool busy: false
    property string error: ""
    signal submitted(var spec)
    signal cancelled()

    implicitHeight: col.implicitHeight + 2 * Theme.cardPad
    radius: Theme.r.md
    color: Theme.surface
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.stroke
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Add a provider")

    function focusFirst() { nameField.forceActiveFocus() }
    function reset() { nameField.text = ""; urlField.text = ""; keyField.text = ""; modelsField.text = "" }
    readonly property bool isGemini: kind.current === "gemini"
    readonly property bool valid: nameField.text.trim() !== "" && (isGemini || urlField.text.trim() !== "")
    function _submit() {
        if (!valid) {
            if (nameField.text.trim() === "") nameField.forceActiveFocus(); else urlField.forceActiveFocus()
            return
        }
        root.submitted({ kind: kind.current, name: nameField.text.trim(), url: urlField.text.trim(),
                         key: keyField.text.trim(), models: modelsField.text.trim() })
        keyField.text = ""
    }
    Keys.onEscapePressed: root.cancelled()

    ColumnLayout {
        id: col
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
        anchors.margins: Theme.cardPad
        spacing: Theme.sp.md

        SectionHeader { Layout.fillWidth: true; title: qsTr("Add a provider")
            description: qsTr("Any service with an OpenAI, Anthropic or Gemini style API, hosted or on your network.") }

        ChipGroup {
            id: kind
            Layout.fillWidth: true
            label: qsTr("API format")
            current: "openai"
            options: [ { id: "openai", label: qsTr("OpenAI-compatible") }, { id: "anthropic", label: qsTr("Anthropic-compatible") }, { id: "gemini", label: qsTr("Gemini") } ]
        }
        GridLayout {
            Layout.fillWidth: true
            columns: root.width > 640 ? 2 : 1
            columnSpacing: Theme.sp.lg; rowSpacing: Theme.sp.md
            TextField { id: nameField; Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; label: qsTr("Name"); placeholder: qsTr("My gateway"); onAccepted: urlField.forceActiveFocus() }
            TextField { id: urlField; Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; label: qsTr("Base URL"); placeholder: root.isGemini ? qsTr("Empty uses Google's address") : "https://host/v1"
                help: root.isGemini ? "" : qsTr("Include the version path, usually ending in /v1."); onAccepted: keyField.forceActiveFocus() }
            TextField { id: keyField; Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; label: qsTr("API key"); secret: true; clearable: false
                placeholder: qsTr("Leave empty for a local server"); help: qsTr("Write-only. It is hidden once saved."); onAccepted: modelsField.forceActiveFocus() }
            TextField { id: modelsField; Layout.fillWidth: true; Layout.alignment: Qt.AlignTop; label: qsTr("Model names"); placeholder: "model-a, model-b"
                help: qsTr("Only needed if the service has no model list."); onAccepted: root._submit() }
        }
        Banner { visible: root.error !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not add provider"); text: root.error }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Item { Layout.fillWidth: true }
            Button { text: qsTr("Cancel"); variant: "subtle"; onClicked: root.cancelled() }
            Button { text: qsTr("Check and add"); variant: "primary"; busy: root.busy
                enabled: root.valid; reason: qsTr("Enter a name and a base URL")
                onClicked: if (!root.busy) root._submit() }
        }
    }
}
