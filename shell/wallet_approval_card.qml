pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// Per-task approval: names each wallet item Nimbus wants to use and where. The model sees none of the values.
// model: { task, title?, items: [{ handle, hint, origin, uses }], expires_in_s? }
// Esc or Deny refuses. Enter does NOT allow: approving takes a click.
Rectangle {
    id: card
    required property var ui
    property var model: null
    property bool armed: false
    property int armDelayMs: 700
    property real remaining: model && model.expires_in_s ? model.expires_in_s : 0
    readonly property var items: model && model.items ? model.items : []
    readonly property color tint: "#ffcc91"
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    signal decided(string answer)          // allow_once | allow_task | deny

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 40
    visible: model !== null && items.length > 0
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.tint, 0.09)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(tint, 0.38)
    Accessible.role: Accessible.Dialog
    Accessible.name: "Wallet approval"

    function answer(a) {
        if (a !== "deny" && !armed) return
        armed = false
        decided(a)
    }
    onVisibleChanged: if (visible) {
        armed = false
        armTimer.restart()
        Qt.callLater(() => { if (card.visible) card.forceActiveFocus() })
    }
    Timer { id: armTimer; interval: card.armDelayMs; onTriggered: card.armed = true }
    Timer {
        running: card.visible && card.model !== null && card.model.expires_in_s > 0
        interval: 1000; repeat: true
        onTriggered: {
            card.remaining = Math.max(0, card.remaining - 1)
            if (card.remaining <= 0) card.answer("deny")
        }
    }
    Keys.onEscapePressed: answer("deny")

    ColumnLayout {
        id: body
        x: 20; y: 20; width: parent.width - 40; spacing: 14
        RowLayout {
            spacing: 12
            Rectangle {
                implicitWidth: 40; implicitHeight: 40; radius: 14
                color: Qt.alpha(card.tint, 0.14)
                Text {
                    anchors.centerIn: parent; color: card.tint
                    font.family: card.icons ? "Material Symbols Rounded" : card.ui.sans
                    font.pixelSize: 23
                    text: card.icons ? "key" : "*"
                }
            }
            Text {
                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
                text: card.items.length === 1 ? "Let Nimbus use this?" : "Let Nimbus use these " + card.items.length + " items?"
            }
        }
        Repeater {
            model: card.items
            delegate: Rectangle {
                id: itemRow
                required property var modelData
                Layout.fillWidth: true
                implicitHeight: col.implicitHeight + 20
                radius: 14; color: Qt.rgba(1, 1, 1, 0.05)
                ColumnLayout {
                    id: col
                    x: 14; y: 10; width: parent.width - 28; spacing: 2
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.Medium; color: card.ui.ink
                        text: itemRow.modelData.hint || itemRow.modelData.handle
                    }
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
                        text: itemRow.modelData.handle + "  ·  " + (itemRow.modelData.uses || "fill") + " on " + itemRow.modelData.origin
                    }
                }
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim; lineHeight: 1.18
            text: "Nimbus never sees these values. The browser extension fills them only on the site named above, and only into fields it checks itself."
        }
        RowLayout {
            spacing: 10
            Text {
                Layout.fillWidth: true; textFormat: Text.PlainText
                font.family: card.ui.sans; font.pixelSize: 13; color: card.tint
                visible: card.model !== null && card.model.expires_in_s > 0
                text: "Auto-deny in " + Math.ceil(card.remaining) + "s"
            }
            Item { Layout.fillWidth: true; visible: !(card.model !== null && card.model.expires_in_s > 0) }
            NimbusButton {
                objectName: "deny"
                ui: card.ui; selected: true; accent: card.ui.ink; implicitHeight: 38
                text: "Deny"
                onClicked: card.answer("deny")
            }
            NimbusButton {
                objectName: "allowOnce"
                ui: card.ui; selected: true; accent: card.tint; implicitHeight: 38
                text: "Allow once"
                enabled: card.armed; opacity: enabled ? 1 : 0.5
                onClicked: card.answer("allow_once")
            }
            NimbusButton {
                objectName: "allowTask"
                ui: card.ui; primary: true; accent: card.tint; implicitHeight: 38
                text: "Allow for this task"
                enabled: card.armed; opacity: enabled ? 1 : 0.5
                onClicked: card.answer("allow_task")
            }
        }
    }
}
