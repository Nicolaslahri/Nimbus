import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

// Microphone setup: pick the input, watch the live level, measure the room's noise floor, get a gain suggestion
// and hear what Nimbus makes of a test recording. Talks to voice/listen.py through ui.micSend and ui.micMessage.
// Shared by the Linux and Windows bars.
Rectangle {
    id: card
    required property var ui
    function send(line) { if (card.ui && card.ui.micSend) card.ui.micSend(line) }   // visibility can change before ui is bound
    property var devices: []
    property string selected: ""
    property real gain: 1
    property real floorRms: 0
    property real level: 0          // 0..1, the live meter
    property string phase: ""       // "", "floor", "speech" or "test": a measurement is running
    property string floorText: ""
    property string speechText: ""
    property real suggested: 0
    property string testText: ""
    property string problem: ""

    Layout.fillWidth: true
    implicitHeight: body.implicitHeight + 36
    visible: !!ui && ui.expanded && ui.showMic && !ui.busy && ui.confirm === null && !ui.showSettings
    radius: 24
    gradient: Gradient {
        GradientStop { position: 0; color: Qt.tint("#1b1d30", Qt.alpha(card.ui.cyan, 0.06)) }
        GradientStop { position: 1; color: "#171928" }
    }
    border.color: Qt.alpha(card.ui.cyan, 0.28)
    NumberAnimation { id: arrive; target: card; property: "opacity"; from: 0; to: 1; duration: 160 }
    onVisibleChanged: {
        if (visible) {
            arrive.restart()
            problem = ""; phase = ""; testText = ""; speechText = ""; floorText = ""; suggested = 0
            card.send("mic list")
            card.send("mic meter on")
        } else {
            card.send("mic meter off")
            level = 0
        }
    }
    readonly property bool icons: !!ui && ui.iconFont === true   // asked once by the root

    Connections {
        target: card.ui
        function onMicMessage(m) {
            if (m.kind === "devices") {
                card.devices = m.devices; card.selected = m.selected; card.gain = m.gain; card.floorRms = m.floor
            } else if (m.kind === "level") {
                card.level = Math.min(1, Math.max(0, m.level))
            } else if (m.kind === "measuring") {
                card.phase = m.what; card.problem = ""
            } else if (m.kind === "floor") {
                card.phase = ""; card.floorRms = m.floor
                card.floorText = "Room noise: " + m.quality + " (" + m.db + " dB)"
                card.send("mic meter on")
            } else if (m.kind === "speech") {
                card.phase = ""; card.suggested = m.heard ? m.gain : 0
                card.speechText = m.advice
                card.send("mic meter on")
            } else if (m.kind === "test") {
                card.phase = ""; card.testText = m.text === "" ? "I heard nothing. Try the test again." : m.text
                card.send("mic meter on")
            } else if (m.kind === "error") {
                card.phase = ""; card.problem = m.error
            }
        }
    }

    component Caption: Text {
        Layout.fillWidth: true; wrapMode: Text.Wrap
        font.family: card.ui.sans; font.pixelSize: 13; color: card.ui.dim
    }

    ColumnLayout {
        id: body
        x: 20; y: 18; width: parent.width - 40; spacing: 12
        RowLayout {
            Layout.fillWidth: true
            Text {
                Layout.fillWidth: true; text: "Set up your microphone"
                font.family: card.ui.sans; font.pixelSize: 19; font.weight: Font.DemiBold; color: card.ui.ink
            }
            NimbusButton {
                ui: card.ui; symbol: "close"; fallback: "✕"; hint: "Close"
                onClicked: card.ui.showMic = false
            }
        }
        Caption { text: card.devices.length > 0 ? "Pick the one you talk into." : "No microphones listed. Nimbus uses the system default." }
        ColumnLayout {
            Layout.fillWidth: true; spacing: 4
            Repeater {
                model: card.devices.slice(0, 6)
                NimbusButton {
                    required property var modelData
                    Layout.fillWidth: true
                    ui: card.ui; selected: modelData.id === card.selected; accent: card.ui.cyan
                    symbol: "mic"; fallback: "•"
                    text: modelData.name + (modelData.default ? "  (default)" : "")
                    enabled: card.phase === ""
                    onClicked: { card.send("mic use " + modelData.id); card.send("mic meter on") }
                }
            }
        }
        // live level meter
        Rectangle {
            Layout.fillWidth: true; implicitHeight: 12; radius: 6; color: Qt.rgba(1, 1, 1, 0.07)
            Rectangle {
                height: parent.height; radius: 6
                width: Math.max(6, parent.width * card.level)
                color: card.level > 0.85 ? card.ui.danger : card.ui.cyan
                Behavior on width { NumberAnimation { duration: 70 } }
            }
        }
        Caption {
            text: card.phase === "floor" ? "Stay quiet for two seconds…"
                : card.phase === "speech" ? "Say a sentence in your normal voice…"
                : card.phase === "test" ? "Recording four seconds, say anything…"
                : card.floorText !== "" ? card.floorText : "Say something: the bar should move."
        }
        Caption { visible: card.speechText !== ""; text: card.speechText; color: card.ui.ink }
        Caption {
            visible: card.testText !== ""; color: card.ui.ink
            text: "“" + card.testText + "”"
        }
        Caption { visible: card.problem !== ""; text: card.problem; color: card.ui.danger }
        Flow {
            Layout.fillWidth: true; spacing: 8
            NimbusButton {
                ui: card.ui; implicitHeight: 34; text: "Measure room noise"; enabled: card.phase === ""
                onClicked: card.send("mic floor")
            }
            NimbusButton {
                ui: card.ui; implicitHeight: 34; text: "Check my voice level"; enabled: card.phase === ""
                onClicked: card.send("mic speech")
            }
            NimbusButton {
                ui: card.ui; implicitHeight: 34; primary: true; accent: card.ui.cyan; enabled: card.phase === ""
                visible: card.suggested > 0 && Math.abs(card.suggested - card.gain) >= 0.1
                text: "Use " + card.suggested.toFixed(1) + "× gain"
                onClicked: { card.send("mic gain " + card.suggested); card.suggested = 0 }
            }
            NimbusButton {
                ui: card.ui; implicitHeight: 34; text: "Record and transcribe"; enabled: card.phase === ""
                onClicked: card.send("mic test")
            }
        }
        Caption { text: "Gain " + card.gain.toFixed(1) + "×. Saved automatically; used the next time Nimbus listens." }
    }
}
