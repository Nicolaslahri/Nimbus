import QtQuick
import QtQuick.Layouts
import ".."
import "../c"

// Before/after slider. Left/Right = 2%, Shift = 10%, Home/End = edges. Drag or click to move.
// Missing images fall back to flat placeholders so the control still works.
FocusScope {
    id: root
    property url before
    property url after
    property real split: 0.5
    property real step: 0.02
    signal moved(real split)
    implicitWidth: 560
    implicitHeight: Math.round(width * 9 / 16)
    activeFocusOnTab: true
    Accessible.role: Accessible.Slider
    Accessible.name: qsTr("Compare before and after")
    Accessible.description: qsTr("%1% after").arg(Math.round(split * 100))
    Accessible.onIncreaseAction: _set(split + step)
    Accessible.onDecreaseAction: _set(split - step)

    function _set(v) {
        var c = Math.max(0, Math.min(1, v))
        if (c === split) return
        split = c
        moved(c)
    }
    readonly property bool rtl: LayoutMirroring.enabled
    Keys.onPressed: function (e) {
        var d = (e.modifiers & Qt.ShiftModifier) ? step * 5 : step
        if (e.key === Qt.Key_Left) { _set(split + (rtl ? d : -d)); e.accepted = true }
        else if (e.key === Qt.Key_Right) { _set(split + (rtl ? -d : d)); e.accepted = true }
        else if (e.key === Qt.Key_Home) { _set(0); e.accepted = true }
        else if (e.key === Qt.Key_End) { _set(1); e.accepted = true }
    }

    Rectangle {
        id: frame
        anchors.fill: parent
        radius: Theme.r.sm
        color: Theme.surfaceInput
        border.width: 1
        border.color: Theme.hc ? Theme.text : Theme.stroke
        clip: false
    }
    // clipped to the rounded frame
    Item {
        id: stage
        anchors.fill: parent
        anchors.margins: 1
        clip: true
        // "Before" fills the whole stage; "After" is revealed from the start edge up to the handle.
        Item {
            anchors.fill: parent
            Rectangle { anchors.fill: parent; color: Theme.surfaceRaised; visible: imgB.status !== Image.Ready
                Icon { anchors.centerIn: parent; name: "movie"; size: 24; color: Theme.textFaint } }
            Image { id: imgB; anchors.fill: parent; source: root.before; fillMode: Image.PreserveAspectCrop; asynchronous: true; smooth: true }
        }
        Item {
            id: afterClip
            x: root.rtl ? parent.width * (1 - root.split) : 0
            width: parent.width * root.split
            height: parent.height
            clip: true
            Item {
                x: root.rtl ? -afterClip.x : 0
                width: stage.width; height: stage.height
                Rectangle { anchors.fill: parent; color: Theme.surface; visible: imgA.status !== Image.Ready
                    Icon { anchors.centerIn: parent; name: "movie"; size: 24; color: Theme.textFaint } }
                Image { id: imgA; anchors.fill: parent; source: root.after; fillMode: Image.PreserveAspectCrop; asynchronous: true; smooth: true }
            }
        }
        component Tag: Rectangle {
            property alias text: tl.text
            implicitWidth: tl.implicitWidth + 16; implicitHeight: 24
            radius: Theme.r.xs
            color: Qt.alpha(Theme.surfaceBase, 0.88)
            border.width: Theme.hc ? 1 : 0; border.color: Theme.text
            Label { id: tl; anchors.centerIn: parent; role: "caption"; wrapMode: Text.NoWrap }
        }
        Tag { text: qsTr("After"); anchors.left: parent.left; anchors.top: parent.top; anchors.margins: 8
            visible: root.split > 0.14 }
        Tag { text: qsTr("Before"); anchors.right: parent.right; anchors.top: parent.top; anchors.margins: 8
            visible: root.split < 0.86 }
    }
    // handle
    Item {
        id: handle
        x: Math.round((root.rtl ? 1 - root.split : root.split) * (root.width - 2)) + 1 - width / 2
        width: Theme.hit; height: parent.height
        Rectangle {
            width: Theme.hc ? 3 : 2; height: parent.height
            anchors.horizontalCenter: parent.horizontalCenter
            color: Theme.text
            opacity: 0.92
        }
        Rectangle {
            id: knob
            anchors.centerIn: parent
            width: 28; height: 28; radius: 14
            color: Theme.surfaceBase
            border.width: root.activeFocus ? Theme.focusW : 1
            border.color: root.activeFocus ? Theme.focusRing : Theme.strokeStrong
            Row {
                anchors.centerIn: parent; spacing: -4
                Icon { name: "chevron_left"; size: 16; color: Theme.text }
                Icon { name: "chevron_right"; size: 16; color: Theme.text }
            }
        }
    }
    MouseArea {
        anchors.fill: parent
        cursorShape: Qt.SplitHCursor
        onPressed: function (m) { root.forceActiveFocus(Qt.MouseFocusReason); _from(m.x) }
        onPositionChanged: function (m) { if (pressed) _from(m.x) }
        function _from(x) {
            var f = Math.max(0, Math.min(1, x / root.width))
            root._set(root.rtl ? 1 - f : f)
        }
    }
}
