import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One request held while offline. Run now (tasks) or Send (messages), and Drop.
Item {
    id: root
    property string text: ""
    property string kind: "task"           // task | message
    property bool offline: false
    property bool last: false
    property int pos: 0
    property int count: 0
    signal run()
    signal send()
    signal drop()
    implicitWidth: 320
    implicitHeight: Math.max(Theme.rowH + 8, row.implicitHeight + Theme.sp.md * 2)
    Accessible.role: Accessible.ListItem
    Accessible.name: text
    Accessible.description: qsTr("%1 of %2").arg(pos + 1).arg(count)
    RowLayout {
        id: row
        anchors.fill: parent
        anchors.leftMargin: Theme.sp.lg; anchors.rightMargin: Theme.sp.md
        spacing: Theme.sp.md
        Icon { Layout.alignment: Qt.AlignVCenter; name: root.kind === "message" ? "upload" : "schedule"; size: 20; color: Theme.textDim }
        Label { Layout.fillWidth: true; text: root.text; maximumLineCount: 2; elide: Text.ElideRight; Accessible.ignored: true }
        Button {
            visible: root.kind !== "message"
            text: qsTr("Run now"); iconName: "play_arrow"; variant: "secondary"
            enabled: !root.offline; reason: qsTr("Needs the internet")
            Accessible.name: qsTr("Run now: %1").arg(root.text)
            onClicked: root.run()
        }
        Button {
            visible: root.kind === "message"
            text: qsTr("Send"); iconName: "upload"; variant: "secondary"
            enabled: !root.offline; reason: qsTr("Needs the internet")
            Accessible.name: qsTr("Send: %1").arg(root.text)
            onClicked: root.send()
        }
        IconButton { iconName: "close"; tip: qsTr("Drop"); Accessible.name: qsTr("Drop: %1").arg(root.text); onClicked: root.drop() }
    }
    Rectangle {
        visible: !root.last
        anchors.bottom: parent.bottom
        x: Theme.sp.lg; width: parent.width - Theme.sp.lg * 2; height: 1
        color: Theme.hc ? Theme.text : Theme.stroke
    }
}
