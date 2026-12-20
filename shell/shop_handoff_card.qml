pragma ComponentBehavior: Bound
// qmllint disable missing-property
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// "Your turn": the user finishes an OTP, UPI approval, bank check or CVV, then Nimbus reads the order result.
// model: shop/handoff.py Handoff.view() plus, when finished, { order_id, eta, total }:
//   { task, merchant, state, message, cancellable, upi_view, purpose, waited_s, secure_input, order_id?, eta?, total? }
// Nothing here times out into a payment: the only exits are the user's Cancel, the user finishing, or a result.
// Signals: action("cancel" | "show_browser" | "dismiss" | "cvv_done")
// `sink` is the wallet secret channel for the CVV field (see wallet_secure_input.qml).
Rectangle {
    id: card
    required property var ui
    property var model: null
    property var sink: null
    property bool canContinue: false        // the daemon waits for "I have finished" (shop.confirm action=continue): the host turns this on
    property bool canShowBrowser: true      // hosts without a way to raise the browser window turn this off
    readonly property string st: model && model.state ? model.state : "idle"
    readonly property bool waiting: st.indexOf("waiting_user_") === 0
    // The native CVV field exists only when the backend says it can take one (secure_input). The daemon does not: the
    // CVV is typed into the shop's own page, so then this card just waits for Continue.
    readonly property bool cvvField: st === "waiting_user_cvv" && model !== null && model.secure_input === true
    readonly property bool finished: st === "done" || st === "cancelled" || st === "unconfirmed"
    readonly property bool withId: st === "done" && model !== null && !!model.order_id
    // The handoff event may carry no order_id; the backend's fixed "Order placed." wording (sent only after it read the
    // order page) still counts. Any other text on a finished card is a failure or an unknown, never a success.
    readonly property bool placed: withId || (st === "done" && model !== null && !model.order_id
                                              && String(model.message || "").replace(/[.\s]+$/, "").toLowerCase() === "order placed")
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property color tint: finished ? (placed ? ui.cyan : "#ffcc91") : ui.violet
    signal action(string name)

    function title() {
        switch (st) {
        case "waiting_user_otp": return model && model.purpose === "login" ? "Enter the code" : "Enter your bank's code"
        case "waiting_user_upi": return model && model.upi_view === "qr" ? "Scan with your UPI app" : "Approve in your UPI app"
        case "waiting_user_3ds": return "Finish the bank check"
        case "waiting_user_cvv": return "Type your CVV"
        case "confirming_result": return "Checking your order"
        case "done": return placed ? "Order placed" : (model && model.title ? String(model.title) : (model && model.message ? "Payment did not complete" : "Finished"))
        case "unconfirmed": return "Not sure it went through"
        case "cancelled": return "Stopped"
        }
        return ""
    }
    function symbol() {
        switch (st) {
        case "waiting_user_otp": return "sms"
        case "waiting_user_upi": return "qr_code_2"
        case "waiting_user_3ds": return "account_balance"
        case "waiting_user_cvv": return "password"
        case "confirming_result": return "hourglass_top"
        case "done": return placed ? "check_circle" : "error"
        }
        return "pause_circle"
    }
    // What to do now, in case the host sends no message (the backend normally does; this is the same plain wording).
    function instruction() {
        switch (st) {
        case "waiting_user_otp": return model && model.purpose === "login"
            ? "Type the code you received in the browser. Nimbus cannot see it."
            : "Enter the one-time code from your bank in the browser. Nimbus cannot see it."
        case "waiting_user_upi": return model && model.upi_view === "qr"
            ? "Scan the QR code in the browser with your UPI app and approve the payment."
            : "Check your UPI app and approve the payment request."
        case "waiting_user_3ds": return "Finish the bank check in the browser window (card OTP or app approval)."
        case "waiting_user_cvv": return "Type your card CVV below. It goes straight to the page and is not saved."
        case "confirming_result": return "Checking the order result."
        case "cancelled": return "Stopped. Nimbus did not press anything."
        }
        return ""
    }
    readonly property string said: {
        const m = model && model.message ? String(model.message) : ""
        if (placed && m.replace(/[.\s]+$/, "").toLowerCase() === "order placed") return ""   // the title already says it
        return m !== "" ? m : (placed ? "" : (st === "done" ? "Nimbus could not read an order result. Check your orders in the shop before trying again." : instruction()))
    }
    function clock(s) {
        const m = Math.floor(s / 60), r = s % 60
        return m + ":" + (r < 10 ? "0" : "") + r
    }
    function inr(n) { return "₹" + Number(n).toFixed(2) }

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null && st !== "idle"
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.tint, 0.09)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(tint, 0.38)
    Accessible.role: Accessible.Dialog
    Accessible.name: title()
    Keys.onEscapePressed: if (model !== null && model.cancellable) action("cancel")

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 12
        RowLayout {
            spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.tint, 0.14)
                Text {
                    anchors.centerIn: parent; color: card.tint
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? card.symbol() : (card.placed ? "✓" : "•")
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text {
                    objectName: "title"
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                    text: card.title()
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: card.model ? card.model.merchant : ""
                }
            }
            BusyIndicator {
                visible: card.waiting || card.st === "confirming_result"
                running: visible; implicitWidth: 28; implicitHeight: 28
                palette.dark: card.tint
            }
        }
        Text {
            objectName: "message"
            visible: text !== ""
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink; lineHeight: 1.2
            text: card.said
        }

        // the result
        Rectangle {
            visible: card.withId
            Layout.fillWidth: true; implicitHeight: res.implicitHeight + 20
            radius: 14; color: Qt.rgba(1, 1, 1, 0.05)
            ColumnLayout {
                id: res
                x: 14; y: 10; width: parent.width - 28; spacing: 3
                Text {
                    objectName: "orderId"
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.Medium; color: card.ui.ink
                    text: card.model && card.model.order_id ? "Order  " + card.model.order_id : ""
                }
                Text {
                    objectName: "etaText"
                    visible: !!(card.model && card.model.eta)
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
                    text: card.model && card.model.eta ? "Arrives  " + card.model.eta : ""
                }
                Text {
                    objectName: "totalText"
                    visible: card.model !== null && card.model.total !== undefined && card.model.total !== null
                    Layout.fillWidth: true; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.dim
                    text: card.model && card.model.total !== undefined ? "Paid  " + card.inr(card.model.total) : ""
                }
            }
        }

        // CVV: native field, straight to the secret channel
        Loader {
            id: cvv
            objectName: "cvvLoader"
            Layout.fillWidth: true
            active: card.cvvField
            Component.onCompleted: setSource("wallet_secure_input.qml", { ui: card.ui })
            onLoaded: {
                item.kind = "cvv"
                item.task = Qt.binding(() => card.model ? card.model.task : "")
                item.sink = Qt.binding(() => card.sink)
                item.actionText = "Send to page"
                item.submitted.connect((kind, ok) => { if (ok) card.action("cvv_done") })
                item.cancelled.connect(() => card.action("cancel"))
                item.focusField()
            }
        }

        RowLayout {
            visible: card.waiting || card.st === "confirming_result"
            spacing: 8
            Text {
                Layout.fillWidth: true; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                text: (card.st === "confirming_result" ? "Checking  ·  " : "Waiting for you  ·  ") + card.clock(card.model ? card.model.waited_s : 0)
                      + "  ·  Screenshots paused"
            }
        }
        RowLayout {
            spacing: 10
            Item { Layout.fillWidth: true }
            NimbusButton {
                objectName: "showBrowser"
                visible: card.canShowBrowser && card.waiting && !card.cvvField
                ui: card.ui; implicitHeight: 38
                text: card.st === "waiting_user_upi" && card.model && card.model.upi_view === "qr" ? "Show the QR" : "Show browser"
                onClicked: card.action("show_browser")
            }
            NimbusButton {
                objectName: "continue"
                visible: card.canContinue && ((card.waiting && !card.cvvField) || card.st === "confirming_result")
                ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38
                text: "I have finished"
                onClicked: card.action("continue")
            }
            NimbusButton {
                objectName: "cancel"
                visible: card.model !== null && card.model.cancellable === true
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 38
                text: "Cancel"
                onClicked: card.action("cancel")
            }
            NimbusButton {
                objectName: "dismiss"
                visible: card.finished
                ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38
                text: "Done"
                onClicked: card.action("dismiss")
            }
        }
    }
}
