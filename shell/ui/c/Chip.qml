import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// 28 px pill. Selected = accent outline + check glyph (never fill alone). `removable` adds a close button.
T.AbstractButton {
    id: control
    property string iconName: ""
    property bool removable: false
    property bool inGroup: false
    signal removed()
    checkable: true
    implicitHeight: 28
    implicitWidth: row.implicitWidth + 20
    hoverEnabled: true
    focusPolicy: inGroup ? Qt.NoFocus : Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    Accessible.role: inGroup ? Accessible.RadioButton : Accessible.CheckBox
    Accessible.name: text
    Accessible.checked: checked
    background: Rectangle {
        radius: height / 2
        color: control.checked ? Theme.tint(Theme.accent, 0.14) : Qt.alpha(Theme.text, control.down ? 0.10 : control.hovered ? 0.06 : 0)
        border.width: control.checked ? 2 : 1
        border.color: control.checked ? Theme.accent : Theme.strokeStrong
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }
    contentItem: Item {
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 4
            Icon { visible: control.checked; name: "check"; size: 16; color: Theme.accentText; anchors.verticalCenter: parent.verticalCenter }
            Icon { visible: !control.checked && control.iconName !== ""; name: control.iconName; size: 16; color: Theme.textDim; anchors.verticalCenter: parent.verticalCenter }
            Text { text: control.text; color: control.checked ? Theme.accentText : Theme.text; font: Type.font("caption")
                anchors.verticalCenter: parent.verticalCenter; renderType: Text.NativeRendering; Accessible.ignored: true }
            Icon { id: x; visible: control.removable; name: "close"; size: 16; color: Theme.textDim; anchors.verticalCenter: parent.verticalCenter
                TapHandler { onTapped: control.removed() } }
        }
    }
    FocusRing { target: control; radius: 14 }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    Keys.onDeletePressed: if (removable) removed()
}
