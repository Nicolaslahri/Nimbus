// The card behind the Presence pill. When Nimbus has paused something it is the quiet toast "Paused while you were away"
// with a Resume button; otherwise it says what is being watched and offers Stop watching. 600 px like the other island cards.
import QtQuick
import QtQuick.Layouts

Rectangle {
    id: card
    required property var ui
    signal dismissed()
    readonly property var pres: ui.presence || ({})
    readonly property bool toast: pres.toast === true
    readonly property color tone: ui.cyan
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
            Text { text: card.toast ? "pause_circle" : "person"; font.family: "Material Symbols Rounded"; font.pixelSize: 20; color: card.tone }
            Text {
                text: card.toast ? (card.pres.toast_title || "Paused while you were away") : "Watching for you leaving"
                Layout.fillWidth: true; elide: Text.ElideRight
                font.family: card.ui.sans; font.pixelSize: 15; font.weight: Font.DemiBold; color: card.tone
            }
        }
        Text {
            Layout.fillWidth: true; wrapMode: Text.Wrap
            text: card.toast ? "Your media is paused and speech is muted. It resumes when you have been back for a few seconds, or press Resume."
                             : "After " + (card.pres.away_s || 20) + " seconds away it pauses media" + (card.pres.lock ? " and locks the screen after 2 minutes" : "")
                               + ". It counts faces and keeps no pictures."
            font.family: card.ui.sans; font.pixelSize: 14; color: card.ui.ink
        }
        RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            NimbusButton {
                ui: card.ui
                text: "Stop watching"; symbol: "visibility_off"; fallback: "×"
                hint: "End presence watching and let go of the camera"
                onClicked: { card.ui.toClient({ cmd: "camera", op: "presence_stop" }); card.dismissed() }
            }
            NimbusButton {
                ui: card.ui
                visible: card.toast
                text: "Resume"; symbol: "play_arrow"; fallback: "▶"
                accent: card.tone; selected: true
                hint: "Resume what was paused"
                onClicked: { card.ui.toClient({ cmd: "camera", op: "presence_resume" }); card.dismissed() }
            }
        }
    }
}
