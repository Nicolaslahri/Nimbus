import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Read-only line: status glyph, title, detail, optional trailing keys or action.
Item {
    id: root
    property string title: ""
    property string detail: ""
    property string status: "ok"          // ok | warn | fail | off | info
    property string iconName: ""          // overrides the status glyph
    property var keys: []
    property string fixText: ""
    property bool divider: true
    signal fix()
    readonly property string glyph: iconName !== "" ? iconName : status === "ok" ? "check_circle" : status === "fail" ? "error"
        : status === "warn" ? "warning" : status === "off" ? "remove" : "info"
    readonly property color ink: status === "ok" ? Theme.success : status === "fail" ? Theme.danger
        : status === "warn" ? Theme.warning : status === "off" ? Theme.textFaint : Theme.textDim
    readonly property string statusWord: status === "ok" ? qsTr("OK") : status === "fail" ? qsTr("Problem")
        : status === "warn" ? qsTr("Warning") : status === "off" ? qsTr("Not needed") : ""
    implicitWidth: 400
    implicitHeight: Math.max(Theme.rowH, row.implicitHeight + Theme.sp.sm * 2)
    Accessible.role: Accessible.Grouping
    Accessible.name: (statusWord !== "" ? statusWord + ": " : "") + title
    Accessible.description: detail
    RowLayout {
        id: row
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter }
        spacing: Theme.sp.md
        Icon { name: root.glyph; size: 20; color: root.ink; Layout.alignment: Qt.AlignTop; Layout.topMargin: 2 }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 0
            Label { Layout.fillWidth: true; text: root.title; role: "bodyStrong"; color: root.status === "off" ? Theme.textFaint : Theme.text }
            Label { visible: root.detail !== ""; Layout.fillWidth: true; text: root.detail; role: "caption"; dim: true }
        }
        KeyCap { visible: root.keys.length > 0; keys: root.keys; Layout.alignment: Qt.AlignVCenter }
        Button { visible: root.fixText !== ""; text: root.fixText; Layout.alignment: Qt.AlignVCenter; onClicked: root.fix() }
    }
    Rectangle {
        visible: root.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1; color: Theme.stroke
    }
}
