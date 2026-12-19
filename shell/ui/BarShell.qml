import QtQuick
import QtQuick.Layouts
import "c"
import "BarShell"

// BarShell: the assistant bar. Orb | live caption / input | state, profile, usage, offline pills | stop or mic.
// One state machine drives everything: `status`.
//   idle listening hearing transcribing thinking acting awaiting speaking error offline
// Data in: properties. Commands out: signals (host maps them to ui.send(...)).
// Naming: `status` replaces the spec's `state` (reserved by Item); `isFolded` + signal folded(bool).
FocusScope {
    id: root

    // ---- in (bound from `ui`) ----
    property string status: "idle"
    property real level: 0                  // 0..1 mic or speech level
    property string heard: ""               // event heard (live caption, filled while hearing)
    property string reply: ""               // event say (latest reply line)
    property string profile: ""
    property real usage: -1                 // 0..1 of budget, <0 unknown (hidden)
    property bool offline: false
    property bool ptt: false                // push-to-talk key is down
    property string dock: "top"             // top | bottom : decides where the footer hints sit
    property bool paused: false
    property string request: ""             // request being worked on, shown while busy
    property string lastRequest: ""         // Up arrow recalls this
    property bool paletteOpen: false        // the quick-actions palette is open: arrows move its list, Enter runs the row
    property bool paletteHasItems: false
    property bool panelOpen: false          // palette or sub-panel open: Esc closes it first
    property string hintsMode: "auto"       // auto (while focused) | on | off
    property string draft: ""               // initial / external draft text
    property bool isFolded: false

    // ---- out ----
    signal run(string text)
    signal stop()
    signal togglePalette()                  // Ctrl+K
    signal closePanel()                     // Esc while panelOpen: the host closes whatever is open (palette, sub-panel)
    signal edited(string text)              // the user typed (not programmatic text): hosts drive palette search and @mentions
    signal paletteMove(int delta)           // Down / Tab / Ctrl+N|J, Up / Shift+Tab / Ctrl+P, PageDown / PageUp, while paletteOpen
    signal paletteRun()                     // Enter while the palette is open and has results
    signal openSettings(string page)
    signal folded(bool folded)
    signal toggleListen()                   // orb or mic button when nothing is running

    // ---- public API ----
    property alias field: input            // the TextInput: hosts (bar.qml) and the palette read/write it as composer.field
    function focusInput() { if (isFolded) unfold(); input.forceActiveFocus() }
    function fold() { if (!isFolded) { isFolded = true; folded(true) } }
    function unfold() { if (isFolded) { isFolded = false; folded(false) } }
    readonly property bool wantsKeyboard: input.activeFocus     // host: KeyboardFocus OnDemand while true, None otherwise
    readonly property string text: input.text
    readonly property bool busy: ["transcribing", "thinking", "acting", "awaiting", "speaking"].indexOf(status) >= 0
    readonly property bool capturing: status === "listening" || status === "hearing"
    readonly property bool editable: !capturing && status !== "transcribing"
    readonly property bool compact: width < 600

    readonly property var labels: ({
        idle: qsTr("Ready"), listening: qsTr("Listening"), hearing: qsTr("Hearing you"), transcribing: qsTr("Transcribing"),
        thinking: qsTr("Thinking"), acting: qsTr("Working"), awaiting: qsTr("Waiting for you"), speaking: qsTr("Speaking"),
        error: qsTr("Something went wrong"), offline: qsTr("Offline") })
    readonly property string stateLabel: labels[status] || status

    implicitWidth: Theme.stackW
    implicitHeight: isFolded ? Theme.barH : Theme.barH + hints.height + (hints.height > 0 ? Theme.sp.xs : 0)
    activeFocusOnTab: false
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Nimbus bar")

    // ---- state machine side effects ----
    property string prevStatus: "idle"
    onStatusChanged: {
        var s = status, p = prevStatus
        if (s === "listening" && p !== "hearing") Sfx.play("listenStart")
        if ((p === "listening" || p === "hearing") && !(s === "listening" || s === "hearing" || s === "transcribing")) Sfx.play("listenStop")
        if (s === "idle" && (p === "listening" || p === "hearing")) announcer.announce(qsTr("Stopped listening"), false)
        else if (s === "error" || s === "awaiting") announcer.announce(stateLabel, true)
        else if (s !== "hearing") announcer.announce(stateLabel, false)
        if (s === "idle") shownRequest = ""
        prevStatus = s
    }
    onHeardChanged: if (capturing || status === "transcribing") input.text = heard
    onDraftChanged: if (draft !== "") input.text = draft
    onRequestChanged: shownRequest = request
    property string shownRequest: ""
    Component.onCompleted: { if (draft !== "") input.text = draft; prevStatus = status }
    onVisibleChanged: if (visible && !isFolded) Qt.callLater(function () { input.forceActiveFocus() })

    Announcer { id: announcer }

    // ---- Esc ladder: panel, draft text, running work / listening, then fold ----
    function escapeLadder() {
        if (panelOpen) { closePanel(); return true }
        if (input.text !== "" && editable && !busy) { input.text = ""; return true }
        if (capturing || busy || status === "error") { stop(); return true }
        fold(); return true
    }
    function submit() {
        if (paletteOpen && paletteHasItems) { paletteRun(); return }
        var t = input.text.trim()
        if (t === "" || !editable) return
        shownRequest = t
        run(t)
        input.text = ""
    }
    // Ctrl+K is the TextInput's own "delete to end of line" shortcut, so the palette keys are handled in the
    // input's Keys.onPressed (before it), and again here for when focus sits elsewhere in the bar.
    function paletteKey(e) {
        var ctrl = e.modifiers & Qt.ControlModifier, shift = e.modifiers & Qt.ShiftModifier
        if (e.key === Qt.Key_K && ctrl) { togglePalette(); e.accepted = true; return }
        if (!paletteOpen) return
        if (e.key === Qt.Key_Down || (e.key === Qt.Key_Tab && !shift) || (ctrl && (e.key === Qt.Key_N || e.key === Qt.Key_J))) { paletteMove(1); e.accepted = true }
        else if (e.key === Qt.Key_Up || e.key === Qt.Key_Backtab || (ctrl && e.key === Qt.Key_P)) { paletteMove(-1); e.accepted = true }
        else if (e.key === Qt.Key_PageDown) { paletteMove(5); e.accepted = true }
        else if (e.key === Qt.Key_PageUp) { paletteMove(-5); e.accepted = true }
    }
    Keys.onPressed: function (e) {
        if (e.key === Qt.Key_Escape) e.accepted = escapeLadder()
        else paletteKey(e)
    }

    // ---- folded: orb only ----
    Rectangle {
        id: foldedBar
        visible: root.isFolded
        width: Theme.barH; height: Theme.barH
        radius: width / 2
        color: Theme.surface
        border.width: 1
        border.color: Theme.stroke
        Elevation { level: 2; radius: foldedBar.radius }
        OrbButton {
            anchors.centerIn: parent
            status: root.status; level: root.level
            onClicked: root.unfold()
            Accessible.description: qsTr("Show the Nimbus bar")
        }
    }

    // ---- full bar ----
    Rectangle {
        id: bar
        visible: !root.isFolded
        width: parent.width
        height: Theme.barH
        y: root.dock === "bottom" ? hints.height + (hints.height > 0 ? Theme.sp.xs : 0) : 0
        radius: Theme.r.lg
        color: Theme.surface
        border.width: Theme.hc ? 2 : 1
        border.color: input.activeFocus ? Theme.accent : Theme.stroke
        Behavior on border.color { ColorAnimation { duration: Motion.fast } }
        Elevation { level: 2; radius: bar.radius }

        RowLayout {
            anchors.fill: parent
            anchors.leftMargin: Theme.sp.sm
            anchors.rightMargin: Theme.sp.md
            spacing: Theme.sp.sm

            OrbButton {
                id: orbBtn
                status: root.status; level: root.level
                onClicked: root.busy || root.capturing ? root.stop() : root.toggleListen()
            }

            // caption / input
            Item {
                id: field
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 120
                clip: true

                // state label stays visible when there is no text (distinct from colour)
                Text {
                    id: ph
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width
                    elide: Text.ElideRight
                    visible: input.text === "" && root.shownRequest === "" && root.reply === ""
                    text: root.status === "idle" ? qsTr("Ask Nimbus") : root.stateLabel
                    color: root.status === "idle" ? Theme.textFaint : (root.status === "error" ? Theme.danger : Theme.textDim)
                    font: Type.font("bodyLg")
                    renderType: Text.NativeRendering
                    Accessible.ignored: true
                }
                // reply line (say) when nothing is typed
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    visible: input.text === "" && root.shownRequest === "" && root.reply !== ""
                    text: root.reply
                    color: Theme.text
                    font: Type.font("bodyLg")
                    renderType: Text.NativeRendering
                    Accessible.role: Accessible.StaticText
                    Accessible.name: qsTr("Nimbus said: %1").arg(root.reply)
                }
                // request being worked on, dim, under the busy state
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    visible: input.text === "" && root.shownRequest !== ""
                    text: root.shownRequest
                    color: Theme.textDim
                    font: Type.font("bodyLg")
                    renderType: Text.NativeRendering
                    Accessible.role: Accessible.StaticText
                    Accessible.name: qsTr("Request: %1").arg(root.shownRequest)
                }
                // live caption: show the tail with a leading ellipsis (TextInput would clip mid-glyph)
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    visible: root.capturing && input.text !== ""
                    text: input.text
                    elide: Text.ElideLeft
                    maximumLineCount: 1
                    color: Theme.text
                    font: Type.font("bodyLg")
                    renderType: Text.NativeRendering
                    Accessible.ignored: true
                }
                // unfocused draft longer than the field: show its start with an ellipsis, not a mid-glyph cut
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width
                    readonly property bool over: input.contentWidth > field.width
                    visible: over && !input.activeFocus && !root.capturing && input.text !== ""
                    text: input.text
                    elide: Text.ElideRight
                    maximumLineCount: 1
                    color: input.color
                    font: Type.font("bodyLg")
                    renderType: Text.NativeRendering
                    Accessible.ignored: true
                }
                TextInput {
                    id: input
                    anchors.verticalCenter: parent.verticalCenter
                    width: parent.width
                    opacity: root.capturing || (input.contentWidth > field.width && !input.activeFocus) ? 0 : 1
                    readOnly: !root.editable
                    color: root.capturing ? Theme.textDim : Theme.text
                    selectionColor: Theme.accentFill
                    selectedTextColor: Theme.textOnAccent
                    font: Type.font("bodyLg")
                    clip: true
                    focus: true
                    selectByMouse: true
                    renderType: Text.NativeRendering
                    cursorDelegate: Rectangle { width: 2; color: Theme.accent; visible: input.activeFocus && !input.readOnly }
                    Accessible.role: Accessible.EditableText
                    Accessible.name: qsTr("Ask Nimbus")
                    Accessible.description: root.capturing ? qsTr("Live caption of what you are saying") : qsTr("Type a request and press Enter")
                    Accessible.editable: !readOnly
                    onTextEdited: root.edited(text)
                    Keys.onPressed: function (e) { root.paletteKey(e) }
                    Keys.onReturnPressed: root.submit()
                    Keys.onEnterPressed: root.submit()
                    Keys.onUpPressed: function (e) {
                        if (!root.paletteOpen && root.editable && root.lastRequest !== "" && (text === "" || text === root.lastRequest)) {
                            text = root.lastRequest; cursorPosition = text.length
                        } else e.accepted = false
                    }
                }
                // live-caption cue: caret-less hint that the text is still being written
                Rectangle {
                    visible: root.capturing && input.text !== ""
                    anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                    width: 6; height: 6; radius: 3
                    color: Theme.accent
                    SequentialAnimation on opacity {
                        running: visible && !Motion.reduced
                        loops: Animation.Infinite
                        NumberAnimation { to: 0.25; duration: 500 }
                        NumberAnimation { to: 1; duration: 500 }
                    }
                }
            }

            Waveform {
                id: wave
                visible: !root.compact && (root.capturing || root.status === "thinking" || root.status === "speaking")
                Layout.preferredWidth: 72
                Layout.preferredHeight: 28
                bars: 14
                barWidth: 3
                mode: root.status === "thinking" ? "thinking" : root.status === "speaking" ? "speaking"
                    : root.status === "hearing" ? "hearing" : root.status === "listening" ? "listening" : "idle"
                level: root.level
            }

            StatusPill {
                visible: root.paused
                interactive: false
                iconName: "pause"; text: qsTr("Paused"); tone: "warning"
            }
            StatusPill {
                visible: root.ptt
                interactive: false
                iconName: "mic"; text: qsTr("Push to talk"); tone: "accent"
            }
            StatusPill {
                visible: root.offline
                iconName: "cloud_off"; text: qsTr("Offline"); tone: "warning"
                spoken: qsTr("Offline. Open system status")
                onClicked: root.openSettings("system")
            }
            StatusPill {
                visible: root.usage >= 0
                iconName: root.usage >= 1 ? "error" : root.usage >= 0.8 ? "warning" : "monitoring"
                tone: root.usage >= 1 ? "danger" : root.usage >= 0.8 ? "warning" : "neutral"
                text: qsTr("%1%").arg(Math.round(root.usage * 100))
                spoken: qsTr("Usage, %1 percent of budget").arg(Math.round(root.usage * 100))
                onClicked: root.openSettings("usage")
            }
            StatusPill {
                visible: root.profile !== "" && !root.compact
                iconName: "person"; text: root.profile; maxTextWidth: 88
                spoken: qsTr("Profile %1. Open profiles").arg(root.profile)
                onClicked: root.openSettings("profiles")
            }
            IconButton {
                iconName: root.capturing || root.busy ? "stop" : "mic"
                tip: root.capturing ? qsTr("Stop listening") : root.busy ? qsTr("Stop") : qsTr("Start listening")
                tone: root.capturing || root.busy ? "danger" : "neutral"
                onClicked: root.capturing || root.busy ? root.stop() : root.toggleListen()
            }
        }
    }

    // ---- footer hints ----
    Item {
        id: hints
        visible: !root.isFolded && height > 0
        width: parent.width
        readonly property bool want: root.hintsMode === "on" || (root.hintsMode === "auto" && root.activeFocus)
        height: want ? Theme.sp.xxl : 0
        opacity: want ? 1 : 0
        clip: true
        y: root.dock === "bottom" ? 0 : Theme.barH + Theme.sp.xs
        Behavior on height { NumberAnimation { duration: Motion.base; easing.type: Motion.enter } }
        Behavior on opacity { NumberAnimation { duration: Motion.base } }
        Accessible.ignored: true
        Row {
            anchors.left: parent.left; anchors.leftMargin: Theme.sp.md
            anchors.verticalCenter: parent.verticalCenter
            spacing: Theme.sp.lg
            Repeater {
                model: root.capturing ? [ { k: ["Esc"], t: qsTr("Cancel") }, { k: ["Ctrl", "K"], t: qsTr("Actions") } ]
                    : root.busy ? [ { k: ["Esc"], t: qsTr("Stop") }, { k: ["Ctrl", "K"], t: qsTr("Actions") } ]
                    : [ { k: ["Enter"], t: qsTr("Run") }, { k: ["Ctrl", "K"], t: qsTr("Actions") },
                        { k: ["Up"], t: qsTr("Last request") }, { k: ["Esc"], t: qsTr("Hide") } ]
                Row {
                    required property var modelData
                    spacing: Theme.sp.xs
                    KeyCap { keys: modelData.k; dim: true; anchors.verticalCenter: parent.verticalCenter }
                    Text { text: modelData.t; color: Theme.textFaint; font: Type.font("caption")
                        anchors.verticalCenter: parent.verticalCenter; renderType: Text.NativeRendering; Accessible.ignored: true }
                }
            }
        }
    }
}
