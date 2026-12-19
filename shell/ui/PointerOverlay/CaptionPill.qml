import QtQuick
import ".."
import "../c"

// Caption pill in Card tokens: surface, stroke, md radius, elevation 2. Never in the accessibility tree
// (PointerOverlay announces through Announcer instead).
Item {
    id: root
    property string text: ""
    property int maxTextWidth: 360
    property int maxLines: 3
    implicitWidth: label.width + Theme.sp.md * 2
    implicitHeight: label.implicitHeight + Theme.sp.sm * 2
    width: implicitWidth
    height: implicitHeight
    Accessible.ignored: true

    Elevation { level: 2; radius: Theme.r.md }
    Rectangle {
        anchors.fill: parent
        radius: Theme.r.md
        color: Theme.surface
        border.width: Theme.borderW
        border.color: Theme.hc ? Theme.text : Theme.stroke
    }
    Label {
        id: label
        x: Theme.sp.md
        y: Theme.sp.sm - (deva ? 2 : 0)
        width: Math.min(root.maxTextWidth, implicitWidth)
        text: root.text
        role: "body"
        wrapMode: Text.Wrap
        maximumLineCount: root.maxLines
        elide: Text.ElideRight
        textFormat: Text.PlainText
        lineHeight: deva ? 1.4 : 1.0      // proportional leading sits above the glyphs; 1.0 centres Latin text in the pill
        Accessible.ignored: true
    }
}
