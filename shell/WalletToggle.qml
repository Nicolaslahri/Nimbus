import QtQuick
import QtQuick.Controls.Basic

// The Nimbus switch (same as the Preference toggle in AssistantPanel): 42x24 track, 18 px thumb, cyan when on.
// `accent` recolours the on state; the wallet uses the caution amber for the weaker options.
Switch {
    id: control
    required property var ui
    property color accent: ui.cyan
    hoverEnabled: true
    padding: 0
    spacing: 0
    implicitWidth: 42
    implicitHeight: 24
    contentItem: Item {}
    indicator: Rectangle {
        x: 0; y: (control.height - height) / 2
        implicitWidth: 42; implicitHeight: 24; radius: 12
        color: control.checked ? control.accent : "#46495d"
        border.width: control.visualFocus ? 2 : 0
        border.color: control.ui.ink
        opacity: control.enabled ? 1 : 0.45
        Behavior on color { ColorAnimation { duration: 160 } }
        Rectangle {
            y: 3; width: 18; height: 18; radius: 9
            x: control.checked ? 21 : 3
            color: control.checked ? "#161a2c" : control.ui.ink
            Behavior on x { NumberAnimation { duration: 210; easing.type: Easing.OutCubic } }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
