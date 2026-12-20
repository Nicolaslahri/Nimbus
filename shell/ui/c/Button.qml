import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// variant: primary | secondary | subtle | danger | dangerSolid (final step inside Confirm only)
T.Button {
    id: control
    property string variant: "secondary"
    property bool large: false
    property string iconName: ""
    property bool busy: false
    property string reason: ""            // tooltip when disabled
    // guarded: a switch-off control (Camera off). Mouse click, or Space once Tab-focused; Enter/Return are left to whatever
    // card wants them, and it cannot be clicked in the first 0.7 s after it appears (a double click on the control that
    // sat in its place). The caller checks `armed` in onClicked.
    property bool guarded: false
    property bool armed: !guarded
    readonly property bool solid: variant === "primary" || variant === "dangerSolid"
    readonly property color ink: !enabled ? Theme.textDim
        : variant === "primary" ? Theme.textOnAccent
        : variant === "dangerSolid" ? Theme.textOnDanger
        : variant === "danger" ? Theme.danger
        : variant === "subtle" ? Theme.text : Theme.text
    readonly property color fill: variant === "primary" ? Theme.accentFill
        : variant === "dangerSolid" ? Theme.danger
        : variant === "secondary" || variant === "danger" ? Theme.surfaceRaised : "transparent"

    implicitHeight: large ? Math.max(40, Theme.hit) : Theme.hit
    implicitWidth: Math.max(implicitHeight, contentItem.implicitWidth + leftPadding + rightPadding)
    leftPadding: iconName !== "" && text === "" ? 0 : 14
    rightPadding: leftPadding
    hoverEnabled: true
    focusPolicy: guarded ? Qt.TabFocus : Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    scale: down && !Motion.reduced ? Motion.pressScale : 1
    Behavior on scale { NumberAnimation { duration: Motion.fast; easing.type: Motion.enter } }
    Accessible.role: Accessible.Button
    Accessible.name: text !== "" ? text : iconName
    Accessible.description: reason

    background: Rectangle {
        radius: Theme.r.sm
        color: control.fill
        border.width: control.variant === "secondary" || control.variant === "danger" || Theme.hc ? 1 : 0
        border.color: Theme.hc ? Theme.text : control.variant === "danger" ? Theme.tint(Theme.danger, 0.5) : Theme.stroke
        Rectangle {
            anchors.fill: parent; radius: parent.radius
            color: control.solid ? Qt.alpha(control.ink, control.down ? 0.16 : control.hovered && control.enabled ? 0.10 : 0)
                                 : Qt.alpha(Theme.text, control.down ? 0.10 : control.hovered && control.enabled ? 0.06 : 0)
            Behavior on color { ColorAnimation { duration: Motion.fast } }
        }
    }
    contentItem: Item {
        implicitWidth: row.implicitWidth
        implicitHeight: row.implicitHeight
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 8
            opacity: control.busy ? 0 : 1
            Icon { visible: control.iconName !== ""; name: control.iconName; size: 20; color: control.ink; anchors.verticalCenter: parent.verticalCenter }
            Text {
                visible: control.text !== ""
                text: control.text
                color: control.ink
                font: Type.font("bodyStrong")
                anchors.verticalCenter: parent.verticalCenter
                renderType: Text.NativeRendering
                Accessible.ignored: true
            }
        }
        Spinner { visible: control.busy; anchors.centerIn: parent; color: control.ink; size: 16 }
    }
    FocusRing { target: control }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: control.enabled }
    T.ToolTip.visible: !enabled && reason !== "" && hovered
    T.ToolTip.text: reason
    T.ToolTip.delay: 400
    Keys.onReturnPressed: event => { if (guarded) event.accepted = false; else if (enabled && !busy && !event.isAutoRepeat) clicked() }
    Keys.onEnterPressed: event => { if (guarded) event.accepted = false; else if (enabled && !busy && !event.isAutoRepeat) clicked() }
    onVisibleChanged: { if (guarded) { armed = false; if (visible) armTimer.restart() } }
    Component.onCompleted: if (guarded && visible) armTimer.restart()
    Timer { id: armTimer; interval: 700; onTriggered: control.armed = true }
}
