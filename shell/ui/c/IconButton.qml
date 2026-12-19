import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// 32 px icon-only button. `tip` is both the tooltip and the Accessible.name.
T.Button {
    id: control
    property string iconName: ""
    property string tip: ""
    property bool selected: false
    property string tone: "neutral"       // neutral | danger | accent
    readonly property color ink: !enabled ? Theme.textDim : selected ? Theme.accentText
        : tone === "danger" ? Theme.danger : tone === "accent" ? Theme.accentText : Theme.textDim
    implicitWidth: Theme.hit
    implicitHeight: Theme.hit
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    scale: down && !Motion.reduced ? Motion.pressScale : 1
    Behavior on scale { NumberAnimation { duration: Motion.fast } }
    Accessible.role: Accessible.Button
    Accessible.name: tip
    background: Rectangle {
        radius: Theme.r.sm
        color: control.selected ? Theme.tint(Theme.accent, 0.16)
            : Qt.alpha(Theme.text, control.down ? 0.10 : control.hovered && control.enabled ? 0.06 : 0)
        border.width: Theme.hc ? 1 : 0
        border.color: Theme.text
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }
    contentItem: Item { Icon { anchors.centerIn: parent; name: control.iconName; size: 20; color: control.ink } }
    FocusRing { target: control }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: control.enabled }
    T.ToolTip.visible: hovered && tip !== "" && !down
    T.ToolTip.text: tip
    T.ToolTip.delay: 500
    Keys.onReturnPressed: if (enabled) clicked()
}
