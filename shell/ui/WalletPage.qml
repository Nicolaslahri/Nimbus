import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "."
import "c"
import "GeneralPage"

// Settings > Wallet. Passwords, cards, UPI ids and addresses Nimbus may use on a site, always behind your master password.
// The model never sees a value: it works with names like login:blinkit, and the browser extension fills the site itself.
//
// One column: what the wallet is, its state (create / unlock / lock), the saved items (add, delete with a confirm), the limits,
// the audit log and "Forget all". The state, unlock box, items, limits and audit are the existing wallet cards
// (shell/wallet_panel.qml, wallet_items.qml, wallet_settings.qml, wallet_audit.qml, wallet_secure_input.qml, wallet_setup.qml)
// embedded here; the add-item form and the delete confirm are native to this page.
// Data: the host's WalletHost (ui/WalletHost.qml) bound by settings_wiring2/wallet.js.
// Show (reveal) is local only: the secure field sends the master password, the daemon answers with the value as a private event.
// Out: wallet({op: "refresh"|"lock"|"settings"|"refresh_audit"|"forget_all"|"add"|"delete"|"setup_finish"|"dismiss", ...}).
Item {
    id: root

    // ---- in ----
    property var hostUi: null              // the host root: the embedded cards read its colours and fonts
    property var model: ({ state: "locked", backend: "local", unlock_mode: "password", items: [], settings: ({}), audit: [], audit_ok: true, audit_count: 0 })
    property var setup: ({ backends: [], os_unlock_available: false })
    property var sink: null                // the wallet's secret channel (WalletHost.sink)
    property string walletState: "locked"  // unknown | down | uninitialised | locked | unlocked
    property string error: ""
    property string notice: ""
    property bool busy: false
    property bool createFailed: false
    property bool loading: false
    property var revealSource: null        // the WalletHost: its revealed(handle, text, showS) signal feeds Show

    // ---- out ----
    signal wallet(var msg)

    // The settings window hands over the host after the page is built: load the embedded panels then too
    // (their Component.onCompleted ran with no host, so they stayed empty).
    onHostUiChanged: if (hostUi) {
        if (!setupLoader.item) setupLoader.setSource("../wallet_setup.qml", { ui: hostUi })
        if (!panelLoader.item) panelLoader.setSource("../wallet_panel.qml", { ui: hostUi })
    }
    // Show: the value the daemon sent back privately after the master password. The embedded list shows it for 20 s, then hides it.
    function showRevealed(handle, text) { if (panelLoader.item) panelLoader.item.showRevealed(handle, text) }
    Connections {
        target: root.revealSource
        ignoreUnknownSignals: true
        function onRevealed(handle, text, showS) { root.showRevealed(handle, text) }
    }
    readonly property bool unlocked: walletState === "unlocked"
    readonly property bool uninit: walletState === "uninitialised"
    property bool inSetup: false           // the setup card stays until its last step is done, even once the vault exists
    property bool adding: false
    property string pendingDelete: ""
    property string pendingDeleteName: ""
    implicitWidth: 640
    implicitHeight: 900
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Wallet settings")

    onUninitChanged: if (uninit) inSetup = true
    onCreateFailedChanged: if (createFailed && setupLoader.item) setupLoader.item.reset()
    onUnlockedChanged: if (!unlocked) { adding = false; clearForm() }

    Component.onCompleted: {
        if (typeof fixture !== "undefined" && fixture) {
            for (var k in fixture) if (k in root) root[k] = fixture[k]
            return
        }
        if (uninit) inSetup = true
        root.wallet({ op: "refresh" })
    }

    // ------------------------------------------------ add-item form
    readonly property var kinds: [ { id: "login", label: qsTr("Login") }, { id: "card", label: qsTr("Card") },
                                   { id: "upi", label: qsTr("UPI ID") }, { id: "addr", label: qsTr("Address") } ]
    property string kind: "login"
    property string formError: ""
    readonly property bool storeCvv: !!(model.settings && model.settings.store_cvv)

    function slug(s) {
        const t = String(s || "").toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^[^a-z0-9]+/, "").replace(/-+$/, "").slice(0, 60)
        return t
    }
    function clearForm() {
        const all = [fName, fUser, fPass, fOrigin, fNumber, fExp, fCardName, fCvv, fUpi, fLine1, fLine2, fCity, fState, fPostal, fPhone, fAddrName]
        for (const f of all) f.text = ""
        formError = ""
    }
    function saveItem() {
        const name = fName.text.trim(), s = slug(name)
        if (s === "") { formError = qsTr("Give it a short name, like Blinkit or Home."); return }
        let fields = {}, origins = []
        if (kind === "login") {
            if (fUser.text.trim() === "" || fPass.text === "") { formError = qsTr("A login needs a username and a password."); return }
            fields = { username: fUser.text.trim(), password: fPass.text }
            const o = fOrigin.text.trim().toLowerCase()
            if (o !== "") {
                const full = o.indexOf("://") < 0 ? "https://" + o : o
                if (!/^https:\/\/[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?$/.test(full)) { formError = qsTr("Use the shop address like https://www.blinkit.com"); return }
                origins = [full]
            }
        } else if (kind === "card") {
            if (fNumber.text.trim() === "") { formError = qsTr("A card needs its number."); return }
            if (fExp.text.trim() !== "" && !/^(0[1-9]|1[0-2])\/[0-9]{2}$/.test(fExp.text.trim())) { formError = qsTr("Expiry looks like 08/29."); return }
            fields = { number: fNumber.text.replace(/[ -]/g, "") }
            if (fExp.text.trim() !== "") fields.exp = fExp.text.trim()
            if (fCardName.text.trim() !== "") fields.name = fCardName.text.trim()
            if (storeCvv && fCvv.text !== "") {
                if (!/^[0-9]{3,4}$/.test(fCvv.text)) { formError = qsTr("The CVV is 3 or 4 digits."); return }
                fields.cvv = fCvv.text
            }
        } else if (kind === "upi") {
            if (!/^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9]{2,}$/.test(fUpi.text.trim())) { formError = qsTr("A UPI ID looks like name@bank."); return }
            fields = { upi_id: fUpi.text.trim() }
        } else {
            if (fLine1.text.trim() === "") { formError = qsTr("An address needs its first line."); return }
            fields = { line1: fLine1.text.trim() }
            const extra = { name: fAddrName, line2: fLine2, city: fCity, state: fState, postal: fPostal, phone: fPhone }
            for (const k in extra) if (extra[k].text.trim() !== "") fields[k] = extra[k].text.trim()
        }
        root.wallet({ op: "add", handle: kind + ":" + s, fields: fields, origins: origins, label: name })
        clearForm()            // the typed values leave this page the moment they are sent
        adding = false
    }

    // The embedded cards' own signals.
    function onPanel(name, p) {
        if (name === "lock") root.wallet({ op: "lock" })
        else if (name === "set_settings") root.wallet({ op: "settings", changes: p })
        else if (name === "refresh_audit") root.wallet({ op: "refresh_audit" })
        else if (name === "forget_all") root.wallet({ op: "forget_all" })
        else if (name === "delete_request") { pendingDelete = p.handle; pendingDeleteName = p.hint || p.handle; delDlg.open() }
        // "reveal" and "unlock_done": the secret channel and the daemon's answer handle those
    }

    Flickable {
        id: flick
        anchors.fill: parent
        contentWidth: width
        contentHeight: page.implicitHeight + Theme.sp.xxxl * 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height
        T.ScrollBar.vertical: Scroller {}

        ColumnLayout {
            id: page
            x: Theme.sp.xxxl; y: Theme.sp.xxxl
            width: Math.min(flick.width - Theme.sp.xxxl * 2, 760)
            spacing: Theme.sp.xxl
            enabled: !root.loading
            opacity: root.loading ? 0.5 : 1

            Label { Layout.fillWidth: true; text: qsTr("Wallet"); role: "title"; Accessible.role: Accessible.Heading }

            Banner {
                Layout.fillWidth: true
                severity: "info"
                title: qsTr("Your secrets stay on this computer")
                text: qsTr("Nimbus uses saved logins, cards and addresses by name only. The AI model never sees a value. Paying always needs your yes here on this computer, never from a phone or a message.")
            }

            Banner {
                objectName: "walletError"
                visible: root.error !== ""
                Layout.fillWidth: true
                severity: "danger"
                title: qsTr("Wallet problem")
                text: root.error
                dismissible: true
                onDismissed: root.wallet({ op: "dismiss" })
            }

            Banner {
                objectName: "walletDown"
                visible: root.walletState === "down"
                Layout.fillWidth: true
                severity: "warning"
                title: qsTr("The wallet is not running")
                text: qsTr("Nimbus starts it when you ask. Try again in a moment.")
                actionText: qsTr("Try again")
                onAction: root.wallet({ op: "refresh" })
            }

            Banner {
                objectName: "walletNotice"
                visible: root.notice !== "" && root.error === ""
                Layout.fillWidth: true
                severity: "success"
                title: root.notice
                dismissible: true
                onDismissed: root.wallet({ op: "dismiss" })
            }

            // ------------------------------------------------ setup (first time)
            Loader {
                id: setupLoader
                objectName: "setupLoader"
                Layout.fillWidth: true
                active: root.hostUi !== null && (root.uninit || root.inSetup)
                visible: active
                Component.onCompleted: if (root.hostUi) setSource("../wallet_setup.qml", { ui: root.hostUi })
                onLoaded: {
                    item.model = Qt.binding(() => root.setup)
                    item.sink = Qt.binding(() => root.sink)
                    item.action.connect((n, p) => {
                        if (n === "finish") { root.inSetup = false; root.wallet({ op: "setup_finish", store_cvv: p && p.store_cvv === true }) }
                        else if (n === "close") root.inSetup = false
                        else if (n === "rescan") root.wallet({ op: "refresh" })
                    })
                }
            }

            // ------------------------------------------------ state, unlock, items, limits, audit, forget all
            Loader {
                id: panelLoader
                objectName: "panelLoader"
                Layout.fillWidth: true
                active: root.hostUi !== null && !root.uninit
                visible: active
                Component.onCompleted: if (root.hostUi) setSource("../wallet_panel.qml", { ui: root.hostUi })
                onLoaded: {
                    item.model = Qt.binding(() => root.model)
                    item.sink = Qt.binding(() => root.sink)
                    item.canReveal = true       // local only: master password again, then the value shows for 20 seconds
                    item.canDelete = true
                    item.action.connect((n, p) => root.onPanel(n, p))
                }
            }

            // ------------------------------------------------ add an item
            ColumnLayout {
                visible: root.unlocked
                Layout.fillWidth: true
                spacing: Theme.sp.md
                SectionHeader {
                    Layout.fillWidth: true; Layout.bottomMargin: Theme.sp.xs
                    title: qsTr("Add to the wallet")
                    description: qsTr("Typed values go straight to your wallet and are cleared from this page.")
                    Button {
                        objectName: "addToggle"
                        text: root.adding ? qsTr("Cancel") : qsTr("Add an item")
                        iconName: root.adding ? "close" : "add"
                        onClicked: { root.adding = !root.adding; if (!root.adding) root.clearForm() }
                    }
                }

                ColumnLayout {
                    objectName: "addForm"
                    visible: root.adding
                    Layout.fillWidth: true
                    spacing: Theme.sp.md

                    ChipGroup {
                        objectName: "kindGroup"
                        Layout.fillWidth: true
                        label: qsTr("What are you adding?")
                        options: root.kinds
                        Binding on current { value: root.kind }
                        onChanged: { root.kind = current; root.formError = "" }
                    }
                    TextField { id: fName; objectName: "fName"; Layout.fillWidth: true; label: qsTr("Name"); placeholder: root.kind === "addr" ? qsTr("Home") : qsTr("Blinkit"); clearable: false }

                    // login
                    ColumnLayout {
                        visible: root.kind === "login"; Layout.fillWidth: true; spacing: Theme.sp.md
                        TextField { id: fUser; objectName: "fUser"; Layout.fillWidth: true; label: qsTr("Username or email"); clearable: false }
                        TextField { id: fPass; objectName: "fPass"; Layout.fillWidth: true; label: qsTr("Password"); secret: true; clearable: false }
                        TextField { id: fOrigin; objectName: "fOrigin"; Layout.fillWidth: true; label: qsTr("Site address (optional)"); placeholder: "https://www.blinkit.com"
                                    help: qsTr("Nimbus fills this login only on this site."); clearable: false }
                    }
                    // card
                    ColumnLayout {
                        visible: root.kind === "card"; Layout.fillWidth: true; spacing: Theme.sp.md
                        TextField { id: fNumber; objectName: "fNumber"; Layout.fillWidth: true; label: qsTr("Card number"); secret: true; clearable: false }
                        RowLayout {
                            Layout.fillWidth: true; spacing: Theme.sp.md
                            TextField { id: fExp; objectName: "fExp"; Layout.fillWidth: true; label: qsTr("Expiry"); placeholder: "08/29"; clearable: false }
                            TextField { id: fCardName; objectName: "fCardName"; Layout.fillWidth: true; label: qsTr("Name on card"); clearable: false }
                        }
                        TextField {
                            id: fCvv; objectName: "fCvv"; visible: root.storeCvv; Layout.fillWidth: true
                            label: qsTr("CVV (stored because you turned that on under Limits)"); secret: true; clearable: false
                        }
                    }
                    // UPI
                    TextField { id: fUpi; objectName: "fUpi"; visible: root.kind === "upi"; Layout.fillWidth: true; label: qsTr("UPI ID"); placeholder: "name@bank"; clearable: false }
                    // address
                    ColumnLayout {
                        visible: root.kind === "addr"; Layout.fillWidth: true; spacing: Theme.sp.md
                        TextField { id: fAddrName; objectName: "fAddrName"; Layout.fillWidth: true; label: qsTr("Full name"); clearable: false }
                        TextField { id: fLine1; objectName: "fLine1"; Layout.fillWidth: true; label: qsTr("Address line 1"); clearable: false }
                        TextField { id: fLine2; objectName: "fLine2"; Layout.fillWidth: true; label: qsTr("Address line 2"); clearable: false }
                        RowLayout {
                            Layout.fillWidth: true; spacing: Theme.sp.md
                            TextField { id: fCity; objectName: "fCity"; Layout.fillWidth: true; label: qsTr("City"); clearable: false }
                            TextField { id: fState; objectName: "fState"; Layout.fillWidth: true; label: qsTr("State"); clearable: false }
                            TextField { id: fPostal; objectName: "fPostal"; Layout.fillWidth: true; label: qsTr("PIN code"); clearable: false }
                        }
                        TextField { id: fPhone; objectName: "fPhone"; Layout.fillWidth: true; label: qsTr("Phone"); clearable: false }
                    }

                    Label { objectName: "formError"; visible: root.formError !== ""; Layout.fillWidth: true; text: root.formError; role: "body"; color: Theme.danger; wrapMode: Text.Wrap }
                    Flow {
                        Layout.fillWidth: true; spacing: Theme.sp.md
                        Button { objectName: "saveItem"; text: qsTr("Save to wallet"); iconName: "save"; variant: "primary"; enabled: !root.busy; onClicked: root.saveItem() }
                        Button { text: qsTr("Cancel"); onClicked: { root.adding = false; root.clearForm() } }
                    }
                }
            }
        }
    }

    Dialog {
        id: delDlg
        objectName: "deleteDialog"
        z: 10
        title: qsTr("Delete this item?")
        body: qsTr("%1 will be removed from the Nimbus wallet. This cannot be undone.").arg(root.pendingDeleteName)
        confirmText: qsTr("Delete")
        cancelText: qsTr("Keep it")
        destructive: true
        onAccepted: { root.wallet({ op: "delete", handle: root.pendingDelete }); root.pendingDelete = "" }
        onRejected: root.pendingDelete = ""
    }
}
