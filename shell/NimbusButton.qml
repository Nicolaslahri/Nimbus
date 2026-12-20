import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Button {
    id: control
    required property var ui
    property string symbol
    property string fallback
    property string hint
    property bool selected: false
    property bool floating: false
    property bool primary: false
    property bool ring: false     // round, dark, with a thin ring and icon in the accent colour (the bar's main button)
    // guarded: for a switch-off control (Camera off). It answers only a deliberate press: a mouse click, or Space while it
    // has been Tab-focused. Enter and Return go to whatever card is waiting for them, and nothing can click it in the first
    // 0.7 s after it appears (a double click on the control that sat in its place, or a held key).
    property bool guarded: false
    property bool armed: !guarded
    property color accent: ui.cyan
    property int iconSize: 18
    readonly property bool symbols: ui.iconFont   // asked once by the root: Qt.fontFamilies() lists every font
    hoverEnabled: true
    implicitWidth: Math.max(Math.round(32 * ui.fs), contentItem.implicitWidth + 20)
    implicitHeight: Math.round(32 * ui.fs)
    padding: 6
    // Reachable with Tab (not by mouse, so clicking never pulls focus out of the text field); Enter/Return press it
    // like Space does. Esc is left to the parent card or bar.
    focusPolicy: Qt.TabFocus
    Accessible.role: Accessible.Button
    Accessible.name: hint || text
    Accessible.description: hint && text && hint !== text ? hint : ""
    Keys.onReturnPressed: event => { if (guarded) event.accepted = false; else if (enabled && !event.isAutoRepeat) clicked() }
    Keys.onEnterPressed: event => { if (guarded) event.accepted = false; else if (enabled && !event.isAutoRepeat) clicked() }
    onVisibleChanged: { if (guarded) { armed = false; if (visible) armTimer.restart() } }
    Component.onCompleted: if (guarded && visible) armTimer.restart()
    Timer { id: armTimer; interval: 700; onTriggered: control.armed = true }
    ToolTip.visible: hovered && hint !== "" && !down
    ToolTip.delay: 550
    ToolTip.text: hint
    scale: down ? 0.96 : 1
    Behavior on scale { NumberAnimation { duration: 90 } }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    background: Rectangle {
        radius: control.primary || control.floating || control.ring ? height / 2 : 10
        color: control.ring ? Qt.alpha(control.accent, control.hovered ? 0.22 : 0.10)
             : control.primary ? (control.hovered ? Qt.lighter(control.accent, 1.1) : control.accent)
             : control.floating ? (control.hovered ? "#283950" : "#eb0b1424")
             : control.selected ? Qt.alpha(control.accent, control.hovered ? 0.22 : 0.13)
             : control.hovered ? "#19ffffff" : "transparent"
        border.width: control.visualFocus ? (control.ui.hc ? 3 : 2) : (control.ui.hc || control.ring ? 1 : 0)
        border.color: control.visualFocus ? control.ui.ink : control.ui.hc ? control.ui.dim : control.floating ? Qt.alpha(control.accent,.4) : control.ring ? Qt.alpha(control.accent, .5) : "transparent"
        Behavior on color { ColorAnimation { duration: 120 } }
        Behavior on border.color { ColorAnimation { duration: 120 } }
    }
    contentItem: Item {
        implicitWidth: row.implicitWidth
        RowLayout {
            id: row
            anchors.centerIn: parent
            width: Math.min(implicitWidth, parent.width)
            spacing: 6
            readonly property color ink: control.ring ? (control.ui.hc ? control.ui.ink : control.accent) : control.primary ? "#121929" : control.selected ? control.accent
                                      : control.hovered || control.text ? control.ui.ink : control.ui.dim
            Text {
                visible: text !== ""
                text: control.symbols ? control.symbol : control.fallback
                font.family: control.symbols ? "Material Symbols Rounded" : control.ui.sans
                font.pixelSize: Math.round(control.iconSize * control.ui.fs)
                color: row.ink
            }
            Text {
                visible: text !== ""
                text: control.text
                textFormat: Text.PlainText
                Layout.fillWidth: true
                elide: Text.ElideRight
                font.family: control.ui.sans
                font.pixelSize: Math.round(13 * control.ui.fs)
                font.weight: Font.Medium
                color: row.ink
            }
        }
    }
}
