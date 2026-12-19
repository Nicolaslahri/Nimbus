import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// 28 px status pill used by BarShell. Always glyph + text (never colour alone).
// interactive=false renders a passive indicator that is skipped by Tab.
T.AbstractButton {
    id: control
    property string iconName: ""
    property string tone: "neutral"      // neutral accent success warning danger
    property bool interactive: true
    property string spoken: ""           // Accessible.name override
    property int maxTextWidth: 120
    readonly property color ink: tone === "neutral" ? Theme.textDim : Theme.tone(tone)
    implicitHeight: 28
    implicitWidth: row.implicitWidth + 20
    hoverEnabled: interactive
    focusPolicy: interactive ? Qt.StrongFocus : Qt.NoFocus
    Accessible.role: interactive ? Accessible.Button : Accessible.StaticText
    Accessible.name: spoken !== "" ? spoken : text
    background: Rectangle {
        radius: height / 2
        color: control.tone === "neutral"
            ? Qt.alpha(Theme.text, control.down ? 0.10 : control.hovered ? 0.06 : 0)
            : Theme.tint(control.ink, control.down ? 0.24 : 0.14)
        border.width: 1
        border.color: control.tone === "neutral" ? Theme.stroke : Theme.tint(control.ink, Theme.hc ? 1 : 0.45)
        Behavior on color { ColorAnimation { duration: Motion.fast } }
    }
    contentItem: Item {
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 4
            Icon { visible: control.iconName !== ""; name: control.iconName; size: 16; color: control.ink
                anchors.verticalCenter: parent.verticalCenter }
            Text {
                text: control.text
                width: Math.min(implicitWidth, control.maxTextWidth)
                elide: Text.ElideRight
                color: control.tone === "neutral" ? Theme.text : control.ink
                font: Type.font("caption")
                anchors.verticalCenter: parent.verticalCenter
                renderType: Text.NativeRendering
                Accessible.ignored: true
            }
        }
    }
    FocusRing { target: control; radius: 14 }
    HoverHandler { cursorShape: Qt.PointingHandCursor; enabled: control.interactive }
    T.ToolTip.visible: interactive && hovered && spoken !== "" && !down
    T.ToolTip.text: spoken
    T.ToolTip.delay: 500
    Keys.onReturnPressed: if (interactive) clicked()
}
