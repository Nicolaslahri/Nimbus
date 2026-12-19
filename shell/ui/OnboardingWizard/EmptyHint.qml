import QtQuick
import QtQuick.Layouts

// An empty list, said kindly: icon 32 dim, one title line, one help line, one action.
//
//   EmptyHint { kind: "no_servers"; onAction: (cmd) => host.run(cmd) }
//   EmptyHint { iconName: "history"; title: "..."; help: "..."; actionText: "..."; onAction: ... }
//
// `kind` pulls everything from Copy.empty; any property set explicitly wins over it.
ColumnLayout {
    id: root
    property string kind: ""
    property string iconName: ""
    property string title: ""
    property string help: ""
    property string actionText: ""
    property string command: ""
    signal action(string command)

    readonly property var entry: kind !== "" ? Copy.emptyState(kind) : ({})
    readonly property string iconShown: iconName !== "" ? iconName : (entry.icon || "")
    readonly property string titleShown: title !== "" ? title : (entry.title || "")
    readonly property string helpShown: help !== "" ? help : (entry.help || "")
    readonly property string actionShown: actionText !== "" ? actionText : (entry.action || "")
    readonly property string commandShown: command !== "" ? command : (entry.command || "")

    implicitWidth: 360
    spacing: 4
    Accessible.role: Accessible.Grouping
    Accessible.name: titleShown
    Accessible.description: helpShown

    Glyph {
        Layout.alignment: Qt.AlignHCenter
        visible: root.iconShown !== ""
        name: root.iconShown
        size: 32
        color: Look.dim
        opacity: 0.8
    }
    Txt {
        Layout.fillWidth: true
        Layout.topMargin: 4
        horizontalAlignment: Text.AlignHCenter
        role: "step"
        text: root.titleShown
    }
    Txt {
        Layout.fillWidth: true
        visible: root.helpShown !== ""
        horizontalAlignment: Text.AlignHCenter
        role: "detail"
        text: root.helpShown
    }
    Btn {
        Layout.alignment: Qt.AlignHCenter
        Layout.topMargin: 8
        visible: root.actionShown !== ""
        text: root.actionShown
        selected: true
        onClicked: root.action(root.commandShown)
    }
}
