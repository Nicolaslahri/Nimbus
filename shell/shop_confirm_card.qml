pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Final confirmation before Pay. Drawn from the verified cart (shop/confirm.py), never from page text:
// items, quantities, total including fees, address, payment method, merchant origin, ETA.
// model: the "confirm_card" event: { id, merchant, origin, lines[{name,qty,unit_price,line_total}], fees[{label,amount}],
//   discounts[{label,amount}], total, currency, address_display, payment_hint, slot_or_eta, cart_hash,
//   needs_extra_confirm, reasons[], findings[{kind,severity,detail}], expires_at, first_time_merchant }
// A reason may start with a code and a colon ("first_time_merchant: ...", "over_limit: ...", "address_change: ...").
// Signals: decided("pay" | "cancel" | "review"). "pay" is only emitted from a click here, after any extra confirm.
Rectangle {
    id: card
    required property var ui
    property var model: null
    property real now: Date.now() / 1000
    property int armDelayMs: 900              // a freshly shown card ignores clicks for a moment (no double-click races)
    property bool armed: false
    property bool acknowledged: false         // the extra-confirm switch
    property bool sent: false
    property bool canReview: true             // hosts that cannot open the cart page turn this off
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property var lines: model && model.lines ? model.lines : []
    readonly property var fees: model && model.fees ? model.fees : []
    readonly property var discounts: model && model.discounts ? model.discounts : []
    readonly property var findings: model && model.findings ? model.findings : []
    readonly property var reasons: model && model.reasons ? model.reasons : []
    readonly property bool blocked: findings.some(f => f.severity === "block")
    readonly property bool expired: model !== null && model.expires_at > 0 && now >= model.expires_at
    readonly property real secondsLeft: model !== null && model.expires_at > 0 ? Math.max(0, model.expires_at - now) : 0
    readonly property bool extra: model !== null && (model.needs_extra_confirm === true || model.first_time_merchant === true || reasons.length > 0)
    readonly property bool canPay: model !== null && armed && !sent && !blocked && !expired && model.total > 0 && (!extra || acknowledged)
    readonly property color tint: blocked ? ui.danger : extra ? "#ffcc91" : ui.cyan
    signal decided(string answer)

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.tint, 0.09)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(tint, 0.38)
    Accessible.role: Accessible.Dialog
    Accessible.name: "Confirm order"

    // ---- formatting (Indian digit grouping: 1,23,456.00)
    function inr(n, cur) {
        const v = Math.abs(Number(n) || 0).toFixed(2)
        let [whole, frac] = v.split(".")
        if (whole.length > 3) {
            const last3 = whole.slice(-3)
            let rest = whole.slice(0, -3)
            rest = rest.replace(/\B(?=(\d{2})+(?!\d))/g, ",")
            whole = rest + "," + last3
        }
        const sym = !cur || cur === "INR" ? "₹" : cur + " "
        return (Number(n) < 0 ? "-" : "") + sym + whole + "." + frac
    }
    function reasonKind(r) { const m = /^([a-z_]+):\s/.exec(r); return m ? m[1] : "" }
    function reasonText(r) { const m = /^([a-z_]+):\s(.*)$/.exec(r); return m ? m[2] : r }
    function reasonTitle(k) {
        return k === "first_time_merchant" ? "First order from this shop"
             : k === "over_limit" ? "Above your limit"
             : k === "address_change" ? "Different address" : "Check this"
    }
    function answer(a) {
        if (a === "pay") {
            if (!canPay) return
            sent = true
        }
        decided(a)
    }
    onModelChanged: { armed = false; acknowledged = false; sent = false; if (model !== null) { now = Date.now() / 1000; armTimer.restart() } }
    Timer { id: armTimer; interval: card.armDelayMs; onTriggered: card.armed = true }
    Timer { running: card.visible; interval: 500; repeat: true; onTriggered: card.now = Date.now() / 1000 }
    Keys.onEscapePressed: answer("cancel")

    component Fact: RowLayout {
        id: fact
        required property string title
        required property string value
        property string missing: ""             // shown (in caution amber) when the cart check found nothing for this row
        Layout.fillWidth: true; spacing: 10
        visible: value !== "" || missing !== ""
        Text {
            Layout.preferredWidth: 78; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim; text: fact.title
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 14; color: fact.value !== "" ? card.ui.ink : "#ffcc91"
            text: fact.value !== "" ? fact.value : fact.missing
        }
    }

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
                    text: card.icons ? (card.blocked ? "warning" : "shopping_bag") : "!"
                }
            }
            ColumnLayout {
                Layout.fillWidth: true; spacing: 1
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                    text: card.model ? (card.blocked ? "Nimbus stopped this order" : "Order from " + card.model.merchant + "?") : ""
                }
                Text {
                    objectName: "origin"
                    Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: card.model ? card.model.origin : ""
                }
            }
        }

        // extra-confirm reasons
        Repeater {
            model: card.reasons
            delegate: Rectangle {
                id: why
                required property string modelData
                objectName: "reason"
                Layout.fillWidth: true
                implicitHeight: whyCol.implicitHeight + 18
                radius: 12; color: Qt.alpha("#ffcc91", 0.12); border.color: Qt.alpha("#ffcc91", 0.35)
                ColumnLayout {
                    id: whyCol
                    x: 12; y: 9; width: parent.width - 24; spacing: 1
                    Text {
                        textFormat: Text.PlainText; color: "#ffcc91"
                        font.family: card.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold
                        text: card.reasonTitle(card.reasonKind(why.modelData))
                    }
                    Text {
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.ink
                        text: card.reasonText(why.modelData)
                    }
                }
            }
        }
        // blocking and warning findings from the cart check
        Repeater {
            model: card.findings
            delegate: Text {
                required property var modelData
                objectName: "finding"
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13
                color: modelData.severity === "block" ? card.ui.danger : card.ui.dim
                text: (modelData.severity === "block" ? "Blocked: " : "Note: ") + modelData.detail
            }
        }

        // items (a long cart scrolls inside the card instead of pushing Pay off the screen)
        ColumnLayout {
            Layout.fillWidth: true; spacing: 6
            Flickable {
                id: linesView
                objectName: "lines"
                Layout.fillWidth: true
                Layout.preferredHeight: Math.min(contentHeight, 210)
                contentWidth: width; contentHeight: linesCol.implicitHeight
                clip: contentHeight > 210; boundsBehavior: Flickable.StopAtBounds
                flickableDirection: Flickable.VerticalFlick
                ScrollBar.vertical: ScrollBar { policy: linesView.contentHeight > 210 ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff }
                ColumnLayout {
                    id: linesCol
                    width: linesView.width - (linesView.contentHeight > 210 ? 12 : 0); spacing: 6
                    Repeater {
                        model: card.lines
                        delegate: RowLayout {
                            id: line
                            required property var modelData
                            objectName: "line"
                            Layout.fillWidth: true; spacing: 8
                            ColumnLayout {
                                Layout.fillWidth: true; spacing: 0
                                Text {
                                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; maximumLineCount: 2; elide: Text.ElideRight
                                    font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink
                                    text: line.modelData.qty + " × " + line.modelData.name
                                }
                                Text {
                                    objectName: "unitPrice"
                                    visible: line.modelData.qty > 1 && line.modelData.unit_price !== undefined
                                    textFormat: Text.PlainText
                                    font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
                                    text: card.inr(line.modelData.unit_price, card.model.currency) + " each"
                                }
                            }
                            Text {
                                Layout.alignment: Qt.AlignTop
                                textFormat: Text.PlainText
                                font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink
                                text: card.inr(line.modelData.line_total, card.model.currency)
                            }
                        }
                    }
                }
            }
            Repeater {
                model: card.fees
                delegate: RowLayout {
                    id: fee
                    required property var modelData
                    objectName: "fee"
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: fee.modelData.label
                    }
                    Text {
                        textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: card.inr(fee.modelData.amount, card.model.currency)
                    }
                }
            }
            Repeater {
                model: card.discounts
                delegate: RowLayout {
                    id: disc
                    required property var modelData
                    objectName: "discount"
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.cyan
                        text: disc.modelData.label
                    }
                    Text {
                        textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.cyan
                        text: "-" + card.inr(Math.abs(disc.modelData.amount), card.model.currency)
                    }
                }
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.ui.hairline }
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.ui.ink
                text: "Total, including fees"
            }
            Text {
                objectName: "total"
                textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 22; font.weight: Font.DemiBold; color: card.ui.ink
                text: card.model ? card.inr(card.model.total, card.model.currency) : ""
            }
        }

        // where, how, when
        Fact { objectName: "address"; title: "Deliver to"; missing: "Not shown. Check the address on the shop's page."; value: card.model ? card.model.address_display || "" : "" }
        Fact { objectName: "payment"; title: "Pay with"; missing: "Not chosen yet. You pick it on the shop's page."; value: card.model ? card.model.payment_hint || "" : "" }
        Fact { objectName: "eta"; title: "Arrives"; value: card.model ? card.model.slot_or_eta || "" : "" }

        // extra confirmation: a deliberate switch before Pay can be pressed
        RowLayout {
            visible: card.extra && !card.blocked
            Layout.fillWidth: true; spacing: 10
            WalletToggle {
                id: ack
                ui: card.ui; accent: card.tint
                objectName: "ack"
                checked: card.acknowledged
                onToggled: card.acknowledged = checked
                Accessible.name: "I have checked the details above"
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
                text: "I have checked the details above"
                TapHandler { onTapped: card.acknowledged = !card.acknowledged }
            }
        }

        Text {
            objectName: "expiry"
            visible: card.expired
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.danger
            text: "This confirmation expired. Ask Nimbus to check the cart again."
        }
        Text {
            visible: !card.expired && card.secondsLeft > 0 && card.secondsLeft < 120 && !card.blocked
            Layout.fillWidth: true; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
            text: "Expires in " + Math.ceil(card.secondsLeft) + "s"
        }

        RowLayout {
            spacing: 10
            NimbusButton {
                objectName: "review"
                visible: card.canReview
                ui: card.ui; implicitHeight: 38
                text: "Review cart"
                onClicked: card.answer("review")
            }
            Item { Layout.fillWidth: true }
            NimbusButton {
                objectName: "cancel"
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 38
                text: "Cancel"
                onClicked: card.answer("cancel")
            }
            NimbusButton {
                objectName: "pay"
                visible: !card.blocked
                ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38
                text: card.model ? "Pay " + card.inr(card.model.total, card.model.currency) : "Pay"
                enabled: card.canPay
                opacity: enabled ? 1 : 0.45
                onClicked: card.answer("pay")
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
            text: "Card OTP and UPI approval are done by you in your bank or UPI app. Nimbus never sees them."
        }
    }
}
