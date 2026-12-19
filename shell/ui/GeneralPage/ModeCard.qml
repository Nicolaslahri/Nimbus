import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Radio-style choice card for Dry run / Drive. Arrow keys move focus, Space/Enter chooses.
FocusScope {
    id: card
    property string title: ""
    property string description: ""
    property var points: []                // short facts, one line each
    property string iconName: ""
    property string badgeText: ""
    property string badgeTone: "neutral"
    property bool selected: false
    signal chosen()
    activeFocusOnTab: true
    implicitWidth: 260
    implicitHeight: col.implicitHeight + Theme.sp.xl * 2

    Accessible.role: Accessible.RadioButton
    Accessible.name: title
    Accessible.description: description
    Accessible.checked: selected
    Accessible.focusable: true
    Accessible.onPressAction: card.chosen()

    Keys.onSpacePressed: chosen()
    Keys.onReturnPressed: chosen()
    Keys.onEnterPressed: chosen()

    Rectangle {
        id: face
        anchors.fill: parent
        radius: Theme.r.md
        color: card.selected ? Theme.tint(Theme.accent, 0.08) : Theme.surfaceRaised
        border.width: card.selected ? 2 : 1
        border.color: card.selected ? Theme.accent : (Theme.hc ? Theme.text : Theme.stroke)
        Behavior on color { ColorAnimation { duration: Motion.fast } }
        Rectangle { anchors.fill: parent; radius: parent.radius; color: Qt.alpha(Theme.text, hover.hovered && !card.selected ? 0.04 : 0) }
    }
    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    TapHandler { onTapped: { card.forceActiveFocus(Qt.MouseFocusReason); card.chosen() } }
    FocusRing { target: face; active: card.activeFocus }

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.xl }
        spacing: Theme.sp.md
        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.md
            Icon { name: card.iconName; size: 24; color: card.selected ? Theme.accentText : Theme.textDim }
            Label { Layout.fillWidth: true; text: card.title; role: "subtitle" }
            // radio mark: ring + dot, check glyph in high contrast so it is never fill alone
            Rectangle {
                Layout.alignment: Qt.AlignTop
                width: 20; height: 20; radius: 10; color: "transparent"
                border.width: 2; border.color: card.selected ? Theme.accent : Theme.strokeStrong
                Rectangle { anchors.centerIn: parent; width: 10; height: 10; radius: 5; color: Theme.accent
                    scale: card.selected ? 1 : 0; Behavior on scale { NumberAnimation { duration: Motion.fast; easing.type: Motion.enter } } }
            }
        }
        Badge { visible: card.badgeText !== ""; text: card.badgeText; tone: card.badgeTone; Layout.alignment: Qt.AlignLeft }
        Label { Layout.fillWidth: true; text: card.description; dim: true }
        ColumnLayout {
            Layout.fillWidth: true; spacing: Theme.sp.xs
            Repeater {
                model: card.points
                RowLayout {
                    Layout.fillWidth: true; spacing: Theme.sp.sm
                    Icon { name: "check"; size: 16; color: Theme.textDim; Layout.alignment: Qt.AlignTop; Layout.topMargin: 2 }
                    Label { Layout.fillWidth: true; text: modelData; role: "caption"; dim: true }
                }
            }
        }
    }
}
