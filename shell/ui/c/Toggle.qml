import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// Switch 40x22. Off track uses strokeStrong (>=3:1). Name carries no On/Off suffix.
T.Switch {
    id: control
    property string label: ""
    implicitWidth: Math.max(40, contentItem.implicitWidth + 40 + (label !== "" ? 10 : 0))
    implicitHeight: Math.max(22, Theme.hit)
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    Accessible.name: label !== "" ? label : text
    indicator: Rectangle {
        x: control.mirrored ? control.width - width : 0
        y: (control.height - height) / 2
        width: 40; height: 22; radius: 11
        color: control.checked ? Theme.accentFill : "transparent"
        border.width: 2
        border.color: control.checked ? Theme.accentFill : Theme.strokeStrong
        Behavior on color { ColorAnimation { duration: Motion.base } }
        Rectangle {
            id: knob
            width: control.checked ? 14 : 12; height: width; radius: width / 2
            anchors.verticalCenter: parent.verticalCenter
            x: control.checked ? parent.width - width - 6 : 5
            color: control.checked ? Theme.textOnAccent : Theme.strokeStrong
            Behavior on x { NumberAnimation { duration: Motion.fast; easing.type: Motion.enter } }
            Behavior on width { NumberAnimation { duration: Motion.fast } }
            // never colour alone: a tick inside the knob when on
            Icon { anchors.centerIn: parent; name: "check"; size: 16; color: Theme.accentFill
                visible: control.checked && Theme.hc; scale: 0.7 }
        }
        FocusRing { target: control.indicator; active: control.visualFocus }
    }
    contentItem: Text {
        leftPadding: control.indicator.width + 10
        text: control.label !== "" ? control.label : control.text
        color: Theme.text
        font: Type.font("body")
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        renderType: Text.NativeRendering
        Accessible.ignored: true
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: control.enabled }
}
