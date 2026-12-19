import QtQuick
import QtQuick.Layouts
import "OnboardingWizard"

// TipCard: an inline offer for a feature that has just become relevant. Never modal, never steals focus,
// and it hides itself while a task runs or while Nimbus is listening.
//
//   tip      {id, title, body, icon?, action: {label, cmd, payload}}   from the daemon `tip` event
//   In:      taskActive, listening
//   Out:     act(tip)            the primary pill: host sends action.cmd and tips_dismiss {id, accepted: true}
//            notNow(id)          tips_dismiss {id}; the second one means never again (the daemon counts)
//            never(id)           tips_dismiss {id, never: true}  (from the small menu)
// Keys: Esc = Not now. Look names used: cardTop, cardBottom, hairline, tile, tileLine, cyan, ink, dim, rResult, rTile,
//       pad, gap, arrive, pop.
FocusScope {
    id: root
    property var tip: null
    property bool taskActive: false
    property bool listening: false
    property bool menuOpen: false

    readonly property bool hasTip: tip !== null && tip !== undefined && !!tip.id
    readonly property bool shown: hasTip && !taskActive && !listening
    readonly property bool narrow: width > 0 && width < 520

    signal act(var tip)
    signal notNow(string id)
    signal never(string id)

    visible: shown
    enabled: shown
    implicitWidth: Look.cardWidth
    implicitHeight: shown ? card.implicitHeight : 0
    Accessible.role: Accessible.Grouping
    Accessible.name: hasTip ? tip.title : ""
    Accessible.description: hasTip ? tip.body : ""

    Keys.onEscapePressed: function (e) {
        if (menuOpen) menuOpen = false
        else if (hasTip) root.notNow(tip.id)
        e.accepted = true
    }
    onShownChanged: if (!shown) menuOpen = false

    Rectangle {
        id: card
        width: parent.width
        implicitHeight: grid.implicitHeight + Look.padY * 2
        radius: Look.rResult
        gradient: Gradient {
            GradientStop { position: 0; color: Look.cardTop }
            GradientStop { position: 1; color: Look.cardBottom }
        }
        border.width: 1
        border.color: Look.hairline
        transformOrigin: Item.Center
        opacity: root.shown ? 1 : 0
        scale: root.shown ? 1 : Look.arriveScale
        Behavior on opacity { NumberAnimation { duration: Look.arrive } }
        Behavior on scale { NumberAnimation { duration: Look.pop; easing.type: Easing.OutCubic } }

        GridLayout {
            id: grid
            anchors { left: parent.left; right: parent.right; top: parent.top; leftMargin: Look.pad; rightMargin: Look.pad; topMargin: Look.padY }
            columns: root.narrow ? 2 : 3
            columnSpacing: Look.gap
            rowSpacing: Look.gapSmall

            Rectangle {
                Layout.row: 0; Layout.column: 0
                Layout.alignment: Qt.AlignTop
                Layout.preferredWidth: 40; Layout.preferredHeight: 40
                radius: Look.rTile
                color: Look.tile
                border.width: 1; border.color: Look.tileLine
                Glyph {
                    anchors.centerIn: parent
                    name: root.hasTip && root.tip.icon ? root.tip.icon : "bolt"
                    size: 20
                    color: Look.cyan
                }
            }

            ColumnLayout {
                Layout.row: 0; Layout.column: 1
                Layout.fillWidth: true
                Layout.alignment: Qt.AlignTop
                spacing: 2
                Txt {
                    Layout.fillWidth: true
                    role: "step"
                    text: root.hasTip ? root.tip.title : ""
                    maximumLineCount: 1
                    elide: Text.ElideRight
                    wrapMode: Text.NoWrap
                }
                Txt {
                    Layout.fillWidth: true
                    role: "detail"
                    text: root.hasTip ? root.tip.body : ""
                }
            }

            RowLayout {
                Layout.row: root.narrow ? 1 : 0
                Layout.column: root.narrow ? 1 : 2
                Layout.alignment: Qt.AlignTop | Qt.AlignRight
                spacing: 4
                Btn {
                    id: primary
                    primary: true
                    text: root.hasTip && root.tip.action ? root.tip.action.label : ""
                    visible: text !== ""
                    focus: true
                    onClicked: { root.menuOpen = false; root.act(root.tip) }
                }
                Btn {
                    text: qsTr("Not now")
                    onClicked: { root.menuOpen = false; root.notNow(root.tip.id) }
                }
                Btn {
                    id: more
                    iconName: "more_horiz"
                    hint: qsTr("More options")
                    selected: root.menuOpen
                    Accessible.description: qsTr("Opens a menu with Never show this")
                    onClicked: root.menuOpen = !root.menuOpen
                }
            }
        }

        Rectangle {
            id: menu
            visible: root.menuOpen
            z: 5
            anchors { top: parent.top; topMargin: root.narrow ? parent.height - 8 : Look.padY + 40; right: parent.right; rightMargin: Look.pad }
            implicitWidth: never.implicitWidth + 12
            implicitHeight: never.implicitHeight + 12
            width: implicitWidth
            height: implicitHeight
            radius: Look.rTile
            color: Look.input
            border.width: 1; border.color: Look.hairline
            Accessible.role: Accessible.PopupMenu
            Accessible.name: qsTr("More options")
            Btn {
                id: never
                anchors.centerIn: parent
                text: qsTr("Never show this")
                onClicked: { root.menuOpen = false; root.never(root.tip.id) }
            }
        }
    }
}
