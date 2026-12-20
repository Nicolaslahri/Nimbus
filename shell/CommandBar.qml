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
    // One slim capsule. The second row only exists while it has something to say (slash prompts, @-mentions,
    // the offline badge); it slides open under the field.
    readonly property int rowH: Math.round(58 * Math.max(1, Math.min(ui.fs, 1.6)))
    readonly property bool extras: picking || (!working && ((ui.mentionItems || []).length > 0 || ui.offline === true || ui.offlineQueued > 0))
    property real extraH: extras ? Math.round(32 * ui.fs) + 10 : 0
    Behavior on extraH { enabled: bar.ui.reducedMotion !== true; NumberAnimation { duration: 180; easing.type: Easing.OutCubic } }
    readonly property color tint: ui.busy ? ui.violet : ui.cyan
    implicitHeight: rowH + extraH
    radius: Math.min(rowH / 2, 30)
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
        // [orb-hero] the capsule grows out of the orb: it starts small at the edge facing it (transformOrigin, set by the host)
        PropertyAction { target: bar; property: "scale"; value: bar.heroMode ? 0.62 : 0.91 }
        ParallelAnimation {
            NumberAnimation { target: bar; property: "scale"; from: bar.heroMode ? 0.62 : 0.91; to: 1; duration: bar.heroMode ? 380 : 320; easing.type: Easing.OutQuint }
            NumberAnimation { target: bar; property: "opacity"; from: 0; to: 1; duration: 170 }
        }
    }
    ParallelAnimation {                                        // [orb-hero] collapse, 220 ms InCubic
        id: leave
        NumberAnimation { target: bar; property: "scale"; to: bar.heroMode ? 0.7 : 0.96; duration: 220; easing.type: Easing.InCubic }
        NumberAnimation { target: bar; property: "opacity"; to: 0; duration: 220; easing.type: Easing.InCubic }
    }
    // neutral smoked glass: no colour of its own, so the orb is the only light on screen
    color: bar.ui.hc ? "#000000" : "#eb0c0d12"
    border.width: ui.hc ? 2 : 1
    border.color: ui.hc ? (recording ? ui.cyan : ui.ink) : working ? Qt.alpha(tint, .55) : editor.activeFocus ? "#3dffffff" : "#1fffffff"
    Behavior on border.color { ColorAnimation { duration: 160 } }

    function openPage(page) {
        const closing = ui.showSettings && ui.page === page
        ui.page = page
        ui.showSettings = !closing
        if (closing) editor.forceActiveFocus()
    }

    // [orb-hero] where the orb lands: a 50 px square, nothing drawn
    Item { id: avatarSlotItem; x: 8; y: Math.round((bar.rowH - 44) / 2); width: 44; height: 44 }
    readonly property int contentX: heroMode ? 24 : 64
    // Soft light behind the avatar, with a stronger edge while listening.
    Rectangle {
        visible: !bar.heroMode   // [orb-hero] the orb-only look has no ring
        x: 8; y: Math.round((bar.rowH - 44) / 2); width: 44; height: 44; radius: 22
        Accessible.ignored: true
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: bar.ui.cyan }
            GradientStop { position: 1; color: bar.ui.violet }
        }
        Rectangle { anchors.fill: parent; anchors.margins: 1; radius: 21; color: bar.ui.hc ? "#000000" : bar.ui.well }
    }
    SignalWave {
        id: wave
        ui: bar.ui
        // the orb is the voice now: the ribbon only keeps the old look (no hero orb) company
        anchors.right: tools.left; anchors.rightMargin: 4
        y: Math.round((bar.rowH - height) / 2); height: 40; width: 110
        gain: 0.5
        visible: !bar.heroMode
        opacity: bar.drafted || editor.inputMethodComposing || ui.fs > 1.25 ? 0 : 1  // decoration: gives way to large text
        Behavior on opacity { NumberAnimation { duration: 180 } }
    }
    // The host draws its draggable avatar in the left inset.
    Item {
        x: bar.contentX; y: 0; height: bar.rowH
        width: tools.x - x - 8 - (wave.visible && wave.opacity > 0 ? 114 : 0)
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
        anchors.right: parent.right; anchors.rightMargin: Math.round((bar.rowH - height) / 2)
        width: Math.round(42 * Math.min(ui.fs, 1.4)); height: width; y: Math.round((bar.rowH - height) / 2); iconSize: 22
        id: submit
        objectName: "submit"
        ring: true
        onSymbolChanged: pop.restart()
        SequentialAnimation {
            id: pop
            NumberAnimation { target: submit.contentItem; property: "scale"; to: 0.7; duration: 75 }
            NumberAnimation { target: submit.contentItem; property: "scale"; to: 1; duration: 210; easing.type: Easing.OutBack }
        }
        enabled: !bar.blocked && !ui.transcribing
        accent: ui.busy ? ui.danger : bar.tint
        symbol: ui.busy ? "stop" : ui.transcribing ? "hourglass_top" : bar.drafted || bar.recording ? "arrow_upward" : "mic"
        fallback: ui.busy ? "■" : ui.transcribing ? "…" : bar.drafted || bar.recording ? "↑" : "◉"
        hint: ui.busy ? "Stop task" : ui.transcribing ? "Transcribing" : bar.recording ? "Send recording" : bar.drafted ? "Send request" : "Start speaking"
        onClicked: {
            if (ui.busy) ui.stop()
            else if (bar.recording || !bar.drafted) ui.talkDown()
            else ui.send(editor.text)
        }
    }
    // ---- second row, only while needed: slash prompts, or the offline badge and @-mentions
    RowLayout {
        visible: bar.picking && bar.extraH > 20
        x: 16; y: bar.rowH; width: parent.width - 32; spacing: 5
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
        visible: !bar.picking && bar.extras && bar.extraH > 20
        x: 16; y: bar.rowH; width: parent.width - 32; spacing: 5
        enabled: !bar.blocked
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
    }
    // ---- the tools, in the capsule beside the main button. They step aside while you type.
    RowLayout {
        id: tools
        anchors.right: submit.left; anchors.rightMargin: 6
        y: Math.round((bar.rowH - height) / 2)
        spacing: 1
        enabled: !bar.blocked
        readonly property bool shown: !bar.working && !bar.drafted
        NimbusButton {
            ui: bar.ui
            visible: tools.shown
            text: ui.modelLabel() + "  ▾"
            Layout.maximumWidth: Math.round(150 * Math.min(ui.fs, 1.5))
            hint: "Choose a model"
            selected: ui.showSettings && ui.page === 1
            onClicked: bar.openPage(1)
        }
        NimbusButton {
            ui: bar.ui
            visible: tools.shown && !!bar.ui.usage && bar.ui.usage.today.tokens > 0 && ui.fs <= 1.4
            text: bar.ui.usage ? bar.ui.usage.label : ""
            hint: "Token usage today"
            selected: ui.showUsage
            onClicked: ui.showUsage = !ui.showUsage
        }
        NimbusButton {
            ui: bar.ui
            visible: tools.shown
            symbol: "bolt"; fallback: "ϟ"
            hint: "Quick actions: search commands, apps, files and routines (Ctrl+K)"
            selected: ui.quickPalette.open
            onClicked: ui.quickPalette.toggle()
        }
        NimbusButton {
            objectName: "jobsButton"
            ui: bar.ui
            visible: tools.shown
            symbol: "event_upcoming"; fallback: "◷"
            text: ui.schedCount > 0 ? String(ui.schedCount) : ""
            hint: "Scheduled jobs"
            selected: ui.showJobs
            onClicked: { ui.showJobs = !ui.showJobs; if (!ui.showJobs) editor.forceActiveFocus() }
        }
        NimbusButton {
            ui: bar.ui
            visible: tools.shown
            symbol: "tune"; fallback: "⚙"; hint: "Settings"
            selected: ui.showSettings && ui.page === 0
            // Linux: the full settings window. Windows has no such window, so it keeps the quick popup.
            onClicked: ui.hasSettingsApp === true ? ui.openFullSettings() : bar.openPage(0)
        }
        NimbusButton {
            ui: bar.ui
            visible: ui.listening && !ui.transcribing
            text: "Cancel"; onClicked: ui.stop()
        }
        NimbusButton {
            ui: bar.ui
            visible: !bar.drafted
            symbol: "remove"; fallback: "−"; hint: "Collapse " + bar.ui.assistantName
            onClicked: ui.expanded = false
        }
    }
}
