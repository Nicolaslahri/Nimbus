import QtQuick
import QtQuick.Layouts

// The microphone in use, with "Change" when there is a choice. Change opens the list in place (no popup, so the
// keyboard and the screen reader stay inside the card). One row per input, the chosen one marked in cyan.
//
//   MicDevicePicker { devices: [{id, name, default}]; selected: "id"; onPicked: (id) => ... }
ColumnLayout {
    id: root
    property var devices: []
    property string selected: ""
    property bool open: false
    signal picked(string id)

    readonly property var current: {
        for (var i = 0; i < devices.length; ++i) if (devices[i].id === selected) return devices[i]
        return devices.length > 0 ? devices[0] : null
    }
    readonly property bool choice: devices.length > 1

    spacing: Look.gapSmall
    implicitWidth: Look.cardWidth - 2 * Look.pad
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Microphone")
    Accessible.description: current ? current.name : ""
    onChoiceChanged: if (!choice) open = false

    Rectangle {   // the device in use
        Layout.fillWidth: true
        implicitHeight: Math.max(Look.tileSize + 16, row.implicitHeight + 16)
        radius: Look.rTile
        color: Look.tile
        border.width: 1
        border.color: Look.tileLine
        RowLayout {
            id: row
            anchors { left: parent.left; right: parent.right; verticalCenter: parent.verticalCenter; margins: 10 }
            spacing: 12
            Rectangle {
                implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                color: Qt.alpha(Look.cyan, 0.16)
                Glyph { anchors.centerIn: parent; name: "mic"; size: 20; color: Look.cyan }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 0
                Txt { Layout.fillWidth: true; role: "step"; text: root.current ? root.current.name : ""; elide: Text.ElideRight; maximumLineCount: 2; Accessible.ignored: true }
                Txt { Layout.fillWidth: true; role: "fine"; text: qsTr("Microphone in use"); Accessible.ignored: true }
            }
            Btn {
                visible: root.choice
                text: root.open ? qsTr("Done") : qsTr("Change")
                selected: root.open
                hint: root.open ? qsTr("Close the microphone list") : qsTr("Choose another microphone")
                onClicked: root.open = !root.open
            }
        }
    }

    Repeater {   // the choices
        model: root.open ? root.devices : []
        delegate: Rectangle {
            required property var modelData
            readonly property bool on: modelData.id === root.selected || (root.selected === "" && modelData.default === true)
            Layout.fillWidth: true
            implicitHeight: Look.tileSize + 4
            radius: Look.rTileSmall
            color: on ? Qt.alpha(Look.cyan, 0.13) : (hover.hovered ? Look.hover : "transparent")
            border.width: 1
            border.color: on ? Qt.alpha(Look.cyan, 0.38) : Look.tileLine
            activeFocusOnTab: true
            Accessible.role: Accessible.RadioButton
            Accessible.name: modelData.name
            Accessible.checked: on
            Accessible.focusable: true
            Accessible.onPressAction: root.picked(modelData.id)
            Keys.onReturnPressed: root.picked(modelData.id)
            Keys.onSpacePressed: root.picked(modelData.id)
            HoverHandler { id: hover; cursorShape: Qt.PointingHandCursor }
            TapHandler { onTapped: root.picked(modelData.id) }
            RowLayout {
                anchors { fill: parent; leftMargin: 12; rightMargin: 12 }
                spacing: 10
                Glyph { name: on ? "check" : "mic"; size: 18; color: on ? Look.cyan : Look.dim }
                Txt { Layout.fillWidth: true; text: modelData.name; role: "body"; color: on ? Look.ink : Look.dim; elide: Text.ElideRight; maximumLineCount: 1; Accessible.ignored: true }
                Txt { visible: modelData.default === true; role: "fine"; text: qsTr("Default"); Accessible.ignored: true }
            }
            Rectangle {   // keyboard focus ring: hairline white like Btn
                anchors.fill: parent; radius: parent.radius; color: "transparent"
                border.width: parent.activeFocus ? 1 : 0; border.color: Look.ink
            }
        }
    }
}
