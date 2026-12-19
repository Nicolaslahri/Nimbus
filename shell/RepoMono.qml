import QtQuick
import QtQuick.Layouts

// A command or a flagged line, shown exactly as it will run: monospace, inset, never interpreted.
Rectangle {
    id: box
    required property var ui
    property string text
    property int lines: 3
    property color ink: ui.ink
    Layout.fillWidth: true
    implicitHeight: label.implicitHeight + 14
    radius: 10
    color: "#101220"
    border.color: ui.hairline
    Text {
        id: label
        x: 10; y: 7; width: parent.width - 20
        text: box.text; textFormat: Text.PlainText
        wrapMode: Text.WrapAnywhere; maximumLineCount: box.lines; elide: Text.ElideRight
        font.family: "monospace"; font.pixelSize: 12; color: box.ink
    }
}
