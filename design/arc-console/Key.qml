import QtQuick
import QtQuick.Controls.Basic

Rectangle {
    id: k
    property string icon: ""
    property string label: ""
    property string hint: label
    property color ink: "#c2cde2"
    property color fill: "transparent"
    property int size: 18
    property int typeSize: 14
    property bool arrow: false
    property bool outline: false
    signal tapped
    implicitHeight: 34
    implicitWidth: label ? row.implicitWidth + 20 : height
    radius: 10
    color: hit.containsMouse ? Qt.lighter(fill.a === 0 ? "#202c46" : fill, 1.16) : fill
    border.width: outline ? 1 : 0
    border.color: hit.containsMouse ? "#6686ad" : "#344665"
    scale: hit.pressed ? .93 : hit.containsMouse ? 1.035 : 1
    Behavior on scale {
        NumberAnimation {
            duration: 130
            easing.type: Easing.OutCubic
        }
    }
    Behavior on color {
        ColorAnimation {
            duration: 120
        }
    }
    Row {
        id: row
        anchors.centerIn: parent
        spacing: 8
        Glyph {
            name: k.icon
            visible: !!k.icon
            ink: k.ink
            width: k.size
            anchors.verticalCenter: parent.verticalCenter
        }
        Text {
            visible: !!k.label
            text: k.label
            color: k.ink
            font.pixelSize: k.typeSize
            font.weight: Font.Medium
            anchors.verticalCenter: parent.verticalCenter
        }
        Glyph {
            visible: k.arrow
            name: "down"
            width: 14
            ink: k.ink
            anchors.verticalCenter: parent.verticalCenter
        }
    }
    MouseArea {
        id: hit
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        hoverEnabled: true
        onClicked: k.tapped()
    }
    ToolTip.visible: hit.containsMouse && hint !== "" && !label
    ToolTip.text: hint
    ToolTip.delay: 620
    Accessible.role: Accessible.Button
    Accessible.name: hint
}
