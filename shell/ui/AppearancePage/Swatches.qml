import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Accent swatch picker. swatches: [{hex, name}]. One tab stop, arrows move and select.
T.Control {
    id: root
    property var swatches: []
    property string current: ""
    property string label: qsTr("Accent colour")
    signal picked(string hex)

    property int focusIdx: Math.max(0, _index(current))
    readonly property int cell: Math.max(28, Theme.hit)
    function _index(hex) {
        for (var i = 0; i < swatches.length; ++i) if (String(swatches[i].hex).toLowerCase() === String(hex).toLowerCase()) return i
        return -1
    }
    implicitWidth: flow.implicitWidth
    implicitHeight: flow.implicitHeight
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.RadioButton
    Accessible.name: label
    Accessible.description: swatches[focusIdx] ? swatches[focusIdx].name : ""
    Accessible.checked: _index(current) >= 0

    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Right || e.key === Qt.Key_Down) { focusIdx = Math.min(swatches.length - 1, focusIdx + 1); picked(swatches[focusIdx].hex); e.accepted = true }
        else if (e.key === Qt.Key_Left || e.key === Qt.Key_Up) { focusIdx = Math.max(0, focusIdx - 1); picked(swatches[focusIdx].hex); e.accepted = true }
        else if (e.key === Qt.Key_Space || e.key === Qt.Key_Return || e.key === Qt.Key_Enter) { picked(swatches[focusIdx].hex); e.accepted = true }
    }

    Flow {
        id: flow
        spacing: Theme.sp.md
        Repeater {
            model: root.swatches
            Item {
                id: sw
                required property var modelData
                required property int index
                readonly property bool on: root._index(root.current) === index
                width: root.cell; height: root.cell
                Accessible.role: Accessible.RadioButton
                Accessible.name: modelData.name
                Accessible.checked: on
                Accessible.onPressAction: root.picked(modelData.hex)
                Rectangle {
                    anchors.centerIn: parent
                    width: root.cell - 8; height: width; radius: width / 2
                    color: sw.modelData.hex
                    border.width: 1
                    border.color: Theme.hc ? Theme.text : Qt.alpha(Theme.text, 0.25)
                    scale: hover.hovered && !Motion.reduced ? 1.08 : 1
                    Behavior on scale { NumberAnimation { duration: Motion.fast } }
                    Icon { anchors.centerIn: parent; visible: sw.on; name: "check"; size: 16; color: Theme.readable(sw.modelData.hex) }
                }
                // selection ring
                Rectangle {
                    anchors.fill: parent; radius: width / 2; color: "transparent"
                    border.width: sw.on ? 2 : 0; border.color: Theme.text
                }
                // keyboard focus ring (roving)
                Rectangle {
                    visible: root.visualFocus && root.focusIdx === sw.index
                    anchors.fill: parent; anchors.margins: -(2 + Theme.focusW); radius: width / 2
                    color: "transparent"; border.width: Theme.focusW; border.color: Theme.focusRing
                }
                HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
                TapHandler { onTapped: { root.focusIdx = sw.index; root.forceActiveFocus(); root.picked(sw.modelData.hex) } }
            }
        }
    }
}
