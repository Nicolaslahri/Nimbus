import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Add a REST connector from an OpenAPI address or pasted spec. Emits submit(payload) -> api_add.
ColumnLayout {
    id: root
    property var existingNames: []
    property string error: ""
    property bool busy: false
    property string authType: "none"
    signal submit(var payload)
    signal cancel()
    spacing: 16

    readonly property string nameTrim: name.text.trim().toLowerCase()
    readonly property string nameError: nameTrim !== "" && existingNames.indexOf(nameTrim) >= 0 ? qsTr("A connector with this name already exists.") : ""
    readonly property bool valid: source.text.trim() !== "" && nameError === "" && creds.complete
    function payload() {
        return { source: source.text.trim(), name: nameTrim, base_url: base.text.trim(), auth: creds.auth(), secret: creds.secret() }
    }
    function focusFirst() { source.forceActiveFocus() }
    function send() { if (valid && !busy) submit(payload()) }

    Banner { visible: root.error !== ""; Layout.fillWidth: true; severity: "danger"; title: qsTr("Could not add this connector"); text: root.error }

    TextField { id: source; Layout.fillWidth: true; multiline: true; lines: 3; label: qsTr("OpenAPI address or spec")
        placeholder: "https://api.example.com/openapi.json"
        help: qsTr("Paste a link to the spec, the spec itself (JSON or YAML), or a curl command. Nimbus reads the operations from it.") }
    GridLayout {
        Layout.fillWidth: true; columns: 2; columnSpacing: 16; rowSpacing: 16
        TextField { id: name; Layout.fillWidth: true; Layout.preferredWidth: 1; label: qsTr("Name (optional)"); placeholder: "shop"
            help: qsTr("Taken from the spec when empty."); error: root.nameError }
        TextField { id: base; Layout.fillWidth: true; Layout.preferredWidth: 1; label: qsTr("Base address (optional)"); placeholder: "https://api.example.com"
            help: qsTr("Only if the spec does not say.") }
    }

    ColumnLayout {
        Layout.fillWidth: true; spacing: 12
        Label { text: qsTr("Sign-in"); role: "bodyStrong" }
        Select {
            id: authSel
            label: qsTr("Sign-in method"); Layout.preferredWidth: 280
            model: [{ value: "none", label: qsTr("None") }, { value: "api_key", label: qsTr("API key") }, { value: "bearer", label: qsTr("Bearer token") },
                    { value: "basic", label: qsTr("Username and password") }, { value: "oauth_cc", label: qsTr("OAuth client credentials") },
                    { value: "form", label: qsTr("Login form") }]
            onActivated: { root.authType = model[currentIndex].value; creds.clear() }
        }
        CredentialFields { id: creds; Layout.fillWidth: true; authType: root.authType }
    }

    RowLayout {
        Layout.fillWidth: true; spacing: 8
        Item { Layout.fillWidth: true }
        Button { text: qsTr("Cancel"); onClicked: root.cancel() }
        Button { text: qsTr("Add connector"); variant: "primary"; busy: root.busy; enabled: root.valid && !root.busy
            reason: qsTr("Add the spec and finish the sign-in details first"); onClicked: root.send() }
    }
}
