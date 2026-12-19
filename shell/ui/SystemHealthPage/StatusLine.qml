import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Name + state Badge. state: ok | wait | bad | unknown. Glyph and text carry the state, colour only reinforces.
Item {
    id: root
    property string title: ""
    property string detail: ""
    property string state: "unknown"
    property string stateText: ""
    property bool last: false
    implicitWidth: 320
    implicitHeight: Math.max(Theme.rowH + 8, row.implicitHeight + Theme.sp.md * 2)
    Accessible.role: Accessible.ListItem
    Accessible.name: title + ": " + stateText
    Accessible.description: detail
    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: Theme.sp.lg; anchors.rightMargin: Theme.sp.lg
        spacing: Theme.sp.md
        ColumnLayout {
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 2
            Label { Layout.fillWidth: true; text: root.title; Accessible.ignored: true }
            Label { visible: root.detail !== ""; Layout.fillWidth: true; text: root.detail; role: "caption"; dim: true; Accessible.ignored: true }
        }
        Badge {
            text: root.stateText
            icon: root.state === "ok" ? "check_circle" : root.state === "bad" ? "error" : root.state === "wait" ? "hourglass_empty" : "info"
            tone: root.state === "ok" ? "success" : root.state === "bad" ? "danger" : root.state === "wait" ? "warning" : "neutral"
        }
    }
    Rectangle {
        visible: !root.last
        anchors.bottom: parent.bottom
        x: Theme.sp.lg; width: parent.width - Theme.sp.lg * 2; height: 1
        color: Theme.hc ? Theme.text : Theme.stroke
    }
}
