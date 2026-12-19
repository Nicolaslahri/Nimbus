import QtQuick
import QtQuick.Layouts
import ".."

// Offscreen preview: one BarShell per scenario in fixture.scenarios.
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    readonly property var list: fx.scenarios || []
    implicitWidth: 700
    implicitHeight: col.implicitHeight + 32
    Rectangle { anchors.fill: parent; color: Theme.bg }
    Column {
        id: col
        x: 20; y: 16
        spacing: 14
        Repeater {
            model: root.list
            Column {
                required property var modelData
                spacing: 4
                Text { text: modelData.title || ""; color: Theme.textFaint; font: Type.font("caption"); renderType: Text.NativeRendering }
                Loader {
                    width: modelData.width || 660
                    height: item ? item.implicitHeight : 80
                    source: "../BarShell.qml"
                    onLoaded: {
                        var m = modelData, it = item
                        it.status = m.status || "idle"; it.level = m.level || 0
                        it.heard = m.heard || ""; it.reply = m.reply || ""
                        it.mode = m.mode || "dry"; it.profile = m.profile || ""
                        it.usage = m.usage === undefined ? -1 : m.usage
                        it.offline = m.offline === true; it.ptt = m.ptt === true; it.paused = m.paused === true
                        it.dock = m.dock || "top"; it.hintsMode = m.hints || "on"
                        it.draft = m.draft || ""; it.request = m.request || ""
                        it.lastRequest = m.lastRequest || ""
                        it.isFolded = m.folded === true; it.panelOpen = m.panelOpen === true
                    }
                    onItemChanged: if (item) item.width = Qt.binding(function () { return width })
                }
            }
        }
    }
}
