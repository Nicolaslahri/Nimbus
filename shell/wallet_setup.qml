pragma ComponentBehavior: Bound
// qmllint disable missing-property
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Wallet setup wizard: where secrets live and how the wallet unlocks. Nothing is bundled or installed here.
// model: { backends: [{ id, name, detail, cli?, found, path? }], os_unlock_available, selected?, store_cvv? }
//   ids: local | bitwarden | keepassxc | onepassword. `found` is the CLI detection result (local is always found).
// Signals: action(name, payload) with name in
//   "rescan" {}                       look for the CLIs again
//   "finish" { backend, unlock_mode, store_cvv }    unlock_mode: "password" | "os"
//   "close" {}
// The master password is typed into the native secure field and goes to `sink` (kind master_new, then master_confirm).
Rectangle {
    id: card
    required property var ui
    property var model: null
    property var sink: null
    property int step: 0                      // 0 where, 1 how it unlocks, 2 done
    property string backend: model && model.selected ? model.selected : ""
    property string unlockMode: "password"
    property bool storeCvv: false
    property bool typedFirst: false           // master password: first entry accepted, asking again
    property string note: ""
    readonly property var backends: model && model.backends ? model.backends : []
    readonly property var chosen: backends.find(b => b.id === backend) || null
    readonly property bool builtIn: backend === "local"
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property color weak: "#ffcc91"
    signal action(string name, var payload)

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.ui.cyan, 0.06)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(ui.cyan, 0.28)
    Accessible.name: "Wallet setup"

    function pick(id) {
        const b = backends.find(x => x.id === id)
        if (!b || !b.found) return
        backend = id
        unlockMode = "password"
        typedFirst = false
        note = ""
    }
    function next() {
        if (step === 0 && chosen) step = builtIn ? 1 : 2
        else if (step === 1) step = 2
    }
    function finish() {
        action("finish", { backend: backend, unlock_mode: builtIn ? unlockMode : "password", store_cvv: builtIn && storeCvv })
    }
    function reset() { step = 0; backend = ""; typedFirst = false; note = ""; unlockMode = "password"; storeCvv = false }

    component Choice: Rectangle {
        id: choice
        required property var b
        readonly property bool on: card.backend === b.id
        Layout.fillWidth: true
        implicitHeight: cc.implicitHeight + 24
        radius: 16
        opacity: b.found ? 1 : 0.55
        color: on ? Qt.alpha(card.ui.cyan, 0.12) : Qt.rgba(1, 1, 1, 0.05)
        border.color: on ? Qt.alpha(card.ui.cyan, 0.6) : "transparent"
        Accessible.role: Accessible.RadioButton
        Accessible.name: b.name
        Accessible.checked: on
        ColumnLayout {
            id: cc
            x: 16; y: 12; width: parent.width - 32; spacing: 2
            Text {
                Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.ui.ink
                text: choice.b.name
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                text: choice.b.detail
            }
            Text {
                objectName: "detect"
                Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 12
                color: choice.b.found ? card.ui.cyan : card.weak
                text: choice.b.id === "local" ? "Built in. Nothing to install."
                      : choice.b.found ? "Found " + (choice.b.cli || "") + " at " + (choice.b.path || "")
                                         + ". Nimbus remembers its fingerprint and warns if it changes."
                                       : (choice.b.cli || "The command line tool") + " not found. Install it, or use the built-in vault."
            }
        }
        TapHandler { enabled: choice.b.found; onTapped: card.pick(choice.b.id) }
    }

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 12
        Text {
            Layout.fillWidth: true; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
            text: card.step === 0 ? "Where should passwords and cards live?"
                : card.step === 1 ? "How should the wallet unlock?" : "Wallet ready"
        }

        // ---- step 0: backend
        ColumnLayout {
            visible: card.step === 0
            Layout.fillWidth: true; spacing: 8
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                text: "Use the password manager you already trust. Nimbus asks it for one item at a time and the AI model never sees the values."
            }
            Repeater { model: card.backends; delegate: Choice { required property var modelData; b: modelData } }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                NimbusButton {
                    objectName: "rescan"
                    ui: card.ui; implicitHeight: 38; text: "Look again"
                    onClicked: card.action("rescan", ({}))
                }
                Item { Layout.fillWidth: true }
                NimbusButton {
                    objectName: "next"
                    ui: card.ui; primary: true; implicitHeight: 38
                    text: "Continue"; enabled: card.chosen !== null; opacity: enabled ? 1 : 0.45
                    onClicked: card.next()
                }
            }
        }

        // ---- step 1: unlock mode (built-in vault only)
        ColumnLayout {
            visible: card.step === 1
            Layout.fillWidth: true; spacing: 10
            Rectangle {
                objectName: "modePassword"
                Layout.fillWidth: true; implicitHeight: m1.implicitHeight + 24; radius: 16
                color: card.unlockMode === "password" ? Qt.alpha(card.ui.cyan, 0.12) : Qt.rgba(1, 1, 1, 0.05)
                border.color: card.unlockMode === "password" ? Qt.alpha(card.ui.cyan, 0.6) : "transparent"
                ColumnLayout {
                    id: m1
                    x: 16; y: 12; width: parent.width - 32; spacing: 2
                    Text { textFormat: Text.PlainText; font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.ui.ink; text: "Master password" }
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: "Recommended. The vault stays locked until you type it. If you lose it, the vault cannot be opened."
                    }
                }
                TapHandler { onTapped: card.unlockMode = "password" }
            }
            Rectangle {
                objectName: "modeOs"
                visible: card.model !== null && card.model.os_unlock_available === true
                Layout.fillWidth: true; implicitHeight: m2.implicitHeight + 24; radius: 16
                color: card.unlockMode === "os" ? Qt.alpha(card.weak, 0.12) : Qt.rgba(1, 1, 1, 0.05)
                border.color: card.unlockMode === "os" ? Qt.alpha(card.weak, 0.6) : "transparent"
                ColumnLayout {
                    id: m2
                    x: 16; y: 12; width: parent.width - 32; spacing: 2
                    Text { textFormat: Text.PlainText; font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.ui.ink; text: "Unlock with this computer's login" }
                    Text {
                        objectName: "osWeaker"
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.weak
                        text: "Weaker protection. Any program running as you can unlock the wallet without a password. Not recommended for cards."
                    }
                }
                TapHandler { onTapped: card.unlockMode = "os" }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: m3.implicitHeight + 24; radius: 16; color: Qt.rgba(1, 1, 1, 0.05)
                RowLayout {
                    id: m3
                    x: 16; y: 12; width: parent.width - 32; spacing: 10
                    WalletToggle { ui: card.ui; accent: card.weak; objectName: "storeCvv"; checked: card.storeCvv; onToggled: card.storeCvv = checked; Accessible.name: "Store card CVV" }
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: "Also store card CVV (off is safer). When off, Nimbus asks you each time and you type it in a private field."
                    }
                }
            }
            // master password entry, twice, never compared here
            Text {
                visible: card.unlockMode === "password"
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.note !== "" ? card.ui.danger : card.ui.dim
                text: card.note !== "" ? card.note : (card.typedFirst ? "Type it once more to confirm." : "Choose a master password, at least 12 characters.")
            }
            Loader {
                id: pw
                objectName: "pwLoader"
                Layout.fillWidth: true
                active: card.step === 1 && card.unlockMode === "password"
                Component.onCompleted: setSource("wallet_secure_input.qml", { ui: card.ui })
                onLoaded: {
                    item.sink = Qt.binding(() => card.sink)
                    item.task = "setup"
                    item.kind = Qt.binding(() => card.typedFirst ? "master_confirm" : "master_new")
                    item.minLength = Qt.binding(() => card.typedFirst ? 1 : 12)
                    item.actionText = Qt.binding(() => card.typedFirst ? "Confirm" : "Next")
                    item.label = Qt.binding(() => card.typedFirst ? "Type it again" : "Master password")
                    item.submitted.connect((kind, ok) => {
                        if (kind === "master_new") { card.typedFirst = ok; card.note = ok ? "" : "That password was not accepted. Use 12 or more characters." }
                        else if (kind === "master_confirm") {
                            if (ok) { card.typedFirst = false; card.note = ""; card.step = 2 }
                            else { card.typedFirst = false; card.note = "They did not match. Start again." }
                        }
                    })
                    item.focusField()
                }
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                NimbusButton { ui: card.ui; implicitHeight: 38; text: "Back"; onClicked: { card.step = 0; card.typedFirst = false } }
                Item { Layout.fillWidth: true }
                NimbusButton {
                    objectName: "useOs"
                    visible: card.unlockMode === "os"
                    ui: card.ui; primary: true; accent: card.weak; implicitHeight: 38
                    text: "Use weaker unlock"
                    onClicked: card.step = 2
                }
            }
        }

        // ---- step 2: summary
        ColumnLayout {
            visible: card.step === 2
            Layout.fillWidth: true; spacing: 10
            Text {
                objectName: "summary"
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink; lineHeight: 1.2
                text: card.chosen ? (card.builtIn
                        ? "Secrets are kept in Nimbus's own encrypted vault. Unlock: "
                          + (card.unlockMode === "os" ? "this computer's login (weaker)." : "master password.")
                          + " Card CVV is " + (card.storeCvv ? "stored." : "not stored.")
                        : "Secrets stay in " + card.chosen.name + ". Nimbus asks it for one item at a time.") : ""
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                text: "The wallet locks itself after a few minutes idle, when the screen locks, and when the computer sleeps."
            }
            RowLayout {
                Layout.fillWidth: true; spacing: 10
                NimbusButton { ui: card.ui; implicitHeight: 38; text: "Back"; onClicked: card.step = card.builtIn ? 1 : 0 }
                Item { Layout.fillWidth: true }
                NimbusButton {
                    objectName: "finish"
                    ui: card.ui; primary: true; implicitHeight: 38; text: "Finish"
                    onClicked: card.finish()
                }
            }
        }
    }
}
