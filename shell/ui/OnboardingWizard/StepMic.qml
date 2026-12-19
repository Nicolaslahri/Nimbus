import QtQuick
import QtQuick.Layouts
import "."

// StepMic (part 4): "Let Nimbus hear you". Allow the microphone, see the level move, see the speech engine get ready.
//
// Step contract (plan section 9): root FocusScope with ob, setup, live, osName, busy, send(), advance(), skip(), back(),
// onShown(), onHidden().
//
// Reads (from `live`):  mic_devices {devices[{id,name,default}], selected, permission, os, code?, detail?}
//                       perm {id:"mic", status granted|denied|unknown}      mic_level {level, peak}
//                       voice_status {phase loading|downloading|ready|error, pct, device, detail, code?}
//                       mic_error {code mic_busy|mic_none, detail}          (the voice process could not open the stream)
// Sends:                mic_list {probe?}   mic_select {id}   mic_meter {on}   mic_open_settings   voice_engine_retry
//
// Grant is detected, never confirmed by a button: mic_list is polled while the step is shown, and the screen follows
// live.perm and live.mic_devices. The level meter runs only while this step is shown (mic_meter on in onShown, off in onHidden).
// One primary: Allow microphone, then (once heard) Continue. "Use typing only" is the skip and is always there.
FocusScope {
    id: root

    // ---- step contract ----
    property var ob: ({})
    property var setup: ({})
    property var live: ({})
    property string osName: "linux"
    property bool busy: false
    property real maxCardHeight: 460              // the wizard host sets this; the body scrolls beyond it
    signal send(string cmd, var payload)
    signal advance()
    signal skip()
    signal back()

    // ---- what the daemon and the voice process said ----
    readonly property var devs: live && live.mic_devices ? live.mic_devices : null
    readonly property var permEv: live && live.perm && live.perm.id === "mic" ? live.perm : null
    readonly property var levelEv: live && live.mic_level ? live.mic_level : null
    readonly property var vs: live && live.voice_status ? live.voice_status : null
    readonly property var streamErr: live && live.mic_error && live.mic_error !== dismissedError ? live.mic_error : null
    property var dismissedError: null

    readonly property var deviceList: devs && devs.devices ? devs.devices : []
    readonly property string permission: permEv && permEv.status !== "unknown" ? permEv.status
        : devs && devs.permission ? devs.permission : "unknown"
    readonly property string devCode: devs && devs.code ? devs.code : ""
    readonly property real level: levelEv && levelEv.level !== undefined ? Number(levelEv.level) : 0
    readonly property real peak: levelEv && levelEv.peak !== undefined ? Number(levelEv.peak) : level
    readonly property string selectedId: devs && devs.selected ? devs.selected : ""

    // checking -> ask | denied | none | error | ready
    readonly property string mode: {
        if (streamErr) return "error"
        if (permission === "denied" || devCode === "mic_denied") return "denied"
        if (devs === null && permEv === null) return "checking"
        if (deviceList.length === 0) return "none"
        if (permission === "granted") return "ready"
        return "ask"
    }
    readonly property bool engineError: vs !== null && vs.phase === "error"

    // ---- "I can hear you": the level crossed the threshold twice (it has to fall back between the two) ----
    readonly property real upAt: 0.15
    readonly property real downAt: 0.06
    property int crossings: 0
    property bool armed: true
    readonly property bool stepDone: stepStatus === "ok"        // coming back to a finished step: no need to talk again
    readonly property string stepStatus: {
        var st = ob && ob.steps ? ob.steps : []
        for (var i = 0; i < st.length; ++i) if (st[i].id === "mic") return st[i].status || ""
        return ""
    }
    readonly property bool heard: crossings >= 2 || stepDone
    onLevelChanged: {
        if (mode !== "ready") return
        if (armed && level >= upAt) { armed = false; crossings += 1 }
        else if (!armed && level <= downAt) armed = true
    }
    onModeChanged: {
        if (mode === "ready" && visible) root.send("mic_meter", { on: true })   // the stream may have failed before the grant
        if (mode !== "ready") { crossings = 0; armed = true }
    }

    property bool probing: false          // Allow microphone pressed, waiting for the answer
    onDevsChanged: probing = false

    function onShown() {
        crossings = 0; armed = true; probing = false; dismissedError = null
        root.send("mic_list", {})
        root.send("mic_meter", { on: true })
        poll.restart()
        Qt.callLater(function () { frame.focusHeading() })
    }
    function onHidden() {
        poll.stop(); probeTimeout.stop()
        root.send("mic_meter", { on: false })
    }

    function allow() {
        probing = true
        probeTimeout.restart()
        root.send("mic_list", { probe: true })
    }
    function recheck() {
        dismissedError = live ? live.mic_error : null
        root.send("mic_list", {})
        root.send("mic_meter", { on: true })
    }
    function openSettings() { root.send("mic_open_settings", {}) }
    function retryEngine() { root.send("voice_engine_retry", {}) }
    function runFix(cmd) {   // the ErrorPanel's fix command, mapped onto this step's own commands
        if (cmd.indexOf("perm_open_settings") === 0) openSettings()
        else if (cmd.indexOf("setup_fix:voice_engine") === 0) retryEngine()
        else if (cmd.indexOf("rescan") === 0 || cmd === "retry") recheck()
        else if (cmd === "skip") root.skip()
    }

    Timer {   // grant, plug-in and unplug are noticed without any button
        id: poll
        interval: 2500; repeat: true
        running: root.visible && root.mode !== "error"
        onTriggered: root.send("mic_list", {})
    }
    Timer { id: probeTimeout; interval: 4000; onTriggered: root.probing = false }

    // ---- voice engine line ----
    readonly property string engineText: {
        if (!vs) return ""
        if (vs.phase === "loading") return qsTr("Loading the speech model…")
        if (vs.phase === "downloading") {
            var note = vs.detail ? vs.detail + ", " + qsTr("first time only") : qsTr("first time only")
            var pct = vs.pct !== undefined && vs.pct !== null && vs.pct !== "" ? "  ·  " + vs.pct + "%" : ""
            return qsTr("Downloading the speech model") + " (" + note + ")" + pct
        }
        if (vs.phase === "ready") return qsTr("Ready")
        return ""
    }
    readonly property bool onCpu: vs !== null && vs.phase === "ready" && vs.device === "cpu"

    implicitWidth: Look.cardWidth
    implicitHeight: frame.implicitHeight
    Accessible.role: Accessible.Pane
    Accessible.name: qsTr("Microphone")

    StepFrame {
        id: frame
        width: parent.width
        ob: root.ob
        stepId: "mic"
        maxCardHeight: root.maxCardHeight
        title: qsTr("Let Nimbus hear you")
        showBack: true
        accent: root.mode === "denied" || root.mode === "none" ? Look.amber : Look.cyan
        tinted: root.mode === "denied" || root.mode === "none"
        skipText: qsTr("Use typing only")
        primaryText: root.mode === "ready" ? qsTr("Continue") : root.mode === "denied" ? qsTr("Open settings")
            : root.mode === "none" ? qsTr("Check again") : (root.osName === "linux" ? qsTr("Test microphone") : qsTr("Allow microphone"))
        primaryEnabled: root.mode === "ready" ? root.heard : (root.mode === "ask" || root.mode === "denied" || root.mode === "none")
        primaryBusy: root.probing
        onPrimary: {
            if (root.mode === "ready") root.advance()
            else if (root.mode === "ask") root.allow()
            else if (root.mode === "denied") root.openSettings()
            else if (root.mode === "none") root.recheck()
        }
        onSkip: root.skip()
        onBack: root.back()

        // ---------------------------------------------------------------- checking
        Txt {
            visible: root.mode === "checking"
            Layout.fillWidth: true
            role: "detail"
            text: qsTr("Looking for your microphone…")
        }

        // ---------------------------------------------------------------- denied (amber, never a dead end)
        Rectangle {
            visible: root.mode === "denied"
            Layout.fillWidth: true
            implicitHeight: deniedCol.implicitHeight + 28
            radius: Look.rTile + 1
            color: Qt.alpha(Look.amber, 0.07)
            border.width: 1
            border.color: Qt.alpha(Look.amber, 0.38)
            Accessible.role: Accessible.AlertMessage
            Accessible.name: qsTr("Microphone is off for Nimbus")
            Accessible.description: qsTr("Typing still works. Turn it on in Settings, then come back.")
            ColumnLayout {
                id: deniedCol
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                spacing: 12
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 12
                    Rectangle {
                        Layout.alignment: Qt.AlignTop
                        implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                        color: Qt.alpha(Look.amber, 0.16)
                        Glyph { anchors.centerIn: parent; name: "mic_off"; size: 20; color: Look.amber }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 2
                        Txt { Layout.fillWidth: true; role: "step"; text: qsTr("Microphone is off for Nimbus"); Accessible.ignored: true }
                        Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("Typing still works. Turn it on in Settings, then come back."); Accessible.ignored: true }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: Look.gapSmall
                    Btn { text: qsTr("Check again"); selected: true; accent: Look.amber; iconName: "refresh"; onClicked: root.recheck() }
                    Item { Layout.fillWidth: true }
                }
            }
        }

        // ---------------------------------------------------------------- no microphone
        Rectangle {
            visible: root.mode === "none"
            Layout.fillWidth: true
            implicitHeight: noneRow.implicitHeight + 28
            radius: Look.rTile + 1
            color: Qt.alpha(Look.amber, 0.07)
            border.width: 1
            border.color: Qt.alpha(Look.amber, 0.38)
            Accessible.role: Accessible.AlertMessage
            Accessible.name: qsTr("No microphone found")
            Accessible.description: qsTr("Plug one in, or use typing only.")
            RowLayout {
                id: noneRow
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 14 }
                spacing: 12
                Rectangle {
                    Layout.alignment: Qt.AlignTop
                    implicitWidth: Look.tileSize; implicitHeight: Look.tileSize; radius: Look.rTileSmall
                    color: Qt.alpha(Look.amber, 0.16)
                    Glyph { anchors.centerIn: parent; name: "mic_off"; size: 20; color: Look.amber }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 2
                    Txt { Layout.fillWidth: true; role: "step"; text: qsTr("No microphone found"); Accessible.ignored: true }
                    Txt { Layout.fillWidth: true; role: "detail"; text: qsTr("Plug one in, or use typing only."); Accessible.ignored: true }
                }
            }
        }

        // ---------------------------------------------------------------- the stream could not open
        ErrorPanel {
            visible: root.mode === "error"
            Layout.fillWidth: true
            code: root.streamErr && root.streamErr.code ? root.streamErr.code : "mic_busy"
            detail: root.streamErr && root.streamErr.detail ? root.streamErr.detail : ""
            primaryFix: true
            onFix: function (cmd) { root.runFix(cmd) }
            onRetry: root.recheck()
        }

        // ---------------------------------------------------------------- ready: meter, device, engine
        MicMeter {
            visible: root.mode === "ready"
            Layout.fillWidth: true
            level: root.level
            peak: root.peak
            active: root.mode === "ready"
        }
        MicDevicePicker {
            objectName: "picker"
            visible: root.mode === "ready"
            Layout.fillWidth: true
            devices: root.deviceList
            selected: root.selectedId
            onPicked: function (id) { root.send("mic_select", { id: id }) }
        }
        RowLayout {   // the prompt, then the tick once the level crossed twice
            visible: root.mode === "ready"
            Layout.fillWidth: true
            spacing: 8
            Glyph { visible: root.heard; name: "check_circle"; size: 20; color: Look.cyan; Layout.alignment: Qt.AlignVCenter }
            Txt {
                Layout.fillWidth: true
                role: root.heard ? "step" : "body"
                color: root.heard ? Look.cyan : Look.ink
                text: root.heard ? qsTr("I can hear you.") : qsTr("Say something. The bar should move.")
            }
        }
        RowLayout {   // voice engine status under the meter
            visible: root.mode === "ready" && root.engineText !== "" && !root.engineError
            Layout.fillWidth: true
            spacing: 8
            Glyph { name: root.vs && root.vs.phase === "ready" ? "check" : "progress_activity"; size: 16
                color: root.vs && root.vs.phase === "ready" ? Look.cyan : Look.violet; Layout.alignment: Qt.AlignVCenter }
            Txt { Layout.fillWidth: true; role: "detail"; tabularNums: true; text: root.engineText }
        }
        Txt {
            visible: root.mode === "ready" && root.onCpu
            Layout.fillWidth: true
            role: "detail"
            text: qsTr("Using your CPU. Replies take a little longer.")
        }
        ErrorPanel {   // the speech engine failed: Retry, or use typing only
            visible: root.mode === "ready" && root.engineError
            Layout.fillWidth: true
            code: root.vs && root.vs.code ? root.vs.code : "voice_engine_failed"
            detail: root.vs && root.vs.detail ? root.vs.detail : ""
            onFix: function (cmd) { root.runFix(cmd) }
            onRetry: root.retryEngine()
        }

        // ---------------------------------------------------------------- the reason, directly above the primary
        Txt {
            visible: root.mode === "ask" || root.mode === "checking"
            Layout.fillWidth: true
            role: "body"
            text: qsTr("Nimbus listens only while you hold the key or say its name, so you can talk instead of typing.")
        }
    }
}
