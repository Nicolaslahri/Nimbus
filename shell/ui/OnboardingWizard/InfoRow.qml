import QtQuick
import QtQuick.Layouts

// One line of a card: a 36 px icon tile, a 15 DemiBold title and a 13 dim detail. Optional trailing slot.
// tone: normal | ok | busy | danger | caution. `boxed` puts the row on a tile (r14) for lists inside a card.
Item {
    id: root
    property string iconName: ""
    property string title: ""
    property string detail: ""
    property string tone: "normal"
    property bool boxed: false
    property bool sentence: false          // the title is a whole sentence: body weight, not DemiBold
    default property alias trailing: trail.data
    implicitWidth: 400
    implicitHeight: (boxed ? 24 : 0) + Math.max(Look.tileSize, col.implicitHeight)
    Layout.fillWidth: true
    Accessible.role: Accessible.Grouping
    Accessible.name: title
    Accessible.description: detail

    readonly property color toneInk: tone === "normal" ? Look.ink : Look.toneColor(tone)
    Rectangle {
        visible: root.boxed
        anchors.fill: parent
        radius: Look.rTile
        color: Look.tile
        border.width: 1
        border.color: Look.tileLine
    }
    RowLayout {
        anchors { fill: parent; margins: root.boxed ? 12 : 0 }
        spacing: 12
        Rectangle {
            Layout.alignment: Qt.AlignTop
            implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
            color: root.tone === "normal" ? Look.tile : Qt.alpha(Look.toneColor(root.tone), 0.16)
            Glyph { anchors.centerIn: parent; name: root.iconName; size: 20; color: root.toneInk }
        }
        ColumnLayout {
            id: col
            Layout.fillWidth: true
            Layout.alignment: Qt.AlignVCenter
            spacing: 2
            Txt { Layout.fillWidth: true; role: root.sentence ? "body" : "step"; text: root.title; Accessible.ignored: true }
            Txt { visible: root.detail !== ""; Layout.fillWidth: true; role: "detail"; text: root.detail; Accessible.ignored: true }
        }
        RowLayout { id: trail; Layout.alignment: Qt.AlignVCenter; spacing: 8 }
    }
}
