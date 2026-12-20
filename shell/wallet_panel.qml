pragma ComponentBehavior: Bound
// qmllint disable missing-property
import QtQuick
import QtQuick.Layouts

// The wallet's own page: lock state, one-tap lock (and a hotkey), saved items, limits, audit, and "forget all".
// model: { state: "unlocked"|"locked"|"uninitialised", backend, unlock_mode, locks_in_s?,
//          items[], settings{}, audit[], audit_ok, audit_count }
// Signals: action(name, payload): "lock" {}, "unlock_done" {}, "reveal" {handle, role}, "set_settings" {...},
//          "refresh_audit" {}, "forget_all" { confirm: "FORGET ALL" }, "open_setup" {}
// `sink` is the wallet secret channel (master password, re-authentication).
Rectangle {
    id: card
    required property var ui
    property var model: null
    property var sink: null
    property bool canDelete: false
    property bool canReveal: true            // passed to the items list; off while the daemon has no reveal command
    property string lockKey: "Ctrl+Alt+L"   // in-window; the daemon's hotkey layer registers the global one
    property int tab: 0                      // 0 items, 1 limits, 2 audit
    property bool forgetting: false
    readonly property string ws: model && model.state ? model.state : "locked"
    readonly property bool unlocked: ws === "unlocked"
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    signal action(string name, var payload)

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.unlocked ? card.ui.cyan : card.ui.violet, 0.07)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(unlocked ? ui.cyan : ui.violet, 0.3)
    Accessible.name: "Wallet"

    function backendName(id) {
        return id === "local" ? "Nimbus vault" : id === "bitwarden" ? "Bitwarden" : id === "keepassxc" ? "KeePassXC"
             : id === "onepassword" ? "1Password" : (id || "")
    }
    function lockNow() {
        itemsPage().hideRevealed()
        forgetting = false
        action("lock", ({}))
    }
    function showRevealed(handle, text) { if (itemsLoader.item) itemsLoader.item.showRevealed(handle, text) }
    function itemsPage() { return itemsLoader.item ? itemsLoader.item : { hideRevealed: function () {} } }
    onWsChanged: if (!unlocked) { itemsPage().hideRevealed(); forgetting = false }
    Shortcut {
        sequence: card.lockKey
        context: Qt.WindowShortcut
        enabled: card.visible && card.unlocked
        onActivated: card.lockNow()
    }

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 12

        RowLayout {
            Layout.fillWidth: true; spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.unlocked ? card.ui.cyan : card.ui.violet, 0.14)
                Text {
                    anchors.centerIn: parent; color: card.unlocked ? card.ui.cyan : card.ui.violet
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? (card.unlocked ? "lock_open" : "lock") : (card.unlocked ? "o" : "#")
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text {
                    objectName: "status"
                    Layout.fillWidth: true; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                    text: card.ws === "unlocked" ? "Wallet unlocked" : card.ws === "uninitialised" ? "Wallet not set up" : "Wallet locked"
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.model && card.model.unlock_mode === "os" && card.unlocked ? "#ffcc91" : card.ui.dim
                    text: !card.model ? "" : card.ws === "uninitialised" ? "Choose where secrets live to begin."
                          : card.backendName(card.model.backend) + (card.model.unlock_mode === "os" ? "  ·  OS unlock (weaker)" : "")
                            + (card.unlocked && card.model.locks_in_s ? "  ·  locks in " + Math.ceil(card.model.locks_in_s / 60) + " min" : "")
                }
            }
            NimbusButton {
                objectName: "lock"
                visible: card.unlocked
                ui: card.ui; primary: true; accent: card.ui.violet; implicitHeight: 38
                symbol: "lock"; fallback: ""; text: "Lock now"
                hint: "Lock wallet (" + card.lockKey + ")"
                onClicked: card.lockNow()
            }
            NimbusButton {
                objectName: "setup"
                visible: card.ws === "uninitialised"
                ui: card.ui; primary: true; implicitHeight: 38; text: "Set up"
                onClicked: card.action("open_setup", ({}))
            }
        }

        // locked: unlock here
        ColumnLayout {
            visible: card.ws === "locked"
            Layout.fillWidth: true; spacing: 8
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                text: "Type your master password to use saved logins and cards."
            }
            Loader {
                objectName: "unlockLoader"
                Layout.fillWidth: true
                active: card.ws === "locked"
                Component.onCompleted: setSource("wallet_secure_input.qml", { ui: card.ui })
                onLoaded: {
                    item.kind = "master"
                    item.task = "unlock"
                    item.sink = Qt.binding(() => card.sink)
                    item.actionText = "Unlock"
                    item.submitted.connect((kind, ok) => { if (ok) card.action("unlock_done", ({})) })
                }
            }
        }

        // unlocked: tabs
        ColumnLayout {
            visible: card.unlocked
            Layout.fillWidth: true; spacing: 10
            RowLayout {
                spacing: 6
                Repeater {
                    model: ["Items", "Limits", "Audit"]
                    delegate: NimbusButton {
                        required property string modelData
                        required property int index
                        objectName: "tab" + modelData
                        ui: card.ui; selected: card.tab === index; implicitHeight: 32; text: modelData
                        onClicked: card.tab = index
                    }
                }
            }
            Loader {
                id: itemsLoader
                Layout.fillWidth: true
                active: card.unlocked && card.tab === 0
                visible: active
                Component.onCompleted: setSource("wallet_items.qml", { ui: card.ui })
                onLoaded: {
                    item.items = Qt.binding(() => card.model && card.model.items ? card.model.items : [])
                    item.sink = Qt.binding(() => card.sink)
                    item.canReveal = Qt.binding(() => card.canReveal)
                    item.canDelete = Qt.binding(() => card.canDelete)
                    item.action.connect((n, p) => card.action(n, p))
                }
            }
            Loader {
                objectName: "settingsLoader"
                Layout.fillWidth: true
                active: card.unlocked && card.tab === 1
                visible: active
                Component.onCompleted: setSource("wallet_settings.qml", { ui: card.ui })
                onLoaded: {
                    item.settings = Qt.binding(() => card.model && card.model.settings ? card.model.settings : ({}))
                    item.action.connect((n, p) => card.action(n, p))
                }
            }
            Loader {
                objectName: "auditLoader"
                Layout.fillWidth: true
                active: card.unlocked && card.tab === 2
                visible: active
                Component.onCompleted: setSource("wallet_audit.qml", { ui: card.ui })
                onLoaded: {
                    item.entries = Qt.binding(() => card.model && card.model.audit ? card.model.audit : [])
                    item.chainOk = Qt.binding(() => card.model ? card.model.audit_ok !== false : true)
                    item.count = Qt.binding(() => card.model && card.model.audit_count ? card.model.audit_count : 0)
                    item.action.connect((n, p) => card.action(n === "refresh" ? "refresh_audit" : n, p))
                }
            }
        }

        // forget all: always reachable except when nothing was ever set up
        Rectangle { visible: card.ws !== "uninitialised"; Layout.fillWidth: true; implicitHeight: 1; color: card.ui.hairline }
        RowLayout {
            visible: card.ws !== "uninitialised" && !card.forgetting
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                text: "Forget all removes every saved login, card, UPI ID and address from Nimbus."
            }
            NimbusButton {
                objectName: "forget"
                ui: card.ui; selected: true; accent: card.ui.danger; implicitHeight: 34; text: "Forget all"
                onClicked: { card.forgetting = true; confirmField.text = ""; confirmField.forceActiveFocus() }
            }
        }
        ColumnLayout {
            objectName: "forgetBox"
            visible: card.forgetting
            Layout.fillWidth: true; spacing: 8
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.danger
                text: "This cannot be undone. Everything in the Nimbus wallet is erased. Your password manager is not touched. Type FORGET ALL to confirm."
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 40; radius: 12
                color: Qt.rgba(1, 1, 1, 0.06); border.color: confirmField.activeFocus ? card.ui.danger : card.ui.hairline
                TextInput {
                    id: confirmField
                    objectName: "confirmField"
                    anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
                    verticalAlignment: TextInput.AlignVCenter
                    font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink
                    inputMethodHints: Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase
                    Keys.onEscapePressed: { card.forgetting = false }
                    Text {
                        visible: confirmField.text === ""; anchors.fill: parent; verticalAlignment: Text.AlignVCenter
                        textFormat: Text.PlainText; font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.dim
                        text: "Type FORGET ALL"
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                Item { Layout.fillWidth: true }
                NimbusButton { objectName: "forgetCancel"; ui: card.ui; implicitHeight: 38; text: "Keep my data"; onClicked: card.forgetting = false }
                NimbusButton {
                    objectName: "forgetConfirm"
                    ui: card.ui; primary: true; accent: card.ui.danger; implicitHeight: 38
                    text: "Erase everything"
                    enabled: confirmField.text === "FORGET ALL"; opacity: enabled ? 1 : 0.45
                    onClicked: {
                        card.forgetting = false
                        card.action("forget_all", { confirm: "FORGET ALL" })
                    }
                }
            }
        }
    }
}
