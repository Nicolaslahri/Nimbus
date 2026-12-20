import QtQuick
import QtQuick.Layouts
import ".."
import "../c"
import "../IntegrationsPage"

// One account or service: status, Connect (fields, or the browser / device sign-in the daemon runs), Test, Disconnect.
// `svc` is one entry of the daemon's accounts_state.services. Secrets typed here are sent once and cleared; they are
// never kept after the request, and the daemon never sends them back (it only says "saved").
// Out: send({op:"connect"|"test"|"disconnect"|"cancel", service, fields?, account?, confirmed?}).
IntegrationCard {
    id: card

    // ---- in ----
    property var svc: ({ id: "", label: "", icon: "extension", intro: "", fields: [], accounts: [], connected: false, configured: false,
                         detail: "", pending: null, error: "" })
    property var result: null                  // the last op result when it was about this service: {ok, op, message}

    // ---- out ----
    signal send(var msg)

    property var vals: ({})                    // typed values by field id (cleared after every send)
    property bool editing: false               // fields shown although already connected (replace a token, add another account)
    property bool waiting: false               // a request is out and no new state has come back yet
    property string confirmFor: ""             // "" or "*" (the service) or an account id: the Disconnect asking for a yes
    readonly property var fields: (svc && svc.fields) || []
    readonly property var accounts: (svc && svc.accounts) || []
    readonly property bool multi: svc.id === "mail" || svc.id === "outlook"
    readonly property bool showFields: fields.length > 0 && (!svc.connected || editing || multi) && !svc.pending
    readonly property bool ready: {
        for (var i = 0; i < fields.length; ++i)
            if (!fields[i].optional && (!vals[fields[i].id] || String(vals[fields[i].id]).trim() === "")) return false
        return true
    }

    title: svc.label || ""
    subtitle: svc.detail || ""
    icon: svc.icon || "extension"
    status: svc.error ? "error" : svc.pending || waiting ? "pending" : svc.connected ? "connected" : "idle"
    statusText: svc.pending || waiting ? "" : svc.connected ? "" : svc.configured ? qsTr("Saved") : qsTr("Not connected")
    errorText: svc.error || ""
    onSvcChanged: { waiting = false; if (svc && svc.connected && !multi) editing = false }

    function _fire(msg) { waiting = true; send(Object.assign({ service: svc.id }, msg)) }
    function _connect() {
        var f = Object.assign({}, vals)
        _fire({ op: "connect", fields: f })
        vals = ({})
        for (var i = 0; i < rep.count; ++i) rep.itemAt(i).text = ""
        editing = false
    }

    Label { Layout.fillWidth: true; text: card.svc.intro || ""; role: "caption"; dim: true; visible: text !== "" }

    // sign-in running in the browser or on another device
    Banner {
        visible: !!card.svc.pending
        Layout.fillWidth: true
        severity: "info"
        title: card.svc.pending && card.svc.pending.code ? qsTr("Type this code: %1").arg(card.svc.pending.code) : qsTr("Waiting for you")
        text: card.svc.pending ? ((card.svc.pending.url ? qsTr("Open %1. ").arg(card.svc.pending.url) : "") + (card.svc.pending.message || "")) : ""
        actionText: qsTr("Cancel")
        onAction: card._fire({ op: "cancel" })
    }

    // connected accounts (mail and calendar can have several)
    ColumnLayout {
        visible: card.accounts.length > 0
        Layout.fillWidth: true
        spacing: 0
        Repeater {
            model: card.accounts
            delegate: RowLayout {
                id: arow
                required property var modelData
                Layout.fillWidth: true
                spacing: 8
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    Label { Layout.fillWidth: true; text: arow.modelData.label; role: "bodyStrong"; wrapMode: Text.NoWrap; elide: Text.ElideRight }
                    Label { Layout.fillWidth: true; text: arow.modelData.detail || ""; role: "caption"; dim: true; visible: text !== "" }
                }
                Button { text: qsTr("Test"); iconName: "network_check"; enabled: !card.waiting
                    onClicked: card._fire({ op: "test", account: arow.modelData.id }) }
                Button { text: qsTr("Disconnect"); variant: "danger"; enabled: !card.waiting
                    onClicked: card.confirmFor = arow.modelData.id }
            }
        }
    }

    // typed fields
    ColumnLayout {
        visible: card.showFields
        Layout.fillWidth: true
        spacing: 12
        Repeater {
            id: rep
            model: card.fields
            delegate: TextField {
                id: tf
                required property var modelData
                Layout.fillWidth: true
                label: modelData.label + (modelData.optional ? " " + qsTr("(optional)") : "")
                placeholder: modelData.placeholder || ""
                help: modelData.help || ""
                secret: modelData.secret === true
                objectName: "acct_" + card.svc.id + "_" + modelData.id
                onTextChanged: { var v = Object.assign({}, card.vals); v[modelData.id] = text; card.vals = v }
                onAccepted: if (card.ready && !card.waiting) card._connect()
            }
        }
    }

    Label {
        visible: card.result !== null && !!card.result.message
        Layout.fillWidth: true
        text: card.result ? card.result.message : ""
        role: "caption"
        color: card.result && card.result.ok ? Theme.success : Theme.danger
        objectName: "acct_result_" + card.svc.id
    }

    // Disconnect asks first: it forgets a saved sign-in.
    Banner {
        visible: card.confirmFor !== ""
        objectName: "acct_confirm_" + card.svc.id
        Layout.fillWidth: true
        severity: "warning"
        title: qsTr("Disconnect %1?").arg(card.svc.label || "")
        text: qsTr("Nimbus forgets the saved sign-in. You can connect again any time.")
        actionText: qsTr("Disconnect")
        dismissible: true
        onAction: { card._fire({ op: "disconnect", confirmed: true, account: card.confirmFor === "*" ? "" : card.confirmFor }); card.confirmFor = "" }
        onDismissed: card.confirmFor = ""
    }

    Flow {
        Layout.fillWidth: true
        spacing: Theme.sp.md
        Button {
            visible: card.showFields || card.svc.id === "whatsapp"
            objectName: "acct_connect_" + card.svc.id
            text: card.multi && card.accounts.length > 0 ? qsTr("Add account") : card.svc.id === "whatsapp" ? qsTr("How to connect") : qsTr("Connect")
            variant: "primary"
            iconName: "link"
            enabled: card.ready && !card.waiting
            onClicked: card._connect()
        }
        Button {
            visible: card.svc.connected && !card.multi && card.fields.length > 0 && !card.editing
            text: card.svc.id === "spotify" || card.svc.id === "obs" ? qsTr("Change settings") : qsTr("Replace token")
            iconName: "edit"
            onClicked: card.editing = true
        }
        Button {
            visible: !card.multi && (card.svc.connected || card.svc.id === "whatsapp" || (card.svc.configured && card.svc.id === "obs"))
            objectName: "acct_test_" + card.svc.id
            text: qsTr("Test")
            iconName: "network_check"
            enabled: !card.waiting
            onClicked: card._fire({ op: "test" })
        }
        Button {
            visible: (card.svc.connected || card.svc.configured) && !card.multi && card.svc.id !== "whatsapp"
            objectName: "acct_disconnect_" + card.svc.id
            text: qsTr("Disconnect")
            variant: "danger"
            enabled: !card.waiting
            onClicked: card.confirmFor = "*"
        }
    }
}
