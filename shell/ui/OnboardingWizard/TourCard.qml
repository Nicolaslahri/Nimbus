import QtQuick
import QtQuick.Layouts

// One card of the "What Nimbus can do" screen: icon tile, title, one line, the phrase to say, "Try it" and "Set up".
// The tile and text follow Settings > Discover (DiscoverPage/FeatureRow.qml).
//
//   card  {id, icon, title, body, section, say}
//   Out   tryIt(card)   host runs card.say      setUp(card)   host opens the settings section card.section
FocusScope {
    id: root
    property var card: ({})
    property bool divider: true
    readonly property bool narrow: width > 0 && width < 480

    signal tryIt(var card)
    signal setUp(var card)

    implicitWidth: 600
    implicitHeight: grid.implicitHeight + 28
    Accessible.role: Accessible.ListItem
    Accessible.name: qsTr(card.title || "")
    Accessible.description: qsTr(card.body || "")

    GridLayout {
        id: grid
        anchors { left: parent.left; right: parent.right; top: parent.top; topMargin: 14 }
        columns: root.narrow ? 2 : 3
        columnSpacing: Look.gap
        rowSpacing: Look.gapSmall

        Rectangle {
            Layout.row: 0; Layout.column: 0
            Layout.alignment: Qt.AlignTop
            Layout.preferredWidth: Look.tileSize; Layout.preferredHeight: Look.tileSize
            radius: Look.rTileSmall
            color: Look.tile
            border.width: 1; border.color: Look.tileLine
            Glyph { anchors.centerIn: parent; name: root.card.icon || "bolt"; size: 18; color: Look.cyan }
        }

        ColumnLayout {
            Layout.row: 0; Layout.column: 1
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignTop
            spacing: 2
            Txt { Layout.fillWidth: true; role: "step"; text: qsTr(root.card.title || "") }
            Txt { Layout.fillWidth: true; role: "detail"; text: qsTr(root.card.body || "") }
            Txt {
                objectName: "tourSay"
                Layout.fillWidth: true
                role: "detail"
                color: Look.cyan
                text: qsTr("Say: “%1”").arg(qsTr(root.card.say || ""))
            }
        }

        RowLayout {
            Layout.row: root.narrow ? 1 : 0
            Layout.column: root.narrow ? 1 : 2
            Layout.alignment: Qt.AlignTop
            spacing: Look.gapSmall
            Btn { objectName: "tourTry"; text: qsTr("Try it"); onClicked: root.tryIt(root.card) }
            Btn { objectName: "tourSetUp"; text: qsTr("Set up"); selected: true; onClicked: root.setUp(root.card) }
        }
    }

    Rectangle {
        visible: root.divider
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        height: 1
        color: Look.hairline
    }
}
