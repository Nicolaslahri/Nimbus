pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import ".." as Shell   // shell/NimbusButton.qml, the button the wallet cards use
import "../bloom/screen_beats.js" as SB   // isUpiWait: the orb's pill says the UPI wait

// The cards that ask the user for a local yes while Nimbus orders something or uses a saved login or card. One mount point
// for both hosts: it shows whichever of these the daemon is waiting on, drawn by the existing card files
// (shell/wallet_approval_card.qml, shop_confirm_card.qml, shop_handoff_card.qml), and sends the answer back through the
// WalletHost. Nothing here answers for the user: a yes exists only as a click on a card button.
//
//   confirm_card  pay       -> shop_confirm_card.qml      "Pay" needs the cart hash and the "I have checked" box when asked
//   confirm_card  approval  -> wallet_approval_card.qml   "Let Nimbus use this?" (a saved item on a site)
//   confirm_card  ask       -> the small question card below ("Is this the right product?", "First order from this shop")
//   handoff                 -> shop_handoff_card.qml      OTP / UPI / 3-DS / CVV steps and the finished order
Item {
    id: root
    required property var ui
    required property var host
    // The bloom pill draws the pay confirmation and the bank / UPI / CVV steps (bloom/design0_beats.js); the other cards stay here.
    property bool bloom: false
    readonly property var bloomHandoff: ["waiting_user_otp", "waiting_user_3ds", "waiting_user_upi", "waiting_user_cvv", "confirming_result"]
    readonly property bool payHere: host.confirm !== null && !(bloom && host.confirm.kind === "pay")
    readonly property bool handoffHere: host.handoff !== null && !(bloom && bloomHandoff.indexOf(String(host.handoff.state)) >= 0)
    readonly property bool shown: payHere || handoffHere

    Layout.fillWidth: true
    implicitHeight: shown ? col.implicitHeight : 0
    visible: shown

    ColumnLayout {
        id: col
        width: parent.width
        spacing: 10

        Loader {
            id: approval
            objectName: "approvalLoader"
            Layout.fillWidth: true
            active: root.host.confirm !== null && root.host.confirm.kind === "approval"
            visible: active
            Component.onCompleted: setSource("../wallet_approval_card.qml", { ui: root.ui })
            onLoaded: {
                item.model = Qt.binding(() => {
                    const c = root.host.confirm
                    if (!c || c.kind !== "approval") return null
                    return { task: c.task, title: "", expires_in_s: Math.max(1, Math.round(c.exp / 1000 - root.host.nowS)),
                             items: [{ handle: c.payment_hint, hint: root.host.hintFor(c.payment_hint),
                                       origin: c.merchant || c.origin, uses: "fill" }] }
                })
                item.decided.connect(a => root.host.answerApproval(a))
            }
        }

        Loader {
            id: pay
            objectName: "payLoader"
            Layout.fillWidth: true
            active: root.payHere && root.host.confirm.kind === "pay"
            visible: active
            Component.onCompleted: setSource("../shop_confirm_card.qml", { ui: root.ui })
            onLoaded: {
                item.canReview = false
                item.model = Qt.binding(() => root.host.confirm && root.host.confirm.kind === "pay" ? root.host.confirm : null)
                item.decided.connect(a => root.host.answerPay(a, item.acknowledged))
            }
        }

        Rectangle {
            id: ask
            objectName: "askCard"
            readonly property var c: root.host.confirm
            readonly property bool on: c !== null && c.kind === "ask"
            property bool armed: false
            Layout.fillWidth: true
            visible: on
            implicitHeight: askBody.implicitHeight + 40
            radius: 24
            color: "#171928"
            border.color: Qt.alpha(root.ui.cyan, 0.3)
            Accessible.role: Accessible.Dialog
            Accessible.name: qsTr("Nimbus has a question")
            onOnChanged: { armed = false; if (on) askArm.restart() }
            Timer { id: askArm; interval: 700; onTriggered: ask.armed = true }
            Keys.onEscapePressed: root.host.answerAsk(false)

            ColumnLayout {
                id: askBody
                x: 20; y: 20; width: parent.width - 40; spacing: 10
                Text {
                    objectName: "askMerchant"
                    visible: text !== ""
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    font.family: root.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: root.ui.ink
                    text: ask.c && ask.c.merchant ? ask.c.merchant : qsTr("Nimbus has a question")
                }
                Repeater {
                    model: ask.c && ask.c.reasons ? ask.c.reasons : []
                    delegate: Text {
                        required property string modelData
                        objectName: "askReason"
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: root.ui.sans; font.pixelSize: 14; color: root.ui.dim
                        text: modelData
                    }
                }
                Repeater {
                    model: ask.c && ask.c.lines ? ask.c.lines : []
                    delegate: Text {
                        required property var modelData
                        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                        font.family: root.ui.sans; font.pixelSize: 14; color: root.ui.ink
                        text: modelData.name
                    }
                }
                RowLayout {
                    spacing: 10
                    Item { Layout.fillWidth: true }
                    Shell.NimbusButton {
                        objectName: "askNo"
                        ui: root.ui; selected: true; accent: root.ui.ink; implicitHeight: 38
                        text: qsTr("No"); onClicked: root.host.answerAsk(false)
                    }
                    Shell.NimbusButton {
                        objectName: "askYes"
                        ui: root.ui; primary: true; implicitHeight: 38
                        text: qsTr("Yes"); enabled: ask.armed; opacity: enabled ? 1 : 0.5
                        onClicked: root.host.answerAsk(true)
                    }
                }
            }
        }

        Loader {
            id: handoff
            objectName: "handoffLoader"
            Layout.fillWidth: true
            active: root.handoffHere && !SB.isUpiWait(root.host.handoff)
            visible: active
            Component.onCompleted: setSource("../shop_handoff_card.qml", { ui: root.ui })
            onLoaded: {
                item.canContinue = true
                item.canShowBrowser = false
                item.model = Qt.binding(() => {
                    const h = root.host.handoff
                    if (!h) return null
                    return Object.assign({}, h, { waited_s: Math.max(0, Math.round(root.host.nowS - (h.at || root.host.nowS))),
                                                  secure_input: h.secure_input === true, upi_view: "", purpose: "payment" })
                })
                item.sink = Qt.binding(() => root.host.sink)
                item.action.connect(a => root.host.answerHandoff(a))
            }
        }
    }
}
