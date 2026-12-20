pragma ComponentBehavior: Bound
// qmllint disable missing-property
import QtQuick
import QtQuick.Layouts

// Saved items as masked hints only. "Reveal" asks for the master password again, shows the value for 10 seconds,
// then hides it. The revealed text is never sent to the model; it is drawn here and dropped.
// items: [{ handle, hint, origin? }]. showRevealed(handle, text) is called by the glue after the service agreed.
// Signals: action("reveal", { handle, role })
ColumnLayout {
    id: view
    required property var ui
    property var items: []
    property var sink: null
    property bool canDelete: false      // Delete asks the host (action "delete_request"); the host confirms before anything is removed
    property bool canReveal: true       // the daemon has no reveal command yet: the host turns this off and the buttons go away
    property int revealMs: 10000
    property string asking: ""          // handle being re-authenticated
    property string shownHandle: ""
    property string shownText: ""
    property real shownLeft: 0
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    signal action(string name, var payload)
    spacing: 8
    Layout.fillWidth: true

    function roleFor(handle) {
        const k = handle.split(":")[0]
        return k === "card" ? "cc-number" : k === "upi" ? "upi-id" : k === "addr" ? "address-line1" : "password"
    }
    function kindSymbol(handle) {
        const k = handle.split(":")[0]
        return k === "card" ? "credit_card" : k === "upi" ? "qr_code_2" : k === "addr" ? "home" : "key"
    }
    function showRevealed(handle, text) {
        shownHandle = handle; shownText = text; shownLeft = revealMs; asking = ""
        hideTimer.restart()
    }
    function hideRevealed() { shownText = ""; shownHandle = ""; shownLeft = 0; hideTimer.stop() }
    onVisibleChanged: if (!visible) { hideRevealed(); asking = "" }
    Timer {
        id: hideTimer
        interval: 100; repeat: true
        onTriggered: {
            view.shownLeft -= interval
            if (view.shownLeft <= 0) view.hideRevealed()
        }
    }
    Connections {
        target: Qt.application
        function onStateChanged() { if (Qt.application.state !== Qt.ApplicationActive) view.hideRevealed() }
    }

    Text {
        visible: view.items.length === 0
        Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
        font.family: view.ui.sans; font.pixelSize: 14; color: view.ui.dim
        text: "Nothing saved yet."
    }
    Repeater {
        model: view.items
        delegate: Rectangle {
            id: row
            required property var modelData
            readonly property bool revealed: view.shownHandle === modelData.handle && view.shownText !== ""
            objectName: "item"
            Layout.fillWidth: true
            implicitHeight: col.implicitHeight + 20
            radius: 14; color: Qt.rgba(1, 1, 1, 0.05)
            ColumnLayout {
                id: col
                x: 14; y: 10; width: parent.width - 28; spacing: 6
                RowLayout {
                    Layout.fillWidth: true; spacing: 10
                    Rectangle {
                        visible: view.icons
                        implicitWidth: 34; implicitHeight: 34; radius: 12
                        color: Qt.alpha(view.ui.cyan, 0.12)
                        Text {
                            anchors.centerIn: parent; color: view.ui.cyan
                            font.family: "Material Symbols Rounded"; font.pixelSize: 20
                            text: view.kindSymbol(row.modelData.handle)
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 1
                        Text {
                            objectName: "hint"
                            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                            font.family: view.ui.sans; font.pixelSize: 15; font.weight: Font.Medium; color: view.ui.ink
                            text: row.modelData.hint
                        }
                        Text {
                            Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                            font.family: view.ui.sans; font.pixelSize: 12; color: view.ui.dim
                            text: row.modelData.handle + (row.modelData.origin ? "  ·  " + row.modelData.origin : "")
                        }
                    }
                    NimbusButton {
                        objectName: "reveal"
                        visible: view.canReveal && !row.revealed && view.asking !== row.modelData.handle
                        ui: view.ui; implicitHeight: 32; text: "Reveal"
                        onClicked: view.asking = row.modelData.handle
                    }
                    NimbusButton {
                        objectName: "delete"
                        visible: view.canDelete && !row.revealed
                        ui: view.ui; implicitHeight: 32; text: "Delete"
                        onClicked: view.action("delete_request", { handle: row.modelData.handle, hint: row.modelData.hint })
                    }
                    NimbusButton {
                        objectName: "hide"
                        visible: row.revealed
                        ui: view.ui; implicitHeight: 32; text: "Hide"
                        onClicked: view.hideRevealed()
                    }
                }
                Text {
                    objectName: "revealed"
                    visible: row.revealed
                    Layout.fillWidth: true; wrapMode: Text.WrapAnywhere; textFormat: Text.PlainText
                    font.family: "monospace"; font.pixelSize: 15; color: view.ui.cyan
                    text: row.revealed ? view.shownText : ""
                }
                Rectangle {
                    visible: row.revealed
                    Layout.fillWidth: true; implicitHeight: 3; radius: 2; color: view.ui.hairline
                    Rectangle {
                        height: 3; radius: 2; color: view.ui.cyan
                        width: parent.width * Math.max(0, Math.min(1, view.shownLeft / view.revealMs))
                    }
                }
                Text {
                    visible: view.asking === row.modelData.handle
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    font.family: view.ui.sans; font.pixelSize: 13; color: view.ui.dim
                    text: "Type your master password to show this. It hides again after 10 seconds."
                }
                Loader {
                    objectName: "reauth"
                    Layout.fillWidth: true
                    active: view.asking === row.modelData.handle
                    Component.onCompleted: setSource("wallet_secure_input.qml", { ui: view.ui })
                    onLoaded: {
                        item.kind = "reauth"
                        item.task = row.modelData.handle
                        item.sink = Qt.binding(() => view.sink)
                        item.actionText = "Show"
                        item.submitted.connect((kind, ok) => {
                            if (ok) view.action("reveal", { handle: row.modelData.handle, role: view.roleFor(row.modelData.handle) })
                        })
                        item.cancelled.connect(() => { view.asking = "" })
                        item.focusField()
                    }
                }
            }
        }
    }
}
