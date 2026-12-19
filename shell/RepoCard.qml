import QtQuick
import QtQuick.Layouts

// The shell every repo-setup card shares: navy gradient, tinted hairline, padding 20, arrives with a short fade.
// Same look as SetupCard and PermissionPrompt, so a question about an install reads like the rest of Nimbus.
Rectangle {
    id: card
    required property var ui
    property color tint: ui.cyan
    property int pad: 20
    readonly property bool icons: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    default property alias content: body.data
    property alias spacing: body.spacing
    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + pad * 2
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.tint, 0.08)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(tint, 0.34)
    onVisibleChanged: if (visible) arrive.restart()
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
    ColumnLayout {
        id: body
        x: card.pad; y: card.pad; width: parent.width - card.pad * 2
        spacing: 14
    }
}
