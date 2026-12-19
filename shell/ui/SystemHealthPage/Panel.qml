import QtQuick
import QtQuick.Layouts
import ".."

// Plain bordered surface that stacks its children. Hairline separators are drawn by the rows themselves.
Rectangle {
    id: root
    default property alias content: col.data
    property int pad: 0
    implicitWidth: 320
    implicitHeight: col.implicitHeight + pad * 2
    radius: Theme.r.md
    color: Theme.surface
    border.width: Theme.borderW
    border.color: Theme.hc ? Theme.text : Theme.stroke
    ColumnLayout {
        id: col
        anchors.fill: parent
        anchors.margins: root.pad
        spacing: 0
    }
}
