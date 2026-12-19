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
// All 40 scenes are reachable from real events (table in shell/arc/README.md, "Which state shows which scene"):
//   step icon / label  -> click, type, shortcut, scroll, applaunch, powershell, desktop, notebook, lens, doc-scan,
//                         vault, pay, otp, clone, learn; four or more scroll steps in a row -> loop-scroll
//   card events        -> countdown (a timer in its last minute), alarm (a ring card), eq (media playing)
//   "orb" events       -> noteOrb(kind, d): notebook, lens, doc-scan, vault, pay, otp, clone, handoff, loop, offline,
//                         alarm, switching ({kind, on, hold, ...inputs}); the daemon sends them with orb_note()
//   model change       -> switching;  network failure -> offline;  user cancels the review pause -> handoff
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
    readonly property var extra: _extra()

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
    property real _switchUntil: 0                // model switch
    property real _handoffUntil: 0               // the user took over
    property real _ringUntil: 0                  // a timer or reminder is ringing
    property var _timer: null                    // {ends (s since epoch), total (s)} of the soonest running timer
    property bool _playing: false                // a media card says something is playing
    property var _orb: ({})                      // scene -> {until, extra}: scenes the daemon asked for with an "orb" event
    property var _scrolls: []                    // timestamps of recent scroll steps (loop-scroll detection)
    property real _loopUntil: 0
    property real _born: Date.now()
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
        case "terminal": return /\b(git (clone|pull)|npm (i|install|ci)|pip3? install|yarn add|cargo (build|fetch)|set ?up)\b/i.test(label || "") ? "clone" : "powershell"
        case "bolt": return "desktop"
        case "edit_note": return "notebook"
        case "photo_camera": case "videocam": case "camera": return "lens"
        case "document_scanner": case "scanner": return "doc-scan"
        case "key": case "vpn_key": case "password": case "lock": return "vault"
        case "payments": case "credit_card": case "shopping_cart_checkout": return "pay"
        case "sms": case "pin": case "123": return "otp"
        case "download": case "call_split": case "folder_zip": case "account_tree": return "clone"
        case "front_hand": case "pan_tool": return "handoff"
        case "repeat": case "loop": case "sync": return "loop-scroll"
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
        // labels that name a feature the step icons cannot (never the text a Type step enters)
        if (label && icon !== "keyboard") {
            if (/\b(webcam|camera|take a photo)\b/i.test(label)) return "lens"
            if (/\bscan (this |the |a )?(document|page|receipt)\b/i.test(label)) return "doc-scan"
            if (/\b(vault|bitwarden|1password|keepass|password manager)\b/i.test(label)) return "vault"
            if (/\b(checkout|pay now|place order|payment)\b/i.test(label)) return "pay"
            if (/\b(one-time code|verification code|otp|2fa)\b/i.test(label)) return "otp"
        }
        return ""
    }
    function holdFor(scene) { return scene === "screenshot" ? 1450 : scene === "notebook" ? 1500 : 850 }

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
        if (s === "scroll") _noteScroll()
        seq++
        _arm()
    }
    // four scroll steps within 6 s: a continuous task (loop-scroll holds until 2.5 s after the last one)
    function _noteScroll() {
        const now = Date.now()
        const a = _scrolls.filter(t => now - t < 6000)
        a.push(now)
        _scrolls = a
        if (a.length >= 4) _loopUntil = now + 2500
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
    function noteSwitching() { _switchUntil = Date.now() + 1300; seq++; _arm() }
    function noteHandoff() { _handoffUntil = Date.now() + 1800; seq++; _arm() }
    function noteOffline(on) { noteOrb("offline", { on: on !== false, hold: 8000 }) }

    // Cards from instant commands: timers count down in their last minute, a ring card sounds the alarm,
    // the media card says whether music is playing (eq).
    function noteCard(d) {
        if (!d) return
        const now = Date.now()
        if (d.type === "cancelled") {
            if (!d.id || d.id === "media") _playing = false
            if (_timer && (!d.id || _timer.id === d.id)) _timer = null
            if (!d.id || (d.id !== "media" && _ringUntil > now)) _ringUntil = 0
            _arm(); return
        }
        if (d.type === "media") { _playing = d.playing === true; _arm(); return }
        if (d.type === "timer" && d.ends) {
            const total = d.total || Math.max(1, d.ends - now / 1000)
            if (!_timer || d.ends <= _timer.ends || _timer.id === d.id) _timer = { id: d.id || "", ends: d.ends, total: total }
            _arm(); return
        }
        if (d.type === "ring") {
            if (_timer && (!d.id || _timer.id === d.id)) _timer = null
            _ringUntil = now + 20000; seq++; _arm()
        }
    }

    // Generic daemon event {ev: "orb", data: {kind, on, hold, ...inputs}}: show `kind` for `hold` ms (default per kind),
    // or until a later event with on: false. Kinds are scene ids; "loop" is loop-scroll, "camera" is lens.
    // Extra keys (fraction, stage, filled, speed, analysing...) are scene inputs, see ArcView.extra.
    readonly property var _orbDefaults: ({ "notebook": 1500, "lens": 4000, "doc-scan": 4000, "vault": 3000, "pay": 6000,
                                           "otp": 8000, "clone": 8000, "handoff": 1800, "loop-scroll": 5000,
                                           "offline": 8000, "alarm": 20000, "switching": 1300 })
    function noteOrb(kind, d) {
        d = d || {}
        const name = kind === "loop" ? "loop-scroll" : kind === "camera" ? "lens" : kind
        if (_orbDefaults[name] === undefined) return
        const o = Object.assign({}, _orb)
        if (d.on === false) { delete o[name]; _orb = o; _arm(); return }
        const x = {}
        for (const k of Object.keys(d)) if (k !== "kind" && k !== "on" && k !== "hold") x[k] = d[k]
        const was = _orb[name] !== undefined
        o[name] = { until: Date.now() + (d.hold > 0 ? d.hold : _orbDefaults[name]), extra: x }
        _orb = o
        _lastActivity = Date.now()
        if (!was) seq++
        _arm()
    }

    // ---- hold expiry: one single-shot timer, only while a hold is pending
    function _arm() {
        const now = Date.now()
        let next = 0
        const ts = [_toolEnd, _shotUntil, _completeUntil, _faultUntil, _speakUntil, _tunnelUntil, _learnUntil,
                    _switchUntil, _handoffUntil, _ringUntil, _loopUntil]
        for (const k of Object.keys(_orb)) ts.push(_orb[k].until)
        if (_timer) ts.push(_timer.ends * 1000 - 60000)        // the countdown starts one minute before the end
        if (_timer) ts.push(_timer.ends * 1000)
        for (const t of ts)
            if (t > now && (next === 0 || t < next)) next = t
        _tick++
        if (next > 0) { holdTimer.interval = Math.max(16, next - now + 8); holdTimer.restart() }
    }
    property Timer holdTimer: Timer { onTriggered: ac._arm() }

    function _orbOn(name, now) { const o = _orb[name]; return o !== undefined && now < o.until }
    function _timerLeft(now) { return _timer ? _timer.ends - now / 1000 : -1 }

    // per-scene engine inputs (ArcView copies them into the engine every frame)
    function _extra() {
        _tick
        const now = Date.now()
        const sc = _wanted
        if (sc === "countdown") {
            if (reviewing) return { cdLeft: Math.max(0, ui.review.seconds - (now - ui.review.t0) / 1000), cdTotal: ui.review.seconds }
            if (_timer) return { cdLeft: Math.max(0, _timerLeft(now)), cdTotal: _timer.total }
        }
        const o = _orb[sc]
        return o ? o.extra : ({})
    }

    function decide() {
        _tick
        const now = Date.now()
        const u = ui
        // 1 fault
        if (now < _faultUntil || (u.errorText || "") !== "" && now - _lastActivity < 4000) return "fault"
        // 2 reconnecting, no network or model
        if (u.reconnecting === true) return "reconnecting"
        if (_orbOn("offline", now) || u.offline === true) return "offline"
        // 3 waiting for the user, a timer ringing
        if (u.confirm || u.askConsent) return "waiting"
        if (now < _ringUntil || _orbOn("alarm", now)) return "alarm"
        if (now < _handoffUntil || _orbOn("handoff", now)) return "handoff"
        // 3b the review pause: the last few seconds before the final send/post/submit
        if (ac.reviewing) return "countdown"
        // 4 tool scenes
        if (now < _shotUntil) return "screenshot"
        if (_toolRunning || now < _toolEnd) return _tool === "scroll" && now < _loopUntil ? "loop-scroll" : _tool
        // 4b scenes the daemon asked for, a continuous scroll task, a model switch
        for (const k of ["pay", "otp", "vault", "doc-scan", "lens", "clone", "notebook"])
            if (_orbOn(k, now)) return k
        if (now < _loopUntil || _orbOn("loop-scroll", now)) return "loop-scroll"
        if (now < _switchUntil || _orbOn("switching", now)) return "switching"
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
        if (_timer && _timerLeft(now) > 0 && _timerLeft(now) <= 60) return "countdown"
        if (_playing && !u.busy) return "eq"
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
        function onModelChanged() { if (Date.now() - ac._born > 10000 && ac.ui.model) ac.noteSwitching() }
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
