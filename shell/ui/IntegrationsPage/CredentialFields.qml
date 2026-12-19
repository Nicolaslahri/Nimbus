import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Credential inputs for one auth type. Secrets are write-only: when `stored` they show Saved + Replace / Remove.
GridLayout {
    id: root
    columns: 2
    columnSpacing: 12
    rowSpacing: 12
    property string authType: "none"          // none api_key bearer basic oauth_cc form
    property bool stored: false
    property string error: ""
    property string where: "header"           // api_key: header | query
    readonly property bool needsSecret: authType !== "none"
    readonly property bool complete: {
        if (!needsSecret) return true
        if (stored && !replacing) return true
        if (authType === "api_key") return fName.text.trim() !== "" && f3.text !== ""
        if (authType === "bearer") return f3.text !== ""
        if (authType === "basic" || authType === "form") return f1.text.trim() !== "" && f3.text !== ""
        if (authType === "oauth_cc") return f1.text.trim() !== "" && f2.text.trim() !== "" && f3.text !== ""
        return true
    }
    property bool replacing: false
    readonly property bool showAll: !stored || replacing
    signal removeRequested()
    function auth() {
        if (authType === "api_key") return { type: "api_key", "in": where, name: fName.text.trim() }
        if (authType === "oauth_cc") return { type: "oauth_cc", token_url: f2.text.trim() }
        if (authType === "form") return { type: "form", login_url: f2.text.trim() }
        return { type: authType }
    }
    function secret() {
        if (authType === "api_key") return { key: f3.text }
        if (authType === "bearer") return { token: f3.text }
        if (authType === "basic") return { username: f1.text, password: f3.text }
        if (authType === "form") return { username: f1.text, password: f3.text }
        if (authType === "oauth_cc") return { client_id: f1.text, client_secret: f3.text }
        return {}
    }
    function clear() { fName.text = ""; f1.text = ""; f2.text = ""; f3.text = ""; replacing = false }

    Label { visible: !root.needsSecret; Layout.fillWidth: true; Layout.columnSpan: 2; dim: true; role: "caption"
        text: qsTr("No credentials needed. Requests are sent as they are.") }

    // api_key
    RowLayout {
        visible: root.authType === "api_key" && root.showAll
        Layout.fillWidth: true; Layout.columnSpan: 2; spacing: 12
        Select { label: qsTr("Send key in"); Layout.preferredWidth: 140; model: [{ value: "header", label: qsTr("Header") }, { value: "query", label: qsTr("Query") }]
            currentIndex: root.where === "query" ? 1 : 0; onActivated: root.where = model[currentIndex].value }
        TextField { id: fName; Layout.fillWidth: true; label: root.where === "query" ? qsTr("Parameter name") : qsTr("Header name")
            placeholder: root.where === "query" ? "api_key" : "X-Api-Key" }
    }
    TextField { id: f2; visible: (root.authType === "oauth_cc" || root.authType === "form") && root.showAll
        Layout.fillWidth: true; Layout.columnSpan: 2
        label: root.authType === "form" ? qsTr("Login URL") : qsTr("Token URL")
        placeholder: root.authType === "form" ? "https://example.com/login" : "https://example.com/oauth/token" }
    TextField { id: f1; visible: (root.authType === "basic" || root.authType === "form" || root.authType === "oauth_cc") && root.showAll
        Layout.fillWidth: true
        label: root.authType === "oauth_cc" ? qsTr("Client ID") : qsTr("Username"); error: "" }
    TextField {
        id: f3
        visible: root.needsSecret
        Layout.fillWidth: true
        Layout.columnSpan: root.authType === "bearer" || root.authType === "api_key" || !root.showAll ? 2 : 1
        secret: true
        stored: root.stored
        label: root.authType === "bearer" ? qsTr("Token") : root.authType === "api_key" ? qsTr("API key")
            : root.authType === "oauth_cc" ? qsTr("Client secret") : qsTr("Password")
        help: root.stored ? "" : qsTr("Write-only. Nimbus stores it privately and never shows it again.")
        error: root.error
        onReplaceRequested: root.replacing = true
        onRemoveRequested: root.removeRequested()
    }
}
