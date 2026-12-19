import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Search results over every setting label. The search field keeps keyboard focus; `activeIndex`
// is the highlighted row (Up/Down/Enter are forwarded by SettingsWindow).
// results: [{section, key, label, sectionLabel, icon, hint}]
Item {
    id: root
    property var results: []
    property string query: ""
    property int activeIndex: 0
    property bool loading: false
    property string error: ""
    signal chosen(var result)
    signal cleared()
    signal retry()

    function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;") }
    function mark(s) {
        var q = query.trim().toLowerCase()
        if (q === "") return esc(s)
        var out = "", lower = String(s).toLowerCase(), i = 0
        var words = q.split(/\s+/).filter(function (w) { return w.length > 0 })
        while (i < s.length) {
            var hit = 0
            for (var k = 0; k < words.length; k++)
                if (lower.substr(i, words[k].length) === words[k] && words[k].length > hit) hit = words[k].length
            if (hit > 0) { out += "<b>" + esc(s.substr(i, hit)) + "</b>"; i += hit }
            else { out += esc(s.charAt(i)); i++ }
        }
        return out
    }

    onActiveIndexChanged: if (list.count > 0) list.positionViewAtIndex(Math.max(0, Math.min(activeIndex, list.count - 1)), ListView.Contain)
    Accessible.role: Accessible.List
    Accessible.name: qsTr("Search results")
    Accessible.description: (results.length === 1 ? qsTr("1 result") : qsTr("%1 results").arg(results.length))

    ListView {
        id: list
        anchors.fill: parent
        anchors.margins: Theme.pagePad
        anchors.topMargin: 4
        visible: root.error === "" && !root.loading && root.results.length > 0
        model: root.results
        spacing: 2
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        T.ScrollBar.vertical: Scroller {}
        header: Item { width: list.width; height: 28
            Label { anchors.verticalCenter: parent.verticalCenter; text: (root.results.length === 1 ? qsTr("1 setting") : qsTr("%1 settings").arg(root.results.length)); dim: true; role: "caption"; width: parent.width; elide: Text.ElideRight; wrapMode: Text.NoWrap } }
        delegate: Item {
            id: row
            required property var modelData
            required property int index
            readonly property bool active: index === root.activeIndex
            width: list.width
            height: Math.max(Theme.rowH, textCol.implicitHeight + 12)
            Accessible.role: Accessible.ListItem
            Accessible.name: modelData.label
            Accessible.description: qsTr("%1. %2 of %3").arg(modelData.sectionLabel).arg(index + 1).arg(root.results.length)
            Accessible.selected: active
            Accessible.onPressAction: root.chosen(modelData)
            Rectangle {
                anchors.fill: parent; radius: Theme.r.sm
                color: row.active ? Theme.surfaceRaised : Qt.alpha(Theme.text, hov.hovered ? 0.05 : 0)
                border.width: Theme.hc && row.active ? 1 : 0; border.color: Theme.text
                Rectangle { visible: row.active; width: 3; height: 16; radius: 1.5; anchors.verticalCenter: parent.verticalCenter
                    x: LayoutMirroring.enabled ? parent.width - 3 : 0; color: Theme.accent }
            }
            RowLayout {
                anchors.fill: parent; anchors.leftMargin: 12; anchors.rightMargin: 12; spacing: 12
                Icon { name: row.modelData.icon || "tune"; size: 20; color: row.active ? Theme.accentText : Theme.textDim }
                ColumnLayout {
                    id: textCol
                    Layout.fillWidth: true; spacing: 0
                    Label { Layout.fillWidth: true; text: root.mark(row.modelData.label); textFormat: Text.StyledText; wrapMode: Text.Wrap
                        Accessible.ignored: true }
                    Label { Layout.fillWidth: true; text: row.modelData.sectionLabel + (row.modelData.hint ? "  ·  " + row.modelData.hint : ""); dim: true; role: "caption"
                        wrapMode: Text.NoWrap; elide: Text.ElideRight; Accessible.ignored: true }
                }
                Icon { name: "chevron_right"; size: 16; color: Theme.textFaint }
            }
            HoverHandler { id: hov; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: root.chosen(row.modelData) }
        }
    }

    // loading skeleton
    Column {
        visible: root.loading
        x: Theme.pagePad; y: 28; width: parent.width - 2 * Theme.pagePad; spacing: 2
        Repeater { model: 5
            Rectangle { width: parent.width; height: Theme.rowH; radius: Theme.r.sm; color: Theme.surfaceRaised; opacity: 0.55; Accessible.ignored: true } }
    }
    Label { visible: root.loading; x: Theme.pagePad; y: 4; text: qsTr("Searching settings"); dim: true; role: "caption" }

    Banner {
        visible: root.error !== ""
        x: Theme.pagePad; y: 8; width: parent.width - 2 * Theme.pagePad
        severity: "danger"; title: qsTr("Search is unavailable"); text: root.error; actionText: qsTr("Try again")
        onAction: root.retry()
    }
    EmptyState {
        visible: root.error === "" && !root.loading && root.results.length === 0
        anchors.centerIn: parent
        width: Math.min(360, parent.width - 2 * Theme.pagePad)
        icon: "search"
        title: qsTr("No settings match “%1”").arg(root.query)
        help: qsTr("Check the spelling, or try a shorter word.")
        actionText: qsTr("Clear search")
        onAction: root.cleared()
    }
}
