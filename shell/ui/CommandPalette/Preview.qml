import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Render harness for CommandPalette: every state side by side.
// python3 tools/render_qml.py shell/ui/CommandPalette/Preview.qml --fixture tests/fixtures/ui/CommandPalette.json
Item {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    implicitWidth: 2 * 640 + 3 * 40
    implicitHeight: grid.implicitHeight + 80
    function pick(ids) {
        var out = []
        for (var i = 0; i < ids.length; i++)
            for (var j = 0; j < fx.results.length; j++) if (fx.results[j].id === ids[i]) out.push(fx.results[j])
        return out
    }
    GridLayout {
        id: grid
        x: 40; y: 40
        columns: 2; columnSpacing: 40; rowSpacing: 40
        Repeater {
            model: root.fx.states || []
            ColumnLayout {
                id: cell
                required property var modelData
                spacing: 8
                Label { text: cell.modelData.name; role: "caption"; dim: true }
                Item {
                    implicitWidth: 640; implicitHeight: 480
                    CommandPalette {
                        id: pal
                        width: 640
                        query: cell.modelData.query || ""
                        results: cell.modelData.results !== undefined ? root.pick(cell.modelData.results) : root.fx.results
                        recents: root.fx.recents
                        profiles: root.fx.profiles
                        frecency: root.fx.frecency
                        answer: cell.modelData.answer || null
                        loading: cell.modelData.loading === true
                        failed: cell.modelData.failed === true
                        actionItems: root.fx.actionItems
                        Component.onCompleted: if (cell.modelData.actionsOpen) { pal._actionFor = pal.current; pal.actionsOpen = true }
                    }
                }
            }
        }
    }
}
