import QtQuick

// One quiet line after a real success: "That worked. You are all set." Never shows how long it took.
Rectangle {
    id: root
    property string text: qsTr("That worked. You are all set.")

    implicitHeight: Math.max(48, line.implicitHeight + 24)
    implicitWidth: 400
    radius: Look.rTile
    color: Qt.alpha(Look.cyan, 0.12)
    border.width: 1
    border.color: Qt.alpha(Look.cyan, 0.28)
    Accessible.role: Accessible.AlertMessage
    Accessible.name: text

    opacity: 0
    scale: Look.arriveScale
    Component.onCompleted: { opacity = 1; scale = 1 }
    Behavior on opacity { NumberAnimation { duration: Look.arrive } }
    Behavior on scale { NumberAnimation { duration: Look.pop; easing.type: Easing.OutCubic } }

    Row {
        anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 14 }
        spacing: 10
        Glyph { anchors.verticalCenter: parent.verticalCenter; name: "check_circle"; size: 20; color: Look.cyan }
        Txt {
            id: line
            width: parent.width - 30
            anchors.verticalCenter: parent.verticalCenter
            role: "body"
            text: root.text
            Accessible.ignored: true
        }
    }
}
