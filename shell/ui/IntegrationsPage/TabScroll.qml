import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Scrolling column for a tab. Children go into the column; the scroller never caps the list height.
Flickable {
    id: root
    default property alias content: col.data
    property alias spacing: col.spacing
    contentWidth: width
    contentHeight: col.implicitHeight + 8
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    flickableDirection: Flickable.VerticalFlick
    activeFocusOnTab: false
    T.ScrollBar.vertical: Scroller {}
    ColumnLayout {
        id: col
        width: root.width - 12
        spacing: 8
    }
}
