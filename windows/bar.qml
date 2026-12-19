// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// A separate overlay window (overlay.qml) draws the pointer, the target ring and annotations.
// Feedback: the same FeedbackState reducer and the same cards as shell/shell.qml (StatusLine in the CommandBar,
// TaskTray, FailureCard, ChangeReceipt, PermissionPrompt, RunControls, ConnectionNotice, BackgroundList), so the
// two hosts show the same thing for the same daemon events. No Windows-only colours or layouts.
import QtQuick
import QtQuick.Layouts
import "../shell/arc"


Item {
    id: root

    // Whether the icon font is installed, asked once here (Qt.fontFamilies() builds the whole font list every call).
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")

    // ---- settings (persisted by the bridge)
    property string mode: "drive"            // "dry-run" | "drive" (Drive asks for consent once, at the first task)
    property bool driveConsent: false
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property bool askDeletes: false
    property var ptt: ({ enabled: true, key: "Super+Space", mode: "hold", supported: false })  // push-to-talk hotkey, from the daemon
    property var grants: null
    property bool showGrants: false
    property var prompts: []
    property var setup: null
    property var profile: null        // the current mode (Work, Gaming...) from nimbusd's "profile" event
    readonly property bool profilePtt: profile !== null && profile.voice === "ptt"
    property bool setupHidden: false
    property var diagnose: null       // "Test my setup" result from nimbusd; null = card closed
    property var usage: null
    property bool showUsage: false
    property string feedbackLevel: "normal"      // Quiet | Normal | Detailed (settings: Feedback)
    property bool bridgeUp: false
    property bool offline: false        // no internet: Nimbus works on this PC (local model, speech, voice)
    property int offlineQueued: 0           // requests waiting for the internet
    property string offlineHint: ""     // what the offline chip says on hover
    // [id, icon, name]; the daemon sends the full list when it starts
    property var models: [["claude-sonnet-5-5", "", "Sonnet 5.5"], ["claude-opus-5-5", "", "Opus 5.5"], ["claude-haiku-5-5", "", "Haiku 5.5"]]
    property bool expanded: false
    property bool showSettings: false
    property var schedJobs: []       // scheduler rows for JobsPanel
    property int schedCount: 0
    property bool showJobs: false    // the Scheduled panel
    onShowJobsChanged: if (showJobs) showSettings = false; else foldTimer.restart()
    function toggleJobs() { root.expanded = true; root.showJobs = !root.showJobs }
    function jobCmd(op, id, when) { toClient({ cmd: "job", op: op, id: id, when: when || undefined }) }
    property int page: 0
    readonly property var input: composer.field
    readonly property bool showResults: !settingsCard.visible && !paletteCard.visible && !jobsPanel.visible && !askConsent && !confirm && !reviewLive
    readonly property bool goalShown: goalPill.shown
    onShowSettingsChanged: if (showSettings) showJobs = false; else foldTimer.restart()
    readonly property var palette: paletteModel   // quick actions (Ctrl+K), see PaletteModel.qml
    PaletteModel { id: paletteModel; ui: root }
    onAskConsentChanged: if (askConsent) {
        showSettings = false
    }
    onListeningChanged: { if (listening) { showSettings = false; paletteModel.close() } wake() }
    // A model that is not here (Claude chosen but not installed, a new install's default): take the first one that
    // is, so the first request works. A plan's or a server's models may still be arriving: those are kept.
    function fitModel() {
        if (!root.models.length || root.models.some(m => m[0] === root.model)) return
        if (root.model.startsWith("cli:") || root.model.startsWith("srv:")) return
        chooseModel(root.models[0][0])
    }
    function chooseModel(id) {
        model = id
        saveSettings()
        toClient({ cmd: "model", model: id })
    }
    function modelLabel() {
        const m = models.find(m => m[0] === model)
        return m ? m[2] : model
    }
    function setAlwaysOn(on) {
        alwaysOn = on
        toVoice(on && !profilePtt ? "auto on" : "auto off")
        saveSettings()
    }
    property var galleryCatalog: []   // widget gallery for settings > Gallery (see widget_gallery/)
    property var galleryModels: []    // the widgets the user added, with live data
    property var galleryConfirm: null // {cmd, uid, action, args, message}: ask before deleting
    property string galleryMsg: ""
    // Modes (Work, Gaming, ...): the daemon also frees hotkeys in bar.py; here the mic goes push-to-talk only.
    function setProfile(id) { toClient({ cmd: "profile", what: "set", name: id }) }
    function setAutoProfiles(on) { toClient({ cmd: "profile", what: "auto", on: on }) }
    function applyProfile(d) {
        profile = d
        if (d.model) model = d.model
        if (voiceReady) toVoice(alwaysOn && !profilePtt ? "auto on" : "auto off")
    }
    property var keys: []            // API-key providers for settings: [{id, name, has, hint, help, env}]
    property var widgetList: []      // desktop widgets for the settings list (windows/widgets_win.py draws them)
    property var widgetTemplates: []
    property var widgetConfirm: null
    property string keyMsg: ""
    property var apis: []            // connected REST APIs for settings: [{name, base_url, auth, has_secret, ops, writes}]
    property string apiMsg: ""
    property string providerMsg: ""  // result of Add / Test / Find local models in settings
    property var learnedItems: []    // what Nimbus learned, for the Learned page: [{id, kind, text, status, trust, conf, ...}]
    property var learnedStats: ({})  // {mode, incognito, items, pending_review}
    property string learnedMsg: ""
    property string connectMsg: ""
    property var mcp: []             // MCP servers for settings: [{name, type, enabled, what, state, error, tools}]
    property string mcpMsg: ""
    property var history: ({ items: [], total: 0, privacy: "full", days: 90 })   // the History page: rows + settings
    property string historyNote: ""

    property var jobs: ({})
    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool dictating: false   // dictation mode: speech is typed into the focused field, not run as a task
    property bool voiceReady: false
    property bool showMic: false        // the microphone setup card (MicCard.qml)
    signal micMessage(var m)            // a {"mic": ...} line from voice/listen.py
    function micSend(line) { toVoice(line) }
    property bool transcribing: false
    property bool hearing: false
    property bool followUp: false           // the follow-up window is open: listening for a reply, no wake word needed
    property string converseState: "idle"   // idle | speaking | listening (converse.py)
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    property string errorText: ""
    property string pendingText: ""
    property string queued: ""
    property bool askConsent: false
    property real islandX: -1                // shared panel code reads these (the Linux island's position)
    property real islandY: -1
    property var confirm: null               // {id, summary, countdown, t0}
    // Review pause (a short hold before the final send/post/submit; design: nimbus-review-pause-design.md).
    // review: {id, category, label, short, seconds, t0 (ms, Date.now() based), kind: pixel|web|keyboard|command,
    //          rect [x,y,w,h] in desktop pixels | null, pointer [x,y] | null, canMouseCancel, instantHint,
    //          detail (the command, for shell commands), ended: "" while counting, else fired|instant|cancelled|target_lost}
    // ReviewPill.qml (shared with the Linux shell) reads ui.review and answers through ui.reviewAnswer("cancel"|"now").
    // On review_end the pause stays up ~0.45 s with `ended` set so the pill can show its check / fade, then goes.
    property var review: null
    property var reviewSuggest: null         // {id, category, text, seconds}: the learning offer, shown as a small card
    property var reviewSettings: ({ enabled: true, seconds: 5, categories: ({}), hover: true, learn: true })
    readonly property bool reviewLive: review !== null && !review.ended
    property var loopList: []   // running continuous loops (LoopPill.qml)
    property var loopNote: null
    property var loopEvent: null
    function loopCmd(op, id) { toClient({ cmd: "loop", op: op, id: id || "" }) }
    property var card: null
    property bool trayShown: true
    property real lastEsc: 0
    property real talkAt: 0
    property int liveRev: 0                  // bumps when a pill's data changes (the open card follows)
    readonly property int liveCount: live.count

    // ---- look (same palette as the Linux bar); ResultCard reads these through `ui`
    readonly property string sans: "Segoe UI"
    // The look comes from the daemon (themes.py): accent colours, light/dark, size. These are the dark defaults.
    property var look: ({})
    readonly property bool canTop: false      // the bar sits at the bottom of a tall window here
    function lk(k, d) { return root.look[k] !== undefined ? root.look[k] : d }
    readonly property color glass: hc ? "#ff000000" : lk("glass", "#f51b1d30")
    readonly property color glassHi: hc ? "#000000" : lk("glassHi", "#1b1d30")
    readonly property color hairline: hc ? "#ffffff" : lk("hairline", "#24ffffff")
    readonly property color cyan: hc ? "#00e5ff" : lk("accent", "#83e4fa")
    readonly property color violet: hc ? "#d9c8ff" : lk("accent2", "#bdaaff")
    readonly property color ink: hc ? "#ffffff" : lk("ink", "#f5f5ff")
    readonly property color dim: hc ? "#e6e6e6" : lk("dim", "#b0b4ce")
    readonly property color danger: hc ? "#ff8a8a" : lk("danger", "#ff899c")
    readonly property color panelTop: lk("panelTop", "#22243a")
    readonly property color panelBot: lk("panelBot", "#171927")
    readonly property color barTop: lk("barTop", "#272940")
    readonly property color barBot: lk("barBot", "#161725")
    readonly property color well: lk("well", "#24263c")
    readonly property color field: lk("field", "#101220")
    readonly property color edge: lk("edge", "#43455d")
    readonly property color toggleOff: lk("toggleOff", "#46495d")
    readonly property color onAccent: lk("onAccent", "#121929")
    readonly property int barWidth: Math.round(640 * lk("scale", 1))
    readonly property string assistantName: lk("name", "Nimbus")
    readonly property string wakeName: lk("wake", "Nimbus")
    property var appearance: ({ settings: {}, presets: [] })   // the saved choices and the colour presets (settings page)
    property string appearanceError: ""
    function onAppearance(d) {
        if (!d || !d.look) return
        root.look = d.look; root.appearance = d; root.appearanceError = d.error || ""
        const p = d.look.position
        if (p !== root.lastPosition) { const first = root.lastPosition === ""; root.lastPosition = p; if (!first && p !== "custom") bridge.placeBar(p) }
    }
    property string lastPosition: ""
    readonly property string avatarUrl: lk("avatarUrl", "") !== "" ? lk("avatarUrl", "") : bridge.avatarUrl
    onAvatarUrlChanged: avatarCanvas.loadImage(avatarUrl)
    function appearanceSend(op, settings) { toClient({ cmd: "appearance", op: op, settings: settings || {} }) }
    // ---- accessibility: the daemon owns the settings (a11y.py) and sends them in an "a11y" event
    property real fs: 1.0            // text scale, 1.0 to 2.0
    property bool hc: false          // high-contrast theme
    function setA11y(d) {
        root.fs = Math.max(1, Math.min(2, d.text_scale || 1))
        root.hc = d.high_contrast === true
    }
    function a11y(op, dir) { toClient({ cmd: "a11y", op: op, dir: dir || 0 }) }
    Shortcut { sequences: ["Ctrl+=", "Ctrl++"]; onActivated: root.a11y("text_step", 1) }
    Shortcut { sequence: "Ctrl+-"; onActivated: root.a11y("text_step", -1) }
    Shortcut { sequence: "Ctrl+0"; onActivated: toClient({ cmd: "a11y", op: "text_set", value: 1.0 }) }
    Shortcut { sequence: "Ctrl+Shift+H"; onActivated: toClient({ cmd: "a11y", op: "contrast", on: !root.hc }) }
    Shortcut { sequence: "Ctrl+Shift+R"; onActivated: root.a11y("read") }
    Shortcut { sequence: "Ctrl+Shift+S"; onActivated: root.a11y("stop") }
    Shortcut { sequence: "Ctrl+Shift+A"; onActivated: root.a11y("autoread_toggle") }

    ListModel { id: steps }   // {cid, label, icon, st: queued|running|ok|fail|skip|not_run, detail, plain, progress, waiting, waitStarted}
    // arc animation (shared with the Linux shell): the controller reads the same state names
    property alias stepsModel: steps
    property bool quiet: false
    property bool reducedMotion: false
    readonly property bool reconnecting: false
    ArcController { id: arc; ui: root }
    readonly property var arcCtl: arc
    ListModel { id: live }    // {key, kind, json}: timers, reminders, now playing and jobs, shown as pills

    // ---- BEGIN feedback wiring: the same as shell/shell.qml (nimbus-feedback-design.md). One reducer; every daemon line
    // goes through onClient, every voice line through onVoice; the surfaces below only read it. The raw copies of the
    // events the cards take as the daemon sent them are kept here.
    FeedbackState {
        id: feedback
        objectName: "feedback"
        dryMode: root.mode === "dry-run"
        onCommand: cmd => root.toClient(cmd)
    }
    readonly property var fb: feedback
    FeedbackView { id: fbView; src: feedback; failData: root.failData }
    readonly property var failData: feedback.failure ? Object.assign({ run: feedback.runId }, feedback.failure) : null
    property var rawChange: null        // last `change` event
    property var rawExit: null          // last `exit` event
    property var undoRes: null          // last `undo_result` event
    property var voiceNote: null        // {kind: "download"|"restart"|"mic"|"crash", text} from the voice process
    property string busyNote: ""        // speech heard while Nimbus was working
    Timer { id: busyNoteClear; interval: 2500; onTriggered: if (!root.queued) root.busyNote = "" }
    function setBusyNote(t, ms) { root.busyNote = t; if (ms > 0) { busyNoteClear.interval = ms; busyNoteClear.restart() } else busyNoteClear.stop() }
    // A reason Nimbus ignored speech while it was busy shows once (the reducer gates it by the Feedback level).
    Connections {
        target: feedback
        function onIgnoredTextChanged() {
            if (root.busy && feedback.ignoredText !== "" && !root.queued) root.setBusyNote("Ignored  ·  " + feedback.ignoredText, 2500)
        }
        // a failure ends the run: the card carries the steps that did run, so the tray folds away
        function onFailureChanged() { if (feedback.failure) root.trayShown = false }
    }
    // AssistantPanel's Feedback setting: remembered, sent to the daemon by the reducer, followed by the overlay windows
    // (the target ring) through bridge.send.
    function setFeedback(level) {
        if (["quiet", "normal", "detailed"].indexOf(level) < 0) return
        root.feedbackLevel = level
        saveSettings()
        feedback.setFeedbackLevel(level)
    }
    function clip(t, n) { t = String(t || "").trim(); return t.length > n ? t.slice(0, n - 1) + "…" : t }
    // Fix buttons: a retry is run here (the reducer knows what was asked); settings open here; the rest go to the daemon.
    function runFix(id) {
        if (id === "open_settings") { root.page = 0; root.expanded = true; root.showSettings = true; return true }
        if (id === "retry" && feedback.lastText !== "" && !root.busy) { const t = feedback.lastText; Qt.callLater(() => root.send(t)); return true }
        return false
    }
    // The confirm card ran out of time: say so calmly (never "you said no").
    function confirmTimedOut(note) { feedback.confirmNote = note }
    function noticeFix(id) { if (!runFix(id)) toClient({ cmd: "fix", id: id, run: "" }) }
    function takeOver() { feedback.takeover(); root.answer(false) }
    // hovering the tray or the receipt holds their fade
    Binding { target: feedback; property: "hoverHold"; value: bubble.hovered || receiptCard.hovered }
    // ---- END feedback wiring

    // ---------------------------------------------------------------- bridge
    Connections {
        target: bridge
        function onClient(line) { root.onClient(line) }
        function onVoice(line) { root.onVoice(line) }
        function onToggled() { root.toggle() }
        function onTalkPressed() { root.talkDown() }
        function onPttPressed() { root.pttDown() }
        function onPttReleased() { root.pttUp() }
        function onHotkeyAction(a) { root.hotkeyAction(a) }
        function onDictatePressed() { root.toClient({ cmd: "dictation", action: "toggle" }) }
        function onPromptHotkey(name) { root.expanded = true; root.send("/" + name) }
        function onShown() { if (root.expanded && !root.busy) input.forceActiveFocus() }
    }

    Component.onCompleted: {
        watchMask()
        try {
            const s = JSON.parse(bridge.loadSettings())
            root.mode = s.mode === "dry-run" ? "dry-run" : "drive"
            root.driveConsent = s.driveConsent === true
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.askDeletes = s.askDeletes === true
            root.quiet = s.quiet === true
            root.reducedMotion = s.reducedMotion === true
            root.setupHidden = s.setupHidden === true
            if (["quiet", "normal", "detailed"].indexOf(s.feedback) >= 0) root.feedbackLevel = s.feedback
        } catch (e) {}
        feedback.feedbackLevel = root.feedbackLevel
        bridge.setFeedback(root.feedbackLevel)
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, mode: root.mode, driveConsent: root.driveConsent, model: root.model,
                                            alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, quiet: root.quiet, reducedMotion: root.reducedMotion, setupHidden: root.setupHidden,
                                            feedback: root.feedbackLevel }))
    }

    function toClient(o) {
        if (o && o.cmd === "fix" && root.runFix(o.id)) return     // handled here, nothing to tell the daemon
        bridge.send(JSON.stringify(o))
    }
    function toVoice(s) { bridge.voiceSend(s) }


    // ---- hotkeys page (hotkeys.py): the state the daemon sends, and what each action does
    property var hotkeys: ({ actions: [], supported: false, note: "", error: "", canForce: false })
    property string lastText: ""
    function hotkeyAction(a) {
        if (a === "toggle") root.toggle()
        else if (a === "talk") { root.talkDown(); root.talkUp() }
        else if (a === "stop") root.stop()
        else if (a === "repeat") {
            if (root.lastText === "") { root.expanded = true; root.status = "Nothing to repeat yet" }
            else { root.expanded = true; root.send(root.lastText) }
        }
        else if (a === "askscreen") { root.expanded = true; root.send("What is this? Look at my screen and tell me what I am looking at.") }
        else if (a === "note") {
            root.expanded = true; root.showSettings = false
            input.text = "note "
            Qt.callLater(() => { input.forceActiveFocus(); input.cursorPosition = input.text.length })
        }
    }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (paletteModel.open) { paletteModel.close(); return }
        if (root.reviewLive) { root.reviewAnswer("cancel"); return }     // one Esc ends the pause; two still stop the task
        if (settingsCard.enabled) { settingsCard.close(); return }
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !root.askConsent) root.expanded = false
            return
        }
        if (root.listening) { toVoice("cancel"); root.partial = ""; return }
        toClient({ cmd: "esc" })
        const now = Date.now()
        root.status = (now - root.lastEsc < 1000) ? "Stopping…" : "Press Esc again to stop"
        root.lastEsc = now
    }

    function stop() {
        if (root.listening) { toVoice("cancel"); return }
        if (root.busy) { toClient({ cmd: "stop" }); root.status = "Stopping…" }
    }

    function setMode(m) {
        if (root.busy) return
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.expanded = true; return }
        root.mode = m
        saveSettings()
    }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        if (root.mode === "drive" && !root.driveConsent) { root.pendingText = t; root.askConsent = true; return }
        steps.clear()
        root.card = null
        root.lastText = t
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.rawChange = null; root.rawExit = null; root.undoRes = null; root.busyNote = ""
        root.status = "Thinking…"
        root.busy = true
        feedback.startRun(t)      // "Thinking…" is on screen at once; the daemon's ack confirms
        input.text = ""
        toClient({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_deletes: root.askDeletes })
    }

    // A run ended. A step still open is closed by how the run ended, never by guesswork: only a verified finish
    // ticks it; a stop marks it "not run"; a failure marks it failed; anything else stays unticked.
    function finishRun(st, outcome, verified) {
        root.busy = false
        root.confirm = null
        root.review = null
        reviewGuard.stop(); reviewClear.stop()
        root.status = st
        root.busyNote = ""
        const closing = outcome === "stopped" ? "not_run" : (outcome === "failed" || outcome === "timeout") ? "fail"
                      : outcome === "done" && verified === true ? "ok" : "skip"
        for (let i = 0; i < steps.count; i++)
            if (steps.get(i).st === "running" || steps.get(i).st === "queued")
                steps.setProperty(i, "st", closing)
        if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
    }

    function findStep(cid) {
        for (let i = 0; i < steps.count; i++) if (steps.get(i).cid === cid) return i
        return -1
    }

    // ---------------------------------------------------------------- events from nimbusd.py
    // Same wiring as shell/shell.qml: the reducer sees every event first, then the bar keeps what only the bar owns
    // (step rows, cards, pills, the consent prompt, settings).
    function liveHas(key) { for (let i = 0; i < live.count; i++) if (live.get(i).key === key) return true; return false }
    function liveUpsert(d) {
        const j = JSON.stringify(d), key = d.id, kind = d.type || "job"
        for (let i = 0; i < live.count; i++) if (live.get(i).key === key) { live.setProperty(i, "json", j); liveRev++; return }
        live.append({ key: key, kind: kind, json: j }); liveRev++
    }
    function liveRemove(key) {
        for (let i = live.count - 1; i >= 0; i--) if (key ? live.get(i).key === key : live.get(i).kind !== "job") live.remove(i)
        liveRev++
    }
    function liveData(key) {
        for (let i = 0; i < live.count; i++) if (live.get(i).key === key) return JSON.parse(live.get(i).json)
        return null
    }
    // Timers and reminders whose time has passed leave (the daemon rings them); now playing is refreshed.
    Timer {
        running: live.count > 0; interval: 4000; repeat: true
        onTriggered: {
            const now = Date.now() / 1000
            for (let i = live.count - 1; i >= 0; i--) {
                const x = JSON.parse(live.get(i).json)
                if ((x.type === "timer" && x.ends < now - 2) || (x.type === "reminder" && x.at < now - 2)) live.remove(i)
            }
            if (liveHas("media")) toClient({ cmd: "card", what: "media_poll" })
            liveRev++
        }
    }
    // A timer, reminder or now-playing card moves into the pill strip after a moment.
    Timer {
        id: dockTimer; interval: 3000
        onTriggered: if (root.card && (root.card.type === "timer" || root.card.type === "reminder" || root.card.type === "media")) {
            if (resultCard.hovered) { restart(); return }
            liveUpsert(root.card); root.card = null
        }
    }

    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        feedback.onClient(line)   // the reducer sees every line first (heard, thinking, waits, failures, conn, bg...)
        const d = o.data
        if (o.ev === "status") {
            root.status = d
        } else if (o.ev === "think") {
            // shown by the reducer as the model and the time on the bar's sub-line; no generic "Working…" any more
        } else if (o.ev === "a11y") {
            root.setA11y(d)
        } else if (o.ev === "say") {
            root.sayText = d
        } else if (o.ev === "job") {
            const fresh = !root.jobs[d.id]
            const rows = Object.assign({}, root.jobs)
            if (d.state === "removed") delete rows[d.id]
            else rows[d.id] = d
            root.jobs = rows
            if (d.state === "removed") liveRemove(d.id); else liveUpsert(Object.assign({ type: "job" }, d))
            const current = root.card && root.card.id === d.id
            if (d.state === "removed") { if (current) root.card = null; return }
            const approving = !root.card && d.state === "queued" && d.index === 3
            if (current || fresh || approving || (!root.card && !root.busy && ["preview","failed","done"].includes(d.state))) {
                root.card = d
                cardFade.stop()
                if (fresh || d.state === "preview") root.expanded = true
            }
        } else if (o.ev === "card") {
            if (d.type === "cancelled") {
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "job_countdown") { root.showJobs = false; root.showSettings = false }
            if (d.type === "media") d.id = "media"
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media"
            if (d.quiet) { if (lives) liveUpsert(d); return }      // an update for the pill strip only
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) dockTimer.restart()
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "job_countdown" ? ((d.countdown_s || 30) + 10) * 1000 : d.type === "job_held" || d.type === "job_missed" ? 60000 : d.type === "sticky" ? (d.pinned ? 86400000 : 120000) : (d.type === "ring" || d.type === "scamguard" || d.type === "widget" || d.annotate) ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "jobs") {
            // scheduler snapshot (scheduler/ui.py): rows for the Scheduled panel, optional open flag
            root.schedJobs = d.jobs || []; root.schedCount = d.count || 0
            if (d.open) { root.expanded = true; root.showSettings = false; root.showJobs = true }
        } else if (o.ev === "step") {
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, icon: d.icon || "", st: "running", detail: d.detail || "", plain: "",
                           progress: typeof d.progress === "number" ? d.progress : 0, waiting: d.waiting || "", waitStarted: d.waiting ? Date.now() : 0 })
            while (steps.count > 12) steps.remove(0)   // the tray shows the last four; a long run must not pile up rows
            // d.points (the pointer), the target ring and drawings are drawn by overlay.qml, one window per monitor
        } else if (o.ev === "step_u") {
            const i = findStep(d.id)
            if (i >= 0) {
                if (d.detail !== undefined) steps.setProperty(i, "detail", d.detail)
                if (typeof d.progress === "number" && d.progress > steps.get(i).progress) steps.setProperty(i, "progress", d.progress)   // never goes back
                if (d.waiting !== undefined) { steps.setProperty(i, "waiting", d.waiting || ""); steps.setProperty(i, "waitStarted", d.waiting ? Date.now() : 0) }
            }
        } else if (o.ev === "wait") {
            // a step's own wait ("Waiting for the page to load") is drawn on its row; a run-level wait shows on the bar
            const i = findStep(d.step)
            if (i >= 0) {
                const on = d.on !== false
                steps.setProperty(i, "waiting", on ? (d.label || "") : "")
                steps.setProperty(i, "waitStarted", on && d.started ? Number(d.started) : (on ? Date.now() : 0))
            }
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                // the daemon's own state wins (ok, fail, skip, not_run); a plain sentence replaces any raw error text
                const st = d.state === "ok" || d.state === "fail" || d.state === "skip" || d.state === "not_run" ? d.state : d.ok ? "ok" : "fail"
                steps.setProperty(i, "st", st)
                steps.setProperty(i, "waiting", ""); steps.setProperty(i, "waitStarted", 0)
                if (st === "ok" && steps.get(i).progress > 0) steps.setProperty(i, "progress", 1)
                if (st === "fail") steps.setProperty(i, "plain", d.plain || "That step did not work")
                else if (d.plain) steps.setProperty(i, "detail", d.plain)
            }
        } else if (o.ev === "change") {
            root.rawChange = d
        } else if (o.ev === "undo_result") {
            root.undoRes = d
        } else if (o.ev === "converse") {
            root.followUp = d.state === "listening"
            if (d.state !== root.converseState) {
                root.converseState = d.state
                toVoice(d.state === "speaking" && d.barge_in ? "tts on" : "tts off")   // the mic watches for talking-over only while Nimbus speaks
            }
        } else if (o.ev === "dictation") {
            if (root.dictating !== (d.active === true)) {   // only on a change: every typed phrase reports too
                root.dictating = d.active === true
                root.status = root.dictating ? "Dictation on: speak, say “stop dictation” to end" : ""
                toVoice(root.dictating || root.alwaysOn ? "auto on" : "auto off")
            }
        } else if (o.ev === "palette") {
            paletteModel.onResults(d)
        } else if (o.ev === "heard") {
            // what the user sees (live words, "Didn't catch that", "Ignored · reason") comes from the reducer; here only the actions
            if (d.consumed) { root.status = ""; return }   // a skill took the answer ("yes", "the second one")
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) {   // a new request replaces the running one: say so while it stops
                root.queued = d.request
                root.setBusyNote("Stopping, then running “" + root.clip(d.request, 48) + "”", 0)
                root.stop()
            }
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) root.expanded = true       // the bar line says `Ignored  ·  reason` or `Didn't catch that`
        } else if (o.ev === "draw") {
            // drawn by overlay.qml (one click-through window per monitor); the bar has nothing to add
        } else if (o.ev === "debug") {
            root.showSettings = false
            root.expanded = true
            root.sayText = d.error ? "Debug report failed: " + d.error : "Debug report saved: " + d.path
        } else if (o.ev === "connected") {
            root.connectMsg = d.ok ? "Added: " + d.models + " model" + (d.models === 1 ? "" : "s") + " now in the list" : d.error
        } else if (o.ev === "mcp") {
            root.mcp = d.servers || []
            if (d.msg) root.mcpMsg = d.msg
        } else if (o.ev === "gallery") {
            root.galleryCatalog = d.catalog || []; root.galleryModels = d.models || []; root.galleryMsg = ""
        } else if (o.ev === "gallery_confirm") {
            root.galleryConfirm = d
        } else if (o.ev === "gallery_msg") {
            root.galleryMsg = d.text || ""
        } else if (o.ev === "history") {
            root.history = d
            root.historyNote = d.error ? d.error : (d.note || "")
            if (d.open) { root.page = 7; root.expanded = true; root.showSettings = true }
        } else if (o.ev === "hotkeys") {
            root.hotkeys = d || root.hotkeys
        } else if (o.ev === "learned") {
            const r = d || {}
            if (r.error) root.learnedMsg = r.error
            else if (r.op === "list") { root.learnedItems = r.data || []; root.learnedMsg = r.data && r.data.length ? "" : "Nothing learned yet. Teach me with \u201cwhen I say \u2026\u201d or \u201cremember that \u2026\u201d." }
            else if (r.op === "stats") root.learnedStats = r.data || ({})
            else { root.learnedMsg = r.op === "undo" ? "Undone." : ""; root.toClient({cmd: "learn", op: "list", limit: 80}); root.toClient({cmd: "learn", op: "stats"}) }
        } else if (o.ev === "keys") {
            root.keys = d || []
        } else if (o.ev === "apis") {
            root.apis = d || []
        } else if (o.ev === "api") {
            root.apiMsg = d.message || ""
        } else if (o.ev === "provider") {
            if (d.action === "detect")
                root.providerMsg = d.local && d.local.length ? "On this PC: " + d.local.map(x => x.name + " (" + x.models.length + ")").join(", ")
                                                              : "No local model server found. Start Ollama or LM Studio first."
            else if (d.action === "test")
                root.providerMsg = d.ok ? (d.name || "Provider") + " works: " + d.model + " answered in " + d.ms + " ms"
                                        : (d.name || "Provider") + ": " + d.error
            else
                root.providerMsg = d.ok ? "Added " + d.name + ": " + d.models + " model" + (d.models === 1 ? "" : "s") + " now in the list" : d.error
        } else if (o.ev === "apikey") {
            root.keyMsg = d.ok ? (d.removed ? "Removed." + (d.note || "") : "Saved: " + d.models + " " + d.name + " model" + (d.models === 1 ? "" : "s") + " now in the list")
                               : d.error
        } else if (o.ev === "models") {
            if (d.models && d.models.length) { root.models = d.models; root.fitModel() }
        } else if (o.ev === "profile") {
            root.applyProfile(d)
        } else if (o.ev === "grants") {
            root.grants = d
            if (d.show === true) root.showGrants = true
        } else if (o.ev === "prompts") {
            root.prompts = d
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "diagnose") {
            root.diagnose = d; root.expanded = true; root.showSettings = false
        } else if (o.ev === "offline") {
            root.offline = d.offline === true; root.offlineQueued = d.queued || 0; root.offlineHint = d.hint || ""
        } else if (o.ev === "usage") {
            root.usage = d
        } else if (o.ev === "appearance") {
            root.onAppearance(d)
        } else if (o.ev === "bridge") {
            if (d.connected !== undefined) root.bridgeUp = d.connected
        } else if (o.ev === "ptt") {
            root.ptt = d
        } else if (o.ev === "ready") {
            toClient({ cmd: "ptt" })
            root.toClient({ cmd: "feedback", level: root.feedbackLevel })     // a fresh daemon starts at Normal
            if (d && d.models && d.models.length) { root.models = d.models; root.fitModel() }
            if (d && d.setup) { root.setup = d.setup; root.bridgeUp = d.bridge === true }
            if (d && d.keys) root.keys = d.keys
            if (d && d.apis) root.apis = d.apis
            if (d && d.usage) root.usage = d.usage
        } else if (o.ev === "widgets") {          // the widget windows themselves are drawn by widgets_win.py
            root.widgetList = d.widgets; root.widgetTemplates = d.templates || []
        } else if (o.ev === "widget_confirm") {
            root.widgetConfirm = d.kind === "closed" ? null : d
        } else if (o.ev === "widget_run") {
            root.send(d.text)
        } else if (o.ev === "widget_error") {
            root.errorText = d.error
        } else if (o.ev === "loops") {   // continuous loops: the pill's feed
            root.loopList = o.loops || []
            if (o.note) root.loopNote = o.note
            if (o.event) root.loopEvent = o.event
        } else if (o.ev === "goal" || o.ev === "goal_ask" || o.ev === "goal_end") {
            goalPill.feed(o.ev, d)
        } else if (o.ev === "confirm") {
            // intent: the plain sentence the `intent` event gave (the reducer has it already); summary stays the technical line
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.timeout_s || d.countdown_s || 60)), t0: Date.now(),
                             intent: feedback.intent, irreversible: !!(feedback.needs && feedback.needs.irreversible),
                             tone: feedback.needs ? feedback.needs.tone : "", takeover: d.takeover === true, kind: d.kind || "", always: d.always || "" }
            root.expanded = true
        } else if (o.ev === "review") {
            root.startReview(d)
        } else if (o.ev === "review_end") {
            root.endReview(d)
        } else if (o.ev === "review_settings") {
            root.reviewSettings = root.cleanReviewSettings(d)
        } else if (o.ev === "review_suggest") {
            if (d && d.id && d.text) { root.reviewSuggest = d; suggestFade.restart() }
        } else if (o.ev === "confirm_result") {
            if (root.confirm && (!d.id || d.id === root.confirm.id)) root.confirm = null
        } else if (o.ev === "exit") {
            // The outcome decides the words, never ok alone. A stop is not an error; an exit with no reason still gets a
            // card from the reducer; raw error text stays in the log and never reaches the screen.
            root.rawExit = d
            const oc = d.outcome || (d.ok ? (d.verified === true ? "done" : "unverified") : "failed")
            root.finishRun(oc === "done" && d.verified === true ? "Done" + (d.ms ? "  ·  " + (d.ms / 1000).toFixed(1) + " s" : "") : "", oc, d.verified)
        }
        // conn, fail, control, bg: the reducer owns them (ConnectionNotice, FailureCard, RunControls, the pills)
    }

    function answer(ok, always) {
        if (!root.confirm) return
        toClient({ cmd: "confirm", id: root.confirm.id, ok: ok, always: always === true })
        feedback.answerLocal()
        root.confirm = null
    }

    // ---------------------------------------------------------------- review pause
    function startReview(d) {
        if (!d || !d.id) return
        const now = Date.now()
        const secs = Math.max(0, Math.min(10, Number(d.seconds) || 0))
        // The UI counts from the daemon's wall clock when it is close to ours (same machine), else from arrival.
        const t0 = d.t0_ms && Math.abs(d.t0_ms - now) < 2000 ? d.t0_ms : now
        root.review = {
            id: d.id, category: d.category || "", label: d.label || "", short: d.short || "Send now",
            seconds: secs, t0: t0, kind: d.kind || "keyboard",
            rect: d.rect && d.rect.length === 4 ? d.rect : null,
            pointer: d.pointer && d.pointer.length === 2 ? d.pointer : null,
            canMouseCancel: d.can_mouse_cancel === true, instantHint: d.instant_hint === true,
            detail: d.detail || "", ended: ""
        }
        reviewClear.stop()
        root.expanded = true
        reviewGuard.interval = Math.round(secs * 1000) + 4000
        reviewGuard.restart()
    }
    function endReview(d) {
        if (root.reviewLive && (!d || !d.id || d.id === root.review.id)) {
            const r = Object.assign({}, root.review)
            r.ended = (d && d.outcome) || "fired"
            root.review = r                          // the pill plays its ending, then reviewClear takes it down
            reviewGuard.stop()
            reviewClear.restart()
            if (d && d.outcome === "cancelled") {
                root.errorText = ""; root.sayText = "Cancelled"; root.trayShown = true; root.fadeTray()
            } else if (d && d.outcome === "target_lost") {
                root.sayText = ""; root.errorText = "The button moved, so I stopped."
            }
        }
    }
    function reviewAnswer(what) {            // "cancel" | "now"
        if (!root.reviewLive) return
        toClient({ cmd: "review", id: root.review.id, "do": what })
        // The daemon answers with review_end; the guard clears a pill that never gets one.
        reviewGuard.interval = 2500; reviewGuard.restart()
    }
    // Keep only what the settings card knows how to show; unknown keys and wrong types fall back to defaults.
    function cleanReviewSettings(d) {
        d = d || {}
        const cats = {}
        for (const k of Object.keys(d.categories || {})) cats[k] = d.categories[k] !== false
        return { enabled: d.enabled !== false, seconds: Math.max(0, Math.min(10, Number(d.seconds) || 0)),
                 categories: cats, hover: d.hover !== false, learn: d.learn !== false }
    }
    function setReviewSettings(patch) {      // optimistic; the daemon echoes review_settings
        const next = Object.assign({}, root.reviewSettings, patch || {})
        root.reviewSettings = root.cleanReviewSettings(next)
        toClient({ cmd: "review_settings", settings: patch })
    }
    function forgetReviewLearning() { toClient({ cmd: "review_settings", settings: { forget: true } }) }
    function answerReviewSuggest(accept) {
        if (!root.reviewSuggest) return
        toClient({ cmd: "review_suggest_answer", id: root.reviewSuggest.id, accept: accept })
        root.reviewSuggest = null
        suggestFade.stop()
    }
    Timer { id: reviewGuard; objectName: "reviewGuard"; interval: 9000; onTriggered: root.review = null }
    Timer { id: reviewClear; objectName: "reviewClear"; interval: 450; onTriggered: root.review = null }
    Timer { id: suggestFade; interval: 20000; onTriggered: root.reviewSuggest = null }

    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        if (what === "job_dismiss") { root.card = null; return }
        if (what === "job_edit") { root.card = null; root.expanded = true; root.showJobs = true; return }
        toClient({ cmd: "card", what: what, arg: arg })
        cardFade.restart()
    }

    // ---------------------------------------------------------------- events from voice/listen.py
    // The speech process is started again by bar.py after a stop; the notice appears with that restart, so a quick flap
    // is silent. Three stops within two minutes are called out as a real problem. (Same rule as shell.qml.)
    property var voiceCrashes: []
    Timer { id: voiceNoteTimer; interval: 3000
        onTriggered: if (!root.voiceReady && !root.voiceNote) root.voiceNote = root.voiceCrashes.length >= 3 ? { kind: "crash", text: "Speech recognition keeps stopping" } : { kind: "restart", text: "Speech recognition stopped  ·  restarting…" } }
    function voiceExited() {
        const t = Date.now()
        root.voiceCrashes = root.voiceCrashes.filter(x => t - x < 120000).concat([t])
        root.voiceReady = false; root.listening = false; root.transcribing = false
        feedback.voiceReady = false
        voiceNoteTimer.restart()
    }
    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        feedback.onVoice(line)
        if (o.ev === "exited") { voiceExited(); return }       // from bar.py: the speech process stopped
        if (o.ev === "status") {   // the speech side talking about itself: a model download, a microphone problem, ready
            if (o.kind === "model_download") root.voiceNote = { kind: "download", text: o.text || "Downloading the speech model…" }
            else if (o.kind === "mic") root.voiceNote = { kind: "mic", text: "Nimbus can't reach the microphone" }
            else if (o.kind === "ready") { root.voiceNote = null; root.voiceReady = true; root.voiceCrashes = []; if (root.alwaysOn) toVoice("auto on") }
            return
        }
        if (o.ev === "transcribing" || o.ev === "ignored") return
        if (o.ready) {
            root.voiceReady = true; root.voiceNote = null; root.voiceCrashes = []
            if (root.alwaysOn && !root.profilePtt) toVoice("auto on")
            root.status = root.alwaysOn && !root.profilePtt ? "Ready: just say “" + root.wakeName + ", …”" : "Ready: Ctrl+Alt+Space to talk"
            heardClear.interval = 6000; heardClear.restart()
        }
        if (o.mic !== undefined) { root.micMessage(o.mic); return }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0; toClient({ cmd: "voice", speaking: o.speaking }) }
        if (o.bargein) { toClient({ cmd: "bargein" }); return }
        if (o.heard !== undefined) { toClient({ cmd: "heard", text: o.heard }); return }
        if (o.status !== undefined) { root.status = o.status; return }
        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = o.partial
        if (o.error) { root.transcribing = false; root.listening = false }   // the reducer says it in plain words; the raw text stays in the log
        if (o.final !== undefined) {
            root.transcribing = false
            const t = o.final.trim()
            root.partial = t
            if (t === "") { root.status = "Didn't catch that"; heardClear.interval = 3500; heardClear.restart(); return }
            if (root.dictating) { toClient({ cmd: "dictation", action: "text", text: t }); return }
            root.send(t)
        }
    }

    // Push-to-talk hotkey (a low-level keyboard hook in bar.py reports press and release).
    function setPtt(change) { toClient({ cmd: "ptt", set: change }) }
    property bool pttActive: false   // the hotkey started listening and has not been let go yet
    function pttDown() {
        if (!root.ptt.enabled) return
        if (root.ptt.mode === "hold" && (root.pttActive || root.listening || root.transcribing)) return   // key repeat
        const idle = !root.listening && !root.busy && root.voiceReady
        if (idle) toVoice("ptt down")
        root.talkDown()   // tap-style: the second press of toggle mode sends
        root.pttActive = idle && root.status === "Listening…"
    }
    function pttUp() {
        const wasActive = root.pttActive
        root.pttActive = false
        if (root.ptt.enabled && root.ptt.mode === "hold" && wasActive) {
            toVoice("ptt up"); toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"
        }
    }

    // Tap to start, tap again to send.
    function talkDown() {
        root.expanded = true
        if (root.transcribing) return
        if (root.listening) { toVoice("ptt up"); toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"; return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        toVoice("start")
        root.status = "Listening…"
    }

    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status.startsWith("Ready") || root.status === "Listening…" || root.status === "Didn't catch that") root.status = "" }
    Timer {
        id: cardFade; interval: 14000
        onTriggered: if (resultCard.hovered) restart(); else root.card = null
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (bubble.hovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    Timer { id: foldTimer; interval: 9000
        onTriggered: if (!(root.trayShown && (root.sayText !== "" || root.errorText !== "")) && !root.showSettings && !root.showJobs && !paletteModel.open && !root.card && !root.busy && !root.listening && !root.confirm && !root.reviewLive && !root.reviewSuggest && !root.askConsent && !input.activeFocus && input.text === "" && !root.feedbackBusy) { root.expanded = false; root.showSettings = false } }
    // something from the feedback layer is still on screen: a failure, a receipt, a notice, a run state: the bar stays
    readonly property bool feedbackBusy: feedback.failure !== null || connection.visible || (receiptSlot.visible && receiptCard.relevant && !receiptCard.parked)
                                         || ["stopped", "finished-verified", "finished-unverified", "queued", "heard-miss", "heard-ignored"].indexOf(feedback.runState) >= 0
    onBusyChanged: {
        wake()
        if (busy) { showSettings = false; trayShown = true; trayFade.stop(); foldTimer.stop() }
        else { fadeTray(); foldTimer.restart(); if (expanded) Qt.callLater(() => input.forceActiveFocus()) }
    }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: { wake(); if (!expanded) { showSettings = false; showJobs = false } else if (!busy) foldTimer.restart() }

    // The window is a fixed size and click-through everywhere except these rectangles (see bar.py setMask).
    // Event-driven: a change of any piece's shape or place asks for a refresh, at most once per frame. (It used to
    // poll ten times a second for ever, which kept the bar from ever being idle.)
    readonly property var maskItems: [orbOnly, liveStrip, permission, setupCard, goalPill, failSlot, cardSlot, receiptSlot, controls, bubble, connection, paletteCard, settingsCard, jobsPanel, reviewPill, suggestCard, loopSlot, composer]
    function maskSoon() { if (!maskTimer.running) maskTimer.start() }
    Timer {
        id: maskTimer
        interval: 16
        property string last: ""
        onTriggered: {
            const rects = []
            for (const it of root.maskItems) {
                if (!it.visible || it.width <= 0 || it.height <= 0) continue
                const p = it.mapToItem(root, 0, 0)
                rects.push([Math.round(p.x), Math.round(p.y), Math.round(it.width), Math.round(it.height)])
            }
            const s = JSON.stringify(rects)
            if (s !== last) { last = s; bridge.setMask(s) }
        }
    }
    // Safety net while the bar is open: a slow check in case some move of a piece slipped past the signals.
    Timer { interval: 1500; repeat: true; running: root.expanded; onTriggered: root.maskSoon() }
    function watchMask() {
        for (const it of root.maskItems) {
            it.visibleChanged.connect(maskSoon); it.xChanged.connect(maskSoon); it.yChanged.connect(maskSoon)
            it.widthChanged.connect(maskSoon); it.heightChanged.connect(maskSoon); it.scaleChanged.connect(maskSoon)
        }
        panel.xChanged.connect(maskSoon); panel.yChanged.connect(maskSoon)
        maskSoon()
    }
    onWidthChanged: maskSoon()
    onHeightChanged: maskSoon()

    // The orb breathes (a one-pixel swell) only for a few seconds after something happens; idle, it is still, so a
    // quiet bar draws no frames at all.
    property bool calm: false
    property int calmMs: 8000
    property bool orbHover: false
    function wake() { calm = false; calmTimer.restart() }
    Timer { id: calmTimer; interval: root.calmMs; running: true; onTriggered: root.calm = true }
    onHearingChanged: wake()
    onOrbHoverChanged: wake()

    // ---------------------------------------------------------------- pieces
    // The orb: Nimbus's face in a circle; a cyan ring swells with your voice, a violet arc spins while she works.
    component Orb: Item {
        id: co
        property real size: 44
        readonly property real voice: Math.min(1, root.level * 1.8)
        readonly property bool arcOn: arc.scene !== "ready" && arc.scene !== "paired" && arc.scene !== "dormant"
        width: size + 12; height: size + 12
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: root.expanded ? "Nimbus, press Enter to fold the bar" : "Nimbus, press Enter to open the bar"
        Keys.onReturnPressed: root.toggle()
        Keys.onSpacePressed: root.toggle()
        Rectangle {
            visible: co.activeFocus; anchors.centerIn: parent; width: parent.width + 6; height: width; radius: width / 2
            color: "transparent"; border.width: root.hc ? 4 : 2; border.color: root.ink
        }
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 8 + 10 * co.voice; height: width; radius: width / 2
            color: "transparent"; border.color: root.cyan; border.width: 2
            opacity: root.listening || root.hearing ? 0.35 + 0.65 * co.voice : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
            Behavior on width { NumberAnimation { duration: 90 } }
        }
        // Follow-up window: Nimbus is listening for a reply without the wake word. A calm pulsing ring until it runs out.
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 10; height: width; radius: width / 2
            color: "transparent"; border.color: root.cyan; border.width: 2
            visible: opacity > 0
            opacity: root.followUp && !root.listening && !root.hearing ? ringPulse.v : 0
            Behavior on opacity { NumberAnimation { duration: 180 } }
            QtObject { id: ringPulse; property real v: 0.35
                SequentialAnimation on v { loops: Animation.Infinite; running: root.followUp
                    NumberAnimation { from: 0.35; to: 0.95; duration: 700; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.95; to: 0.35; duration: 700; easing.type: Easing.InOutSine } } }
        }
        Item {
            id: face
            anchors.centerIn: parent
            width: co.size; height: co.size
            scale: 1 + breathe.v
            QtObject { id: breathe; property real v: 0
                SequentialAnimation on v { loops: Animation.Infinite; running: co.visible && !root.calm
                    NumberAnimation { from: 0; to: 0.025; duration: 1800; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.025; to: 0; duration: 1800; easing.type: Easing.InOutSine } } }
            Rectangle { anchors.fill: parent; radius: width / 2; color: root.hc ? "#000000" : "#0b1020"
                border.color: root.listening ? root.cyan : Qt.rgba(1, 1, 1, 0.18); border.width: 1 }
            // Clip once at high resolution, including on Qt's software renderer.
            Canvas {
                id: avatarCanvas
                anchors.centerIn: parent
                width: 128; height: 128; scale: co.size / 128
                Component.onCompleted: loadImage(root.avatarUrl)
                onImageLoaded: requestPaint()
                onPaint: {
                    if (!isImageLoaded(root.avatarUrl)) return
                    const c = getContext("2d")
                    c.reset()
                    c.beginPath()
                    c.arc(64, 64, 64, 0, Math.PI * 2)
                    c.clip()
                    c.drawImage(root.avatarUrl, 0, 0, 128, 128)
                }
                opacity: co.arcOn ? 0 : 1
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
            }
            // the arc animation takes over the disc while Nimbus is doing something
            ArcView {
                anchors.fill: parent
                preset: "orb"; showFace: true
                faceColor: root.hc ? "#000000" : "#0b1020"
                visible: opacity > 0.01
                opacity: co.arcOn ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                animate: co.arcOn
                reducedMotion: root.reducedMotion
                scene: arc.scene; seq: arc.seq
                micLevel: arc.micLevel; speakLevel: arc.speakLevel
                aimX: arc.aimX; aimY: arc.aimY; scrollDir: arc.scrollDir; keyCount: arc.keyCount
                progress: arc.progress; muted: arc.muted
            }
        }
        // working: a violet arc around the face
        Rectangle {
            visible: root.busy && !co.arcOn
            anchors.centerIn: parent
            width: co.size + 8; height: width; radius: width / 2
            color: "transparent"; border.width: 2.5; border.color: Qt.alpha(root.violet, 0.25)
            Rectangle { width: 9; height: 9; radius: 4.5; color: root.violet; x: parent.width / 2 - 4.5; y: -4.5 }
            RotationAnimation on rotation { running: root.busy; loops: Animation.Infinite; from: 0; to: 360; duration: 1100 }
        }
        // Click: open/close. Drag: move Nimbus anywhere (Windows does the moving, so it follows the cursor exactly;
        // the spot is remembered). Right-click: back to the bottom middle.
        MouseArea {
            anchors.fill: parent; cursorShape: Qt.PointingHandCursor
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            hoverEnabled: true
            onContainsMouseChanged: root.orbHover = containsMouse
            property point p0
            property bool moved: false
            onPressed: m => { p0 = Qt.point(m.x, m.y); moved = false }
            onPositionChanged: m => {
                if (!moved && (m.buttons & Qt.LeftButton) && Math.abs(m.x - p0.x) + Math.abs(m.y - p0.y) > 6) {
                    moved = true
                    bridge.startMove()
                }
            }
            onClicked: m => {
                if (m.button === Qt.RightButton) { bridge.resetPosition(); return }
                if (!moved) root.toggle()
            }
        }
    }

    // ---------------------------------------------------------------- layout
    ColumnLayout {
        id: panel
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 8
        anchors.horizontalCenter: parent.horizontalCenter
        width: root.barWidth
        spacing: 10

        // ---- timers, reminders, now playing and background jobs, loops and schedules: the island's pills, in the column
        LiveStrip {
            id: liveStrip
            objectName: "liveStrip"
            ui: root
            items: live
            bg: feedback.bg
            Layout.fillWidth: true
            visible: root.expanded && root.showResults && liveStrip.pillCount > 0
        }

        // The column, top to bottom, is the Linux column (shell.qml): permission, setup, failure, result card, receipt,
        // run controls, tray, notice, then the settings and the bar.
        PermissionPrompt {
            id: permission
            ui: root
        }

        GrantsCard { ui: root }
        SetupCard { id: setupCard; ui: root }
        DiagnoseCard { ui: root }
        MicCard { ui: root }
        UsageCard { ui: root }
        ProfileChip { ui: root }

        GoalPill {
            id: goalPill
            ui: root
        }

        // ---- what went wrong, in plain words, with one fix (replaces the raw error line)
        Item {
            id: failSlot
            visible: root.expanded && root.showResults && root.failData !== null && !root.busy
            Layout.fillWidth: true
            implicitHeight: failCard.implicitHeight
            FailureCard {
                id: failCard
                width: parent.width
                ui: root
                fail: root.failData
                onDismissed: feedback.dismiss()
                onFixed: id => feedback.dismiss()
            }
        }

        // ---- result card (weather, timer, now playing, maths ...), the same ResultCard.qml as the Linux bar
        Item {
            id: cardSlot
            visible: root.expanded && root.showResults && root.card !== null
            Layout.fillWidth: true
            implicitHeight: resultCard.implicitHeight
            ResultCard {
                id: resultCard
                width: parent.width
                ui: root
                d: root.card
                onAction: (what, arg) => root.cardAction(what, arg)
            }
        }

        Item {   // what is running (keep scrolling, skipping ads...) with a stop button
            id: loopSlot
            Layout.alignment: Qt.AlignHCenter
            visible: root.loopList.length > 0
            implicitWidth: loopPill.implicitWidth
            implicitHeight: loopPill.implicitHeight
            LoopPill {
                id: loopPill
                loops: root.loopList
                theme: ({ glassHi: root.glassHi, hairline: root.hairline, cyan: root.cyan, violet: root.violet,
                          ink: root.ink, dim: root.dim, danger: root.danger })
                onStopRequested: id => root.loopCmd("stop", id)
                onPauseRequested: id => root.loopCmd("pause", id)
                onResumeRequested: id => root.loopCmd("resume", id)
                onStopAllRequested: root.loopCmd("stop_all")
            }
        }

        LoopFeedback {
            note: root.loopNote
            event: root.loopEvent
            running: root.loopList.length > 0
            theme: ({ cyan: root.cyan, violet: root.violet, ink: root.ink, dim: root.dim, danger: root.danger })
            Layout.alignment: Qt.AlignHCenter
        }

        // ---- what changed and whether it was confirmed (Undo while it can be), or a dry run's "nothing was changed"
        Item {
            id: receiptSlot
            visible: root.expanded && root.showResults && !root.busy && root.card === null && root.failData === null
                     && receiptCard.relevant && (root.rawChange !== null || (root.rawExit !== null && root.rawExit.dry === true))
            Layout.fillWidth: true
            implicitHeight: receiptCard.implicitHeight
            ChangeReceipt {
                id: receiptCard
                width: parent.width
                ui: root
                change: root.rawChange
                exit: root.rawExit
                undoResult: root.undoRes
                detail: root.feedbackLevel
                onExpired: { root.rawChange = null; root.rawExit = null }
            }
        }

        RunControls {
            id: controls
            Layout.fillWidth: true
            ui: root
            live: root.busy && root.expanded && !root.confirm
            runState: feedback.controlState
        }

        TaskTray {
            id: bubble
            ui: root
            fb: fbView
            entries: steps
            includeStatus: true
        }

        QuickPalette {
            id: paletteCard
            ui: root
        }

        ConnectionNotice {
            id: connection
            ui: root
            conn: feedback.conn
            lost: feedback.restartLost
            backOnline: feedback.connBackOnline
            daemonNote: feedback.daemonNote
            voiceNote: root.voiceNote
            busyNote: root.busyNote
            onFixRequested: id => root.noticeFix(id)
        }

        AssistantPanel {
            id: settingsCard
            ui: root
            field: composer.field
            windows: true
            onQuitRequested: bridge.quit()
        }

        // ---- review pause: the countdown card (same ReviewPill.qml as the Linux bar), then the learning offer
        ReviewPill {
            id: reviewPill
            objectName: "reviewPill"
            ui: root
        }

        Rectangle {
            id: suggestCard
            objectName: "suggestCard"
            visible: root.expanded && root.reviewSuggest !== null && !root.reviewLive
            Layout.fillWidth: true
            implicitHeight: suggestRow.implicitHeight + 28
            radius: 20; color: root.glassHi; border.color: root.hairline
            onVisibleChanged: if (visible) suggestArrive.restart()
            NumberAnimation { id: suggestArrive; target: suggestCard; property: "opacity"; from: 0; to: 1; duration: 170 }
            RowLayout {
                id: suggestRow
                x: 16; y: 14; width: parent.width - 32; spacing: 10
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: root.reviewSuggest ? root.reviewSuggest.text : ""
                    color: root.ink; font.family: root.sans; font.pixelSize: 14; lineHeight: 1.2
                }
                NimbusButton {
                    ui: root; text: "No thanks"; implicitHeight: 36; selected: true; accent: root.dim
                    onClicked: root.answerReviewSuggest(false)
                }
                NimbusButton {
                    ui: root; primary: true; implicitHeight: 36
                    text: root.reviewSuggest && root.reviewSuggest.seconds === 0 ? "Turn off" : "Shorten"
                    onClicked: root.answerReviewSuggest(true)
                }
            }
        }

        JobsPanel {
            id: jobsPanel
            ui: root
            open: root.showJobs && root.expanded
            jobs: root.schedJobs
            onJob: (op, id, when) => root.jobCmd(op, id, when)
            onCloseRequested: root.showJobs = false
        }

        // ---- collapsed: just the orb
        Item {
            id: orbOnly
            visible: !root.expanded
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: lone.width; implicitHeight: lone.height
            Orb { id: lone }
        }

        CommandBar {
            id: composer
            objectName: "composer"
            ui: root
            feedback: fbView
            visible: root.expanded
            Layout.fillWidth: true
            Orb { x: 11; y: 6; size: 44 }
        }
    }

    // Esc anywhere in the bar that no field took (the cards, the panel)
    Keys.onEscapePressed: root.pressEsc()
}
