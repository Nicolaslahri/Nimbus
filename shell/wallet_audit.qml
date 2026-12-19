pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// Audit viewer: every fill and order, newest first. Handles, origins and outcomes only; there are no secrets in it.
// entries: [{ seq, at, action, handle?, origin?, outcome?, reason? }], chain_ok: bool, count: int
// Signals: action("refresh", {})
ColumnLayout {
    id: view
    required property var ui
    property var entries: []
    property bool chainOk: true
    property int count: 0
    property int maxRows: 60
    signal action(string name, var payload)
    spacing: 8
    Layout.fillWidth: true

    readonly property var words: ({
        unlock: "Unlocked", lock: "Locked", fill: "Filled", fill_refused: "Refused to fill", order_started: "Order started",
        confirm_shown: "Confirmation shown", confirm_yes: "You approved", pay_clicked: "Pay pressed",
        order_placed: "Order result", forget_all: "Forgot everything", approve: "You allowed an item",
        event_dropped: "Event dropped", unlock_failed: "Unlock failed" })
    readonly property var rows: (entries || []).slice().sort((a, b) => (b.seq || 0) - (a.seq || 0)).slice(0, maxRows)
    function when(at) { return at ? Qt.formatDateTime(new Date(at * 1000), "dd MMM, hh:mm") : "" }
    function detail(e) {
        const bits = []
        if (e.handle) bits.push(e.handle)
        if (e.origin) bits.push(e.origin)
        if (e.outcome) bits.push(e.outcome)
        if (e.reason) bits.push(e.reason)
        return bits.join("  ·  ")
    }

    RowLayout {
        Layout.fillWidth: true
        Text {
            objectName: "chain"
            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
            font.family: view.ui.sans; font.pixelSize: 13
            color: view.chainOk ? view.ui.cyan : view.ui.danger
            text: view.chainOk ? "Log intact, " + view.count + " entries" : "The log was changed after it was written"
        }
        NimbusButton { objectName: "refresh"; ui: view.ui; implicitHeight: 30; text: "Refresh"; onClicked: view.action("refresh", ({})) }
    }
    Text {
        visible: view.rows.length === 0
        Layout.fillWidth: true; textFormat: Text.PlainText
        font.family: view.ui.sans; font.pixelSize: 14; color: view.ui.dim; text: "Nothing logged yet."
    }
    Repeater {
        model: view.rows
        delegate: Rectangle {
            id: row
            required property var modelData
            objectName: "entry"
            Layout.fillWidth: true
            implicitHeight: rc.implicitHeight + 16
            radius: 12; color: Qt.rgba(1, 1, 1, 0.04)
            ColumnLayout {
                id: rc
                x: 12; y: 8; width: parent.width - 24; spacing: 1
                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        font.family: view.ui.sans; font.pixelSize: 14; font.weight: Font.Medium
                        color: row.modelData.action === "fill_refused" || row.modelData.action === "unlock_failed" ? view.ui.danger : view.ui.ink
                        text: view.words[row.modelData.action] || row.modelData.action
                    }
                    Text {
                        textFormat: Text.PlainText
                        font.family: view.ui.sans; font.pixelSize: 12; color: view.ui.dim; text: view.when(row.modelData.at)
                    }
                }
                Text {
                    visible: text !== ""
                    Layout.fillWidth: true; elide: Text.ElideMiddle; textFormat: Text.PlainText
                    font.family: view.ui.sans; font.pixelSize: 12; color: view.ui.dim; text: view.detail(row.modelData)
                }
            }
        }
    }
}
