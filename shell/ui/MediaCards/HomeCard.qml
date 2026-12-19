import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import "../c"
import ".."

// Home Assistant entities as list rows with a switch. Disconnected shows a banner and dims rows.
Card {
    id: root
    property var home: null
    property bool connected: true
    property bool loading: false
    signal toggleEntity(string id)
    signal reconnect()

    readonly property var entities: home && home.entities ? home.entities : []
    readonly property var glyphs: ({ "light": "lightbulb", "switch": "toggle_on", "fan": "mode_fan", "lock": "lock",
        "climate": "thermostat", "cover": "blinds", "sensor": "sensors", "scene": "palette", "media_player": "music_note" })
    function togglable(e) { return e.state === "on" || e.state === "off" }

    title: qsTr("Home")
    subtitle: connected && entities.length > 0 ? qsTr("%1 devices").arg(entities.length) : ""
    icon: "home"
    status: connected ? "normal" : "error"
    summary: connected ? qsTr("%1 devices").arg(entities.length) : qsTr("Home Assistant is not connected")

    Banner {
        visible: !root.connected
        Layout.fillWidth: true
        severity: "warning"
        title: qsTr("Home Assistant is not connected")
        text: qsTr("Showing the last known state. Controls are off until it reconnects.")
        actionText: qsTr("Retry")
        onAction: root.reconnect()
    }
    Column {
        visible: root.loading
        Layout.fillWidth: true; spacing: 4
        Repeater { model: 3
            Rectangle { width: parent.width; height: 36; radius: Theme.r.sm; color: Theme.surfaceRaised } }
    }
    EmptyState {
        visible: !root.loading && root.entities.length === 0
        Layout.fillWidth: true
        icon: "home"
        title: qsTr("No devices yet")
        help: qsTr("Choose which Home Assistant devices Nimbus can control in Settings.")
    }
    ListView {
        id: list
        visible: !root.loading && root.entities.length > 0
        Layout.fillWidth: true
        Layout.preferredHeight: Math.min(contentHeight, Theme.rowH * 6)
        model: root.entities
        clip: true
        interactive: contentHeight > height
        keyNavigationEnabled: true
        boundsBehavior: Flickable.StopAtBounds
        T.ScrollBar.vertical: Scroller {}
        Accessible.role: Accessible.List
        Accessible.name: qsTr("Home devices")
        delegate: ListRow {
            id: row
            required property var modelData
            required property int index
            width: ListView.view.width
            icon: root.glyphs[modelData.kind] || "home"
            title: modelData.name
            subtitle: root.togglable(modelData) ? (modelData.state === "on" ? qsTr("On") : qsTr("Off")) : modelData.state
            pos: index; count: root.entities.length
            enabled: root.connected
            focusPolicy: index === list.currentIndex ? Qt.StrongFocus : Qt.ClickFocus
            onActiveFocusChanged: if (activeFocus) list.currentIndex = index
            Accessible.description: (root.togglable(modelData) ? (modelData.state === "on" ? qsTr("On") : qsTr("Off")) : modelData.state)
                + ". " + qsTr("%1 of %2").arg(index + 1).arg(root.entities.length)
            onActivated: if (root.togglable(modelData)) root.toggleEntity(modelData.id)
            onToggled: if (root.togglable(modelData)) root.toggleEntity(modelData.id)
            Toggle {
                id: sw
                visible: root.togglable(row.modelData)
                focusPolicy: Qt.NoFocus
                width: 40
                checked: row.modelData.state === "on"
                Accessible.name: row.modelData.name
                onToggled: { root.toggleEntity(row.modelData.id); checked = Qt.binding(function () { return row.modelData.state === "on" }) }
            }
        }
    }
}
