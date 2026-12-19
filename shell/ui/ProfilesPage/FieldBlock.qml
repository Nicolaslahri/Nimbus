import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// One editable profile field. When `canInherit`, a "Custom" switch decides whether this profile sets the field or
// takes it from the default profile; while inheriting, the inherited value is shown as text and the editor is hidden.
ColumnLayout {
    id: root
    property string title: ""
    property string description: ""
    property bool canInherit: true
    property bool overridden: true
    property string inheritedText: ""
    property bool readOnly: false
    default property alias editor: slot.data
    signal overrideToggled(bool on)

    spacing: Theme.sp.sm
    Accessible.role: Accessible.Grouping
    Accessible.name: title
    Accessible.description: description

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.sp.md
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 2
            Label { Layout.fillWidth: true; text: root.title; role: "bodyStrong" }
            Label { visible: root.description !== ""; Layout.fillWidth: true; text: root.description; role: "caption"; dim: true }
        }
        Toggle {
            visible: root.canInherit
            enabled: !root.readOnly
            label: qsTr("Custom")
            Accessible.name: qsTr("Custom value for %1").arg(root.title)
            checked: root.overridden
            onToggled: root.overrideToggled(checked)
        }
    }
    // inherited state: plain text with a link glyph, never an empty-looking control
    RowLayout {
        visible: root.canInherit && !root.overridden
        Layout.fillWidth: true
        spacing: Theme.sp.sm
        Icon { name: "sync"; size: 16; color: Theme.textFaint }
        Label {
            Layout.fillWidth: true
            text: qsTr("Same as default: %1").arg(root.inheritedText)
            role: "caption"; faint: true
        }
    }
    ColumnLayout {
        id: slot
        visible: !root.canInherit || root.overridden
        enabled: !root.readOnly
        Layout.fillWidth: true
        spacing: Theme.sp.sm
    }
    Rectangle {
        Layout.fillWidth: true; Layout.topMargin: Theme.sp.sm
        height: 1; color: Theme.hc ? Theme.text : Theme.stroke; opacity: 0.6
        Accessible.ignored: true
    }
}
