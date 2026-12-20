import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One sticky note, editable in place. Every change is sent as sticky({op, id, ...}) with ops:
// text, title, tint (one of the seven colours), pin, item (index, done|t), add_item (text), delete. The daemon echoes the new note back.
Rectangle {
    id: root
    property var note: ({})
    signal sticky(var op)
    signal deleteRequested()
    Tints { id: tints }

    readonly property var items: note && note.checklist ? note.checklist : []
    readonly property string tint: note && note.tint ? note.tint : "yellow"
    readonly property string heading: {
        var t = (note && note.title ? note.title : "").trim()
        if (t === "") t = (note && note.text ? note.text : "").split("\n")[0].trim()
        return t !== "" ? t : qsTr("Empty note")
    }
    implicitHeight: col.implicitHeight + Theme.sp.md * 2
    implicitWidth: 280
    radius: Theme.r.md
    color: tints.fill(tint)
    border.width: 1
    border.color: note && note.pinned ? Theme.accent : tints.edge(tint)
    Behavior on color { ColorAnimation { duration: Motion.base } }
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Sticky note: %1").arg(heading)

    function bodyFont(strike) { var f = Type.font("body"); f.strikeout = strike; return f }
    function focusText() { area.forceActiveFocus(Qt.TabFocusReason) }

    ColumnLayout {
        id: col
        anchors { left: parent.left; right: parent.right; top: parent.top; margins: Theme.sp.md }
        spacing: Theme.sp.sm

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            TintPicker {
                current: root.tint
                onPicked: function (t) { root.sticky({ op: "tint", id: root.note.id, tint: t }) }
            }
            Item { Layout.fillWidth: true }
            Toggle {
                label: qsTr("Pin")
                Binding on checked { value: !!(root.note && root.note.pinned) }
                Accessible.name: qsTr("Pin to desktop")
                onToggled: root.sticky({ op: "pin", id: root.note.id, pinned: checked })
            }
            IconButton { iconName: "delete"; tip: qsTr("Delete note"); tone: "danger"; onClicked: root.deleteRequested() }
        }

        T.TextField {
            id: titleField
            Layout.fillWidth: true
            text: root.note && root.note.title ? root.note.title : ""
            placeholderText: qsTr("Title (optional)")
            placeholderTextColor: Theme.textDim
            color: Theme.text
            font: Type.font("bodyStrong")
            maximumLength: 60
            background: null
            leftPadding: 0; rightPadding: 0
            implicitHeight: Math.max(28, Theme.hit)
            Accessible.name: qsTr("Note title")
            onEditingFinished: if (text.trim() !== ((root.note && root.note.title) || "")) root.sticky({ op: "title", id: root.note.id, title: text.trim() })
            FocusRing { target: titleField; active: titleField.activeFocus && titleField.focusReason === Qt.TabFocusReason; gap: 0 }
        }

        T.TextArea {
            id: area
            Layout.fillWidth: true
            Layout.minimumHeight: Math.max(56, Type.line("body") * 3)
            text: root.note && root.note.text ? root.note.text : ""
            placeholderText: qsTr("Write a note")
            placeholderTextColor: Theme.textDim
            color: Theme.text
            font: Type.font("body")
            wrapMode: TextEdit.Wrap
            selectionColor: Theme.accent
            selectedTextColor: Theme.textOnAccent
            leftPadding: 0; rightPadding: 0; topPadding: 4; bottomPadding: 4
            background: null
            Accessible.name: qsTr("Note text")
            onActiveFocusChanged: if (!activeFocus && text !== (root.note.text || "")) root.sticky({ op: "text", id: root.note.id, text: text })
            Keys.onEscapePressed: root.forceActiveFocus()
            FocusRing { target: area; active: area.activeFocus && area.focusReason === Qt.TabFocusReason; gap: 0 }
        }

        Repeater {
            model: root.items
            delegate: RowLayout {
                id: it
                required property var modelData
                required property int index
                Layout.fillWidth: true
                spacing: Theme.sp.sm
                T.CheckBox {
                    id: cb
                    checked: !!it.modelData.done
                    implicitWidth: 20; implicitHeight: Math.max(20, Theme.hit)
                    focusPolicy: Qt.StrongFocus
                    Accessible.name: it.modelData.t
                    Accessible.checked: checked
                    indicator: Rectangle {
                        x: 0; y: (cb.height - height) / 2; width: 18; height: 18; radius: Theme.r.xs
                        color: cb.checked ? Theme.accentFill : "transparent"
                        border.width: 2; border.color: cb.checked ? Theme.accentFill : Theme.strokeStrong
                        Icon { anchors.centerIn: parent; visible: cb.checked; name: "check"; size: 16; color: Theme.textOnAccent }
                        FocusRing { target: parent; active: cb.visualFocus }
                    }
                    contentItem: Item {}
                    onToggled: root.sticky({ op: "item", id: root.note.id, index: it.index, done: checked })
                    HoverHandler { cursorShape: Qt.PointingHandCursor }
                }
                Label {
                    Layout.fillWidth: true
                    text: it.modelData.t
                    color: it.modelData.done ? Theme.textDim : Theme.text
                    font: root.bodyFont(!!it.modelData.done)
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.sp.sm
            Icon { name: "add"; size: 16; color: Theme.textDim }
            T.TextField {
                id: addField
                Layout.fillWidth: true
                placeholderText: qsTr("Add checklist item")
                placeholderTextColor: Theme.textDim
                color: Theme.text
                font: Type.font("caption")
                background: null
                leftPadding: 0
                implicitHeight: Math.max(28, Theme.hit)
                Accessible.name: qsTr("Add checklist item")
                onAccepted: if (text.trim() !== "") { root.sticky({ op: "add_item", id: root.note.id, text: text.trim() }); text = "" }
                FocusRing { target: addField; active: addField.activeFocus && addField.focusReason === Qt.TabFocusReason; gap: 0 }
            }
        }
    }
}
