pragma ComponentBehavior: Bound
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
    readonly property bool drafted: editor.text.trim() !== ""
    // What Enter does: run the highlighted quick action while that list is open, else send the draft.
    function submit() {
        if (bar.ui.quickPalette.open && bar.ui.quickPalette.hasItems) bar.ui.quickPalette.runSelected()
        else if (!bar.blocked) bar.ui.send(editor.text)
    }
    readonly property bool blocked: ui.confirm !== null || (!!ui.repo && ui.repo.modal)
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
    implicitHeight: 84 + Math.round(32 * ui.fs)
    radius: 25
    // Esc from anywhere inside the bar (a focused button, the field) means the same as the global Esc.
    Keys.onEscapePressed: ui.pressEsc()
    Accessible.role: Accessible.Pane
    Accessible.name: "Nimbus command bar"
    transformOrigin: Item.Bottom
    // [orb-hero] In the orb-only look the avatar is the hero orb itself: it flies into `avatarSlot`, so no ring is drawn here.
    readonly property bool heroMode: ui.heroOrb === true && ui.alwaysShowBar !== true
    readonly property Item avatarSlot: avatarSlotItem
    function fold() { if (visible) leave.restart() }          // [orb-hero] the bar fades and shrinks as the orb flies home
    function reopen() { leave.stop(); arrive.restart() }       // [orb-hero] opened again while folding
    onVisibleChanged: if (visible) { leave.stop(); arrive.restart() }
    SequentialAnimation {
        id: arrive
        // [orb-hero] starts 60 ms after the orb leaves, so the orb is moving first
        PropertyAction { target: bar; property: "opacity"; value: 0 }
        PropertyAction { target: bar; property: "scale"; value: 0.91 }
        PauseAnimation { duration: bar.heroMode ? 60 : 0 }
        ParallelAnimation {
            NumberAnimation { target: bar; property: "scale"; from: 0.91; to: 1; duration: 320; easing.type: Easing.OutQuint }
            NumberAnimation { target: bar; property: "opacity"; from: 0; to: 1; duration: 150 }
        }
    }
    ParallelAnimation {                                        // [orb-hero] collapse, 220 ms InCubic
        id: leave
        NumberAnimation { target: bar; property: "scale"; to: 0.96; duration: 220; easing.type: Easing.InCubic }
        NumberAnimation { target: bar; property: "opacity"; to: 0; duration: 220; easing.type: Easing.InCubic }
    }
    color: bar.ui.hc ? "#000000" : "#fa091221"
    border.width: ui.hc ? 2 : 1
    border.color: ui.hc ? (recording ? ui.cyan : ui.ink) : recording ? ui.cyan : ui.busy ? ui.violet : editor.activeFocus ? "#77789f" : "#43455d"
    Behavior on border.color { ColorAnimation { duration: 160 } }

    function openPage(page) {
        const closing = ui.showSettings && ui.page === page
        ui.page = page
        ui.showSettings = !closing
        if (closing) editor.forceActiveFocus()
    }

    // [orb-hero] where the orb lands: a 50 px square, nothing drawn
    Item { id: avatarSlotItem; x: 14; y: 9; width: 50; height: 50 }
    // Soft light behind the avatar, with a stronger edge while listening.
    Rectangle {
        visible: !bar.heroMode   // [orb-hero] the orb-only look has no ring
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
            placeholderText: statusLine.active && !bar.working ? ""
                             : bar.ui.status === "Loading speech model…" && !bar.ui.voiceReady ? bar.ui.status : "Ask " + bar.ui.assistantName + " anything…"
            Accessible.name: "Ask " + bar.ui.assistantName
            Accessible.description: placeholderText
            onAccepted: bar.submit()
            // Enter and the numpad Enter, spelled out. The TextField's own `accepted` is not relied on alone: on Windows
            // the first Enter was seen to do nothing while the click on the arrow worked. A specific key handler is
            // accepted on its own, so the field never also fires onAccepted for the same press (nothing is sent twice,
            // and send() ignores a second call anyway: it clears the field and marks the run busy).
            Keys.onReturnPressed: (e) => bar.submit()
            Keys.onEnterPressed: (e) => bar.submit()
            onTextEdited: {
                if (bar.ui.quickPalette.open) bar.ui.quickPalette.search(text)
                else if (bar.ui.showSettings) bar.ui.showSettings = false
                if (bar.ui.mentionQuery) bar.ui.mentionQuery(text)
            }
            Keys.onEscapePressed: bar.ui.pressEsc()
            Keys.onPressed: (e) => {
                const p = bar.ui.quickPalette, ctrl = e.modifiers & Qt.ControlModifier
                if (ctrl && e.key === Qt.Key_K) { p.toggle(); e.accepted = true; return }
                if (!p.open) return
                if (e.key === Qt.Key_Down || (e.key === Qt.Key_Tab && !(e.modifiers & Qt.ShiftModifier)) || (ctrl && (e.key === Qt.Key_N || e.key === Qt.Key_J))) { p.move(1); e.accepted = true }
                else if (e.key === Qt.Key_Up || e.key === Qt.Key_Backtab || (ctrl && (e.key === Qt.Key_P))) { p.move(-1); e.accepted = true }
                else if (e.key === Qt.Key_PageDown) { p.move(5); e.accepted = true }
                else if (e.key === Qt.Key_PageUp) { p.move(-5); e.accepted = true }
            }
            Keys.onTabPressed: (e) => { if (bar.picking) bar.complete(bar.matches[0].name); else e.accepted = false }  // not picking: Tab moves the quick-actions list (onPressed)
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
            symbol: "auto_awesome"
            text: ui.modelLabel() + "  ▾"
            Layout.maximumWidth: Math.round(208 * Math.min(ui.fs, 1.5))
            hint: "Choose a model"
            selected: ui.showSettings && ui.page === 1
            enabled: !bar.working
            onClicked: bar.openPage(1)
        }
        OfflineBadge { ui: bar.ui; enabled: !bar.working }
        Item {
            Layout.fillWidth: true; implicitHeight: 32; clip: true
            Row {
                anchors.verticalCenter: parent.verticalCenter; spacing: 4
                visible: !bar.working && (bar.ui.mentionItems || []).length > 0
                Repeater {
                    model: (bar.ui.mentionItems || []).slice(0, 4)
                    NimbusButton {
                        required property var modelData
                        ui: bar.ui
                        text: modelData.insert.length > 26 ? modelData.insert.slice(0, 24) + "…" : modelData.insert
                        hint: modelData.label + (modelData.hint ? "  ·  " + modelData.hint : "")
                        selected: true
                        accent: bar.ui.violet
                        onClicked: if (bar.ui.applyMention) bar.ui.applyMention(modelData.insert)
                    }
                }
            }
        }
        NimbusButton {
            ui: bar.ui
            visible: !bar.working
            clip: true && !bar.drafted
            symbol: "bolt"; text: ui.fs > 1.4 ? "" : "Quick actions"
            hint: "Search commands, apps, files and routines (Ctrl+K)"
            selected: ui.quickPalette.open
            onClicked: ui.quickPalette.toggle()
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
            // Linux: the full settings window. Windows has no such window, so it keeps the quick popup.
            onClicked: ui.hasSettingsApp === true ? ui.openFullSettings() : bar.openPage(0)
        }
        NimbusButton {
            ui: bar.ui
            symbol: "remove"; fallback: "−"; hint: "Collapse " + bar.ui.assistantName
            onClicked: ui.expanded = false
        }
    }
}
