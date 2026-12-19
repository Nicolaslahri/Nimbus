import QtQuick
import QtQuick.Controls.Basic as T
import ".."

// Horizontal tabs for 2-4 sub-pages. tabs: [{id,label,badge?}]. Left/Right, Home/End.
T.Control {
    id: root
    property var tabs: []
    property string current: ""
    signal changed(string id)
    implicitHeight: Math.max(36, Theme.hit)
    implicitWidth: row.implicitWidth
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.PageTabList
    Accessible.name: qsTr("Tabs")
    function idx() { for (var i = 0; i < tabs.length; i++) if (tabs[i].id === current) return i; return 0 }
    function go(i) { i = Math.max(0, Math.min(tabs.length - 1, i)); current = tabs[i].id; changed(current) }
    Keys.onPressed: function (e) {
        var rtl = LayoutMirroring.enabled
        if (e.key === Qt.Key_Right) go(idx() + (rtl ? -1 : 1))
        else if (e.key === Qt.Key_Left) go(idx() + (rtl ? 1 : -1))
        else if (e.key === Qt.Key_Home) go(0)
        else if (e.key === Qt.Key_End) go(tabs.length - 1)
        else return
        e.accepted = true
    }
    Rectangle { anchors.bottom: parent.bottom; width: parent.width; height: 1; color: Theme.hc ? Theme.text : Theme.stroke }
    Flickable {
        anchors.fill: parent
        contentWidth: row.implicitWidth; contentHeight: height
        clip: true
        flickableDirection: Flickable.HorizontalFlick
        boundsBehavior: Flickable.StopAtBounds
        Row {
            id: row
            height: parent.height
            spacing: 4
            Repeater {
                model: root.tabs
                Item {
                    id: tab
                    required property var modelData
                    required property int index
                    readonly property bool sel: modelData.id === root.current
                    width: lbl.implicitWidth + 24 + (bdg.visible ? bdg.width + 6 : 0)
                    height: row.height
                    Accessible.role: Accessible.PageTab
                    Accessible.name: modelData.label
                    Accessible.selected: sel
                    Rectangle { anchors.fill: parent; anchors.bottomMargin: 2; radius: Theme.r.sm
                        color: Qt.alpha(Theme.text, hh.hovered && !tab.sel ? 0.05 : 0) }
                    Row {
                        anchors.centerIn: parent; spacing: 6
                        Label { id: lbl; text: tab.modelData.label; role: tab.sel ? "bodyStrong" : "body"; dim: !tab.sel
                            wrapMode: Text.NoWrap; anchors.verticalCenter: parent.verticalCenter }
                        Badge { id: bdg; visible: tab.modelData.badge !== undefined; text: String(tab.modelData.badge); anchors.verticalCenter: parent.verticalCenter }
                    }
                    Rectangle { visible: tab.sel; anchors.bottom: parent.bottom; width: parent.width - 16; x: 8; height: 3; radius: 1.5; color: Theme.accent }
                    HoverHandler { id: hh; cursorShape: Qt.PointingHandCursor }
                    TapHandler { onTapped: { root.forceActiveFocus(); root.current = tab.modelData.id; root.changed(root.current) } }
                }
            }
        }
    }
    FocusRing { target: root; radius: Theme.r.sm; gap: -2 }
}
