import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// Settings left nav, 200 px. items: [{id,label,icon,badge?}]. Up/Down, Home/End, PageUp/PageDown, type-ahead.
T.Control {
    id: root
    property var items: []
    property string current: ""
    property real navWidth: 200
    signal navigate(string id)
    implicitWidth: navWidth
    implicitHeight: list.contentHeight + 16
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.PageTabList
    Accessible.name: qsTr("Sections")
    property string typed: ""
    Timer { id: typeReset; interval: 700; onTriggered: root.typed = "" }
    function idx() { for (var i = 0; i < items.length; i++) if (items[i].id === current) return i; return 0 }
    function go(i) { i = Math.max(0, Math.min(items.length - 1, i)); current = items[i].id; navigate(current) }
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Down) go(idx() + 1)
        else if (e.key === Qt.Key_Up) go(idx() - 1)
        else if (e.key === Qt.Key_Home) go(0)
        else if (e.key === Qt.Key_End) go(items.length - 1)
        else if (e.key === Qt.Key_PageDown) go(idx() + 5)
        else if (e.key === Qt.Key_PageUp) go(idx() - 5)
        else if (e.text.length === 1 && e.text.trim() !== "" && !(e.modifiers & Qt.ControlModifier)) {
            typed += e.text.toLowerCase(); typeReset.restart()
            for (var i = 0; i < items.length; i++)
                if (items[i].label.toLowerCase().indexOf(typed) === 0) { go(i); break }
        } else return
        e.accepted = true
    }
    ListView {
        id: list
        anchors.fill: parent
        anchors.margins: 4
        spacing: 2
        interactive: contentHeight > height
        clip: true
        model: root.items
        delegate: Item {
            id: dlg
            required property var modelData
            required property int index
            readonly property bool sel: modelData.id === root.current
            width: list.width
            height: Theme.rowH
            Accessible.role: Accessible.PageTab
            Accessible.name: modelData.label
            Accessible.selected: sel
            Accessible.description: qsTr("%1 of %2").arg(index + 1).arg(root.items.length)
            Rectangle {
                anchors.fill: parent; radius: Theme.r.sm
                color: dlg.sel ? Theme.surfaceRaised : Qt.alpha(Theme.text, hh.hovered ? 0.05 : 0)
                border.width: Theme.hc && dlg.sel ? 1 : 0; border.color: Theme.text
                Behavior on color { ColorAnimation { duration: Motion.fast } }
                Rectangle { visible: dlg.sel; width: 3; height: 16; radius: 1.5; anchors.verticalCenter: parent.verticalCenter
                    x: LayoutMirroring.enabled ? parent.width - 3 : 0; color: Theme.accent }
            }
            Row {
                anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 6
                spacing: 12
                Icon { name: dlg.modelData.icon || ""; size: 20; color: dlg.sel ? Theme.accentText : Theme.textDim; anchors.verticalCenter: parent.verticalCenter }
                Label { text: dlg.modelData.label; role: dlg.sel ? "bodyStrong" : "body"; wrapMode: Text.NoWrap; elide: Text.ElideRight
                    width: parent.width - 32 - (badge.visible ? badge.width + 12 : 0); anchors.verticalCenter: parent.verticalCenter }
                Badge { id: badge; visible: dlg.modelData.badge !== undefined && dlg.modelData.badge !== ""
                    text: String(dlg.modelData.badge || ""); tone: dlg.modelData.badgeTone || "danger"; anchors.verticalCenter: parent.verticalCenter }
            }
            HoverHandler { id: hh; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: { root.forceActiveFocus(); root.current = dlg.modelData.id; root.navigate(dlg.modelData.id) } }
        }
    }
    FocusRing { target: root; gap: -2; radius: Theme.r.sm }
}
