import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Usage page: tokens and estimated cost for today and this month, a 14-day chart, the split per provider and
// budget limits. Shared by the Linux and Windows bars. Local models count as free; costs are estimates.
Rectangle {
    id: card
    required property var ui
    readonly property var u: ui.usage || ({})
    readonly property var today: u.today || ({ tokens: 0, cost: 0, calls: 0, unpriced: 0 })
    readonly property var month: u.month || ({ tokens: 0, cost: 0, calls: 0, unpriced: 0 })
    readonly property var days: u.days || []
    readonly property var providers: u.providers || []
    readonly property var budget: u.budget || ({ daily: 0, monthly: 0 })
    readonly property real peak: { let m = 0; for (const d of days) m = Math.max(m, d.cost > 0 ? d.cost : d.tokens / 1e6); return m }

    function money(c) { return c >= 0.01 || c === 0 ? "$" + c.toFixed(2) : "<$0.01" }
    function tokens(n) { return n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? (n / 1e3).toFixed(1) + "k" : String(n) }
    function figure(a) { return a.unpriced && !a.cost ? tokens(a.tokens) + " tokens" : money(a.cost) + " · " + tokens(a.tokens) }
    function overBudget(spent, limit) { return limit > 0 && spent >= limit }

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 36
    visible: ui.expanded && ui.showUsage && !ui.busy && ui.confirm === null
    radius: 24
    color: ui.glassHi
    border.color: ui.hairline
    onVisibleChanged: if (visible) { arrive.restart(); ui.toClient({ cmd: "usage" }) }
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }

    ColumnLayout {
        id: body
        x: 18; y: 16; width: parent.width - 36; spacing: 12
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; text: "Usage"; color: card.ui.ink
                font.family: card.ui.sans; font.pixelSize: 16; font.weight: Font.DemiBold
            }
            NimbusButton {
                ui: card.ui; symbol: "close"; fallback: "×"; hint: "Close usage"
                implicitHeight: 26; implicitWidth: 28
                onClicked: card.ui.showUsage = false
            }
        }
        RowLayout {
            Layout.fillWidth: true; spacing: 10
            Repeater {
                model: [
                    { name: "Today", a: card.today, limit: card.budget.daily },
                    { name: "This month", a: card.month, limit: card.budget.monthly }
                ]
                delegate: Rectangle {
                    id: tile
                    required property var modelData
                    readonly property bool over: card.overBudget(modelData.a.cost, modelData.limit)
                    Layout.fillWidth: true; implicitHeight: 74; radius: 14
                    color: "#101220"; border.color: over ? Qt.alpha(card.ui.danger, 0.6) : card.ui.hairline
                    Column {
                        x: 12; y: 9; spacing: 2
                        Text { text: tile.modelData.name; color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 12 }
                        Text {
                            text: card.figure(tile.modelData.a); color: tile.over ? card.ui.danger : card.ui.ink
                            font.family: card.ui.sans; font.pixelSize: 17; font.weight: Font.DemiBold
                        }
                        Text {
                            visible: tile.modelData.limit > 0
                            text: "budget " + card.money(tile.modelData.limit); color: card.ui.dim
                            font.family: card.ui.sans; font.pixelSize: 11
                        }
                    }
                }
            }
        }
        // 14 days: bar height is the day's cost (or its tokens for models without a price)
        Item {
            id: chart
            Layout.fillWidth: true; implicitHeight: 84
            Row {
                anchors.fill: parent; spacing: 4
                Repeater {
                    model: card.days
                    delegate: Item {
                        id: col
                        required property var modelData
                        required property int index
                        readonly property real v: modelData.cost > 0 ? modelData.cost : modelData.tokens / 1e6
                        width: (chart.width - 13 * 4) / 14; height: chart.height
                        Rectangle {
                            anchors.bottom: parent.bottom; width: parent.width
                            height: card.peak > 0 && col.v > 0 ? Math.max(3, (parent.height - 14) * col.v / card.peak) : 2
                            radius: 3
                            color: col.index === card.days.length - 1 ? card.ui.cyan : Qt.alpha(card.ui.violet, col.v > 0 ? 0.75 : 0.25)
                        }
                        HoverHandler { id: hh }
                        ToolTip.visible: hh.hovered
                        ToolTip.text: modelData.date + "  " + card.figure(modelData)
                    }
                }
            }
        }
        Repeater {
            model: card.providers
            delegate: RowLayout {
                id: prow
                required property var modelData
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; text: prow.modelData.name
                    color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 13
                }
                Text {
                    text: prow.modelData.cost === 0 && prow.modelData.unpriced === 0 ? "free · " + card.tokens(prow.modelData.tokens)
                                                                                    : card.figure(prow.modelData)
                    color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
                }
            }
        }
        Text {
            visible: card.providers.length === 0
            text: "Nothing used yet this month."; color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: card.ui.hairline }
        RowLayout {
            Layout.fillWidth: true; spacing: 8
            Text { text: "Budget (USD, 0 = off)"; color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 12 }
            Item { Layout.fillWidth: true }
            Repeater {
                model: [{ label: "Day", key: "daily" }, { label: "Month", key: "monthly" }]
                delegate: RowLayout {
                    id: fld
                    required property var modelData
                    spacing: 6
                    Text { text: fld.modelData.label; color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 12 }
                    TextField {
                        id: input
                        implicitWidth: 64; implicitHeight: 30; leftPadding: 8
                        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.ink
                        validator: DoubleValidator { bottom: 0; decimals: 2 }
                        text: card.budget[fld.modelData.key] > 0 ? String(card.budget[fld.modelData.key]) : ""
                        placeholderText: "0"; placeholderTextColor: card.ui.dim
                        background: Rectangle { radius: 9; color: "#101220"; border.color: input.activeFocus ? card.ui.cyan : card.ui.hairline }
                        onEditingFinished: {
                            const v = parseFloat(text)
                            const msg = { cmd: "usage_budget" }
                            msg[fld.modelData.key] = isNaN(v) ? 0 : v
                            card.ui.toClient(msg)
                        }
                    }
                }
            }
        }
    }
}
