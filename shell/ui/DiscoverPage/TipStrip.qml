import QtQuick
import QtQuick.Layouts
import "../OnboardingWizard"

// TipStrip: one dismissible line on the idle bar, shown on days 2, 7 and 21. The daemon decides when
// (`tips_next {context: "idle"}` returns a tip of kind "strip" or nothing); this only draws it.
//
//   tip  {id, title, body, icon?, action: {label, cmd, payload}}      In: taskActive, listening
//   Out  act(tip)  dismissed(id)  (host sends tips_dismiss {id}; the close button is one "Not now")
// Look names used: tile, tileLine, cyan, ink, dim, rTile, gap, gapSmall, arrive.
FocusScope {
    id: root
    property var tip: null
    property bool taskActive: false
    property bool listening: false
    readonly property bool hasTip: tip !== null && tip !== undefined && !!tip.id
    readonly property bool shown: hasTip && !taskActive && !listening

    signal act(var tip)
    signal dismissed(string id)

    visible: shown
    enabled: shown
    implicitWidth: Look.cardWidth
    implicitHeight: shown ? 44 : 0
    Accessible.role: Accessible.Grouping
    Accessible.name: hasTip ? tip.title : ""
    Accessible.description: hasTip ? tip.body : ""
    Keys.onEscapePressed: function (e) { if (hasTip) root.dismissed(tip.id); e.accepted = true }

    Rectangle {
        anchors.fill: parent
        radius: Look.rTile
        color: Look.tile
        border.width: 1
        border.color: Look.tileLine
        opacity: root.shown ? 1 : 0
        Behavior on opacity { NumberAnimation { duration: Look.arrive } }

        RowLayout {
            anchors { fill: parent; leftMargin: 12; rightMargin: 4 }
            spacing: Look.gapSmall
            Glyph {
                name: root.hasTip && root.tip.icon ? root.tip.icon : "bolt"
                size: 18
                color: Look.cyan
            }
            Txt {
                role: "label"
                text: root.hasTip ? root.tip.title : ""
                wrapMode: Text.NoWrap
                maximumLineCount: 1
                Layout.maximumWidth: root.width * 0.45
                elide: Text.ElideRight
            }
            Txt {
                Layout.fillWidth: true
                role: "detail"
                text: root.hasTip ? root.tip.body : ""
                wrapMode: Text.NoWrap
                maximumLineCount: 1
                elide: Text.ElideRight
            }
            Btn {
                visible: root.hasTip && !!root.tip.action && root.tip.action.label !== ""
                selected: true
                text: root.hasTip && root.tip.action ? root.tip.action.label : ""
                focus: true
                onClicked: root.act(root.tip)
            }
            Btn {
                iconName: "close"
                hint: qsTr("Dismiss")
                onClicked: root.dismissed(root.tip.id)
            }
        }
    }
}
