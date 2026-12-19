pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// "I found several. Which one?" Up to five repos with stars, last commit and licence; click one, or none.
RepoCard {
    id: card
    required property var stack
    readonly property var ask: stack.pick || ({})
    readonly property var list: ask.candidates || []
    visible: stack.pick !== null
    pad: 18

    function stars(n) { return n >= 10000 ? (n / 1000).toFixed(0) + "k" : n >= 1000 ? (n / 1000).toFixed(1) + "k" : String(n || 0) }
    function ago(iso) {
        const t = Date.parse(iso || "")
        if (isNaN(t)) return ""
        const d = Math.max(0, Math.floor((Date.now() - t) / 86400000))
        return d < 1 ? "today" : d < 60 ? d + " days ago" : d < 700 ? Math.round(d / 30) + " months ago" : Math.round(d / 365) + " years ago"
    }
    function choose(i) {
        stack.reply("repo_pick", ask.id, { choice: i < 0 ? null : i })
        stack.pick = null
    }
    Keys.onEscapePressed: choose(-1)
    onVisibleChanged: if (visible) Qt.callLater(() => { if (card.visible) card.forceActiveFocus() })

    RepoHead {
        ui: card.ui; symbol: "search"; fallback: "?"
        title: "Which one?"
        caption: card.list.length + " found"
    }
    Repeater {
        model: card.list
        Rectangle {
            id: item
            required property var modelData
            required property int index
            Layout.fillWidth: true; implicitHeight: col.implicitHeight + 24; radius: 14
            color: hover.hovered ? Qt.alpha(card.ui.cyan, 0.12) : Qt.rgba(1, 1, 1, 0.06)
            border.color: hover.hovered ? Qt.alpha(card.ui.cyan, 0.5) : Qt.rgba(1, 1, 1, 0.07)
            Behavior on color { ColorAnimation { duration: 120 } }
            Accessible.role: Accessible.Button
            Accessible.name: (modelData.owner || "") + "/" + (modelData.name || "")
            HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: card.choose(item.index) }
            ColumnLayout {
                id: col
                x: 14; y: 12; width: parent.width - 28; spacing: 3
                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                        text: (item.modelData.owner || "") + "/" + (item.modelData.name || "")
                        color: card.ui.ink; font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold
                    }
                    Text {
                        text: "★ " + card.stars(item.modelData.stars)
                        color: card.ui.cyan; font.family: card.ui.sans; font.pixelSize: 13
                    }
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    visible: text !== ""; text: item.modelData.description || ""
                    color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 13
                }
                Text {
                    Layout.fillWidth: true; elide: Text.ElideRight; textFormat: Text.PlainText
                    text: [item.modelData.pushed_at ? "last commit " + card.ago(item.modelData.pushed_at) : "",
                           item.modelData.license || "no licence",
                           item.modelData.archived ? "archived" : ""].filter(Boolean).join("  ·  ")
                    color: card.ui.dim; font.family: card.ui.sans; font.pixelSize: 12
                }
            }
        }
    }
    RowLayout {
        Layout.fillWidth: true
        Item { Layout.fillWidth: true }
        NimbusButton { ui: card.ui; implicitHeight: 36; text: "None of these  ·  Esc"; onClicked: card.choose(-1) }
    }
}
