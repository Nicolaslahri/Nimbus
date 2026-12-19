import QtQuick
import QtQuick.Layouts
import ".."

// Icon, one-line title, one-line help, one primary action. Required for every list surface.
ColumnLayout {
    id: root
    property string icon: "info"
    property string title: ""
    property string help: ""
    property string actionText: ""
    signal action()
    spacing: 8
    implicitWidth: 320
    Accessible.role: Accessible.Grouping
    Accessible.name: title
    Accessible.description: help
    Icon { name: root.icon; size: 24; color: Theme.textFaint; Layout.alignment: Qt.AlignHCenter; scale: 1.33 }
    Label { text: root.title; role: "bodyStrong"; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; Layout.topMargin: 4 }
    Label { visible: root.help !== ""; text: root.help; dim: true; role: "caption"; Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter }
    Button { visible: root.actionText !== ""; text: root.actionText; variant: "primary"; Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 8; onClicked: root.action() }
}
