import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Orb as a real button: Tab-focusable, Space/Enter activate, name "Nimbus, <state>".
T.AbstractButton {
    id: control
    property string status: "idle"
    property real level: 0
    property int size: 36
    implicitWidth: size + 8
    implicitHeight: size + 8
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.Button
    Accessible.name: orb.Accessible.name
    Accessible.description: qsTr("Activate to start or stop listening")
    scale: down && !Motion.reduced ? Motion.pressScale : 1
    Behavior on scale { NumberAnimation { duration: Motion.fast } }
    background: Item {}
    contentItem: Item {
        Orb { id: orb; anchors.centerIn: parent; size: control.size; status: control.status; level: control.level
            Accessible.ignored: true }
    }
    FocusRing { target: control; radius: width / 2 - 6 }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
    Keys.onReturnPressed: clicked()
}
