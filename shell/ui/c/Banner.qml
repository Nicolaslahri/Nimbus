import QtQuick
import QtQuick.Layouts
import ".."

// Inline InfoBar. severity: info success warning danger. Glyph + text + colour, never colour alone.
Rectangle {
    id: root
    property string severity: "info"
    property string title: ""
    property string text: ""
    property string actionText: ""
    property bool dismissible: false
    signal action()
    signal dismissed()
    readonly property color ink: severity === "success" ? Theme.success : severity === "warning" ? Theme.warning
        : severity === "danger" ? Theme.danger : Theme.accentText
    readonly property string glyph: severity === "success" ? "check_circle" : severity === "warning" ? "warning"
        : severity === "danger" ? "error" : "info"
    implicitWidth: 360
    implicitHeight: row.implicitHeight + 24
    radius: Theme.r.sm
    color: Theme.tint(ink, 0.12)
    border.width: 1
    border.color: Theme.hc ? Theme.text : Theme.tint(ink, 0.5)
    Accessible.role: severity === "danger" || severity === "warning" ? Accessible.AlertMessage : Accessible.Notification
    Accessible.name: title !== "" ? title : text
    Accessible.description: title !== "" ? text : ""
    RowLayout {
        id: row
        anchors.fill: parent; anchors.margins: 12
        spacing: 12
        Icon { name: root.glyph; size: 20; color: root.ink; Layout.alignment: Qt.AlignTop }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 2
            Label { visible: root.title !== ""; Layout.fillWidth: true; text: root.title; role: "bodyStrong" }
            Label { visible: root.text !== ""; Layout.fillWidth: true; text: root.text; dim: root.title !== "" }
        }
        Button { visible: root.actionText !== ""; text: root.actionText; variant: "secondary"; Layout.alignment: Qt.AlignTop; onClicked: root.action() }
        IconButton { visible: root.dismissible; iconName: "close"; tip: qsTr("Dismiss"); Layout.alignment: Qt.AlignTop; onClicked: root.dismissed() }
    }
}
