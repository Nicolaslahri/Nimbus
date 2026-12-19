import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Six accent shifts of the user's own accent (analytic hue steps only, never a second accent). shift = 0..5, -1 = none.
// Hue offsets are degrees; the swatch colour is derived from Theme.accent so it follows the OS accent.
T.Control {
    id: root
    property int shift: 0
    readonly property var degrees: [0, 20, 40, 60, -20, -40]
    readonly property var names: [qsTr("Your accent"), qsTr("Shade 2 of 6"), qsTr("Shade 3 of 6"), qsTr("Shade 4 of 6"), qsTr("Shade 5 of 6"), qsTr("Shade 6 of 6")]
    property int focusIdx: Math.max(0, shift)
    signal picked(int shift)
    function shifted(i) {
        var c = Theme.accent
        var h = (c.hslHue + degrees[i] / 360 + 1) % 1
        return Qt.hsla(h, c.hslSaturation, c.hslLightness, 1)
    }
    implicitWidth: row.implicitWidth
    implicitHeight: Math.max(36, Theme.hit)
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.RadioButton
    Accessible.name: qsTr("Accent colour")
    Accessible.description: names[Math.max(0, shift)]
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Right || e.key === Qt.Key_Down) { focusIdx = Math.min(5, focusIdx + 1); picked(focusIdx); e.accepted = true }
        else if (e.key === Qt.Key_Left || e.key === Qt.Key_Up) { focusIdx = Math.max(0, focusIdx - 1); picked(focusIdx); e.accepted = true }
    }
    Row {
        id: row
        spacing: Theme.sp.sm
        anchors.verticalCenter: parent.verticalCenter
        Repeater {
            model: 6
            Item {
                id: sw
                required property int index
                readonly property bool on: root.shift === index
                width: 32; height: 32
                Accessible.role: Accessible.RadioButton
                Accessible.name: root.names[index]
                Accessible.checked: on
                Accessible.onPressAction: root.picked(index)
                Rectangle {
                    anchors.fill: parent; radius: width / 2
                    color: root.shifted(sw.index)
                    border.width: sw.on ? 2 : 1
                    border.color: sw.on ? Theme.text : Theme.hc ? Theme.text : Theme.strokeStrong
                    Icon { anchors.centerIn: parent; visible: sw.on; name: "check"; size: 20; color: Theme.readable(root.shifted(sw.index)) }
                }
                Rectangle {   // roving focus ring
                    anchors.fill: parent; anchors.margins: -(2 + Theme.focusW); radius: width / 2
                    visible: root.visualFocus && root.focusIdx === sw.index
                    color: "transparent"; border.width: Theme.focusW; border.color: Theme.focusRing
                }
                HoverHandler { id: hv; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: { root.focusIdx = sw.index; root.forceActiveFocus(); root.picked(sw.index) } }
                T.ToolTip.visible: hv.hovered; T.ToolTip.text: root.names[index]; T.ToolTip.delay: 500
            }
        }
    }
}
