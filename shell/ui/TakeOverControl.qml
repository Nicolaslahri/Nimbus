import QtQuick
import QtQuick.Layouts
import "."
import "TakeOverControl"

// Take-over surface: control chip, "Your turn" pause banner, step-mode gate. Idle = hidden, zero height.
// Host wiring (see ui.send):  pause() -> {cmd:"pause"}  resume() -> {cmd:"resume"}  step(id) -> {cmd:"step",do:"next",id}
//   skip(id) -> {cmd:"step",do:"skip",id}  stop() -> stop  setStepMode(on) -> {cmd:"step_mode",on}
// Events -> properties: paused/resumed -> paused (+ pauseReason), step_mode {on} -> stepMode,
//   step_wait {id,label,points} -> stepWait (null when answered), controlling from the task running with takeover on.
// Global stop hotkey is registered by the host (works without focus); this surface only displays it.
// Highlighting: the host binds PointerOverlay.marks to stepWait.points and PointerOverlay.controlling to `controlling`.
// Accessible tree: Group "Nimbus is controlling..." > buttons; AlertMessage "Your turn"; Dialog "Next action".
FocusScope {
    id: root
    property bool paused: false
    property string pauseReason: ""
    property bool stepMode: false
    property var stepWait: null                    // {id,label,points[]} or null
    property bool controlling: false
    property var takeoverHotkey: ["Ctrl", "Alt", "Esc"]   // array of caps or "Ctrl+Alt+Esc"

    signal pause()
    signal resume()
    signal step(string id)
    signal skip(string id)
    signal stop()
    signal setStepMode(bool on)
    signal announceRequested(string text, bool urgent)   // host may also use its own Announcer

    readonly property bool waitingStep: stepWait !== null && stepWait !== undefined
    readonly property bool active: controlling || paused || waitingStep
    readonly property string phase: waitingStep ? "waiting-step" : paused ? "paused" : controlling ? "controlling" : "idle"
    readonly property var hotkeyKeys: typeof takeoverHotkey === "string"
        ? (takeoverHotkey === "" ? [] : takeoverHotkey.split("+"))
        : (takeoverHotkey ? Array.prototype.slice.call(takeoverHotkey) : [])

    visible: active
    implicitWidth: Theme.stackW
    implicitHeight: active ? col.implicitHeight : 0
    Accessible.role: Accessible.Grouping
    Accessible.name: qsTr("Take-over controls")

    Announcer { id: live }
    function _say(text, urgent) { live.announce(text, urgent); announceRequested(text, urgent) }

    onControllingChanged: {
        Sfx.play("takeOver")
        _say(controlling ? qsTr("Nimbus is controlling your mouse and keyboard. %1 stops it.").arg(hotkeyKeys.join(qsTr(" plus ")))
                         : qsTr("Nimbus released your mouse and keyboard."), true)
    }
    onPausedChanged: {
        if (paused) Sfx.play("takeOver")
        _say(paused ? qsTr("Paused. Your turn.") : qsTr("Resumed."), true)
    }
    onStepWaitChanged: if (waitingStep)
        _say(qsTr("Next action: %1. Press Enter to continue, S to skip, Escape to stop.").arg(stepWait.label || ""), true)

    ColumnLayout {
        id: col
        width: parent.width
        spacing: Theme.sp.md

        StepGate {
            id: gate
            Layout.fillWidth: true
            visible: root.waitingStep
            focus: visible
            stepId: root.waitingStep ? String(root.stepWait.id || "") : ""
            label: root.waitingStep ? String(root.stepWait.label || "") : ""
            points: root.waitingStep && root.stepWait.points ? root.stepWait.points : []
            defaultContinue: root.stepMode
            onContinueClicked: root.step(stepId)
            onSkipClicked: root.skip(stepId)
            onStopClicked: root.stop()
        }
        PauseBanner {
            Layout.fillWidth: true
            visible: root.paused && !root.waitingStep
            reason: root.pauseReason
            onResumeClicked: root.resume()
            onStopClicked: root.stop()
        }
        ControlChip {
            Layout.alignment: Qt.AlignHCenter
            visible: root.controlling || root.paused || root.waitingStep
            controlling: root.controlling
            paused: root.paused
            stepMode: root.stepMode
            hotkey: root.hotkeyKeys
            onPauseClicked: root.paused ? root.resume() : root.pause()
            onStopClicked: root.stop()
            onStepModeToggled: function (on) { root.setStepMode(on) }
        }
    }
    Keys.onEscapePressed: if (active) root.stop()

    // Preview/test only: render_qml.py supplies `fixture`; absent in the real shell.
    Component.onCompleted: {
        if (typeof fixture === "undefined" || !fixture) return
        for (var k in fixture) if (k in root) root[k] = fixture[k]
    }
}
