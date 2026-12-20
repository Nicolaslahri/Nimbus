import QtQuick
import QtQuick.Layouts
import ".."
import "../c"
import "../IntegrationsPage"

// The business details invoices and payment reminders use: name, GSTIN, address, phone, UPI id, bank lines, payment days.
// Out: save({name, gstin, address, phone, upi_id, bank, due_days}) -> the daemon's business_save.
IntegrationCard {
    id: card

    // ---- in ----
    property var biz: ({ name: "", gstin: "", address: "", phone: "", upi_id: "", bank: "", due_days: 15, saved: false })
    property var result: null

    // ---- out ----
    signal save(var fields)

    property bool dirty: false
    property bool waiting: false
    title: qsTr("Invoice business details")
    subtitle: biz.saved ? biz.name + (biz.upi_id ? " · " + biz.upi_id : "") : qsTr("Used on invoices and payment reminders")
    icon: "receipt_long"
    status: waiting ? "pending" : biz.saved ? "connected" : "idle"
    statusText: waiting ? "" : biz.saved ? qsTr("Saved") : qsTr("Not set")

    function _load() {
        if (dirty) return
        fName.text = biz.name || ""; fGstin.text = biz.gstin || ""; fAddr.text = biz.address || ""
        fPhone.text = biz.phone || ""; fUpi.text = biz.upi_id || ""; fBank.text = biz.bank || ""
        fDays.text = String(biz.due_days || 15)
    }
    onBizChanged: { waiting = false; _load() }
    // A refused save (bad GSTIN, ...) keeps what the user typed; only a saved result lets the daemon's values back in.
    property var seenAt: 0
    onResultChanged: {
        if (result && result.ok && result.at !== seenAt) { seenAt = result.at; dirty = false; _load() }
    }
    Component.onCompleted: _load()
    Connections { target: fName.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fGstin.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fAddr.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fPhone.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fUpi.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fBank.inputField; function onTextEdited() { card.dirty = true } }
    Connections { target: fDays.inputField; function onTextEdited() { card.dirty = true } }

    Label { Layout.fillWidth: true; role: "caption"; dim: true
        text: qsTr("Printed on invoices, and the UPI id becomes the pay link in payment reminders. Stored only on this computer.") }
    TextField { id: fName; objectName: "biz_name"; Layout.fillWidth: true; label: qsTr("Business name"); placeholder: qsTr("Your business") }
    TextField { id: fGstin; objectName: "biz_gstin"; Layout.fillWidth: true; label: qsTr("GSTIN") + " " + qsTr("(optional)"); placeholder: "27ABCDE1234F1Z5" }
    TextField { id: fAddr; objectName: "biz_address"; Layout.fillWidth: true; label: qsTr("Address") + " " + qsTr("(optional)") }
    TextField { id: fPhone; objectName: "biz_phone"; Layout.fillWidth: true; label: qsTr("Phone") + " " + qsTr("(optional)") }
    TextField { id: fUpi; objectName: "biz_upi"; Layout.fillWidth: true; label: qsTr("UPI id") + " " + qsTr("(optional)"); placeholder: "name@bank"
        help: qsTr("Customers pay to this id from the QR code and reminders.") }
    TextField { id: fBank; objectName: "biz_bank"; Layout.fillWidth: true; label: qsTr("Bank details") + " " + qsTr("(optional)"); multiline: true; lines: 3
        help: qsTr("Up to four lines, printed under the QR code.") }
    TextField { id: fDays; objectName: "biz_days"; Layout.fillWidth: true; label: qsTr("Payment due after (days)"); placeholder: "15" }

    Label {
        visible: card.result !== null && !!card.result.message
        Layout.fillWidth: true
        text: card.result ? card.result.message : ""
        role: "caption"
        color: card.result && card.result.ok ? Theme.success : Theme.danger
        objectName: "biz_result"
    }
    Flow {
        Layout.fillWidth: true
        Button {
            objectName: "biz_save"
            text: qsTr("Save")
            variant: "primary"
            iconName: "save"
            enabled: fName.text.trim() !== "" && !card.waiting
            onClicked: {
                card.waiting = true
                card.save({ name: fName.text, gstin: fGstin.text, address: fAddr.text, phone: fPhone.text,
                            upi_id: fUpi.text, bank: fBank.text, due_days: fDays.text })
            }
        }
    }
}
