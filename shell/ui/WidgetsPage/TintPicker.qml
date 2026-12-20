import QtQuick
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// Seven tint swatches (the daemon's colours) as a radio group: arrows move, Space/Enter pick. Selected = ring + check, never colour alone.
T.Control {
    id: root
    property string current: "yellow"
    property string label: qsTr("Note tint")
    signal picked(string tint)
    Tints { id: tints }
    implicitWidth: row.implicitWidth
    implicitHeight: Math.max(28, Theme.hit)
    focusPolicy: Qt.NoFocus
    Accessible.role: Accessible.RadioButton
    Accessible.name: label
    Row {
        id: row
        anchors.verticalCenter: parent.verticalCenter
        spacing: Theme.sp.sm
        Repeater {
            id: rep
            model: tints.names
            delegate: T.AbstractButton {
                id: sw
                required property string modelData
                required property int index
                readonly property bool sel: tints.norm(root.current) === modelData
                width: 28; height: 28
                focusPolicy: Qt.StrongFocus
                hoverEnabled: true
                checkable: false
                Accessible.role: Accessible.RadioButton
                Accessible.name: tints.label(modelData)
                Accessible.checked: sel
                onClicked: root.picked(modelData)
                Keys.onPressed: function (e) {
                    var d = (e.key === Qt.Key_Right || e.key === Qt.Key_Down) ? 1 : (e.key === Qt.Key_Left || e.key === Qt.Key_Up) ? -1 : 0
                    if (d === 0) return
                    var n = Math.max(0, Math.min(tints.names.length - 1, index + d))
                    rep.itemAt(n).forceActiveFocus(Qt.TabFocusReason)
                    root.picked(tints.names[n])
                    e.accepted = true
                }
                background: Rectangle {
                    radius: 14
                    color: tints.fill(sw.modelData)
                    border.width: sw.sel ? 2 : 1
                    border.color: sw.sel ? Theme.accent : Theme.strokeStrong
                    Rectangle { anchors.fill: parent; radius: parent.radius; color: Qt.alpha(Theme.text, sw.hovered ? 0.08 : 0) }
                }
                contentItem: Item { Icon { anchors.centerIn: parent; visible: sw.sel; name: "check"; size: 16; color: Theme.text } }
                FocusRing { target: sw; radius: 14 }
                HoverHandler { cursorShape: Qt.PointingHandCursor }
                T.ToolTip.visible: hovered
                T.ToolTip.text: tints.label(modelData)
                T.ToolTip.delay: 500
            }
        }
    }
}
