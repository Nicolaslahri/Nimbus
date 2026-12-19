import QtQuick

// Shared keyboard focus ring: shown only for Tab/Backtab focus (Control.visualFocus).
// Usage: FocusRing { target: control; radius: control.background.radius }
Rectangle {
    id: ring
    property Item target
    property bool active: target ? (target.visualFocus === true) : false
    property real gap: 2
    visible: active
    anchors.fill: target
    anchors.margins: -(gap + Theme.focusW)
    color: "transparent"
    border.width: Theme.focusW
    border.color: Theme.focusRing
    radius: (target && target.radius !== undefined ? target.radius : 6) + gap + Theme.focusW
    z: 100
    Accessible.ignored: true
}
