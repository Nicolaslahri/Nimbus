import QtQuick
import QtQuick.Layouts

// One choice on the brain step. Radio semantics: the parent keeps exactly one selected. The body (default slot)
// is only shown while selected, so a screen shows one open card and two quiet ones.
FocusScope {
    id: root

    property string title: ""
    property string detail: ""
    property string iconName: "neurology"
    property string badge: ""             // "Recommended"
    property bool selected: false
    property bool done: false             // a real round trip succeeded on this card
    default property alias body: bodyCol.data

    signal chosen()

    implicitWidth: 400
    implicitHeight: card.height
    activeFocusOnTab: true
    Accessible.role: Accessible.RadioButton
    Accessible.name: title + (badge !== "" ? ", " + badge : "")
    Accessible.description: detail
    Accessible.checkable: true
    Accessible.checked: selected
    Accessible.focusable: true
    Accessible.onPressAction: root.chosen()
    Keys.onSpacePressed: root.chosen()
    Keys.onReturnPressed: function (e) { if (!selected) { root.chosen(); e.accepted = true } else e.accepted = false }

    Rectangle {
        id: card
        width: parent.width
        height: head.implicitHeight + 28 + (root.selected ? bodyCol.implicitHeight + 12 : 0)
        radius: Look.rTile
        color: root.selected ? Qt.tint(Look.tile, Qt.alpha(Look.cyan, 0.06)) : Look.tile
        border.width: 1
        border.color: root.activeFocus ? Look.cyan : root.selected ? Qt.alpha(Look.cyan, 0.5) : Look.tileLine
        Behavior on color { ColorAnimation { duration: Look.arrive } }
        Behavior on border.color { ColorAnimation { duration: Look.arrive } }

        MouseArea {
            anchors { left: parent.left; right: parent.right; top: parent.top }
            height: head.implicitHeight + 28
            cursorShape: Qt.PointingHandCursor
            onClicked: { root.forceActiveFocus(); root.chosen() }
            Accessible.ignored: true
        }

        RowLayout {
            id: head
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
            spacing: 12
            Rectangle {
                Layout.alignment: Qt.AlignTop
                Layout.preferredWidth: Look.tileSize; Layout.preferredHeight: Look.tileSize
                radius: Look.rTileSmall
                color: root.done || root.selected ? Qt.alpha(Look.cyan, 0.16) : Look.tile
                Glyph { anchors.centerIn: parent; name: root.done ? "check" : root.iconName; size: 20
                        color: root.done || root.selected ? Look.cyan : Look.ink }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Flow {
                    Layout.fillWidth: true
                    spacing: 8
                    Txt { role: "step"; text: root.title; width: Math.min(implicitWidth, parent.width); Accessible.ignored: true }
                    Rectangle {
                        visible: root.badge !== ""
                        width: badgeText.implicitWidth + 16
                        height: 20
                        radius: 10
                        color: Qt.alpha(Look.cyan, 0.16)
                        border.width: 1
                        border.color: Qt.alpha(Look.cyan, 0.5)
                        Txt { id: badgeText; anchors.centerIn: parent; role: "fine"; color: Look.cyan; wrapMode: Text.NoWrap
                              text: root.badge; Accessible.ignored: true }
                    }
                }
                Txt { Layout.fillWidth: true; role: "detail"; text: root.detail; Accessible.ignored: true }
            }
            Rectangle {
                Layout.alignment: Qt.AlignTop
                Layout.topMargin: 9
                Layout.preferredWidth: 18; Layout.preferredHeight: 18
                radius: 9
                color: "transparent"
                border.width: root.selected ? 5 : 1
                border.color: root.selected ? Look.cyan : Look.hairline
                Behavior on border.width { NumberAnimation { duration: Look.tick * 2 } }
            }
        }

        Item {
            visible: root.selected
            opacity: root.selected ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: Look.stepMs } }
            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: 14; rightMargin: 14; topMargin: head.implicitHeight + 24 }
            height: bodyCol.implicitHeight
            Column { id: bodyCol; width: parent.width; spacing: 10 }
        }
    }
}
