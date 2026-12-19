import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."

// 40 px row. Enter = primary, Space = toggle, Menu / Ctrl+K = actions. Selected = raised + start bar.
T.Control {
    id: root
    property string title: ""
    property string subtitle: ""
    property string icon: ""
    property bool selected: false
    property bool chevron: false
    property var keys: []
    property int pos: -1
    property int count: 0
    property bool dense: false
    default property alias trailing: trail.data
    signal activated()
    signal toggled()
    signal actionsRequested()
    implicitWidth: 320
    implicitHeight: dense ? 32 : Theme.rowH
    focusPolicy: Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    Accessible.role: Accessible.ListItem
    Accessible.name: title
    Accessible.description: (subtitle !== "" ? subtitle + ". " : "") + (pos >= 0 && count > 0 ? qsTr("%1 of %2").arg(pos + 1).arg(count) : "")
    Accessible.selected: selected
    Accessible.onPressAction: activated()
    Keys.onReturnPressed: activated()
    Keys.onEnterPressed: activated()
    Keys.onSpacePressed: toggled()
    Keys.onMenuPressed: actionsRequested()
    Keys.onPressed: function (e) {
        if ((e.modifiers & Qt.ControlModifier) && e.key === Qt.Key_K) { actionsRequested(); e.accepted = true }
    }
    Rectangle {
        id: bgr
        anchors.fill: parent
        radius: Theme.r.sm
        color: root.selected ? Theme.surfaceRaised : Qt.alpha(Theme.text, tap.pressed ? 0.08 : hover.hovered ? 0.05 : 0)
        border.width: Theme.hc && root.selected ? 1 : 0
        border.color: Theme.text
        Behavior on color { ColorAnimation { duration: Motion.fast } }
        Rectangle {
            visible: root.selected
            width: 3; height: 16; radius: 1.5
            x: LayoutMirroring.enabled ? parent.width - 3 : 0
            anchors.verticalCenter: parent.verticalCenter
            color: Theme.accent
        }
    }
    RowLayout {
        anchors.fill: parent
        anchors.leftMargin: 12; anchors.rightMargin: 8
        spacing: 12
        Icon { visible: root.icon !== ""; name: root.icon; size: 20; color: root.selected ? Theme.accentText : Theme.textDim }
        Label { text: root.title; wrapMode: Text.NoWrap; elide: Text.ElideRight; Layout.fillWidth: root.subtitle === ""
            Layout.maximumWidth: root.width * 0.7 }
        Label { visible: root.subtitle !== ""; text: root.subtitle; role: "caption"; dim: true; wrapMode: Text.NoWrap; elide: Text.ElideRight; Layout.fillWidth: true }
        KeyCap { visible: root.keys.length > 0; keys: root.keys; dim: true }
        Row { id: trail; spacing: 8 }
        Icon { visible: root.chevron; name: "chevron_right"; size: 20; color: Theme.textFaint; rotation: LayoutMirroring.enabled ? 180 : 0 }
    }
    FocusRing { target: root; radius: Theme.r.sm; gap: 0 }
    HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
    TapHandler { id: tap; onTapped: { root.forceActiveFocus(); root.activated() } }
}
