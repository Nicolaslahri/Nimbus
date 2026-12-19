import QtQuick
import QtQuick.Layouts
import QtQuick.Controls.Basic

Rectangle {
    id: bar
    required property var ui
    property alias field: editor
    readonly property bool recording: ui.listening || ui.transcribing
    readonly property bool working: recording || ui.busy
    readonly property bool driving: ui.mode === "drive"
    readonly property bool drafted: editor.text.trim() !== ""
    readonly property bool blocked: ui.askConsent || ui.confirm !== null
    implicitHeight: 84 + Math.round(32 * ui.fs)
    radius: 25
    // Esc from anywhere inside the bar (a focused button, the field) means the same as the global Esc.
    Keys.onEscapePressed: ui.pressEsc()
    Accessible.role: Accessible.Pane
    Accessible.name: "Nimbus command bar"
    transformOrigin: Item.Bottom
    onVisibleChanged: if (visible) arrive.restart()
    ParallelAnimation {
        id: arrive
        NumberAnimation { target: bar; property: "scale"; from: 0.91; to: 1; duration: 320; easing.type: Easing.OutQuint }
        NumberAnimation { target: bar; property: "opacity"; from: 0; to: 1; duration: 150 }
    }
    gradient: Gradient {
        GradientStop { position: 0; color: bar.ui.hc ? "#000000" : bar.ui.barTop }
        GradientStop { position: 1; color: bar.ui.hc ? "#000000" : bar.ui.barBot }
    }
    border.width: ui.hc ? 2 : 1
    border.color: ui.hc ? (recording ? ui.cyan : ui.ink) : recording ? ui.cyan : ui.busy ? ui.violet : editor.activeFocus ? bar.ui.dim : bar.ui.edge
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
        Accessible.ignored: true
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: bar.ui.cyan }
            GradientStop { position: 1; color: bar.ui.violet }
        }
        Rectangle { anchors.fill: parent; anchors.margins: 1; radius: 24; color: bar.ui.hc ? "#000000" : bar.ui.well }
    }
    SignalWave {
        id: wave
        ui: bar.ui
        anchors.right: parent.right; anchors.rightMargin: 65
        y: 2; height: 64; width: 152
        opacity: bar.drafted || editor.inputMethodComposing || ui.fs > 1.25 ? 0 : 1  // decoration: gives way to large text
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
            font.pixelSize: Math.round(18 * bar.ui.fs)
            color: bar.ui.ink
            selectionColor: bar.ui.violet
            selectedTextColor: "#131527"
            placeholderTextColor: bar.ui.dim
            placeholderText: bar.ui.status === "Loading speech model…" && !bar.ui.voiceReady
                             || bar.ui.status === "Didn't catch that" ? bar.ui.status : "Ask " + bar.ui.assistantName + " anything…"
            Accessible.name: "Ask " + bar.ui.assistantName
            Accessible.description: placeholderText
            onAccepted: bar.ui.palette.open && bar.ui.palette.hasItems ? bar.ui.palette.runSelected() : bar.ui.send(text)
            onTextEdited: {
                if (bar.ui.palette.open) bar.ui.palette.search(text)
                else if (bar.ui.showSettings) bar.ui.showSettings = false
            }
            Keys.onEscapePressed: bar.ui.pressEsc()
            Keys.onPressed: (e) => {
                const p = bar.ui.palette, ctrl = e.modifiers & Qt.ControlModifier
                if (ctrl && e.key === Qt.Key_K) { p.toggle(); e.accepted = true; return }
                if (!p.open) return
                if (e.key === Qt.Key_Down || (e.key === Qt.Key_Tab && !(e.modifiers & Qt.ShiftModifier)) || (ctrl && (e.key === Qt.Key_N || e.key === Qt.Key_J))) { p.move(1); e.accepted = true }
                else if (e.key === Qt.Key_Up || e.key === Qt.Key_Backtab || (ctrl && (e.key === Qt.Key_P))) { p.move(-1); e.accepted = true }
                else if (e.key === Qt.Key_PageDown) { p.move(5); e.accepted = true }
                else if (e.key === Qt.Key_PageUp) { p.move(-5); e.accepted = true }
            }
        }
        Column {
            visible: bar.working
            width: parent.width
            anchors.verticalCenter: parent.verticalCenter
            spacing: 3
            Text {
                width: parent.width; elide: Text.ElideLeft; textFormat: Text.PlainText
                text: bar.ui.partial || (bar.ui.transcribing ? "Transcribing…" : bar.recording ? "Listening…" : bar.ui.status)
                font.family: bar.ui.sans; font.pixelSize: Math.round(17 * bar.ui.fs); color: bar.ui.ink
                Accessible.role: Accessible.StaticText
            }
            Text {
                visible: bar.ui.partial !== ""
                width: parent.width; elide: Text.ElideRight
                text: bar.ui.status
                font.family: bar.ui.sans; font.pixelSize: Math.round(13 * bar.ui.fs); color: bar.ui.dim
            }
        }
    }
    NimbusButton {
        ui: bar.ui
        anchors.right: parent.right; anchors.rightMargin: 15
        width: Math.round(42 * Math.min(ui.fs, 1.4)); height: width; y: Math.round((68 - height) / 2); iconSize: 23
        id: submit
        objectName: "submit"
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
            Layout.maximumWidth: Math.round(208 * Math.min(ui.fs, 1.5))
            hint: "Choose a model"
            selected: ui.showSettings && ui.page === 1
            enabled: !bar.working
            onClicked: bar.openPage(1)
        }
        OfflineBadge { ui: bar.ui; enabled: !bar.working }
        Item { Layout.fillWidth: true }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working
            clip: true && !bar.drafted
            symbol: "bolt"; text: ui.fs > 1.4 ? "" : "Quick actions"
            hint: "Search commands, apps, files and routines (Ctrl+K)"
            selected: ui.palette.open
            onClicked: ui.palette.toggle()
        }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working && !!bar.ui.usage && bar.ui.usage.today.tokens > 0
            symbol: "monitoring"; fallback: "▥"; text: bar.ui.usage ? bar.ui.usage.label : ""
            hint: "Token usage today"
            selected: ui.showUsage
            onClicked: ui.showUsage = !ui.showUsage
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
            symbol: "remove"; fallback: "−"; hint: "Collapse " + bar.ui.assistantName
            onClicked: ui.expanded = false
        }
    }
}
