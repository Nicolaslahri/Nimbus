import QtQuick
import QtQuick.Layouts

// Review sheet: expanded cards, compare open, and overlays (dialog / menu / toast). Not shipped UI.
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    implicitWidth: 1360
    implicitHeight: 900
    ColumnLayout {
        x: 24; y: 24; width: 640; spacing: 12
        Loader {
            id: a; Layout.fillWidth: true; Layout.preferredHeight: item ? item.implicitHeight : 0
            source: "../JobCard.qml"
            onLoaded: { item.job = root.fx.doneAfter; item.showToast = false; item.expanded = true; item.compareOpen = true }
        }
    }
    ColumnLayout {
        x: 696; y: 24; width: 640; spacing: 12
        Loader {
            id: b; Layout.fillWidth: true; Layout.preferredHeight: item ? item.implicitHeight : 0
            source: "../JobCard.qml"
            onLoaded: { item.job = root.fx.states.long; item.showToast = false; item.expanded = true }
        }
        Loader {
            id: c; Layout.fillWidth: true; Layout.preferredHeight: item ? item.implicitHeight : 0
            source: "../JobCard.qml"
            onLoaded: { item.job = root.fx.states.running; item.showToast = false; item.expanded = true }
        }
    }
}
