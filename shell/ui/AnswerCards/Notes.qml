import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// notes: {items[], checklist, added?}. items are strings or {text, done}. In checklist mode the list is a
// keyboard group: Up/Down move, Space/Enter toggles and emits checkItem(i). Otherwise each row copies its note.
FocusScope {
    id: root
    property var payload: ({})
    signal copy(string text)
    signal checkItem(int index)
    readonly property bool checklist: !!payload.checklist
    readonly property var raw: payload.items || []
    property var done: ({})                       // local override so a toggle feels instant
    readonly property string copyText: raw.map(function (it) { return typeof it === "string" ? it : it.text }).join("\n")
    function text(it) { return typeof it === "string" ? it : (it.text || "") }
    function isDone(i) { return done[i] !== undefined ? done[i] : (typeof raw[i] === "object" && !!raw[i].done) }
    function toggle(i) {
        var d = Object.assign({}, done); d[i] = !isDone(i); done = d
        checkItem(i)
    }
    onRawChanged: done = ({})
    readonly property int remaining: { var n = 0; for (var i = 0; i < raw.length; i++) if (!isDone(i)) n++; return n }
    readonly property int maxH: 252
    implicitWidth: 560
    implicitHeight: col.implicitHeight
    Accessible.role: Accessible.List
    Accessible.name: checklist ? qsTr("Checklist, %1 of %2 left").arg(remaining).arg(raw.length) : qsTr("Notes, %1").arg(raw.length)

    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.sm
        EmptyState {
            visible: root.raw.length === 0
            Layout.fillWidth: true
            icon: "edit"
            title: qsTr("No notes yet")
            help: qsTr("Say “note that…” to add one.")
        }
        Label {
            visible: root.raw.length > 0
            text: root.checklist ? qsTr("%1 left of %2").arg(root.remaining).arg(root.raw.length) : (root.raw.length === 1 ? qsTr("1 note") : qsTr("%1 notes").arg(root.raw.length))
            role: "caption"; dim: true
            Accessible.ignored: true
        }
        ListView {
            id: list
            visible: root.raw.length > 0
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(contentHeight, root.maxH)
            clip: true
            spacing: 2
            model: root.raw
            currentIndex: 0
            focus: true
            activeFocusOnTab: true
            keyNavigationEnabled: true
            boundsBehavior: Flickable.StopAtBounds
            highlightMoveDuration: 0
            T.ScrollBar.vertical: Scroller {}
            Keys.onPressed: (e) => {
                if (root.checklist && (e.key === Qt.Key_Space || e.key === Qt.Key_Return || e.key === Qt.Key_Enter) && currentIndex >= 0) {
                    root.toggle(currentIndex); e.accepted = true
                }
            }
            delegate: Item {
                id: d
                required property var modelData
                required property int index
                readonly property bool on: root.checklist && root.isDone(index)
                readonly property bool cur: ListView.isCurrentItem && list.activeFocus
                width: list.width - (list.contentHeight > list.height ? 10 : 0)
                implicitHeight: Math.max(Theme.rowH, txt.implicitHeight + Theme.sp.sm * 2)
                height: implicitHeight
                Accessible.role: root.checklist ? Accessible.CheckBox : Accessible.ListItem
                Accessible.name: root.text(modelData)
                Accessible.checkable: root.checklist
                Accessible.checked: on
                Accessible.onToggleAction: root.toggle(index)
                Rectangle {
                    anchors.fill: parent
                    radius: Theme.r.sm
                    color: hov.hovered ? Qt.alpha(Theme.text, 0.05) : "transparent"
                    border.width: d.cur ? Theme.focusW : 0
                    border.color: Theme.focusRing
                }
                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: Theme.sp.md
                    anchors.rightMargin: Theme.sp.xs
                    spacing: Theme.sp.md
                    // box
                    Rectangle {
                        visible: root.checklist
                        Layout.preferredWidth: 18; Layout.preferredHeight: 18
                        Layout.alignment: Qt.AlignVCenter
                        radius: 5
                        color: d.on ? Theme.accentFill : "transparent"
                        border.width: d.on ? 0 : 1.5
                        border.color: Theme.strokeStrong
                        Icon { anchors.centerIn: parent; visible: d.on; name: "check"; size: 14; color: Theme.textOnAccent }
                        Accessible.ignored: true
                    }
                    Label {
                        visible: !root.checklist
                        text: String(d.index + 1)
                        role: "caption"; faint: true
                        Layout.preferredWidth: 18
                        horizontalAlignment: Text.AlignRight

                        Accessible.ignored: true
                    }
                    Label {
                        id: txt
                        Layout.fillWidth: true
                        text: root.text(d.modelData)
                        dim: d.on
                        font.strikeout: d.on
                        Accessible.ignored: true
                    }
                    IconButton {
                        visible: !root.checklist && (hov.hovered || d.cur)
                        iconName: "content_copy"; tip: qsTr("Copy note")
                        onClicked: root.copy(txt.text)
                    }
                }
                HoverHandler { id: hov }
                TapHandler {
                    onTapped: { list.currentIndex = d.index; list.forceActiveFocus(); if (root.checklist) root.toggle(d.index) }
                }
            }
        }
    }
}
