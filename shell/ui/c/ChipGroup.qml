import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// Exclusive (default) or multi-select chip set. options: [{id,label,icon?}]. Arrow keys move, Space selects.
T.Control {
    id: root
    property var options: []
    property string current: ""           // exclusive
    property var selected: []             // multi
    property bool multi: false
    property string label: ""
    signal changed()
    implicitWidth: flow.implicitWidth
    implicitHeight: flow.implicitHeight
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.Grouping
    Accessible.name: label
    property int focusIdx: 0
    function _isOn(id) { return multi ? selected.indexOf(id) >= 0 : current === id }
    function _toggle(id) {
        if (multi) {
            var s = selected.slice(); var i = s.indexOf(id)
            if (i >= 0) s.splice(i, 1); else s.push(id)
            selected = s
        } else current = id
        changed()
    }
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Right || e.key === Qt.Key_Down) { focusIdx = Math.min(options.length - 1, focusIdx + 1); e.accepted = true; if (!multi) _toggle(options[focusIdx].id) }
        else if (e.key === Qt.Key_Left || e.key === Qt.Key_Up) { focusIdx = Math.max(0, focusIdx - 1); e.accepted = true; if (!multi) _toggle(options[focusIdx].id) }
        else if (e.key === Qt.Key_Space && multi) { _toggle(options[focusIdx].id); e.accepted = true }
    }
    Flow {
        id: flow
        width: parent.width
        spacing: 8
        Repeater {
            model: root.options
            Chip {
                required property var modelData
                required property int index
                inGroup: true
                text: modelData.label
                iconName: modelData.icon || ""
                checked: root._isOn(modelData.id)
                onClicked: { root.focusIdx = index; root.forceActiveFocus(); root._toggle(modelData.id) }
                // roving focus ring on the group-focused chip
                Rectangle { anchors.fill: parent; anchors.margins: -(2 + Theme.focusW); radius: 14 + 2 + Theme.focusW
                    visible: root.visualFocus && root.focusIdx === parent.index
                    color: "transparent"; border.width: Theme.focusW; border.color: Theme.focusRing }
            }
        }
    }
}
