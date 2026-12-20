pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Spending limits, auto-lock, merchant allow-list, and the two switches that weaken defaults (both off by default).
// settings: { per_order_limit, per_day_limit, autolock_s, merchant_allowlist[], store_cvv, remote_pay_yes, auto_unlock }
// Signals: action("set_settings", { ...only what changed })
ColumnLayout {
    id: view
    required property var ui
    property var settings: ({})
    property var allow: []                  // working copy of the allow-list
    property string problem: ""
    property bool dirty: false
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property color weak: "#ffcc91"
    signal action(string name, var payload)
    spacing: 10
    Layout.fillWidth: true

    function load() {
        const s = settings || {}
        perOrder.text = String(s.per_order_limit !== undefined ? s.per_order_limit : 1000)
        perDay.text = String(s.per_day_limit !== undefined ? s.per_day_limit : 3000)
        autolock.text = String(Math.round((s.autolock_s !== undefined ? s.autolock_s : 0) / 60))
        allow = (s.merchant_allowlist || []).slice()
        storeCvv.checked = s.store_cvv === true
        remotePay.checked = s.remote_pay_yes === true
        autoUnlock.checked = s.auto_unlock !== false
        problem = ""; dirty = false
    }
    onSettingsChanged: load()
    Component.onCompleted: load()

    function validOrigin(o) { return /^https:\/\/[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?$/.test(o) }
    function addOrigin() {
        let o = newOrigin.text.trim().toLowerCase()
        if (o !== "" && o.indexOf("://") < 0) o = "https://" + o
        if (!validOrigin(o)) { problem = "Use a shop address like https://www.blinkit.com"; return }
        if (o.indexOf("xn--") >= 0) { problem = "Look-alike or non-Latin addresses cannot be added here"; return }
        if (allow.indexOf(o) < 0) allow = allow.concat([o])
        newOrigin.text = ""; problem = ""; dirty = true
    }
    function removeOrigin(o) { allow = allow.filter(x => x !== o); dirty = true }
    function apply() {
        const po = Number(perOrder.text), pd = Number(perDay.text), al = Number(autolock.text)
        if (!(po >= 0) || !(pd >= 0) || perOrder.text.trim() === "" || perDay.text.trim() === "") { problem = "Limits must be numbers"; return }
        if (pd < po) { problem = "The daily limit cannot be smaller than the per-order limit"; return }
        if (!(al === 0 || (al >= 1 && al <= 1440))) { problem = "Idle lock must be 0 (never) or 1 to 1440 minutes"; return }
        const s = settings || {}
        const out = {}
        if (po !== s.per_order_limit) out.per_order_limit = po
        if (pd !== s.per_day_limit) out.per_day_limit = pd
        if (Math.round(al * 60) !== s.autolock_s) out.autolock_s = Math.round(al * 60)
        if (JSON.stringify(allow) !== JSON.stringify(s.merchant_allowlist || [])) out.merchant_allowlist = allow
        if (storeCvv.checked !== (s.store_cvv === true)) out.store_cvv = storeCvv.checked
        if (remotePay.checked !== (s.remote_pay_yes === true)) out.remote_pay_yes = remotePay.checked
        if (autoUnlock.checked !== (s.auto_unlock !== false)) out.auto_unlock = autoUnlock.checked
        problem = ""; dirty = false
        action("set_settings", out)
    }

    component Num: Rectangle {
        id: num
        property alias text: inp.text
        property string suffix: ""
        property alias field: inp
        implicitHeight: 40; implicitWidth: 120; radius: 12
        color: Qt.rgba(1, 1, 1, 0.06)
        border.color: inp.activeFocus ? view.ui.cyan : view.ui.hairline
        TextInput {
            id: inp
            objectName: num.objectName + "Input"
            anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
            verticalAlignment: TextInput.AlignVCenter
            inputMethodHints: Qt.ImhFormattedNumbersOnly
            validator: RegularExpressionValidator { regularExpression: /^[0-9]{0,9}(\.[0-9]{0,2})?$/ }
            font.family: view.ui.sans; font.pixelSize: 15; color: view.ui.ink
            onTextEdited: view.dirty = true
        }
    }
    component Row2: RowLayout {
        id: r2
        property string title: ""
        property string detail: ""
        default property alias content: slot.data
        Layout.fillWidth: true; spacing: 12
        ColumnLayout {
            Layout.fillWidth: true; spacing: 1
            Text { textFormat: Text.PlainText; font.family: view.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: view.ui.ink; text: r2.title }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; visible: text !== ""
                font.family: view.ui.sans; font.pixelSize: 12; color: view.ui.dim; text: r2.detail
            }
        }
        RowLayout { id: slot; spacing: 6 }
    }

    Row2 { title: "Limit per order (₹)"; detail: "Above this, an order needs an extra confirmation."; Num { id: perOrder; objectName: "perOrder" } }
    Row2 { title: "Limit per day (₹)"; detail: "Counts orders that were placed today."; Num { id: perDay; objectName: "perDay" } }
    Row2 { title: "Lock after idle (minutes, 0 = never)"; detail: "Off by default. With the switch below on, the wallet opens itself again from this computer's keyring after any lock except the Lock button. The wallet also locks when the screen locks or the computer sleeps."; Num { id: autolock; objectName: "autolock" } }

    Text {
        Layout.fillWidth: true; textFormat: Text.PlainText; topPadding: 6
        font.family: view.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold; color: view.ui.ink
        text: "Shops Nimbus may order from"
    }
    Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        font.family: view.ui.sans; font.pixelSize: 12; color: view.ui.dim
        text: view.allow.length === 0 ? "None yet. Nimbus asks before using a shop for the first time." : "Other shops always get an extra confirmation."
    }
    Repeater {
        model: view.allow
        delegate: RowLayout {
            id: allowRow
            required property string modelData
            objectName: "allowed"
            Layout.fillWidth: true; spacing: 8
            Text {
                Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                font.family: view.ui.sans; font.pixelSize: 14; color: view.ui.ink; text: allowRow.modelData
            }
            NimbusButton { ui: view.ui; implicitHeight: 30; text: "Remove"; onClicked: view.removeOrigin(allowRow.modelData) }
        }
    }
    RowLayout {
        Layout.fillWidth: true; spacing: 8
        Rectangle {
            Layout.fillWidth: true; implicitHeight: 40; radius: 12
            color: Qt.rgba(1, 1, 1, 0.06); border.color: newOrigin.activeFocus ? view.ui.cyan : view.ui.hairline
            TextInput {
                id: newOrigin
                objectName: "newOrigin"
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12
                verticalAlignment: TextInput.AlignVCenter
                font.family: view.ui.sans; font.pixelSize: 14; color: view.ui.ink
                inputMethodHints: Qt.ImhUrlCharactersOnly | Qt.ImhNoPredictiveText
                onAccepted: view.addOrigin()
                Text { visible: newOrigin.text === ""; textFormat: Text.PlainText; anchors.verticalCenter: parent.verticalCenter; font.family: view.ui.sans; font.pixelSize: 14; color: view.ui.dim; text: "https://www.blinkit.com" }
            }
        }
        NimbusButton { objectName: "addOrigin"; ui: view.ui; implicitHeight: 40; text: "Add"; onClicked: view.addOrigin() }
    }

    Row2 {
        title: "Unlock automatically on this computer"
        detail: "After you unlock once, Nimbus keeps the key in this computer's keyring and opens the wallet itself at start. Turning it off deletes that key. Paying always still asks you."
        WalletToggle { ui: view.ui; accent: view.ui.cyan; id: autoUnlock; objectName: "autoUnlockSwitch"; checked: true; onToggled: view.dirty = true; Accessible.name: "Unlock automatically on this computer" }
    }
    Text {
        Layout.fillWidth: true; textFormat: Text.PlainText; topPadding: 6
        font.family: view.ui.sans; font.pixelSize: 14; font.weight: Font.DemiBold; color: view.ui.ink
        text: "Weaker options (off by default)"
    }
    Row2 {
        title: "Store card CVV"
        detail: "Saves the 3 or 4 digits inside the wallet. Safer left off: Nimbus asks you each time."
        WalletToggle { ui: view.ui; accent: view.weak; id: storeCvv; objectName: "storeCvvSwitch"; onToggled: view.dirty = true; Accessible.name: "Store card CVV" }
    }
    Row2 {
        title: "Approve payments from my phone"
        detail: "Off means paying can only be approved on this computer."
        WalletToggle { ui: view.ui; accent: view.weak; id: remotePay; objectName: "remotePaySwitch"; onToggled: view.dirty = true; Accessible.name: "Approve payments from my phone" }
    }
    Text {
        objectName: "weakWarn"
        visible: remotePay.checked || storeCvv.checked
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        font.family: view.ui.sans; font.pixelSize: 12; color: view.weak
        text: (remotePay.checked ? "Anyone holding your unlocked phone could approve a payment. " : "")
              + (storeCvv.checked ? "A stolen vault file plus your master password would expose card CVVs." : "")
    }
    Text {
        objectName: "problem"
        visible: view.problem !== ""
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        font.family: view.ui.sans; font.pixelSize: 13; color: view.ui.danger; text: view.problem
    }
    RowLayout {
        Layout.fillWidth: true
        Item { Layout.fillWidth: true }
        NimbusButton { ui: view.ui; implicitHeight: 38; text: "Reset"; enabled: view.dirty; onClicked: view.load() }
        NimbusButton { objectName: "apply"; ui: view.ui; primary: true; implicitHeight: 38; text: "Save"; enabled: view.dirty; opacity: enabled ? 1 : 0.45; onClicked: view.apply() }
    }
}
