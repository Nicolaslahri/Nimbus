// The card behind the camera pill: which features are reading the camera, where their frames go, and a Camera off
// button. 600 px wide like the other island cards.
import QtQuick
import QtQuick.Layouts

Rectangle {
    id: card
    required property var ui
    signal dismissed()
    readonly property var cam: ui.camera || ({})
    readonly property bool cloud: cam.level === "cloud"
    readonly property color tone: cloud ? "#ffca89" : ui.danger   // see CameraDot: the one amber exception
    readonly property var feats: cam.features || []
    width: 600
    implicitHeight: body.implicitHeight + 36
    height: implicitHeight
    radius: 22
    gradient: Gradient {
        orientation: Gradient.Horizontal
        GradientStop { position: 0; color: Qt.tint("#181a2b", Qt.alpha(card.tone, 0.13)) }
        GradientStop { position: 1; color: "#141623" }
    }
    border.color: ui.hairline
    onVisibleChanged: if (visible) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
        NumberAnimation { target: card; property: "scale"; from: 0.95; to: 1; duration: 300; easing.type: Easing.OutCubic }
    }

    ColumnLayout {
        id: body
        x: 18; y: 18; width: parent.width - 36
        spacing: 12
        RowLayout {
            spacing: 8
            Text { text: "videocam"; font.family: "Material Symbols Rounded"; font.pixelSize: 20; color: card.tone }
            Text {
                text: "Camera is on"; Layout.fillWidth: true
                font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.tone
            }
            Text {
                text: card.cloud ? "Frames go to a cloud model" : "Frames stay on this computer"
                font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
            }
        }
        Repeater {
            model: card.feats
            delegate: Rectangle {
                required property var modelData
                Layout.fillWidth: true
                implicitHeight: 44; radius: 14
                color: Qt.rgba(1, 1, 1, 0.06); border.color: Qt.rgba(1, 1, 1, 0.07)
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    x: 14; width: parent.width - 28; elide: Text.ElideRight
                    text: card.ui.cameraTitle(modelData)
                    font.family: card.ui.sans; font.pixelSize: 14; font.weight: Font.Medium; color: card.ui.ink
                }
            }
        }
        Text {
            visible: text !== ""
            text: (card.cam.purposes || []).join(" · ")
            Layout.fillWidth: true; elide: Text.ElideRight
            font.family: card.ui.sans; font.pixelSize: 12; color: card.ui.dim
        }
        RowLayout {
            Item { Layout.fillWidth: true }
            NimbusButton {
                ui: card.ui
                text: "Camera off"; symbol: "videocam_off"; fallback: "×"
                accent: card.ui.danger; selected: true
                hint: "Stop every camera feature now"
                guarded: true
                onClicked: if (armed) { card.ui.toClient({ cmd: "camera", op: "kill", source: "island-card" }); card.dismissed() }
            }
        }
    }
}
