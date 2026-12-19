import QtQuick
import QtQuick.Layouts
import ".."
import "../c"
import ".."

// Review sheet: every Island state from fixture.variants, one Island per block.
Rectangle {
    id: root
    readonly property var fx: typeof fixture !== "undefined" ? fixture : ({})
    color: Theme.bg
    implicitWidth: 760
    implicitHeight: col.implicitHeight + 40
    ColumnLayout {
        id: col
        x: 20; y: 20; width: parent.width - 40
        spacing: 14
        Repeater {
            model: root.fx.variants || []
            ColumnLayout {
                required property var modelData
                Layout.fillWidth: true
                spacing: 4
                Label { text: modelData.title; role: "caption"; faint: true }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: 52
                    radius: Theme.r.md
                    color: Theme.surface
                    border.width: 1; border.color: Theme.stroke
                    Loader {
                        anchors.verticalCenter: parent.verticalCenter
                        x: 6
                        sourceComponent: isl
                        onLoaded: { item.pills = modelData.pills; item.maxWidth = modelData.maxWidth || 700
                            if (modelData.focus !== undefined) item.focusPill(modelData.focus) }
                    }
                    Label { visible: modelData.pills.length === 0; anchors.centerIn: parent; text: qsTr("(hidden: nothing to show)"); role: "caption"; faint: true }
                }
            }
        }
    }
    Component { id: isl; Island { } }
}
