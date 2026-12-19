import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."
import "../c"

// One choice of a single-choice group, with a plain statement of what is kept. Space or Enter picks it.
T.AbstractButton {
    id: opt
    property string title: ""
    property string description: ""
    property string stores: ""          // "Kept: ..."
    property string iconName: ""
    property bool current: false
    signal chosen()
    checkable: false
    padding: Theme.sp.lg
    implicitHeight: col.implicitHeight + padding * 2
    implicitWidth: 360
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.RadioButton
    Accessible.name: title
    Accessible.description: description + (stores !== "" ? " " + stores : "")
    Accessible.checked: current
    Accessible.onPressAction: chosen()
    onClicked: chosen()
    Keys.onReturnPressed: chosen()
    Keys.onEnterPressed: chosen()
    Keys.onSpacePressed: chosen()

    background: Rectangle {
        radius: Theme.r.md
        color: opt.current ? Theme.tint(Theme.accent, 0.08)
            : Qt.alpha(Theme.text, opt.down ? 0.08 : opt.hovered ? 0.04 : 0)
        border.width: opt.current ? 2 : 1
        border.color: opt.current ? Theme.accent : Theme.stroke
        Behavior on color { ColorAnimation { duration: Motion.fast } }
        FocusRing { target: parent; active: opt.visualFocus; radius: Theme.r.md }
    }
    contentItem: RowLayout {
        id: lay
        spacing: Theme.sp.lg
        // radio mark: ring plus dot, so state never rides on colour alone
        Rectangle {
            Layout.alignment: Qt.AlignTop
            Layout.topMargin: 2
            width: 20; height: 20; radius: 10
            color: "transparent"
            border.width: 2
            border.color: opt.current ? Theme.accent : Theme.strokeStrong
            Rectangle { anchors.centerIn: parent; width: 10; height: 10; radius: 5; color: Theme.accent; visible: opt.current }
        }
        ColumnLayout {
            id: col
            Layout.fillWidth: true
            spacing: Theme.sp.xs
            Label { Layout.fillWidth: true; text: opt.title; role: "bodyStrong"; Accessible.ignored: true }
            Label { Layout.fillWidth: true; text: opt.description; dim: true; Accessible.ignored: true }
            RowLayout {
                visible: opt.stores !== ""
                Layout.fillWidth: true
                Layout.topMargin: Theme.sp.xs
                spacing: Theme.sp.sm
                Icon { name: "lock"; size: 16; color: Theme.textDim; Layout.alignment: Qt.AlignTop }
                Label { Layout.fillWidth: true; text: opt.stores; role: "caption"; dim: true; Accessible.ignored: true }
            }
        }
    }
}
