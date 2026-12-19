import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Review sheet for TaskTray: every state side by side. Render with
// python3 tools/render_qml.py shell/ui/TaskTray/Preview.qml tests/fixtures/ui/TaskTray.json
Item {
    id: root
    readonly property var vs: (typeof fixture !== "undefined" && fixture.variants) ? fixture.variants : []
    implicitWidth: 24 + 2 * 640 + 24 + 24
    implicitHeight: Math.max(left.implicitHeight, right.implicitHeight) + 48
    Rectangle { anchors.fill: parent; color: Theme.bg }

    component Case: ColumnLayout {
        id: c
        property var v: ({})
        spacing: 6
        Label { text: c.v.name || ""; role: "caption"; dim: true }
        TaskTray {
            Layout.preferredWidth: 640
            title: c.v.title || ""
            steps: c.v.steps || []
            total: c.v.total !== undefined ? c.v.total : -1
            reply: c.v.reply || ""
            busy: c.v.busy === true
            error: c.v.error || ""
            listOpen: c.v.listOpen === true
            expandedId: c.v.expandedId || ""
        }
    }
    ColumnLayout {
        id: left
        x: 24; y: 24; width: 640; spacing: 20
        Repeater { model: [0, 1, 2, 3]; delegate: Case { required property int modelData; v: root.vs[modelData] || ({}) } }
    }
    ColumnLayout {
        id: right
        x: 24 + 640 + 24; y: 24; width: 640; spacing: 20
        Repeater { model: [4, 5, 6, 7, 8]; delegate: Case { required property int modelData; v: root.vs[modelData] || ({}) } }
    }
}
