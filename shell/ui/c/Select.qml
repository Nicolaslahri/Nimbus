import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic as T
import ".."

// Dropdown. model: [{value,label,hint?}] or plain strings. Type-ahead, Up/Down, Enter.
T.ComboBox {
    id: control
    property string label: ""
    property string valueKey: "value"
    textRole: "label"
    implicitWidth: 240
    implicitHeight: Math.max(36, Theme.hit)
    hoverEnabled: true
    focusPolicy: Qt.StrongFocus
    opacity: enabled ? 1 : 0.38
    Accessible.role: Accessible.ComboBox
    Accessible.name: label !== "" ? label : displayText
    Accessible.description: displayText
    readonly property var selectedValue: currentIndex >= 0 && model[currentIndex] !== undefined
        ? (model[currentIndex].value !== undefined ? model[currentIndex].value : model[currentIndex]) : undefined

    background: Rectangle {
        radius: Theme.r.sm
        color: Theme.surfaceInput
        border.width: control.popup.visible || control.visualFocus ? 2 : 1
        border.color: control.popup.visible || control.visualFocus ? Theme.accent : Theme.strokeStrong
        Rectangle { anchors.fill: parent; radius: parent.radius; color: Qt.alpha(Theme.text, control.hovered ? 0.05 : 0) }
    }
    contentItem: Text {
        leftPadding: 12; rightPadding: 32
        text: control.displayText
        color: Theme.text
        font: Type.font("body")
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        renderType: Text.NativeRendering
        Accessible.ignored: true
    }
    indicator: Icon {
        x: control.width - width - 8; y: (control.height - height) / 2
        name: "expand_more"; size: 20; color: Theme.textDim
        rotation: control.popup.visible ? 180 : 0
        Behavior on rotation { NumberAnimation { duration: Motion.fast } }
    }
    delegate: T.ItemDelegate {
        id: dlg
        required property var model
        required property int index
        width: control.width - 8
        height: Math.max(36, Theme.hit)
        highlighted: control.highlightedIndex === index
        hoverEnabled: true
        contentItem: RowLayout {
            spacing: 8
            Label { Layout.fillWidth: true; text: dlg.model[control.textRole] !== undefined ? dlg.model[control.textRole] : dlg.model.modelData
                wrapMode: Text.NoWrap; elide: Text.ElideRight }
            Icon { visible: control.currentIndex === dlg.index; name: "check"; size: 20; color: Theme.accentText }
        }
        background: Rectangle {
            radius: Theme.r.xs
            color: dlg.highlighted || dlg.hovered ? Theme.surfaceRaised : "transparent"
            Rectangle { visible: control.currentIndex === dlg.index; width: 3; height: 16; radius: 1.5
                anchors.verticalCenter: parent.verticalCenter; x: 0; color: Theme.accent }
        }
        Accessible.role: Accessible.ListItem
        Accessible.name: dlg.model[control.textRole] !== undefined ? dlg.model[control.textRole] : String(dlg.model.modelData)
    }
    popup: T.Popup {
        y: control.height + 4
        width: control.width
        height: Math.min(contentItem.implicitHeight + 8, 320)
        padding: 4
        modal: false
        closePolicy: T.Popup.CloseOnEscape | T.Popup.CloseOnPressOutside
        enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: Motion.base } }
        contentItem: ListView {
            clip: true
            implicitHeight: contentHeight
            model: control.popup.visible ? control.delegateModel : null
            currentIndex: control.highlightedIndex
            T.ScrollBar.vertical: Scroller {}
        }
        background: Item {
            Elevation { level: 2; radius: Theme.r.sm }
            Rectangle { anchors.fill: parent; radius: Theme.r.sm; color: Theme.surfaceBase
                border.width: 1; border.color: Theme.hc ? Theme.text : Theme.stroke }
        }
    }
    FocusRing { target: control }
}
