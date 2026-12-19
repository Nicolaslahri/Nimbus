import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// One gallery tile: preview, name, one-line description, an on/off Toggle and a Set up button that opens the
// widget's settings inside the tile. Tab order: Toggle, Set up, then the fields.
Rectangle {
    id: root
    property var widget: ({})
    property string title: ""
    property string description: ""
    property bool editing: false
    signal setEnabled(bool on)
    signal toggleEditing()
    signal configEdited(var cfg)

    readonly property bool on: !!(widget && widget.enabled)
    implicitHeight: col.implicitHeight + Theme.sp.lg * 2
    implicitWidth: 240
    radius: Theme.r.md
    color: Theme.surface
    border.width: 1
    border.color: on ? Theme.accent : Theme.stroke
    Behavior on border.color { ColorAnimation { duration: Motion.base } }
    Accessible.role: Accessible.Grouping
    Accessible.name: title
    Accessible.description: on ? qsTr("On the desktop") : qsTr("Off")

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.lg }
        spacing: Theme.sp.md

        WidgetPreview {
            Layout.fillWidth: true
            Layout.preferredHeight: 104
            type: root.widget.type || ""
            dimmed: !root.on
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            ColumnLayout {
                Layout.fillWidth: true; spacing: 2
                Label { Layout.fillWidth: true; text: root.title; role: "bodyStrong"; elide: Text.ElideRight; maximumLineCount: 2
                    wrapMode: Text.Wrap }
                Label { Layout.fillWidth: true; visible: text !== ""; text: root.description; role: "caption"; dim: true
                    maximumLineCount: 2; elide: Text.ElideRight }
            }
            Toggle {
                id: sw
                Layout.alignment: Qt.AlignTop
                implicitWidth: 40
                Binding on checked { value: root.on }
                Accessible.name: qsTr("%1 on the desktop").arg(root.title)
                onToggled: root.setEnabled(checked)
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Button {
                text: root.editing ? qsTr("Done") : qsTr("Set up")
                iconName: root.editing ? "check" : "tune"
                variant: "subtle"
                Accessible.name: root.editing ? qsTr("Close %1 settings").arg(root.title) : qsTr("Set up %1").arg(root.title)
                onClicked: root.toggleEditing()
            }
            Item { Layout.fillWidth: true }
        }
        Rectangle { visible: root.editing; Layout.fillWidth: true; height: 1; color: Theme.stroke }
        ConfigEditor {
            visible: root.editing
            Layout.fillWidth: true
            widget: root.widget
            onEdited: function (cfg) { root.configEdited(cfg) }
        }
    }
}
