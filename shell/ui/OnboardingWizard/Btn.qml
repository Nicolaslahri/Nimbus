import QtQuick
import QtQuick.Controls.Basic as T

// The only button: the NimbusButton look. Quiet (default), selected (tinted chip), primary (solid accent pill),
// danger (accent: Look.danger), icon-only (no text, set `hint`). One primary per screen.
T.AbstractButton {
    id: control
    property string iconName: ""
    property bool primary: false
    property bool selected: false
    property bool danger: false
    property bool busy: false
    property string hint: ""                       // accessible name and tooltip for icon-only buttons
    property color accent: danger ? Look.danger : Look.cyan
    property int iconSize: 18

    readonly property bool iconOnly: text === "" && iconName !== ""
    readonly property color ink: primary ? Look.onAccent : selected ? accent
        : (hovered || text !== "") ? Look.ink : Look.dim
    readonly property bool showFocus: visualFocus

    implicitHeight: Math.max(Look.buttonH, row.implicitHeight + 14)         // grows with the text size
    implicitWidth: Math.max(implicitHeight, row.implicitWidth + (iconOnly ? 0 : 28))
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    activeFocusOnTab: true
    scale: down ? Look.pressScale : 1
    Behavior on scale { NumberAnimation { duration: Look.press } }
    Accessible.role: Accessible.Button
    Accessible.name: hint !== "" ? hint : text
    Accessible.focusable: true
    Accessible.onPressAction: control.clicked()

    // Return and Enter press the focused button (Space is built in).
    Keys.onReturnPressed: function (e) { if (!busy) clicked(); e.accepted = true }
    Keys.onEnterPressed: function (e) { if (!busy) clicked(); e.accepted = true }

    HoverHandler { cursorShape: Qt.PointingHandCursor }
    T.ToolTip.visible: hint !== "" && hovered && !down
    T.ToolTip.text: hint
    T.ToolTip.delay: 550

    background: Rectangle {
        radius: control.primary ? height / 2 : Look.rButton
        color: control.primary ? (control.hovered ? Qt.lighter(control.accent, 1.1) : control.accent)
             : control.selected ? Qt.alpha(control.accent, control.hovered ? 0.22 : 0.13)
             : control.hovered ? Look.hover : "transparent"
        border.width: control.showFocus ? 1 : 0
        border.color: Look.ink
        Behavior on color { ColorAnimation { duration: Look.hoverMs } }
    }
    contentItem: Item {
        implicitWidth: row.implicitWidth
        implicitHeight: row.implicitHeight
        Row {
            id: row
            anchors.centerIn: parent
            spacing: 6
            Glyph {
                visible: control.iconName !== "" || control.busy
                anchors.verticalCenter: parent.verticalCenter
                name: control.busy ? "progress_activity" : control.iconName
                size: control.iconSize
                color: control.ink
                RotationAnimator on rotation {
                    from: 0; to: 360; duration: 900; loops: Animation.Infinite
                    running: control.busy && !Look.reducedMotion && control.visible
                }
            }
            Text {
                visible: control.text !== ""
                anchors.verticalCenter: parent.verticalCenter
                text: control.text
                color: control.ink
                font.family: Look.sans
                font.pixelSize: Look.sizeButton
                font.weight: Font.Medium
                renderType: Text.NativeRendering
                Accessible.ignored: true
            }
        }
    }
}
