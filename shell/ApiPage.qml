import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Settings > APIs: connect any REST API (paste an OpenAPI/Swagger address, a spec file path or a curl command), keep its
// credentials, test it, remove it. The credentials go to the daemon once and are never shown again; the list only says
// whether one is saved. Shared by the Linux and Windows bars (loaded from AssistantPanel).
ColumnLayout {
    id: page
    required property var ui
    spacing: 10

    property string chosen: ""        // an API picked from the list; empty = adding a new one
    property string authKind: "auto"  // auto | api_key | bearer | basic | oauth_cc | none
    readonly property var current: ui.apis.find(a => a.name === chosen) || null
    readonly property bool adding: current === null

    component Cap: Text { font.family: page.ui.sans; font.pixelSize: 14; color: page.ui.ink }
    component Field: TextField {
        id: f
        Layout.fillWidth: true; implicitHeight: 36; leftPadding: 12
        font.family: page.ui.sans; font.pixelSize: 13
        placeholderTextColor: page.ui.dim; color: page.ui.ink
        background: Rectangle { radius: 11; color: "#101220"; border.color: f.activeFocus ? page.ui.cyan : page.ui.hairline }
    }
    component Btn: NimbusButton { ui: page.ui }

    function clearForm() { source.clear(); nameField.clear(); secretA.clear(); secretB.clear(); tokenUrl.clear(); keyName.clear() }
    function secretFor() {
        const k = authKind
        if (k === "api_key") return { key: secretA.text.trim() }
        if (k === "bearer") return { token: secretA.text.trim() }
        if (k === "basic") return { username: secretA.text.trim(), password: secretB.text }
        if (k === "oauth_cc") return { client_id: secretA.text.trim(), client_secret: secretB.text }
        return {}
    }
    function authObject() {
        const k = authKind
        if (k === "auto") return null
        const a = { type: k }
        if (k === "api_key") { a["in"] = keyIn.inQuery ? "query" : "header"; a.name = keyName.text.trim() || (keyIn.inQuery ? "api_key" : "X-API-Key") }
        if (k === "oauth_cc") a.token_url = tokenUrl.text.trim()
        return a
    }
    function submit() {
        if (adding) {
            if (!source.text.trim()) { source.forceActiveFocus(); return }
            ui.apiMsg = "Reading the spec…"
            ui.toClient({ cmd: "api_add", source: source.text.trim(), name: nameField.text.trim(), auth: authObject(), secret: secretFor() })
        } else {
            ui.apiMsg = "Saving…"
            ui.toClient({ cmd: "api_secret", name: chosen, auth: authObject(), secret: secretFor() })
        }
        clearForm()
    }

    Cap { text: "Connect an API"; font.weight: Font.Medium }
    Cap {
        Layout.fillWidth: true; wrapMode: Text.Wrap; font.pixelSize: 12; color: page.ui.dim
        text: "Then ask Nimbus to use it. Anything that changes data asks you first."
    }
    Flow {
        Layout.fillWidth: true; spacing: 6
        visible: page.ui.apis.length > 0
        Repeater {
            model: page.ui.apis
            delegate: Rectangle {
                id: chip
                required property var modelData
                readonly property bool picked: page.chosen === modelData.name
                implicitWidth: chipText.implicitWidth + 22; implicitHeight: 28; radius: 14
                color: picked ? Qt.alpha(page.ui.cyan, 0.22) : Qt.rgba(1, 1, 1, 0.06)
                border.color: picked ? page.ui.cyan : "transparent"
                Text {
                    id: chipText; anchors.centerIn: parent
                    text: (modelData.has_secret || modelData.auth === "none" ? "✓ " : "") + modelData.name
                    font.family: page.ui.sans; font.pixelSize: 12; color: page.ui.ink
                }
                MouseArea {
                    anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                    onClicked: { page.chosen = chip.picked ? "" : modelData.name; page.ui.apiMsg = ""; page.authKind = "auto" }
                }
            }
        }
    }
    // The picked API: what it is, and Test / Remove.
    RowLayout {
        visible: !page.adding
        Layout.fillWidth: true; spacing: 8
        Cap {
            Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 12; color: page.ui.dim
            text: page.current ? page.current.base_url + "  ·  " + page.current.ops + " operations  ·  "
                                 + page.current.writes + " ask first  ·  " + page.current.auth : ""
        }
        Btn { text: "Test"; implicitWidth: 64; implicitHeight: 32; onClicked: { page.ui.apiMsg = "Testing…"; page.ui.toClient({ cmd: "api_test", name: page.chosen }) } }
        Btn { text: "Remove"; implicitWidth: 80; implicitHeight: 32; onClicked: { page.ui.apiMsg = "Removing…"; page.ui.toClient({ cmd: "api_remove", name: page.chosen }); page.chosen = "" } }
    }
    TextArea {
        id: source
        visible: page.adding
        Layout.fillWidth: true; implicitHeight: 62; leftPadding: 12; topPadding: 9
        wrapMode: TextArea.Wrap
        font.family: page.ui.sans; font.pixelSize: 13
        placeholderText: "OpenAPI / Swagger address or file, or paste a curl command"
        placeholderTextColor: page.ui.dim; color: page.ui.ink
        background: Rectangle { radius: 11; color: "#101220"; border.color: source.activeFocus ? page.ui.cyan : page.ui.hairline }
    }
    Field { id: nameField; visible: page.adding; placeholderText: "Name (optional, e.g. github)" }
    Flow {
        Layout.fillWidth: true; spacing: 6
        Repeater {
            model: [["auto", "Auto"], ["api_key", "API key"], ["bearer", "Bearer token"], ["basic", "Login"], ["oauth_cc", "OAuth"], ["none", "No auth"]]
            Btn {
                required property var modelData
                text: modelData[1]; selected: page.authKind === modelData[0]; accent: page.ui.violet
                implicitHeight: 28
                visible: modelData[0] !== "auto" || page.adding
                onClicked: page.authKind = modelData[0]
            }
        }
    }
    RowLayout {
        visible: page.authKind === "api_key"
        Layout.fillWidth: true; spacing: 8
        Field { id: keyName; placeholderText: "Header name (X-API-Key)" }
        Btn { id: keyIn; property bool inQuery: false; text: inQuery ? "In the URL" : "In a header"; implicitHeight: 32; onClicked: inQuery = !inQuery }
    }
    Field { id: tokenUrl; visible: page.authKind === "oauth_cc"; placeholderText: "Token address (https://…/oauth/token)" }
    Field {
        id: secretA
        visible: ["api_key", "bearer", "basic", "oauth_cc"].includes(page.authKind)
        echoMode: ["api_key", "bearer"].includes(page.authKind) ? TextInput.Password : TextInput.Normal
        placeholderText: page.authKind === "api_key" ? "API key" : page.authKind === "bearer" ? "Token"
                         : page.authKind === "basic" ? "Username" : "Client id"
        onAccepted: page.submit()
    }
    Field {
        id: secretB
        visible: page.authKind === "basic" || page.authKind === "oauth_cc"
        echoMode: TextInput.Password
        placeholderText: page.authKind === "basic" ? "Password" : "Client secret"
        onAccepted: page.submit()
    }
    RowLayout {
        Layout.fillWidth: true
        Cap {
            Layout.fillWidth: true; wrapMode: Text.Wrap; maximumLineCount: 3; elide: Text.ElideRight
            font.pixelSize: 12; color: page.ui.dim
            text: page.ui.apiMsg !== "" ? page.ui.apiMsg
                  : (page.authKind !== "auto" && page.authKind !== "none" ? "Saved on this PC, readable only by you." : "")
        }
        Btn {
            primary: true; implicitWidth: 100; implicitHeight: 36
            text: page.adding ? "Add API" : "Save"
            visible: page.adding || page.authKind !== "auto"
            onClicked: page.submit()
        }
    }
}
