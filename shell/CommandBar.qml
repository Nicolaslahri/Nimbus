import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: bar
    required property var ui
    property var feedback: null   // FeedbackState (optional); StatusLine falls back to ui.partial / ui.status without it
    property alias field: editor
    readonly property bool recording: ui.listening || ui.transcribing
    readonly property bool working: recording || ui.busy
    readonly property bool driving: ui.mode === "drive"
    readonly property bool drafted: editor.text.trim() !== ""
    readonly property bool blocked: ui.askConsent || ui.confirm !== null
    // Typing "/" shows the saved prompt shortcuts that fit what is typed, in place of the button row.
    readonly property var matches: {
        const t = editor.text
        if (t.charAt(0) !== "/" || t.indexOf(" ") >= 0 || !ui.prompts) return []
        const q = t.slice(1).toLowerCase()
        return ui.prompts.filter(p => p.name.indexOf(q) >= 0).slice(0, 4)
    }
    readonly property bool picking: matches.length > 0 && !working
    function complete(name) {
        editor.text = "/" + name + " "
        editor.forceActiveFocus()
        editor.cursorPosition = editor.length
    }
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
        y: 2; height: 64; width: 152
        opacity: bar.drafted || editor.inputMethodComposing ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: 180 } }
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
            placeholderText: statusLine.active && !bar.working ? ""
                             : bar.ui.status === "Loading speech model…" && !bar.ui.voiceReady ? bar.ui.status : "Ask Nimbus anything…"
            Accessible.name: "Ask Nimbus"
            onAccepted: bar.ui.send(text)
            onTextEdited: { if (bar.ui.showSettings) bar.ui.showSettings = false; bar.ui.mentionQuery(text) }
            Keys.onEscapePressed: bar.ui.pressEsc()
            Keys.onTabPressed: if (bar.picking) bar.complete(bar.matches[0].name)
        }
        // Heard, thinking, waiting, verifying: see StatusLine.qml. Idle states leave the field alone; a miss or an
        // ignored phrase sits over the empty field and goes away as soon as the user types.
        StatusLine {
            id: statusLine
            ui: bar.ui
            fb: bar.feedback
            anchors.fill: parent
            visible: bar.working || (active && !bar.drafted)
            enabled: false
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
        symbol: ui.busy ? "stop" : ui.transcribing ? "hourglass_top" : bar.drafted || bar.recording ? "arrow_upward" : "mic"
        fallback: ui.busy ? "■" : ui.transcribing ? "…" : bar.drafted || bar.recording ? "↑" : "◉"
        hint: ui.busy ? "Stop task" : ui.transcribing ? "Transcribing" : bar.recording ? "Send recording" : bar.drafted ? "Send request" : "Start speaking"
        onClicked: {
            if (ui.busy) ui.stop()
            else if (bar.recording || !bar.drafted) ui.talkDown()
            else ui.send(editor.text)
        }
    }
    Rectangle { x: 18; y: 68; width: parent.width - 36; height: 1; color: bar.ui.hairline }
    RowLayout {
        visible: bar.picking
        x: 14; y: 76; width: parent.width - 28; spacing: 5
        enabled: !bar.blocked
        Repeater {
            model: bar.matches
            NimbusButton {
                required property var modelData
                ui: bar.ui
                symbol: modelData.scope === "page" ? "language" : "bolt"
                fallback: modelData.scope === "page" ? "◍" : "/"
                text: "/" + modelData.name
                Layout.maximumWidth: 150
                hint: modelData.description
                onClicked: bar.complete(modelData.name)
            }
        }
        Item { Layout.fillWidth: true }
        Text {
            text: "Tab to pick"
            font.family: bar.ui.sans; font.pixelSize: 12; color: bar.ui.dim
        }
    }
    RowLayout {
        visible: !bar.picking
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
        Item {
            Layout.fillWidth: true; implicitHeight: 32; clip: true
            Row {
                anchors.verticalCenter: parent.verticalCenter; spacing: 4
                visible: !bar.working && ui.mentionItems.length > 0
                Repeater {
                    model: ui.mentionItems.slice(0, 4)
                    NimbusButton {
                        required property var modelData
                        ui: bar.ui
                        text: modelData.insert.length > 26 ? modelData.insert.slice(0, 24) + "…" : modelData.insert
                        hint: modelData.label + (modelData.hint ? "  ·  " + modelData.hint : "")
                        selected: true
                        accent: bar.ui.violet
                        onClicked: bar.ui.applyMention(modelData.insert)
                    }
                }
            }
        }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working
            clip: true && !bar.drafted
            symbol: "bolt"; text: "Quick actions"
            selected: ui.showSettings && ui.page === 2
            onClicked: bar.openPage(2)
        }
        NimbusButton {
            objectName: "jobsButton"
            ui: bar.ui
            visible: !bar.working
            symbol: "event_upcoming"; fallback: "◷"
            text: ui.schedCount > 0 ? String(ui.schedCount) : ""
            hint: "Scheduled jobs"
            selected: ui.showJobs
            onClicked: { ui.showJobs = !ui.showJobs; if (!ui.showJobs) editor.forceActiveFocus() }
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
