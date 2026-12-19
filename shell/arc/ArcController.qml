// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (scene selection and hold rules follow arc_gfx_scene / arc_ui.cpp).
//
// ArcController: turns Nimbus daemon state into an arc scene.
//   ArcController { id: arc; ui: root }      // ui = the shell root (shell.qml or windows/bar.qml)
//   ArcView { scene: arc.scene; seq: arc.seq; micLevel: arc.micLevel; speakLevel: arc.speakLevel ... }
//
// ui must expose: busy, listening, hearing, transcribing, level, confirm, askConsent, errorText, sayText,
// status, bridgeUp, stepsModel (ListModel with icon/label/st), and optionally quiet, idleHidden, reconnecting,
// px, py, screenW, screenH, extConnecting, updating, loadingModel, runningCommand.
//
// NIMBUS-MORE scenes not wired here (their features are not on this branch; scenes are registered and render):
// countdown, alarm, notebook, loop-scroll, lens, doc-scan, vault, pay, otp, clone, eq, handoff, offline.
// Drive them by setting ArcView.scene and ArcView.extra (see ArcView).
// Priority, highest first (16 levels). Tool scenes are held 850 ms after their step ends (screenshot 1450 ms),
// complete 5000 ms. A new tool call or completion bumps `seq`, which restarts the scene without a morph.
import QtQuick

QtObject {
    id: ac
    required property var ui

    // ---- outputs
    readonly property string scene: _wanted
    property int seq: 0
    readonly property real micLevel: Math.min(1, (ui.level || 0) * 1.8)
    property real speakLevel: 0                 // synthetic envelope while speaking (no TTS audio tap in Nimbus)
    readonly property real aimX: _aim(ui.px, ui.screenW, 0.5)
    readonly property real aimY: _aim(ui.py, ui.screenH, 0.5)
    property int scrollDir: 1
    property int keyCount: 2
    property real progress: 0
    readonly property bool muted: ui.quiet === true
    readonly property string toolLabel: _toolLabel
    // the review pause (ui.review: {seconds, t0 ms}, ui.reviewLive): the countdown scene counts down by itself from cdLeft
    readonly property bool reviewing: ui.reviewLive === true && !!ui.review && ui.review.seconds > 0
    readonly property var extra: reviewing ? ({ cdLeft: Math.max(0, ui.review.seconds - (Date.now() - ui.review.t0) / 1000), cdTotal: ui.review.seconds }) : ({})

    property int _tick: 0
    property string _tool: ""
    property string _toolLabel: ""
    property bool _toolRunning: false
    property real _toolEnd: 0
    property real _shotUntil: 0
    property real _completeUntil: 0
    property real _faultUntil: 0
    property real _speakUntil: 0
    property real _tunnelUntil: 0
    property real _learnUntil: 0                 // NIMBUS-MORE: learn scene hold
    property real _lastActivity: Date.now()
    property bool _wasBusy: false

    function _aim(p, size, dflt) {
        if (p === undefined || !size || size <= 0) return dflt
        return Math.max(0, Math.min(1, p / size))
    }

    // icon of the daemon step -> scene (step.icon routing)
    function toolFor(icon, label) {
        switch (icon) {
        case "ads_click": case "drag_pan": case "arrow_selector_tool": case "my_location": return "click"
        case "keyboard": return "type"
        case "keyboard_command_key": return "shortcut"
        case "swap_vert": return "scroll"
        case "open_in_new": case "select_window": case "space_dashboard": return "applaunch"
        case "terminal": return "powershell"
        case "bolt": return "desktop"
        case "hourglass_top": return "thinking"
        case "chat": case "task_alt": return ""
        }
        if (!icon && label) {      // hosts whose step rows carry no icon (the Windows bar)
            const l = label.toLowerCase()
            if (l.indexOf("click") === 0 || l.indexOf("double") === 0 || l.indexOf("drag") === 0 || l.indexOf("move") === 0) return "click"
            if (l.indexOf("type") === 0) return "type"
            if (l.indexOf("press") === 0 || l.indexOf("hold") === 0) return "shortcut"
            if (l.indexOf("scroll") === 0) return "scroll"
            if (l.indexOf("open") === 0) return "applaunch"
        }
        return ""
    }
    function holdFor(scene) { return scene === "screenshot" ? 1450 : 850 }

    // ---- events from the host
    function noteScreenshot() {                 // optional daemon hint, sent just before screen.shot()
        _shotUntil = Date.now() + holdFor("screenshot")
        seq++
        _arm()
    }
    function noteTool(icon, label) {
        const s = toolFor(icon, label)
        if (s === "") return
        _tool = s; _toolLabel = label || ""
        _toolRunning = true
        _toolEnd = Date.now() + holdFor(s)
        if (s === "shortcut") keyCount = /\+.*\+/.test(label || "") ? 3 : 2
        if (s === "scroll") scrollDir = /up/i.test(label || "") ? -1 : 1
        _lastActivity = Date.now()
        seq++
        _arm()
    }
    function noteToolDone() {
        _toolRunning = false
        _toolEnd = Date.now() + holdFor(_tool)
        _arm()
    }
    function noteComplete() { _completeUntil = Date.now() + 5000; seq++; _arm() }
    function noteFault() { _faultUntil = Date.now() + 3500; _arm() }
    function noteSpeech(text) {
        const words = String(text || "").trim().split(/\s+/).filter(x => x).length
        _speakUntil = Date.now() + Math.min(7000, 900 + words * 290)
        _arm()
    }
    // NIMBUS-MORE: memory step "Learned: ..." -> one-shot learn scene (the text is never read)
    function noteLearned() { _learnUntil = Date.now() + 1600; seq++; _arm() }
    function noteBridgeUp() { _tunnelUntil = Date.now() + 1800; _arm() }

    // ---- hold expiry: one single-shot timer, only while a hold is pending
    function _arm() {
        const now = Date.now()
        let next = 0
        for (const t of [_toolEnd, _shotUntil, _completeUntil, _faultUntil, _speakUntil, _tunnelUntil, _learnUntil])
            if (t > now && (next === 0 || t < next)) next = t
        _tick++
        if (next > 0) { holdTimer.interval = Math.max(16, next - now + 8); holdTimer.restart() }
    }
    property Timer holdTimer: Timer { onTriggered: ac._arm() }

    function decide() {
        _tick
        const now = Date.now()
        const u = ui
        // 1 fault
        if (now < _faultUntil || (u.errorText || "") !== "" && now - _lastActivity < 4000) return "fault"
        // 2 reconnecting
        if (u.reconnecting === true) return "reconnecting"
        // 3 waiting for the user
        if (u.confirm || u.askConsent) return "waiting"
        // 3b the review pause: the last few seconds before the final send/post/submit
        if (ac.reviewing) return "countdown"
        // 4 tool scenes
        if (now < _shotUntil) return "screenshot"
        if (_toolRunning || now < _toolEnd) return _tool
        // 5 updating / 6 loading the speech model / 7 running a command
        if (u.updating === true) return "ota"
        if (u.loadingModel === true) return "ignition"
        if (u.runningCommand === true) return "powershell"
        // 8 user speaking, 9 listening
        if (u.listening && (u.level || 0) > 0.06 || u.hearing) return "userspeaking"
        if (u.listening) return "listening"
        // 10 speaking (synthetic), 11 complete, 12 thinking
        if (now < _speakUntil && !u.busy) return "speaking"
        if (now < _learnUntil) return "learn"   // NIMBUS-MORE
        if (now < _completeUntil) return "complete"
        if (u.busy || u.transcribing) return "thinking"
        // 13 wake, 14 quiet, 15 extension / bridge link, 16 idle
        if ((u.status || "") === "Listening…") return "waking"
        if (u.quiet === true) return "muted"
        if (u.extConnecting === true) return "wifi"
        if (now < _tunnelUntil) return "tunnel"
        if (u.idleHidden === true && now - _lastActivity > 8000) return "dormant"
        return u.bridgeUp === true ? "paired" : "ready"
    }
    // re-decide whenever a tracked input changes
    property string _wanted: decide()

    property Connections _steps: Connections {
        target: ac.ui.stepsModel
        ignoreUnknownSignals: true
        function onRowsInserted(parent, first, last) {
            const m = ac.ui.stepsModel
            const i = m.count - 1
            if (i < 0) return
            const row = m.get(i)
            if (/^learned:/i.test(row.label || "")) { ac.noteLearned(); return }   // NIMBUS-MORE
            ac.noteTool(row.icon || "", row.label || "")
        }
        function onDataChanged(tl, br, roles) {
            const m = ac.ui.stepsModel
            const row = m.get(tl.row)
            if (!row) return
            if (row.st === "fail") ac.noteFault()
            if (row.st !== "running" && row.st !== "queued") {
                let running = false
                for (let i = 0; i < m.count; i++) if (m.get(i).st === "running") running = true
                if (!running) ac.noteToolDone()
            }
        }
        function onModelReset() { ac._toolRunning = false }
    }
    property Connections _ui: Connections {
        target: ac.ui
        ignoreUnknownSignals: true
        function onBusyChanged() {
            if (ac.ui.busy) { ac._lastActivity = Date.now(); ac._wasBusy = true }
            else if (ac._wasBusy) {
                ac._wasBusy = false
                ac._toolRunning = false
                if ((ac.ui.errorText || "") !== "") ac.noteFault()
            }
        }
        // finishRun sets busy = false first and the "Done ..." status right after
        function onStatusChanged() {
            if ((ac.ui.status || "").startsWith("Done") && Date.now() - ac._lastActivity < 600000) ac.noteComplete()
        }
        function onErrorTextChanged() { if ((ac.ui.errorText || "") !== "") { ac._lastActivity = Date.now(); ac.noteFault() } }
        function onSayTextChanged() { if ((ac.ui.sayText || "") !== "") { ac._lastActivity = Date.now(); ac.noteSpeech(ac.ui.sayText) } }
        function onBridgeUpChanged() { if (ac.ui.bridgeUp) ac.noteBridgeUp() }
        function onListeningChanged() { ac._lastActivity = Date.now() }
        function onUpdatingChanged() { ac.progress = ac.ui.updating ? ac.progress : 0 }
    }

    // synthetic speaking envelope: syllable-rate bursts with word gaps, only while the scene is speaking
    property real _clock: 0
    property FrameAnimation _env: FrameAnimation {
        running: ac.scene === "speaking"
        onTriggered: {
            ac._clock += frameTime
            const t = ac._clock
            const syl = 0.5 + 0.5 * Math.sin(t * 17.0) * Math.sin(t * 4.3 + 1.2)
            const word = 0.35 + 0.65 * Math.max(0, Math.sin(t * 2.7))
            ac.speakLevel = Math.max(0, Math.min(1, 0.12 + 0.75 * syl * word))
        }
        onRunningChanged: if (!running) ac.speakLevel = 0
    }
}
