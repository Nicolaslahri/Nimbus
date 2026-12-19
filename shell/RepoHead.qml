import QtQuick
import QtQuick.Layouts

// Icon tile, title, and an optional caption on the right: the header row of every repo-setup card.
RowLayout {
    id: head
    required property var ui
    property string symbol: "download"
    property string fallback: "•"
    property string title
    property string caption
    property color tint: ui.cyan
    property color captionColor: ui.dim
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    Layout.fillWidth: true
    spacing: 12
    Rectangle {
        implicitWidth: 40; implicitHeight: 40; radius: 14
        color: Qt.alpha(head.tint, 0.14)
        Text {
            anchors.centerIn: parent; color: head.tint
            font.family: head.icons ? "Material Symbols Rounded" : head.ui.sans
            font.pixelSize: 23
            text: head.icons ? head.symbol : head.fallback
        }
    }
    Text {
        Layout.fillWidth: true
        text: head.title; textFormat: Text.PlainText; elide: Text.ElideMiddle
        font.family: head.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: head.ui.ink
    }
    Text {
        visible: text !== ""
        text: head.caption; textFormat: Text.PlainText
        font.family: head.ui.sans; font.pixelSize: 13; color: head.captionColor
    }
}
