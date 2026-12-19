import QtQuick
import QtQuick.Layouts

// Review sheet: every JobCard state from the fixture. Not shipped UI.
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    readonly property var names: ["queued", "running", "unknown", "unknown3", "legacy", "done", "failed", "cancelled", "hindi", "long"]
    property bool expandAll: false
    implicitWidth: 1360
    implicitHeight: Math.max(left.implicitHeight, right.implicitHeight) + 48
    component Cell: Loader {
        required property string modelData
        Layout.fillWidth: true
        Layout.preferredHeight: item ? item.implicitHeight : 0
        onLoaded: { item.job = root.fx.states[modelData]; item.showToast = false; item.expanded = root.expandAll }
        source: "../JobCard.qml"
    }
    ColumnLayout {
        id: left
        x: 24; y: 24; width: 640; spacing: 12
        Repeater { model: root.names.slice(0, 5); delegate: Cell {} }
    }
    ColumnLayout {
        id: right
        x: 696; y: 24; width: 640; spacing: 12
        Repeater { model: root.names.slice(5); delegate: Cell {} }
    }
}
