import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One action: name + hint, capture field, reset. Conflict note sits under the text, with glyph and words.
Item {
    id: row
    property var action: ({})
    property bool wide: width >= 560
    property bool allowSuper: true
    property bool down: false
    property bool divider: true
    readonly property string chord: action.chord !== undefined ? action.chord : (action.combo || "")
    readonly property string dflt: action["default"] || ""
    readonly property string conflict: action.conflict || ""
    signal setChord(string id, string combo)
    signal resetRequested(string id)
    signal announce(string text, bool urgent)
    signal recordingChanged(bool on)
    implicitWidth: 560
    implicitHeight: grid.implicitHeight + Theme.sp.md * 2

    GridLayout {
        id: grid
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter
            leftMargin: Theme.sp.lg; rightMargin: Theme.sp.lg }
        columns: row.wide ? 2 : 1
        columnSpacing: Theme.sp.xl
        rowSpacing: Theme.sp.sm
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Label { Layout.fillWidth: true; text: row.action.label || row.action.id || ""; role: "bodyStrong" }
            Label { visible: (row.action.hint || "") !== ""; Layout.fillWidth: true; text: row.action.hint || ""; role: "caption"; dim: true }
            RowLayout {
                visible: row.conflict !== ""
                Layout.fillWidth: true; Layout.topMargin: 2
                spacing: Theme.sp.xs
                Icon { name: row.action.level === "block" ? "error" : "warning"; size: 16
                    color: row.action.level === "block" ? Theme.danger : Theme.warning; Layout.alignment: Qt.AlignTop }
                Label { Layout.fillWidth: true; text: row.conflict; role: "caption"
                    color: row.action.level === "block" ? Theme.danger : Theme.warning }
            }
        }
        RowLayout {
            Layout.alignment: row.wide ? Qt.AlignRight | Qt.AlignVCenter : Qt.AlignLeft
            spacing: Theme.sp.xs
            KeyCapture {
                id: cap
                Layout.preferredWidth: row.wide ? 232 : 260
                label: row.action.label || row.action.id || ""
                chord: row.chord
                conflict: row.conflict !== ""
                blocked: row.action.level === "block"
                allowSuper: row.allowSuper
                down: row.down
                onCommitted: function (c) { row.setChord(row.action.id, c) }
                onCleared: row.setChord(row.action.id, "")
                onAnnounce: function (t, u) { row.announce(t, u) }
                onRecordingChanged: function (on) { row.recordingChanged(on) }
            }
            IconButton {
                iconName: "restart_alt"
                tip: qsTr("Reset %1 to %2").arg(row.action.label || "").arg(row.dflt)
                enabled: row.dflt !== "" && row.chord !== row.dflt
                opacity: enabled ? 1 : 0.0
                onClicked: { row.resetRequested(row.action.id); row.announce(qsTr("%1 reset to default").arg(row.action.label || ""), false) }
            }
        }
    }
    Rectangle { visible: row.divider; anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 1; color: Theme.stroke }
}
