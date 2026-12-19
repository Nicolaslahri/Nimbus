import QtQuick

// Tutorial step chip: "2 / 5", Back, Next. 190 x 38 (the host adds chip.rect to the click mask).
Rectangle {
    id: root
    required property var chip
    required property var pos
    property string family: "sans-serif"
    signal action(var o)
    x: pos.x; y: pos.y; width: 190; height: 38; radius: 19
    color: DrawTokens.glass
    border.width: 1; border.color: DrawTokens.hairline
    opacity: 0; scale: DrawTokens.popFrom
    Component.onCompleted: { opacity = 1; scale = 1 }
    Behavior on opacity { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }
    Behavior on scale { NumberAnimation { duration: DrawTokens.cardMs; easing.type: Easing.OutCubic } }

    Text {
        x: 16; anchors.verticalCenter: parent.verticalCenter
        text: root.chip.n + " / " + root.chip.total
        font.family: root.family; font.pixelSize: 14; font.weight: Font.DemiBold; color: DrawTokens.dim
    }
    Row {
        anchors.right: parent.right; anchors.rightMargin: 6; anchors.verticalCenter: parent.verticalCenter
        spacing: 4
        Rectangle {
            visible: root.chip.prev
            width: 54; height: 28; radius: 14; color: backArea.containsMouse ? Qt.alpha(DrawTokens.ink, 0.12) : "transparent"
            Text { anchors.centerIn: parent; text: "Back"; font.family: root.family; font.pixelSize: 14; color: DrawTokens.ink }
            Behavior on color { ColorAnimation { duration: 120 } }
            MouseArea { id: backArea; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                onClicked: root.action({ cmd: "draw_step", group: root.chip.group, dir: -1 }) }
        }
        Rectangle {
            width: 62; height: 28; radius: 14
            color: nextArea.containsMouse ? Qt.lighter(DrawTokens.cyan, 1.1) : DrawTokens.cyan
            scale: nextArea.pressed ? 0.96 : 1
            Behavior on color { ColorAnimation { duration: 120 } }
            Behavior on scale { NumberAnimation { duration: 90 } }
            Text { anchors.centerIn: parent; text: root.chip.next_label; font.family: root.family; font.pixelSize: 14
                   font.weight: Font.DemiBold; color: DrawTokens.glass }
            MouseArea { id: nextArea; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                onClicked: root.action({ cmd: "draw_step", group: root.chip.group, dir: 1 }) }
        }
    }
}
