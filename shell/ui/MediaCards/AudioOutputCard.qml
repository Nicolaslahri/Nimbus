import QtQuick
import QtQuick.Layouts
import "../c"
import ".."

// Audio output: pick the default device, per-device volume.
Card {
    id: root
    property var audio: null
    property bool loading: false
    signal setOutput(string id)
    signal setVolume(string id, real v)

    readonly property var outputs: audio && audio.outputs ? audio.outputs : []

    title: qsTr("Audio output")
    icon: "volume_up"
    summary: outputs.length === 0 ? qsTr("No audio outputs") : qsTr("%1 outputs").arg(outputs.length)

    Column {
        visible: root.loading
        Layout.fillWidth: true; spacing: 12
        Repeater { model: 2
            Rectangle { width: parent.width; height: 40; radius: Theme.r.sm; color: Theme.surfaceRaised } }
    }
    EmptyState {
        visible: !root.loading && root.outputs.length === 0
        Layout.fillWidth: true
        icon: "volume_up"
        title: qsTr("No audio outputs")
        help: qsTr("Plug in or pair a device and it will appear here.")
    }
    ColumnLayout {
        visible: !root.loading && root.outputs.length > 0
        Layout.fillWidth: true
        spacing: 8
        Repeater {
            model: root.outputs
            ColumnLayout {
                id: dev
                required property var modelData
                required property int index
                Layout.fillWidth: true
                spacing: 0
                ListRow {
                    Layout.fillWidth: true
                    icon: dev.modelData.bt ? "bluetooth" : "volume_up"
                    title: dev.modelData.name
                    subtitle: Math.round(vol.value) + "%"
                    selected: !!dev.modelData.default
                    pos: dev.index; count: root.outputs.length
                    Accessible.description: (dev.modelData.default ? qsTr("Default output. ") : "") + (dev.modelData.bt ? qsTr("Bluetooth. ") : "")
                        + qsTr("%1 of %2").arg(dev.index + 1).arg(root.outputs.length)
                    onActivated: if (!dev.modelData.default) root.setOutput(dev.modelData.id)
                    Badge { visible: !!dev.modelData.bt; text: qsTr("Bluetooth") }
                    Badge { visible: !!dev.modelData.default; text: qsTr("Default"); tone: "accent"; icon: "check" }
                    Button {
                        visible: !dev.modelData.default
                        text: qsTr("Use")
                        variant: "subtle"
                        Accessible.name: qsTr("Use %1 as output").arg(dev.modelData.name)
                        onClicked: root.setOutput(dev.modelData.id)
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: 44; Layout.rightMargin: 8
                    spacing: 8
                    Slider {
                        id: vol
                        Layout.fillWidth: true
                        label: qsTr("%1 volume").arg(dev.modelData.name)
                        unit: "%"
                        from: 0; to: 100; stepSize: 5
                        Binding { target: vol; property: "value"; value: Math.round((dev.modelData.volume || 0) * 100) / 100; when: !vol.pressed }
                        Accessible.description: qsTr("%1 percent").arg(Math.round(vol.value))
                        onMoved: if (!pressed) root.setVolume(dev.modelData.id, value)
                        onPressedChanged: if (!pressed) root.setVolume(dev.modelData.id, value)
                    }
                }
            }
        }
    }
}
