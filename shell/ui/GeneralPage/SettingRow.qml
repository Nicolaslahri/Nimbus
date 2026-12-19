import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One setting: title + one-line help on the start side, the control on the end side.
// Clicking the text activates `control` (set `activate` to a function-less signal target via `clicked`).
Item {
    id: row
    property string title: ""
    property string description: ""
    property bool divider: true
    property bool wide: false              // control goes under the text (narrow pages, long controls)
    default property alias control: slot.data
    signal activated()
    implicitWidth: 480
    implicitHeight: Math.max(Theme.rowH, grid.implicitHeight + Theme.sp.md * 2)

    GridLayout {
        id: grid
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        columns: row.wide ? 1 : 2
        columnSpacing: Theme.sp.xl
        rowSpacing: Theme.sp.sm
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Label { Layout.fillWidth: true; text: row.title; role: "bodyStrong" }
            Label { visible: row.description !== ""; Layout.fillWidth: true; text: row.description; role: "caption"; dim: true }
            TapHandler { onTapped: row.activated() }
        }
        Item {
            id: slot
            Layout.alignment: row.wide ? Qt.AlignLeft : Qt.AlignRight | Qt.AlignVCenter
            Layout.fillWidth: row.wide
            implicitWidth: childrenRect.width
            implicitHeight: childrenRect.height
        }
    }
    Rectangle {
        visible: row.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1; color: Theme.stroke
    }
}
