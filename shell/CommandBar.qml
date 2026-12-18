import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: bar
    required property var ui
    property alias field: editor
    readonly property bool recording: ui.listening || ui.transcribing
    readonly property bool autoListening: ui.alwaysOn && ui.listening && !ui.transcribing
    readonly property bool working: recording || ui.busy
    readonly property bool driving: ui.mode === "drive"
    readonly property bool drafted: editor.text.trim() !== ""
    readonly property bool blocked: ui.askConsent || ui.confirm !== null
    implicitHeight: 116
    radius: 25
    transformOrigin: Item.Bottom
    onVisibleChanged: if (visible) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: bar; property: "scale"; from: 0.91; to: 1; duration: 320; easing.type: Easing.OutQuint }
        NumberAnimation { target: bar; property: "opacity"; from: 0; to: 1; duration: 150 }
    }
    gradient: Gradient {
        GradientStop { position: 0; color: "#272940" }
        GradientStop { position: 1; color: "#161725" }
    }
    border.color: recording ? ui.cyan : ui.busy ? ui.violet : editor.activeFocus ? "#77789f" : "#43455d"
    Behavior on border.color { ColorAnimation { duration: 160 } }

    function openPage(page) {
        const closing = ui.showSettings && ui.page === page
        ui.page = page
        ui.showSettings = !closing
        if (closing) editor.forceActiveFocus()
    }

    // Only a heartbeat from actual microphone frames marks the mic as live.
    property string lastFilter: ""
    property int speechCount: 0
    property int decodedCount: 0
    property int acceptedCount: 0
    readonly property bool micLive: ui.alwaysOn && ui.voiceReady && heartbeat.running
    readonly property bool paused: ui.profileState === "unavailable"
    readonly property string micLabel: !ui.alwaysOn ? "Mic off" : paused ? "Profile unavailable"
        : !ui.voiceReady ? "Starting voice" : !micLive ? "No mic signal"
        : ui.profileState === "recording" ? "Enrolling" : ui.hearing ? "Hearing speech"
        : micCheck.running ? "I can hear you" : feedback.running ? lastFilter : ui.status === "Listening…" ? "Ready for request" : "Listening"
    function meter(speech) {
        if (!ui.alwaysOn) return
        if (speech && !ui.hearing) { speechCount++; feedback.stop() }
        ui.hearing = speech
        heartbeat.restart()
    }
    function confirmMic() { feedback.stop(); micCheck.restart() }
    Timer { id: micCheck; interval: 3200 }
    function filtered(reason) {
        // Ordinary conversation should settle back to Listening without an alert.
        if (reason === "intent") { feedback.stop(); lastFilter = ""; return }
        lastFilter = ({ speaker: "Voice mismatch", unclear: "Unclear speech", call: "Call detected",
                        media: "Media playing", busy: "Task in progress",
                        error: "Voice error" })[reason] || "Try again"
        feedback.restart()
    }
    Timer { id: heartbeat; interval: 1600; onTriggered: { bar.ui.hearing = false; bar.ui.level = 0 } }
    Timer { id: feedback; interval: 3200 }

    // Soft light behind the avatar, with a stronger edge while listening.
    Rectangle {
        x: 14; y: 9; width: 50; height: 50; radius: 25
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: bar.ui.cyan }
            GradientStop { position: 1; color: bar.ui.violet }
        }
        Rectangle { anchors.fill: parent; anchors.margins: 1; radius: 24; color: "#24263c" }
    }
    SignalWave {
        id: wave
        ui: bar.ui
        anchors.right: parent.right; anchors.rightMargin: 65
        y: 3; height: 42; width: 152
        opacity: bar.drafted || editor.inputMethodComposing ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: 180 } }
    }
    Row {
        anchors.horizontalCenter: wave.horizontalCenter
        y: 43; spacing: 6; opacity: wave.opacity
        Rectangle {
            anchors.verticalCenter: parent.verticalCenter
            width: 7; height: 7; radius: 4
            color: !bar.ui.alwaysOn ? bar.ui.dim : !bar.micLive || bar.paused || feedback.running
                   ? "#ffc083" : bar.ui.hearing ? bar.ui.cyan : "#65e6b2"
            Behavior on color { ColorAnimation { duration: 110 } }
        }
        Text {
            text: bar.micLabel
            font.family: bar.ui.sans; font.pixelSize: 12; font.weight: Font.Medium
            color: bar.ui.hearing ? bar.ui.cyan : "#d3d5e9"
        }
    }
    // The host draws its draggable avatar in the left inset.
    Item {
        x: 76; y: 0; height: 68; width: parent.width - x - 76 - (wave.opacity > 0 ? 144 : 0)
        TextField {
            id: editor
            anchors.fill: parent
            visible: !bar.working
            clip: true
            enabled: !bar.blocked
            background: null
            padding: 0
            font.family: bar.ui.sans
            font.pixelSize: 18
            color: bar.ui.ink
            selectionColor: bar.ui.violet
            selectedTextColor: "#131527"
            placeholderTextColor: bar.ui.dim
            placeholderText: bar.ui.status === "Listening…" ? "Listening…" : bar.ui.status === "Loading speech model…" && !bar.ui.voiceReady
                             || bar.ui.status === "Didn't catch that" ? bar.ui.status : "Ask Nimbus anything…"
            Accessible.name: "Ask Nimbus"
            onAccepted: bar.ui.send(text)
            onTextEdited: if (bar.ui.showSettings) bar.ui.showSettings = false
            Keys.onEscapePressed: bar.ui.pressEsc()
        }
        Column {
            visible: bar.working
            width: parent.width
            anchors.verticalCenter: parent.verticalCenter
            spacing: 3
            Text {
                width: parent.width; elide: Text.ElideLeft; textFormat: Text.PlainText
                text: bar.ui.partial || (bar.ui.transcribing ? "Transcribing…" : bar.recording ? "Listening…" : bar.ui.status)
                font.family: bar.ui.sans; font.pixelSize: 17; color: bar.ui.ink
            }
            Text {
                visible: bar.ui.partial !== ""
                width: parent.width; elide: Text.ElideRight
                text: bar.ui.status
                font.family: bar.ui.sans; font.pixelSize: 13; color: bar.ui.dim
            }
        }
    }
    NimbusButton {
        ui: bar.ui
        anchors.right: parent.right; anchors.rightMargin: 15
        y: 13; width: 42; height: 42; iconSize: 23
        id: submit
        primary: true
        onSymbolChanged: pop.restart()
        SequentialAnimation {
            id: pop
            NumberAnimation { target: submit.contentItem; property: "scale"; to: 0.7; duration: 75 }
            NumberAnimation { target: submit.contentItem; property: "scale"; to: 1; duration: 210; easing.type: Easing.OutBack }
        }
        enabled: !bar.blocked && !ui.transcribing
        accent: ui.busy ? ui.danger : bar.drafted || bar.recording ? ui.cyan : ui.violet
        symbol: ui.busy || bar.autoListening ? "stop" : ui.transcribing ? "hourglass_top" : bar.drafted || bar.recording ? "arrow_upward" : "mic"
        fallback: ui.busy || bar.autoListening ? "■" : ui.transcribing ? "…" : bar.drafted || bar.recording ? "↑" : "◉"
        hint: ui.busy ? "Stop task" : bar.autoListening ? "Cancel listening" : ui.transcribing ? "Transcribing" : bar.recording ? "Send recording" : bar.drafted ? "Send request" : "Start speaking"
        onClicked: {
            if (ui.busy) ui.stop()
            else if (bar.recording || !bar.drafted) ui.talkDown()
            else ui.send(editor.text)
        }
    }
    Rectangle { x: 18; y: 68; width: parent.width - 36; height: 1; color: bar.ui.hairline }
    RowLayout {
        x: 14; y: 76; width: parent.width - 28; spacing: 5
        enabled: !bar.blocked
        NimbusButton {
            ui: bar.ui
            symbol: bar.driving ? "mouse" : "visibility"
            text: bar.driving ? "Drive" : "Dry run"
            accent: bar.driving ? "#ffca89" : ui.cyan
            selected: true
            hint: "Change control mode"
            enabled: !bar.working
            onClicked: bar.openPage(0)
        }
        NimbusButton {
            ui: bar.ui
            symbol: "auto_awesome"
            text: ui.modelLabel() + "  ▾"
            Layout.maximumWidth: 208
            hint: "Choose a model"
            selected: ui.showSettings && ui.page === 1
            enabled: !bar.working
            onClicked: bar.openPage(1)
        }
        Item { Layout.fillWidth: true }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working
            clip: true && !bar.drafted
            symbol: "bolt"; text: "Quick actions"
            selected: ui.showSettings && ui.page === 2
            onClicked: bar.openPage(2)
        }
        NimbusButton {
            ui: bar.ui
            visible: ui.listening && !ui.transcribing
            text: "Cancel"; onClicked: ui.stop()
        }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working
            clip: true
            symbol: "tune"; fallback: "⚙"; hint: "Settings"
            selected: ui.showSettings && ui.page === 0
            onClicked: bar.openPage(0)
        }
        NimbusButton {
            ui: bar.ui
            symbol: "remove"; fallback: "−"; hint: "Collapse Nimbus"
            onClicked: ui.expanded = false
        }
    }
}
