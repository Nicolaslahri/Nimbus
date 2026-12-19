import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// 4 px track, 16 px knob. Left/Right = step, PageUp/PageDown = x10, Home/End. Value tooltip while active.
T.Slider {
    id: control
    property string label: ""
    property string unit: ""
    property int ticks: 0                 // number of tick marks (0 = none)
    function format(v) { return Math.round(v * 100) / 100 + unit }
    implicitWidth: 200
    implicitHeight: Math.max(24, Theme.hit)
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    Accessible.role: Accessible.Slider
    Accessible.name: label
    Accessible.description: format(value)

    Keys.onPressed: function (e) {
        var big = (stepSize > 0 ? stepSize : (to - from) * 0.1) * 10
        if (e.key === Qt.Key_PageUp) { value = Math.min(to, value + big); e.accepted = true; moved() }
        else if (e.key === Qt.Key_PageDown) { value = Math.max(from, value - big); e.accepted = true; moved() }
    }
    background: Item {
        x: control.leftPadding + 8
        y: control.topPadding + (control.availableHeight - height) / 2
        width: control.availableWidth - 16
        height: 4
        Rectangle { anchors.fill: parent; radius: 2; color: Theme.surfaceRaised
            border.width: 1; border.color: Theme.hc ? Theme.text : Theme.strokeStrong }
        Rectangle { width: control.visualPosition * parent.width; height: parent.height; radius: 2; color: Theme.accentFill }
        Repeater {
            model: control.ticks
            Rectangle {
                required property int index
                x: control.ticks > 1 ? index * (parent.width - 1) / (control.ticks - 1) : 0
                y: 8; width: 1; height: 5
                color: Theme.strokeStrong
            }
        }
    }
    handle: Rectangle {
        x: control.leftPadding + control.visualPosition * (control.availableWidth - 16)
        y: control.topPadding + (control.availableHeight - height) / 2
        width: 16; height: 16; radius: 8
        color: Theme.accentFill
        border.width: 2; border.color: Theme.bg
        scale: control.pressed && !Motion.reduced ? 1.12 : 1
        Behavior on scale { NumberAnimation { duration: Motion.fast } }
        Rectangle {
            visible: control.visualFocus
            anchors.centerIn: parent
            width: 16 + 2 * (2 + Theme.focusW); height: width; radius: width / 2
            color: "transparent"; border.width: Theme.focusW; border.color: Theme.focusRing
        }
        Rectangle {
            visible: control.pressed || control.visualFocus
            y: -height - 6
            anchors.horizontalCenter: parent.horizontalCenter
            width: tipText.implicitWidth + 16; height: 24; radius: Theme.r.xs
            color: Theme.surfaceRaised; border.width: 1; border.color: Theme.strokeStrong
            Text { id: tipText; anchors.centerIn: parent; text: control.format(control.value); color: Theme.text
                font: Type.font("caption"); Accessible.ignored: true }
        }
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: control.enabled }
}
