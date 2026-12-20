import QtQuick
import QtQuick.Layouts

// The results list of the quick actions palette. The text box is the bar's own field; Up/Down/Tab move,
// Enter runs, Esc closes (handled in CommandBar.qml and the bar's pressEsc).
Rectangle {
    id: panel
    required property var ui
    readonly property var pal: ui.quickPalette
    readonly property int rowH: 46
    readonly property bool symbols: ui.iconFont === true   // asked once by the root: Qt.fontFamilies() lists every font
    readonly property var glyphs: ({ command: "⚡", fill: "⚡", widget: "▣", app: "◧", file: "▤", routine: "↻", recent: "↺", ask: "✦" })

    visible: pal.open
    Layout.fillWidth: true
    implicitHeight: 20 + Math.max(1, list.count) * rowH + 34 + (pal.note !== "" ? 22 : 0)
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: "#22243a" }
        GradientStop { position: 1; color: "#171927" }
    }
    border.color: ui.hairline
    transformOrigin: Item.Bottom
    onVisibleChanged: if (visible) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: panel; property: "scale"; from: 0.96; to: 1; duration: 200; easing.type: Easing.OutCubic }
        NumberAnimation { target: panel; property: "opacity"; from: 0; to: 1; duration: 120 }
    }
    Behavior on implicitHeight { enabled: panel.visible; NumberAnimation { duration: 140; easing.type: Easing.OutCubic } }

    Column {
        id: list
        readonly property int count: panel.pal.items.length
        x: 10; y: 10; width: parent.width - 20
        Repeater {
            model: panel.pal.items
            Rectangle {
                id: row
                required property var modelData
                required property int index
                readonly property bool on: index === panel.pal.index
                width: list.width; height: panel.rowH; radius: 14
                color: on ? Qt.alpha(panel.ui.violet, 0.16) : hit.containsMouse ? "#19ffffff" : "transparent"
                border.color: on ? Qt.alpha(panel.ui.violet, 0.45) : "transparent"
                Behavior on color { ColorAnimation { duration: 90 } }
                Accessible.role: Accessible.ListItem
                Accessible.name: modelData.title + ", " + modelData.label
                Text {
                    id: icon
                    x: 12; anchors.verticalCenter: parent.verticalCenter; width: 26
                    horizontalAlignment: Text.AlignHCenter
                    text: panel.symbols ? modelData.icon : (panel.glyphs[modelData.kind] || "•")
                    font.family: panel.symbols ? "Material Symbols Rounded" : panel.ui.sans
                    font.pixelSize: 21
                    color: row.on ? panel.ui.cyan : panel.ui.dim
                }
                Column {
                    anchors.verticalCenter: parent.verticalCenter
                    x: 52; width: parent.width - 52 - badge.width - 24
                    spacing: 1
                    Text {
                        width: parent.width; elide: Text.ElideRight; textFormat: Text.PlainText
                        text: modelData.title
                        font.family: panel.ui.sans; font.pixelSize: 15; font.weight: Font.Medium
                        color: panel.ui.ink
                    }
                    Text {
                        visible: text !== ""
                        width: parent.width; elide: Text.ElideMiddle; textFormat: Text.PlainText
                        text: modelData.sub
                        font.family: panel.ui.sans; font.pixelSize: 12
                        color: panel.ui.dim
                    }
                }
                Text {
                    id: badge
                    anchors.right: parent.right; anchors.rightMargin: 14; anchors.verticalCenter: parent.verticalCenter
                    text: row.on ? modelData.label + "  ↵" : modelData.label
                    font.family: panel.ui.sans; font.pixelSize: 11
                    color: row.on ? panel.ui.violet : panel.ui.dim
                }
                MouseArea {
                    id: hit
                    anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                    onPositionChanged: panel.pal.index = row.index
                    onClicked: panel.pal.pick(row.index)
                }
            }
        }
    }
    Text {
        visible: list.count === 0
        x: 22; y: 10; height: panel.rowH; verticalAlignment: Text.AlignVCenter
        text: "Searching…"
        font.family: panel.ui.sans; font.pixelSize: 14; color: panel.ui.dim
    }
    Text {
        visible: panel.pal.note !== ""
        x: 22; y: panel.height - 56; width: parent.width - 44; elide: Text.ElideRight
        text: panel.pal.note
        font.family: panel.ui.sans; font.pixelSize: 12; color: panel.ui.danger
    }
    Rectangle { x: 18; y: panel.height - 34; width: parent.width - 36; height: 1; color: panel.ui.hairline }
    Text {
        x: 22; y: panel.height - 27; width: parent.width - 44; elide: Text.ElideRight
        text: "↑↓ move   ↵ run   Esc close   ·   apps, files, routines, commands"
        font.family: panel.ui.sans; font.pixelSize: 11; color: panel.ui.dim
    }
}
