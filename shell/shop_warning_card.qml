pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// Stop cards. They carry no Pay button and nothing here can lead to one.
//   kind "cart_changed": the cart no longer matches what the user asked for (shop/cart.py findings).
//   kind "wrong_site":   the browser is somewhere other than the shop (look-alike domain, redirect, popup).
// model: { kind, merchant, origin, expected_origin?, findings[{kind,severity,detail}], message? }
// Signals: decided("review" | "stop" | "back")
Rectangle {
    id: card
    required property var ui
    property var model: null
    readonly property string kind: model && model.kind ? model.kind : "cart_changed"
    readonly property bool wrongSite: kind === "wrong_site"
    readonly property var findings: model && model.findings ? model.findings : []
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    signal decided(string answer)

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.ui.danger, 0.12)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(ui.danger, 0.5)
    Accessible.role: Accessible.AlertMessage
    Accessible.name: wrongSite ? "Wrong site" : "Cart changed"
    Keys.onEscapePressed: decided("stop")
    onVisibleChanged: if (visible) Qt.callLater(() => { if (card.visible) card.forceActiveFocus() })

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 12
        RowLayout {
            spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.ui.danger, 0.16)
                Text {
                    anchors.centerIn: parent; color: card.ui.danger
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? (card.wrongSite ? "gpp_maybe" : "production_quantity_limits") : "!"
                }
            }
            Text {
                objectName: "title"
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                text: card.wrongSite ? "Wrong site" : "Cart changed"
            }
        }
        Text {
            objectName: "lead"
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 15; color: card.ui.ink; lineHeight: 1.2
            text: card.wrongSite
                  ? "The browser is not on " + (card.model && card.model.merchant ? card.model.merchant : "the shop")
                    + ". Nimbus stopped and filled nothing."
                  : "The cart is not what you asked for, so Nimbus will not continue to payment."
        }
        Rectangle {
            visible: card.wrongSite && card.model !== null
            Layout.fillWidth: true; implicitHeight: urls.implicitHeight + 18
            radius: 12; color: Qt.rgba(1, 1, 1, 0.05)
            ColumnLayout {
                id: urls
                x: 12; y: 9; width: parent.width - 24; spacing: 2
                Text {
                    Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                    text: "Expected  " + (card.model && card.model.expected_origin ? card.model.expected_origin : "")
                }
                Text {
                    objectName: "actualOrigin"
                    Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 13; font.weight: Font.DemiBold; color: card.ui.danger
                    text: "Now on  " + (card.model && card.model.origin ? card.model.origin : "")
                }
            }
        }
        Repeater {
            model: card.findings
            delegate: RowLayout {
                id: row
                required property var modelData
                objectName: "finding"
                Layout.fillWidth: true; spacing: 8
                Rectangle {
                    Layout.alignment: Qt.AlignTop; Layout.topMargin: 6
                    implicitWidth: 6; implicitHeight: 6; radius: 3
                    color: row.modelData.severity === "block" ? card.ui.danger : card.ui.dim
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
                    text: row.modelData.detail
                }
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
            text: "The cart was read by Nimbus's own code, not by the AI. Nothing has been paid."
        }
        RowLayout {
            spacing: 10
            Item { Layout.fillWidth: true }
            NimbusButton {
                objectName: "back"
                visible: card.wrongSite
                ui: card.ui; implicitHeight: 38; text: "Go back to the shop"
                onClicked: card.decided("back")
            }
            NimbusButton {
                objectName: "review"
                visible: !card.wrongSite
                ui: card.ui; implicitHeight: 38; text: "Review cart"
                onClicked: card.decided("review")
            }
            NimbusButton {
                objectName: "stop"
                ui: card.ui; primary: true; accent: card.ui.danger; implicitHeight: 38
                text: "Stop order"
                onClicked: card.decided("stop")
            }
        }
    }
}
