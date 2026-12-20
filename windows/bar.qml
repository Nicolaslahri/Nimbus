// Nimbus for Windows: the bloom look (shell/bloom, the same stage as the Linux shell) in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and gives this item a
// see-through window over the monitor's work area. This file keeps the daemon state (the `ui` the stage reads, the
// same property names as shell/shell.qml) and routes the stage's intents back to the daemon; windows/WinBloomHost.qml
// is the adapter (mask, keyboard, orb place, DPI).
// A separate overlay window (overlay.qml) draws the pointer, the target ring and annotations.
// Feedback: the same FeedbackState reducer as shell/shell.qml, so the two hosts say the same thing for the same daemon
// events. No Windows-only colours or layouts.
import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import "../shell/arc"
import "bloom"
import "bloom/PartialText.js" as PartialText
import "bloom/cards_intent.js" as CardsIntent
import "bloom/RunGate.js" as RunGate
import "bloom/answers_intent.js" as AnswersIntent
import "bloom/screen_intent.js" as ScreenIntent
import "../shell/HeroLogic.js" as HL
import "ui" as UI
import "ui/OnboardingWizard" as OB


Item {
    id: root

    // Whether the icon font is installed, asked once here (Qt.fontFamilies() builds the whole font list every call).
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")

    // ---- settings (persisted by the bridge)
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property string askBefore: "deletes"     // "deletes" (default, asks only before deleting things) | "more"  // winfix-r5
    readonly property bool askDeletes: askBefore === "more"   // the older cards ask this way
    property var ptt: ({ enabled: true, key: "Ctrl+Alt+H", mode: "hold", supported: false })  // push-to-talk hotkey, from the daemon
    property var grants: null
    property bool showGrants: false
    property var prompts: []
    property var profile: null        // the current mode (Work, Gaming...) from nimbusd's "profile" event
    readonly property bool profilePtt: profile !== null && profile.voice === "ptt"
    property var diagnose: null       // "Test my setup" result from nimbusd; null = card closed
    property var usage: null
    property bool showUsage: false
    property string feedbackLevel: "normal"      // Quiet | Normal | Detailed (settings: Feedback)
    // ---- talkback (spoken replies): the daemon owns the engine and its config (config.json "tts"); this only mirrors it
    property var ttsInfo: null             // the daemon's `tts` event: engines, voices, speed, replies, download (see voice/talkback/page.py)
    property bool speaking: false          // Nimbus is talking right now (drives the bar's wave)
    property real speakLevel: 0.5          // 0..1 loudness, or 0.5 when the daemon does not report it
    property string ttsPreviewing: ""      // voice id whose sample is playing
    property string ttsMsg: ""
    property bool readAnswers: false       // accessibility "read results aloud" (the a11y event)
    function onTtsEvent(ev, d) {
        d = d || {}
        if (ev === "tts") ttsInfo = d
        else if (ev === "tts_state") {
            if (d.speaking !== undefined) { speaking = d.speaking === true; if (!speaking) speakLevel = 0.5 }
            if (typeof d.level === "number") speakLevel = Math.max(0, Math.min(1, d.level))
            if (typeof d.preview === "string") ttsPreviewing = d.preview
            else if (d.speaking === false) ttsPreviewing = ""
        } else if (ev === "tts_msg") ttsMsg = d.text || ""
    }
    property var setup: null
    property bool setupHidden: false         // old setup-card flag, kept so saved settings round-trip
    // ---- onboarding (the wizard lives in shell/ui/OnboardingWizard.qml; this file only hosts it)
    property var ob: null                    // latest `onboarding` object from the daemon {phase, current, steps[], ...}
    readonly property var obLive: obRouter.live  // last payload per event name, for the wizard's steps (live.mic_level ...)
    readonly property bool wizardOpen: wizardHost.item ? wizardHost.item.open : false
    readonly property var onboardWizard: wizardHost.item      // bloom/onboarding-care/OnboardingFlow reads the real wizard through this (same name as shell/shell.qml)
    property bool startHandled: false        // the automatic first-run open was decided
    property var dispatchState: null          // "dispatch" event payload (Settings > Phone, quick task page)
    property var behaviourState: ({})         // "behaviour_state" event payload (Settings > Behaviour)
    property var phoneDevices: null           // "phone_devices" payload (Settings > Phone)
    property var phoneReach: null             // "phone_reach" payload (can a phone really get here)
    property var phonePair: null              // "phone_pair_card" payload + recv, null = no pairing going on
    UI.WalletHost { id: walletHostObj; ui: root; onAttention: root.wake() }
    readonly property var walletHost: walletHostObj   // pay / approval / handoff cards and Settings > Wallet
    // Settings (the orb's menu, the tray, "open settings") is one window with every page, the same SettingsAppBody.qml as
    // shell/SettingsApp.qml, in an OS window of its own (settingsWin below). Setup and Discover are pages of it.
    readonly property bool hasSettingsApp: true
    property bool fullSettingsOpen: false
    property string dockPos: "top"           // where running things sit (settings > General); the Windows column ignores it
    // Clipboard for the settings pages' "Copy" buttons (QML has no clipboard call of its own)
    function copyText(text) { clipHelper.text = String(text); clipHelper.selectAll(); clipHelper.copy(); clipHelper.text = "" }
    TextEdit { id: clipHelper; visible: false; width: 0; height: 0 }
    function openFullSettings(section, key) {
        if (wizardHost.item && wizardHost.item.open) wizardHost.item.closeWizard("later")
        root.settingsStart = section || ""
        root.fullSettingsOpen = true
        if (settingsLoader.item) { settingsLoader.item.openSection(section || settingsLoader.item.section, key || ""); settingsWin.raise() }
    }
    property string settingsStart: ""
    function closeFullSettings() { root.fullSettingsOpen = false }
    property var hotkeyFailures: []          // [{combo, ok:false, conflict_with, alternative, action}]: shown until fixed
    // The microphone stays closed until the user has said yes in the mic step (or already used Nimbus before).
    property bool micConsent: false
    readonly property bool wizardLive: wizardOpen
    property bool bridgeUp: false
    property string bridgeError: ""   // why the bridge could not listen (port in use ...), from event bridge; "" while fine
    property var updateStatus: ({})   // event update_status: installed version, branch, update found, last check (Settings > System)
    property var bridgePair: null     // {code, ttl_s} from event bridge_pair (Settings > Integrations > Browser)
    property bool offline: false        // no internet: Nimbus works on this PC (local model, speech, voice)
    property int offlineQueued: 0           // requests waiting for the internet
    property string offlineHint: ""     // what the offline chip says on hover
    // [id, icon, name]; the daemon sends the full list when it starts
    property var models: [["claude-sonnet-5-5", "", "Sonnet 5.5"], ["claude-opus-5-5", "", "Opus 5.5"], ["claude-haiku-5-5", "", "Haiku 5.5"]]
    // ---- the bloom look. `expanded` is the typing pill (the stage reads it, as on Linux): the hotkey, a click on the orb and
    // a few events open it, the fold timer and Esc close it. The orb's size is the Appearance setting.
    property bool expanded: false
    property int orbSize: 112                // logical px, 80..160 (BloomHost.orbPx maps it to the orb's diameter)
    function snapOrbSize(v) {
        const n = (v === null || v === undefined || v === "") ? NaN : Number(v)
        return isFinite(n) ? Math.max(80, Math.min(160, Math.round(n / 8) * 8)) : 112
    }
    property bool showSettings: false         // the old settings card: whatever asks for it opens the full settings window
    onShowSettingsChanged: if (showSettings) { showSettings = false; root.openFullSettings("") }
    property var schedJobs: []       // scheduler rows for JobsPanel
    property int schedCount: 0
    property bool showJobs: false    // the Scheduled panel
    function toggleJobs() { root.showJobs = !root.showJobs }
    function jobCmd(op, id, when) { toClient({ cmd: "job", op: op, id: id, when: when || undefined }) }
    property int page: 0
    // The typing field lives in the stage's pill (the @mention and quick-action code reads and writes it).
    readonly property var input: stage.pillItem.inputField
    readonly property var repo: repoStack   // the "set up a repo" state: RepoJobCard reads results through this
    readonly property bool showResults: !confirm && !reviewLive && !repoStack.modal && !quickPalette.open
    readonly property bool goalShown: goalPill.shown
    readonly property var quickPalette: paletteModel   // quick actions (Ctrl+K), see PaletteModel.qml
    PaletteModel { id: paletteModel; ui: root }
    onListeningChanged: { if (listening) paletteModel.close(); wake() }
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
        if (on) micConsent = true            // switching it on yourself is the consent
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
    // Camera layer (nimbusd "camera" and "camera_settings" events): the indicator state, when it last arrived (the pill hides
    // itself after 3 s of silence), and the settings page's feature list.
    property var camera: ({ active: false, level: "off", features: [], purposes: [], fps: 0, killed: false })
    property real cameraSeen: 0
    property var cameraSettings: ({ features: [], killed: false, cloud_target: null, error: "" })
    function cameraTitle(id) {
        const f = (cameraSettings.features || []).find(x => x.id === id)
        if (f) return f.title
        const t = String(id).replace(/[-_]+/g, " ")
        return t.charAt(0).toUpperCase() + t.slice(1)
    }
    property var gesture: ({ state: "off" })   // last "gesture" event (shell/GestureHud.qml); not stored anywhere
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
    property var learnedReview: []   // drafts waiting for a yes/no (learn review), for the Learned page
    property var learnedMacros: []   // saved macros: [{id, name, steps, ...}] (macros event)
    property var stickyNotes: []     // sticky notes for the Widgets page (stickies event)
    property bool widgetLayerVisible: true   // the Widgets page's "show on desktop" switch; the widget layer reads it
    property var usageAlert: null    // the daemon's budget warning sentence (usage_alert event), for the Usage page
    property var services: []        // Home Assistant / Jellyfin / Plex for settings: [{id, kind, name, url, has_secret, status, detail}]
    property var serviceEvent: ({})  // the last service event {ok, message, id}
    property var apiEvent: ({})      // the last api event {ok, message, name}, so a repeated message still fires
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
    // ---- what the listener (voice/listen.py) says about itself: state, and why it ignored the last thing
    property string lstate: "loading"
    property var lstateInfo: ({})
    property string peekLabel: ""
    property real peekAt: 0
    property bool orbHovered: false
    Timer { id: peekClear; interval: 3600; onTriggered: root.peekLabel = "" }
    function showPeek(o) {
        const now = Date.now()
        if (now - root.peekAt < 900) return
        root.peekAt = now
        root.peekLabel = o.label || "not for me"
        peekClear.restart()
    }
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    // Who owns the orb: the newest command. Text of an older run goes to the history, never over the newest command (bloom/RunGate.js).
    property var runGate: RunGate.make()
    property int briefMs: 0                   // a late text of an older run may stay up this long only (0 = the normal time)
    function runStale(run) { return RunGate.verdict(root.runGate, "exit", run) === "stale" }
    function toHistory(text) { if (String(text || "").trim() !== "") root.daemonEvent("stale_text", { text: String(text) }) }
    // The user said something new: what the last command showed is gone at once, not when the new run starts.
    function clearOldAnswer() { root.sayText = ""; root.errorText = ""; root.card = null; root.partial = ""; root.briefMs = 0; cardFade.stop() }
    // The daemon went away (or came back): nothing on screen belongs to a run any more.
    function daemonLost() { RunGate.reset(root.runGate); root.clearOldAnswer(); root.queued = "" }
    property string errorText: ""
    property string queued: ""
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
    // what the Linux shell keeps and BloomState reads (the same names, the same daemon events)
    property bool paused: false               // the task is held: "You moved the mouse", Pause, or "pause"
    property string pauseReason: ""
    property var stepWait: null               // {id, label}: step mode is waiting for Next / Skip / Stop
    property bool stepMode: false
    property bool updating: false             // an update was just downloaded
    property bool loadingModel: false         // the speech model is loading (the first seconds of the voice process; 60 s at most)
    Timer { id: modelLoadClear; interval: 60000; onTriggered: root.loadingModel = false }
    onVoiceReadyChanged: if (voiceReady) loadingModel = false
    property bool runningCommand: false       // a terminal step is running
    property bool idleDim: false              // (the stage dims its own orb; kept so BloomState can read it)
    property var bgJobs: []                   // the jobs of the latest `bg` event
    property var phoneIndicator: null         // phone_indicator payload; shown while active is true
    property var presence: ({ active: false, state: "off", toast: false })
    property real presenceSeen: 0
    readonly property bool reduceMotion: reducedMotion   // the name the phone cards use
    Timer { id: updatingClear; interval: 6000; onTriggered: root.updating = false }
    function setStepMode(on) { root.stepMode = on; toClient({ cmd: "step_mode", on: on }) }
    property real lastEsc: 0
    property real talkAt: 0
    property int liveRev: 0                  // bumps when a pill's data changes (the open card follows)
    readonly property int liveCount: live.count

    // ---- look (same palette as the Linux bar); ResultCard reads these through `ui`
    readonly property string sans: UI.Type.sans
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
    property bool osHc: false        // Windows high contrast (themeInfo)
    function setA11y(d) {
        root.fs = Math.max(1, Math.min(2, d.text_scale || 1))
        root.hc = d.high_contrast === true
        root.readAnswers = d.read_answers === true
        UI.Theme.osHighContrast = root.hc || root.osHc  // the shared bar surfaces follow the daemon's contrast setting too
    }
    function a11y(op, dir) { toClient({ cmd: "a11y", op: op, dir: dir || 0 }) }
    Shortcut { sequences: ["Ctrl+=", "Ctrl++"]; onActivated: root.a11y("text_step", 1) }
    Shortcut { sequence: "Ctrl+-"; onActivated: root.a11y("text_step", -1) }
    Shortcut { sequence: "Ctrl+0"; onActivated: toClient({ cmd: "a11y", op: "text_set", value: 1.0 }) }
    Shortcut { sequence: "Ctrl+Shift+H"; onActivated: toClient({ cmd: "a11y", op: "contrast", on: !root.hc }) }
    Shortcut { sequence: "Ctrl+Shift+R"; onActivated: root.a11y("read") }
    Shortcut { sequence: "Ctrl+Shift+S"; onActivated: root.a11y("stop") }
    Shortcut { sequence: "Ctrl+Shift+A"; onActivated: root.a11y("autoread_toggle") }
    readonly property color cardTop: UI.Theme.surfaceRaised
    readonly property color cardBottom: UI.Theme.surfaceBase
    readonly property color cardSolid: UI.Theme.surfaceBase
    readonly property color chipOff: UI.Theme.strokeStrong
    readonly property color onCyan: UI.Theme.textOnAccent
    readonly property color wash: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(0, 0, 0, 0.05)
    readonly property color washLine: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(0, 0, 0, 0.09)
    readonly property color tickOff: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.25) : Qt.rgba(0, 0, 0, 0.2)
    readonly property color warn: UI.Theme.warning

    readonly property string barStatus: {
        if (errorText !== "" && !busy) return "error"
        if (confirm) return "awaiting"
        if (listening) return hearing ? "hearing" : "listening"
        if (transcribing) return "transcribing"
        if (busy) return steps.count > 0 ? "acting" : "thinking"
        return "idle"
    }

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
        if (id === "open_settings") { root.openFullSettings(""); return true }
        if (id === "retry" && feedback.lastText !== "" && !root.busy) { const t = feedback.lastText; Qt.callLater(() => root.send(t)); return true }
        return false
    }
    // The confirm card ran out of time: say so calmly (never "you said no").
    function confirmTimedOut(note) { feedback.confirmNote = note }
    function noticeFix(id) { if (!runFix(id)) toClient({ cmd: "fix", id: id, run: "" }) }
    function takeOver() { feedback.takeover(); root.answer(false) }
    // hovering the tray or the receipt holds their fade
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
        function onOpenWizard(step) { root.openWizard(step) }
        function onOpenSettings(section) { root.openSettings(section) }
    }
    // Settings > General "Launch at login": the bar's own state (Start-up shortcut / scheduled task), read by Bridge off the GUI thread
    property bool launchAtLogin: false
    function refreshLaunchAtLogin() { if (typeof bridge.refreshLaunchAtLogin === "function") bridge.refreshLaunchAtLogin() }
    function setLaunchAtLogin(on) { if (typeof bridge.setLaunchAtLogin === "function") bridge.setLaunchAtLogin(on === true) }
    Connections {
        target: bridge
        ignoreUnknownSignals: true
        function onLaunchAtLoginChanged() { root.launchAtLogin = bridge.launchAtLogin === true }
    }
    // the Widgets page's layer switch: widgets_win.py closes or reopens every desktop widget window
    onWidgetLayerVisibleChanged: if (typeof bridge.setWidgetLayer === "function") bridge.setWidgetLayer(root.widgetLayerVisible)

    Component.onCompleted: {
        try {   // the Windows look: accent, text scale, transparency and high contrast follow the system
            const t = JSON.parse(bridge.themeInfo())
            if (t.accent) UI.Theme.accentOS = t.accent
            if (t.textScale) UI.Type.scale = t.textScale
            if (t.reduceTransparency !== undefined) UI.Theme.reduceTransparency = t.reduceTransparency
            if (t.highContrast !== undefined) { root.osHc = t.highContrast; UI.Theme.osHighContrast = root.hc || root.osHc }
        } catch (e) {}
        try {
            const s = JSON.parse(bridge.loadSettings())
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.quiet = s.quiet === true
            root.reducedMotion = s.reducedMotion === true
            root.askBefore = (s.askBefore === "more" || (s.askBefore === undefined && s.askDeletes === true)) ? "more" : "deletes"
            root.setupHidden = s.setupHidden === true
            root.orbSize = root.snapOrbSize(s.orbSize)
            root.widgetLayerVisible = s.widgetLayerVisible !== false
            if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
            if (["quiet", "normal", "detailed"].indexOf(s.feedback) >= 0) root.feedbackLevel = s.feedback
            // An explicit answer wins. A settings file from before onboarding, with the mic on and no installer
            // hand-off file next to it, is someone who already uses Nimbus: they keep what they had.
            const fresh = Object.keys(JSON.parse(bridge.firstRunInfo())).length > 0
            root.micConsent = s.micConsent !== undefined ? s.micConsent === true : (!fresh && s.v >= 2 && s.alwaysOn === true)
        } catch (e) {}
        if (bridge.voiceEnabled === false) root.lstate = "off"      // no speech process (--no-voice): nothing will ever say "ready"
        else if (root.alwaysOn && root.micConsent) { root.loadingModel = true; modelLoadClear.restart() }
        feedback.feedbackLevel = root.feedbackLevel
        bridge.setFeedback(root.feedbackLevel)
        try { root.hotkeyFailures = JSON.parse(bridge.hotkeyState()).failed || [] } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, model: root.model,
                                            alwaysOn: root.alwaysOn, askBefore: root.askBefore, askDeletes: root.askDeletes, quiet: root.quiet,
                                            reducedMotion: root.reducedMotion, setupHidden: root.setupHidden, micConsent: root.micConsent,
                                            feedback: root.feedbackLevel,
                                            orbSize: root.orbSize, dockPos: root.dockPos,
                                            widgetLayerVisible: root.widgetLayerVisible }))
    }

    function toClient(o) {
        if (o && o.cmd === "fix" && root.runFix(o.id)) return     // handled here, nothing to tell the daemon
        bridge.send(JSON.stringify(o))
    }
    function toVoice(s) { bridge.voiceSend(s) }

    // @mentions: the daemon completes what is being typed (@tab, @tabs, @clipboard, @selection, @file:path), as on Linux
    property var mentionItems: []
    function mentionQuery(t) {
        if (/(^|\s)@[^\s@]*$/.test(t || "")) toClient({ cmd: "mention", text: t })
        else if (mentionItems.length) mentionItems = []
    }
    function applyMention(ins) {
        const t = input.text.replace(/@[^\s@]*$/, ins)
        const open = /[:\/]$/.test(ins)
        input.text = open ? t : t + " "
        input.cursorPosition = input.text.length
        mentionItems = []
        input.forceActiveFocus()
        if (open) mentionQuery(input.text)
    }


    // ---- hotkeys page (hotkeys.py): the state the daemon sends, and what each action does
    property var hotkeys: ({ actions: [], supported: false, note: "", error: "", canForce: false })
    property string lastText: ""
    function hotkeyAction(a) {
        if (a === "toggle") root.toggle()
        else if (a === "talk") { root.talkDown(); root.talkUp() }
        else if (a === "stop") root.stop()
        else if (a === "repeat") {
            root.expanded = true
            if (root.lastText === "") root.status = "Nothing to repeat yet"
            else root.send(root.lastText)
        }
        else if (a === "askscreen") { root.expanded = true; root.send("What is this? Look at my screen and tell me what I am looking at.") }
        else if (a === "note") {
            root.expanded = true
            input.text = "note "
            Qt.callLater(() => { input.forceActiveFocus(); input.cursorPosition = input.text.length })
        }
        else if (a === "rewrite") root.toClient({ cmd: "rewrite", preset: "proofread" })   // the selected text, rewritten in place (undoable)
        else if (a === "read_selection") root.toClient({ cmd: "tts_read" })               // the selected text, spoken
        else if (a === "mute") root.toVoice(root.lstate === "muted" ? "unmute" : "mute")
        else if (a === "listen_only") {
            root.listenOnly = !root.listenOnly
            root.toVoice("listen_only " + (root.listenOnly ? "on" : "off"))
            root.status = root.listenOnly ? "Listening to your voice only" : "Listening to everyone"
        }
    }
    property bool listenOnly: false     // "listen to me only", as last set from the Hotkeys page key

    // Enter in the typing pill submits (BloomStage emits intent("submit", {text}), routed by onStageIntent below).

    // ---------------------------------------------------------------- onboarding host
    // The Router (shell/ui/OnboardingWizard/Router.qml) turns daemon events and voice-process lines into the `live`
    // map the wizard's steps read. The wizard never talks to the daemon itself: commands leave through fromWizard().
    OB.Router { id: obRouter; ui: root }
    function routeLive(ev, d) { obRouter.event(ev, d); if (ev === "tips") root.publishState() }
    // The Settings pages (Setup, Discover) read this through the bridge: the onboarding object, the tips list, and the
    // brain in use for the privacy summary.
    function publishState() {
        const a = root.ob && root.ob.steps ? root.ob.steps : []
        const b = a.find(x => x.id === "brain") || ({})
        const first = b.via && b.via.length ? b.via[0] : ""
        bridge.publishOnboarding(JSON.stringify({
            ob: root.ob || ({}), tips: root.obLive.tips || null,
            provider: first === "claude" ? "Claude" : first === "key" ? "your API provider" : first === "server" ? "your model server" : "",
            localOnly: first === "local" }))
    }
    function stepStatus(id) {
        const a = root.ob && root.ob.steps ? root.ob.steps : []
        for (let i = 0; i < a.length; i++) if (a[i].id === id) return a[i].status
        return ""
    }
    function setOb(d) {
        root.ob = d
        // The mic step passing is the consent to listen; skipping it ("Use typing only") is not.
        if (!root.micConsent && stepStatus("mic") === "ok") {
            root.micConsent = true
            saveSettings()
            if (root.alwaysOn && root.voiceReady) toVoice("auto on")
        }
        if (!root.startHandled) {
            root.startHandled = true
            const m = bridge.startMode()
            if (m === "force" || (m === "auto" && d.phase !== "done")) root.openWizard("")
        }
        root.publishState()
    }
    // The wizard shows a shortcut another program took until it is fixed, not for a moment.
    function noteHotkey(d) {
        if (!d) return
        const keep = root.hotkeyFailures.filter(f => (d.action ? f.action !== d.action : f.combo !== d.combo))
        root.hotkeyFailures = d.ok ? keep : keep.concat([d])
    }
    // Open the wizard. "" = full setup, where it was left; "all" = every step again; a step id = that one screen
    // only (Settings > Setup "Fix"). The wizard also draws the small "Finish setting up" card by itself.
    property string pendingWizard: ""
    property string returnTo: ""
    function openWizard(step) {
        root.returnTo = root.fullSettingsOpen && step && step !== "all" && settingsLoader.item ? settingsLoader.item.section : ""   // one screen, then back to the page
        root.fullSettingsOpen = false
        const w = wizardHost.item
        if (!w) { pendingWizard = step || "full"; return }
        wizardWin.show()
        w.openWizard(step && step !== "all" ? { mode: "single", step: step } : { mode: "full", showAll: step === "all" })
        for (const f of root.hotkeyFailures) root.routeLive("hotkey_result", f)
    }
    // Settings: one window for every page (Setup and Discover included); the orb's menu and the tray both land here.
    function openSettings(section) { root.openFullSettings(section === "" ? "" : section) }
    function closeSettings() { root.fullSettingsOpen = false }
    // Commands from the wizard. Two of them are about the microphone, which this process owns, so they go to the
    // voice process as well (it meters and switches devices; the daemon only keeps the choice).
    function fromWizard(cmd, p) {
        p = p || {}
        if (cmd === "mic_meter") toVoice(JSON.stringify({ cmd: "meter", on: p.on === true }))
        else if (cmd === "mic_select") toVoice(JSON.stringify({ cmd: "mic", id: p.id }))
        toClient(Object.assign({}, p, { cmd: cmd }))
    }

    // Things that used to open the bar (a card, a voice request, a review pause) leave it closed: the stage draws what is
    // happening out of the orb. Only the user (click, hotkey) opens the typing pill.
    function openBar() {}

    property bool askWanted: false   // the Ask box: only the user opens it (toggle / hotkey); a sent request or Esc closes it
    function toggle() {
        root.expanded = !root.expanded
        root.askWanted = root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        root.askWanted = false
        if (paletteModel.open) { paletteModel.close(); return }
        if (root.wizardOpen) return            // the wizard asks "Finish later?" itself
        if (root.reviewLive) { root.reviewAnswer("cancel"); return }     // one Esc ends the pause; two still stop the task
        const act = HL.escAction({ busy: root.busy, listening: root.listening, expanded: root.expanded,
                                   settingsOpen: false, blocked: root.confirm !== null || repoStack.modal })
        if (act === "collapse") { root.expanded = false; return }
        if (act === "none") return
        if (act === "voice") { toVoice("cancel"); root.partial = ""; return }
        toClient({ cmd: "esc" })
        const now = Date.now()
        root.status = (now - root.lastEsc < 1000) ? "Stopping…" : "Press Esc again to stop"
        root.lastEsc = now
    }

    function stop() {
        if (root.listening) { toVoice("cancel"); return }
        if (root.busy) { toClient({ cmd: "stop" }); root.status = "Stopping…" }
    }

    function send(t) {
        t = (t || "").trim()
        root.askWanted = false   // a request (sent, or dropped while busy) closes the Ask box
        if (t === "" || root.busy) return
        // bloom: once a request is sent the orb shows its progress and reply, then goes back to rest. The Ask box does not
        // stay open (live 2026-12-21: it sat there idle after every typed or IPC request). Click or the hotkey opens it again.
        if (root.heroOn !== false) root.expanded = false
        steps.clear()
        root.card = null
        RunGate.command(root.runGate)   // from here the run that owned the orb is older; the new run's id comes with its ack
        root.lastText = t
        root.sayText = ""; root.errorText = ""; root.partial = t; root.briefMs = 0
        root.rawChange = null; root.rawExit = null; root.undoRes = null; root.busyNote = ""
        root.status = "Thinking…"
        root.busy = true
        feedback.startRun(t)      // "Thinking…" is on screen at once; the daemon's ack confirms
        input.text = ""
        mentionItems = []
        toClient({ cmd: "run", text: t, model: root.model, ask_before: root.askBefore })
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
        if (!root.listening && !root.transcribing) root.partial = ""   // the request's own words are not what the next "Listening" shows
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
    // what the orb's satellites show (bloom/cards-widgets): the timers and music set aside, and a click on one brings its card back
    function liveItems() {
        const out = []
        for (let i = 0; i < live.count; i++) { const it = live.get(i); try { out.push({ key: it.key, kind: it.kind, d: JSON.parse(it.json) }) } catch (e) {} }
        return out
    }
    function satelliteOpen(id) {
        if (id.indexOf("live:") === 0) {
            const key = id.slice(5)
            for (let i = 0; i < live.count; i++) if (live.get(i).key === key) { root.card = JSON.parse(live.get(i).json); liveRemove(key); return }
        } else jobCmd("list", "")
    }
    readonly property var premiereUi: premiereHostObj.model   // the Premiere companion's last snapshot (bloom/cards_beats.js)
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
            if (stage.pillHovered) { restart(); return }
            liveUpsert(root.card); root.card = null
        }
    }

    signal daemonEvent(string ev, var data)   // every daemon event, for the bloom stage's Modes and Notices (shell/bloom/modes-notices)
    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ev) root.daemonEvent(o.ev, o.data)
        feedback.onClient(line)   // the reducer sees every line first (heard, thinking, waits, failures, conn, bg...)
        const d = o.data
        if (o.ev === "ack" && d) RunGate.ack(root.runGate, d.run, d.side === true)
        else if (o.ev === "ready") RunGate.ready(root.runGate)
        else if (o.ev === "conn" && d && d.state === "restarted" && d.detail === "Nimbus") root.daemonLost()
        if (repoStack.handle(o.ev, d)) return   // repo setup: questions, installed apps
        root.routeLive(o.ev, d)
        if (walletHostObj.handles(o.ev)) { walletHostObj.onEvent(o.ev, d); return }
        if (premiereHostObj.handles(o.ev)) { premiereHostObj.onEvent(o.ev, d); return }   // Premiere companion panel
        if (o.ev === "phone_devices") root.phoneDevices = d || null
        else if (o.ev === "phone_reach") root.phoneReach = d || null
        else if (o.ev === "phone_pair_card") root.phonePair = (!d || d.state === "closed") ? null : Object.assign({ recv: Date.now() }, d)
        if (o.ev === undefined && o.error) {      // a message from bar.py itself (the agent or voice process would not start)
            root.errorText = o.error
        } else if (o.ev === "mentions") {
            root.mentionItems = (d && d.items && /(^|\s)@[^\s@]*$/.test(input.text) && input.text.endsWith(d.token)) ? d.items : []
        } else if (o.ev === "onboarding") {
            root.setOb(d)
        } else if (o.ev === "hotkey_result") {
            root.noteHotkey(d)
        } else if (o.ev === "open_discover") {   // "What can you do?" by voice: the Discover page of the full settings window, like Linux
            root.openFullSettings("discover")
        } else if (o.ev === "status") {
            root.status = d
        } else if (o.ev === "think") {
            // shown by the reducer as the model and the time on the bar's sub-line; no generic "Working…" any more
        } else if (o.ev === "a11y") {
            root.setA11y(d)
        } else if (o.ev === "say") {
            const sv = RunGate.say(root.runGate, o.run, d, root.busy, Date.now())
            if (sv.where === "history") { root.toHistory(d); return }       // an older run's late words, or a replay: never over the newest command
            if (sv.where === "drop") return                                  // the same words again
            root.briefMs = sv.ms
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
                if (fresh || d.state === "preview") root.openBar()
            }
        } else if (o.ev === "card") {
            const cv = d.quiet ? { where: "pill", ms: 0 } : RunGate.card(root.runGate, o.run, d, root.busy)
            if (cv.where === "history") { root.toHistory(RunGate.line(d)); return }
            if (d.type === "cancelled") {
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "job_countdown") root.showJobs = false
            if (d.type === "media") d.id = "media"
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media"
            if (d.quiet) {   // an update for the pill strip only (a playing media card follows along)
                if (d.type === "media" && root.card?.type === "media") root.card = d
                if (lives) liveUpsert(d)
                return
            }
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) { dockTimer.interval = 10000; dockTimer.restart() }
            root.openBar(); root.trayShown = true
            cardFade.interval = d.type === "job_countdown" ? ((d.countdown_s || 30) + 10) * 1000 : d.type === "job_held" || d.type === "job_missed" ? 60000 : d.type === "actions" ? 30000 : d.type === "sticky" ? (d.pinned ? 86400000 : 120000) : (d.type === "ring" || d.type === "scamguard" || d.type === "widget" || d.annotate) ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
            if (cv.ms > 0) cardFade.interval = Math.min(cardFade.interval, cv.ms)   // a late card of an older run: briefly
            cardFade.restart()
        } else if (o.ev === "jobs") {
            // scheduler snapshot (scheduler/ui.py): rows for the Scheduled panel, optional open flag
            root.schedJobs = d.jobs || []; root.schedCount = d.count || 0
            if (d.open) root.showJobs = true
        } else if (o.ev === "bg") {
            root.bgJobs = (d && d.jobs) || []
        } else if (o.ev === "paused") {
            root.paused = true; root.pauseReason = d.reason || ""; root.trayShown = true
        } else if (o.ev === "step_mode") {
            root.stepMode = d.on === true
        } else if (o.ev === "resumed") {
            root.paused = false
        } else if (o.ev === "step_wait") {
            root.stepWait = { id: d.id, label: d.label }; root.trayShown = true
        } else if (o.ev === "screenshot") {
            arc.noteScreenshot()
        } else if (o.ev === "orb") {                  // the daemon asks for a scene (nimbusd.orb_note)
            arc.noteOrb(d && d.kind, d)
        } else if (o.ev === "phone_indicator") {
            root.phoneIndicator = d && d.active === true ? d : null
        } else if (o.ev === "presence") {
            root.presence = d; root.presenceSeen = Date.now()
        } else if (o.ev === "updated") {
            root.updating = true; updatingClear.restart()
        } else if (o.ev === "step") {
            root.stepWait = null
            root.runningCommand = d.icon === "terminal"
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
            root.runningCommand = false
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
        } else if (o.ev === "voice") {      // a line for the listener (speaking / task state / mute ...)
            if (d.line) toVoice(d.line)
        } else if (o.ev === "heard") {
            // what the user sees (live words, "Didn't catch that", "Ignored · reason") comes from the reducer; here only the actions
            if (d.consumed) { root.status = ""; return }   // a skill took the answer ("yes", "the second one")
            if (d.listener) return          // "stop listening for 10 minutes" and friends: already handled
            if (d.how === "wake") { root.openBar(); root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request) root.clearOldAnswer()   // the new words replace the old answer now, not when the run starts
            if (d.addressed && d.request && root.busy) {   // a new request replaces the running one: say so while it stops
                root.queued = d.request
                root.setBusyNote("Stopping, then running “" + root.clip(d.request, 48) + "”", 0)
                root.stop()
            }
            else if (d.addressed && d.request) { root.openBar(); root.send(d.request) }
            else if (!root.busy) root.openBar()       // the bar line says `Ignored  ·  reason` or `Didn't catch that`
        } else if (o.ev === "draw") {
            // drawn by overlay.qml (one click-through window per monitor); the bar has nothing to add
        } else if (o.ev === "debug") {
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
            if (d.open && RunGate.verdict(root.runGate, "history", o.run) === "main") root.openFullSettings("history")   // an older run's reply never opens the page
        } else if (o.ev === "hotkeys") {
            root.hotkeys = d || root.hotkeys
        } else if (o.ev === "learned") {
            const r = d || {}
            if (r.error) root.learnedMsg = r.error
            else if (r.op === "list") { root.learnedItems = r.data || []; root.learnedMsg = r.data && r.data.length ? "" : "Nothing learned yet. Teach me with \u201cwhen I say \u2026\u201d or \u201cremember that \u2026\u201d." }
            else if (r.op === "stats") root.learnedStats = r.data || ({})
            else if (r.op === "review") root.learnedReview = r.data || []
            else { root.learnedMsg = r.op === "undo" ? "Undone." : ""; root.toClient({cmd: "learn", op: "list", limit: 80}); root.toClient({cmd: "learn", op: "stats"}) }
        } else if (o.ev === "tts" || o.ev === "tts_state" || o.ev === "tts_msg") {
            root.onTtsEvent(o.ev, d)
        } else if (o.ev === "keys") {
            root.keys = d || []
        } else if (o.ev === "apis") {
            root.apis = d || []
        } else if (o.ev === "services") {
            root.services = d || []
        } else if (o.ev === "service") {
            root.serviceEvent = d || ({})
        } else if (o.ev === "api") {
            root.apiMsg = d.message || ""
            root.apiEvent = d || ({})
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
        } else if (o.ev === "camera") {
            root.camera = d; root.cameraSeen = Date.now()
        } else if (o.ev === "gesture") {
            root.gesture = Object.assign({ recv: Date.now() }, d || {})   // recv: the orb shows it for a moment (BloomBeats gestureBeat)
        } else if (o.ev === "dispatch") {
            root.dispatchState = d || null
        } else if (o.ev === "behaviour_state") {
            root.behaviourState = d || ({})
        } else if (o.ev === "confirm_done") {
            walletHostObj.confirmDone(d)
            if (root.confirm && root.confirm.id === d.id) root.confirm = null   // answered by a hand gesture
        } else if (o.ev === "camera_settings") {
            root.cameraSettings = d
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "diagnose") {
            root.diagnose = d
        } else if (o.ev === "offline") {
            root.offline = d.offline === true; root.offlineQueued = d.queued || 0; root.offlineHint = d.hint || ""
        } else if (o.ev === "usage") {
            root.usage = d
        } else if (o.ev === "usage_alert") {
            root.usageAlert = d
        } else if (o.ev === "macros") {
            root.learnedMacros = (d && d.macros) || []
        } else if (o.ev === "stickies") {
            root.stickyNotes = (d && d.notes) || []
        } else if (o.ev === "appearance") {
            root.onAppearance(d)
        } else if (o.ev === "bridge") {
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
            if (d.connected === true) root.bridgeError = ""
            else if (d.error) root.bridgeError = String(d.error)
            if (d.forgotten === true) root.bridgePair = null
        } else if (o.ev === "update_status") {
            root.updateStatus = d || ({})
        } else if (o.ev === "ptt") {
            root.ptt = d
        } else if (o.ev === "ready") {
            toClient({ cmd: "ptt" })
            toClient({ cmd: "hotkeys" })   // the Hotkeys page's list (it also asks when opened; this covers a daemon that restarted)
            root.toClient({ cmd: "feedback", level: root.feedbackLevel })     // a fresh daemon starts at Normal
            if (d && d.models && d.models.length) { root.models = d.models; root.fitModel() }
            if (d && d.setup) root.setup = d.setup
            if (d && d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d && d.keys) root.keys = d.keys
            if (d && d.onboarding) root.setOb(d.onboarding)
            if (d && d.apis) root.apis = d.apis
            if (d && d.usage) root.usage = d.usage
            if (d && d.tts) root.onTtsEvent("tts", d.tts)
        } else if (o.ev === "bridge_pair") {      // Settings > Integrations > Browser: the pairing code the daemon offers
            root.bridgePair = d || null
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
            root.openBar()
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
            if (!RunGate.exitIsCurrent(root.runGate, o.run)) return        // an older (or turned-away) run ended: the newest one goes on
            // The outcome decides the words, never ok alone. A stop is not an error; an exit with no reason still gets a
            // card from the reducer; raw error text stays in the log and never reaches the screen.
            root.rawExit = d
            root.runningCommand = false; root.paused = false; root.stepWait = null
            const oc = d.outcome || (d.ok ? (d.verified === true ? "done" : "unverified") : "failed")
            root.finishRun(oc === "done" && d.verified === true ? "Done" + (d.ms ? "  ·  " + (d.ms / 1000).toFixed(1) + " s" : "") : "", oc, d.verified)
        }
        // conn, fail, control, bg: the reducer owns them (ConnectionNotice, FailureCard, RunControls, the pills)
        // draw: windows/overlay.qml; snap: the bar is hidden from screen capture, so there is nothing to report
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
        root.openBar()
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
        if (what === "job_edit") { root.card = null; root.showJobs = true; return }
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
        root.voiceReady = false; root.listening = false; root.transcribing = false; root.loadingModel = false
        feedback.voiceReady = false
        voiceNoteTimer.restart()
    }
    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        feedback.onVoice(line)
        if (obRouter.voiceLine(line)) { if (o.ev === "voice_status") return }   // level lines go on: the orb moves too
        else if (o.ev === "mic_error") { obRouter._put("mic_error", o); return }
        if (o.ev === "exited") { voiceExited(); return }       // from bar.py: the speech process stopped
        if (o.ev === "status" && o.kind !== undefined) {   // the speech side talking about itself: a model download, a microphone problem, ready
            if (o.kind === "model_download") root.voiceNote = { kind: "download", text: o.text || "Downloading the speech model…" }
            else if (o.kind === "mic") root.voiceNote = { kind: "mic", text: "Nimbus can't reach the microphone" }
            else if (o.kind === "ready") { root.voiceNote = null; root.voiceReady = true; root.voiceCrashes = []; if (root.alwaysOn && root.micConsent && !root.profilePtt) toVoice("auto on") }
            return
        }
        if (o.ev === "transcribing" || o.ev === "ignored") return
        if (o.ready === false) { root.voiceReady = false; root.transcribing = false }   // the speech side exited; bar.py restarts it
        if (o.ready) {
            root.voiceReady = true; root.voiceNote = null; root.voiceCrashes = []
            if (root.alwaysOn && root.micConsent && !root.profilePtt) toVoice("auto on")
            root.status = root.alwaysOn && root.micConsent && !root.profilePtt ? "Ready: just say “" + root.wakeName + ", …”" : "Ready: Ctrl+Alt+Space to talk"
            heardClear.interval = 6000; heardClear.restart()
        }
        if (o.mic !== undefined) { root.micMessage(o.mic); return }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0; toClient({ cmd: "voice", speaking: o.speaking }) }
        if (o.bargein) { toClient({ cmd: "bargein" }); return }
        if (o.heard !== undefined) {
            toClient({ cmd: "heard", text: o.heard, pre: o.pre === true, maybe: o.maybe === true, verdict: o.verdict || "", barge: o.barge === true, p: o.p || 0 })
            return
        }
        if (o.lstate !== undefined) { root.lstate = o.lstate.state || "listening"; root.lstateInfo = o.lstate; return }
        if (o.ignored !== undefined) { root.showPeek(o); return }
        if (o.why !== undefined) { root.sayText = o.why; return }
        if (o.enroll !== undefined) {
            const e = o.enroll
            root.daemonEvent("enroll", e)
            if (e.state === "start") root.status = e.prompt
            else if (e.state === "clip") root.status = "Got it, " + e.have + " of " + e.need + ". Keep talking."
            else if (e.state === "done") root.status = "Done. I only listen to your voice now."
            else if (e.state === "failed") root.status = "Could not learn your voice: " + (e.why || "try again")
            else if (e.state === "timeout" || e.state === "cancelled") root.status = "Voice learning stopped"
            heardClear.interval = 8000; heardClear.restart()
            return
        }
        // status lines of the listener's parts ("mic: ok", "loading") are noise unless something is wrong
        if (o.status !== undefined) {
            if ((o.component === undefined && o.status !== "loading" && o.status.indexOf("exiting") !== 0) || o.ok === false) root.status = o.status
            return
        }
        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = PartialText.clean(o.partial)   // a looping preview shows once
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
        root.openBar()
        if (root.lstate === "muted") toVoice("unmute")   // pressing the key always brings the listener back
        if (root.transcribing) return
        if (root.listening) { toVoice("ptt up"); toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"; return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        toVoice("start")
        root.status = "Listening…"
    }

    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status.startsWith("Ready") || root.status === "Listening…" || root.status === "Didn't catch that" || root.status.startsWith("Say ") || root.status.startsWith("Got it") || root.status.startsWith("Done.") || root.status.startsWith("Could not learn") || root.status.startsWith("Voice learning")) root.status = "" }
    Timer { id: cardFade; interval: 14000; onTriggered: if (stage.pillHovered) restart(); else root.card = null }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; const ms = Math.max(6000, Math.min(15000, 2500 + w * 330)); return /\?\s*$/.test(String(t || "")) ? Math.max(ms, 30000) : ms }   // a question waits longer
    function trayFadeMsForTests() { return trayFade.interval }
    function fadeTray() { trayFade.interval = root.briefMs > 0 ? root.briefMs : readMs(root.errorText || root.sayText); root.briefMs = 0; trayFade.restart() }
    // A reply that has had its time is spent: it must not come back when something else (a card, a pause) raises the tray again.
    Timer { id: trayFade; interval: 6000; onTriggered: if (stage.pillHovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; root.sayText = ""; root.errorText = ""; foldTimer.restart() } }
    // something from the feedback layer is still on screen: a failure, a receipt, a notice, a run state: the pill stays
    readonly property bool feedbackBusy: feedback.failure !== null || notice.visible || (receiptSlot.visible && receiptCard.relevant && !receiptCard.parked)
                                         || ["stopped", "finished-verified", "finished-unverified", "queued", "heard-miss", "heard-ignored"].indexOf(feedback.runState) >= 0
    // The typing pill folds back to the orb: 4 s after a task ends, 9 s when nothing was done (the rule shell/HeroLogic.js has).
    function foldState() {
        return { expanded: root.expanded, busy: root.busy, listening: root.listening, transcribing: root.transcribing,
                 inputFocus: input.activeFocus, inputDrafted: input.text !== "",
                 settingsOpen: root.showJobs || paletteModel.open,
                 card: root.card !== null || wizardOpen || repoStack.modal || repoStack.showApps || root.feedbackBusy,
                 confirm: root.confirm !== null,
                 review: root.review !== null, reviewSuggest: root.reviewSuggest !== null,
                 trayHasText: root.trayShown && (root.sayText !== "" || root.errorText !== "") }
    }
    function armFold(ms) { foldTimer.interval = ms; foldTimer.restart() }
    Timer { id: foldTimer; objectName: "foldTimer"; interval: 9000; onTriggered: if (HL.mayCollapse(root.foldState())) root.expanded = false }
    onBusyChanged: {
        wake()
        if (busy) { trayShown = true; trayFade.stop(); foldTimer.stop() }
        else { fadeTray(); armFold(4000) }
    }
    onCardChanged: if (card === null) armFold(4000)
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: {
        wake()
        if (!expanded) showJobs = false
        else if (!busy) armFold(9000)
    }

    // The stage breathes only for a few seconds after something happens; idle, it draws at 12 fps (BloomStage.idleFps), so a
    // quiet Nimbus costs next to nothing.
    property bool calm: false
    property int calmMs: 8000
    function wake() { calm = false; calmTimer.restart() }
    Timer { id: calmTimer; interval: root.calmMs; running: true; onTriggered: root.calm = true }
    onHearingChanged: wake()

    // ---------------------------------------------------------------- the stage
    // WinBloomHost (windows/WinBloomHost.qml) is the adapter: work area and scaling from bar.py, the click-through mask,
    // the keyboard, where the orb lives. BloomStage draws the orb, its pills, the menu and the typing field and says what
    // the user did through intents (onStageIntent below, the same list as shell.qml's bloomIntent).
    WinBloomHost {
        id: host
        objectName: "winHost"
        ui: root
        fontFamily: bloomFont.family
        iconFont: root.iconFont
    }
    BloomFont { id: bloomFont }
    BloomStage {
        id: stage
        objectName: "stage"
        anchors.fill: parent
        ui: root
        host: host
        idleFps: root.calm ? 12 : 30
        // The bar window is a full-work-area layered window: Windows copies the whole surface on every frame, so the orb
        // at 60 fps (eq while media plays, listening) cost ~1.3 cores on a 2560x1528 panel. Cap it: 30 while something
        // happens, idle rate once calm. Speech keeps 30, which still reads as live.
        maxFps: root.calm ? 12 : 30
    }
    Connections {
        target: bridge
        ignoreUnknownSignals: true
        function onScreenChanged() { host.reload() }
    }

    // BloomStage.closeAll() (Esc, click away) and openTyping() fire the stage's `intent` signal but never call host.intent(),
    // which is what emit() does as well. Until the stage does both, answer a signal the host did not also get (emit's call
    // reaches the host synchronously, so one pass of the event loop tells the two apart).
    Connections {
        target: paletteModel
        function onOpenChanged() { if (!paletteModel.open && stage.panel === "quick") stage.panel = "" }
    }
    property string hostSaw: ""
    property var sigQueue: []
    Connections {
        target: stage
        function onIntent(kind, data) {
            root.sigQueue = root.sigQueue.concat([{ kind: kind, data: data }])
            Qt.callLater(root.flushStageSignals)
        }
    }
    function flushStageSignals() {
        const q = root.sigQueue
        root.sigQueue = []
        for (const m of q) {
            if (root.hostSaw === m.kind) root.hostSaw = ""
            else root.onStageIntent(m.kind, m.data)
        }
        root.hostSaw = ""
    }

    function extraShownForTests() { return JSON.stringify(extraWin.cards.map(i => i.visible && i.implicitHeight > 0)) }
    function bloomStageForTests() { return stage }   // tests/win_bloom_stills.py and the host tests reach the stage through here
    function phoneCmd(what, extra) { toClient(Object.assign({ cmd: "phone", what: what }, extra || {})) }
    function phoneDismissPair() { root.phonePair = null }
    function phonePairClose() {
        const p = root.phonePair
        if (!p) return
        if (p.state === "request") phoneCmd("pair_decision", { id: p.id, approve: false })
        else if (p.state === "waiting" || p.state === undefined) phoneCmd("pair_cancel", { id: p.id })
        phoneDismissPair()
    }
    function voiceMuteToggle() { if (root.voiceReady) toVoice(root.lstate === "muted" ? "unmute" : "mute") }

    // What the user did in the stage, as the same calls the old bar made. The kinds are BloomHost's list; this is the Linux
    // shell's bloomIntent (shell/shell.qml), call for call.
    function onStageIntent(kind, d) {
        d = d || {}
        root.wake()
        switch (kind) {
        case "submit": root.send(d.text); break
        case "toggle": if (d.open) { root.expanded = true; root.askWanted = true } else root.toggle(); break
        case "talk": root.talkDown(); break
        case "stop": root.stop(); break
        case "pause": toClient({ cmd: "pause", mode: "step" }); break
        case "resume": toClient({ cmd: "resume" }); break
        case "confirm": root.answer(d.ok === true, d.always === true); break
        case "review": root.reviewAnswer(d["do"]); break
        case "secret":
            repoStack.reply("secret", d.id, { value: d.cancel || d.value === undefined || d.value === "" ? null : d.value })
            repoStack.secret = null; break
        case "elevate":
            if (d["do"] === "copy") toClient({ cmd: "card", what: "copy", arg: d.text || "" })
            else { repoStack.reply("elevate_done", d.id, { ok: d["do"] === "done" }); repoStack.elevate = null }
            break
        case "card":
            if (d.via === "job") toClient({ cmd: "job", what: d.name, id: d.arg })
            else root.cardAction(d.name, d.arg)
            break
        case "step": toClient({ cmd: "step", id: d.id, "do": d["do"] }); break
        case "pick":
            if (d.via === "repo_pick") { repoStack.reply("repo_pick", d.id, { choice: d.index < 0 ? null : d.index }); repoStack.pick = null }
            else if (d.via === "model") root.chooseModel(d.id)
            break
        case "palette":
            if (d.q !== undefined) paletteModel.search(d.q)
            else if (d.run) paletteModel.runSelected()
            else if (d.move) paletteModel.move(d.move)
            else if (d.index !== undefined) { paletteModel.pick(d.index); if (!paletteModel.open) root.expanded = false }
            break
        case "menu":
            if (d.id === "quick") { root.expanded = true; paletteModel.show() }
            else if (d.id === "jobs") root.jobCmd("list", "")
            else if (d.id === "cost") toClient({ cmd: "usage" })
            else if (d.id === "newjob") root.openFullSettings("")
            break
        case "dismiss":
            if (paletteModel.open) { paletteModel.close(); root.expanded = false }
            else if (root.card !== null) root.card = null
            else if (root.showGrants === true) root.showGrants = false      // Folder access has no Close of its own: a click outside or Esc
            else if (root.errorText !== "" || root.failData !== null) { root.errorText = ""; feedback.dismiss() }
            else if (root.sayText !== "" && !root.busy) { root.sayText = ""; root.trayShown = false }
            else if (root.phonePair) root.phonePairClose()
            else root.pressEsc()
            if (!root.busy && !root.confirm && !root.reviewLive) root.expanded = false
            break
        case "mute": root.voiceMuteToggle(); break
        case "phone": if (d.what === "dismiss") phoneDismissPair(); else phoneCmd(d.what, d.extra); break
        case "fix": root.noticeFix(d.id); break
        case "cards": CardsIntent.run(root, d); break      // the Cards group (bloom/cards_beats.js)
        case "answers": AnswersIntent.run(root, d); break  // Answers and Panels (bloom/answers_beats.js)
        case "screen": ScreenIntent.run(root, d); break    // Screen and System (bloom/screen_beats.js)
        }
    }

    // Keys the stage does not take. Ctrl+K opens the quick palette (as the old bar did); while it is open Up / Down / Tab
    // move through its rows (the pill draws them, the typing field keeps the focus). Esc anywhere that no field took.
    Keys.onEscapePressed: root.pressEsc()
    Keys.onPressed: e => {
        if (e.key === Qt.Key_K && (e.modifiers & Qt.ControlModifier)) {
            root.expanded = true
            if (paletteModel.open) paletteModel.close()
            else { stage.panel = "quick"; paletteModel.show() }      // the pill draws the palette while the stage's panel is "quick"
            e.accepted = true
        } else if (paletteModel.open && e.key === Qt.Key_Down) { paletteModel.move(1); e.accepted = true }
        else if (paletteModel.open && e.key === Qt.Key_Up) { paletteModel.move(-1); e.accepted = true }
    }
    Keys.onTabPressed: e => { if (paletteModel.open) { paletteModel.move(1); e.accepted = true } }
    Keys.onBacktabPressed: e => { if (paletteModel.open) { paletteModel.move(-1); e.accepted = true } }

    // ---------------------------------------------------------------- windows of their own
    // Cards the bloom stage does not draw yet (wallet, Premiere, grants, the setup check, repo plan, loops, the undo receipt, the
    // connection notice ...): the same column as the Linux shell's extraWin, in a small window of its own that sits above the
    // orb (below it when the orb is in the top half). It exists only while one of them is showing, and it is only as big as
    // they are, so it never needs a click mask.
    Window {
        id: extraWin
        objectName: "extraWin"
        readonly property var cards: [walletCards, premiereHostObj, grantsCard, diagnoseBox, micCard, goalPill, profileChip, repoStack,
                                      suggestCard, loopSlot, loopFeedback, receiptSlot, notice]
        readonly property bool wanted: cards.some(i => i && i.visible && i.implicitHeight > 0)   // LoopFeedback is "visible" but empty
        visible: wanted && host.visible && !host.screenLocked
        flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        color: "transparent"
        readonly property bool below: stage.orbCenter.y < host.workArea.height / 2
        width: 640
        height: Math.max(1, Math.min(host.workArea.height - 40, extraCol.implicitHeight))
        x: host.origin.x + Math.max(0, Math.min(host.workArea.width - width, stage.orbCenter.x - width / 2))
        y: host.origin.y + (below ? Math.min(host.workArea.height - height - 8, stage.orbCenter.y + stage.orbD / 2 + 16)
                                  : Math.max(8, stage.orbCenter.y - stage.orbD / 2 - 16 - height))
        onVisibleChanged: if (visible && typeof bridge.excludeWindow === "function") bridge.excludeWindow(extraWin)
        ColumnLayout {
            id: extraCol
            anchors.bottom: parent.bottom
            width: 640
            spacing: 10

            UI.WalletCards { id: walletCards; ui: root; host: walletHostObj; bloom: true }
            UI.PremiereHost { id: premiereHostObj; ui: root; }   // shows only while Premiere is the active app
            GrantsCard { id: grantsCard; ui: root }
            ColumnLayout {  // the "test my setup" result
                id: diagnoseBox
                Layout.fillWidth: true; spacing: 10
                visible: diagnoseCard.visible
                DiagnoseCard { id: diagnoseCard; ui: root }
            }
            MicCard { id: micCard; ui: root; visible: false }   // drawn by the orb's pill now (bloom/screen_beats.js "microphone-setup")
            GoalPill { id: goalPill; ui: root; bloom: true }
            ProfileChip { id: profileChip; ui: root; visible: false }   // old-look mode strip: not part of bloom (as in shell.qml)
            RepoStack { id: repoStack; ui: root; bloom: true }
            Rectangle {   // the review pause's learning offer ("you usually skip the pause for emails, shorten it?")
                id: suggestCard
                objectName: "suggestCard"
                visible: root.reviewSuggest !== null && !root.review
                Layout.fillWidth: true
                implicitHeight: suggestRow.implicitHeight + 28
                radius: 20; color: root.glassHi; border.color: root.hairline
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
                        focusPolicy: Qt.NoFocus
                        onClicked: root.answerReviewSuggest(false)
                    }
                    NimbusButton {
                        ui: root; primary: true; implicitHeight: 36
                        focusPolicy: Qt.NoFocus
                        text: root.reviewSuggest && root.reviewSuggest.seconds === 0 ? "Turn off" : "Shorten"
                        onClicked: root.answerReviewSuggest(true)
                    }
                }
            }
            Item {   // what is running (keep scrolling, skipping ads...) with a stop button, always visible
                id: loopSlot
                Layout.alignment: Qt.AlignHCenter
                visible: root.loopList.length > 1       // one loop is the orb's "A repeating task" pill (bloom/design0_beats.js)
                implicitWidth: loopPill.implicitWidth
                implicitHeight: loopPill.implicitHeight
                LoopPill {
                    id: loopPill
                    loops: root.loopList
                    theme: ({ glassHi: root.glassHi, hairline: root.hairline, cyan: root.cyan, violet: root.violet,
                              ink: root.ink, dim: root.dim, danger: root.danger })
                    anchorsEdge: "bottom"
                    onStopRequested: id => root.loopCmd("stop", id)
                    onPauseRequested: id => root.loopCmd("pause", id)
                    onResumeRequested: id => root.loopCmd("resume", id)
                    onStopAllRequested: root.loopCmd("stop_all")
                }
            }
            LoopFeedback {
                id: loopFeedback
                note: root.loopNote
                event: root.loopEvent
                running: root.loopList.length > 0
                theme: ({ cyan: root.cyan, violet: root.violet, ink: root.ink, dim: root.dim, danger: root.danger })
                Layout.alignment: Qt.AlignHCenter
            }
            // what changed and whether it was confirmed (Undo while it can be)
            Item {
                id: receiptSlot
                visible: root.showResults && !root.busy && root.card === null && root.failData === null
                         && receiptCard.relevant && root.rawChange !== null && !root.rawChange.undo_id   // an undoable change is the orb's Undo toast (bloom/modes-notices)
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
            ConnectionNotice {
                id: notice
                ui: root
                conn: null              // the browser bridge is the orb's toast now (bloom/modes-notices, shown when it stays down)
                lost: []
                backOnline: false       // "Back online" is the orb's toast now (bloom/modes-notices)
                daemonNote: null        // daemon notices and failed fixes are toasts too (ModesState: notice, fix_result)
                voiceNote: root.voiceNote
                busyNote: root.busyNote
                onFixRequested: id => root.noticeFix(id)
            }
        }
    }

    // The setup wizard (shell/ui/OnboardingWizard.qml) is not part of the bloom design yet: it opens in a window of its
    // own, centred on the monitor Nimbus is on. It is always loaded, so the daemon's onboarding state is always routed.
    Window {
        id: wizardWin
        objectName: "wizardWin"
        title: "Set up Nimbus"
        visible: root.wizardOpen
        width: 700
        height: Math.min(Math.max(wizardHost.item ? wizardHost.item.implicitHeight + 32 : 320, 240), 760)
        color: UI.Theme.bg
        flags: Qt.Window | Qt.WindowStaysOnTopHint
        onVisibleChanged: {
            if (!visible) return
            if (typeof bridge.centerOnBar === "function") {
                const c = bridge.centerOnBar(width, height)
                if (c && c.length === 2) { x = c[0]; y = c[1] }
            }
            if (typeof bridge.excludeWindow === "function") bridge.excludeWindow(wizardWin)
        }
        Loader {
            id: wizardHost
            objectName: "wizardHost"
            anchors.fill: parent
            anchors.margins: 16
            source: "ui/OnboardingWizard.qml"
            onLoaded: {
                if (root.pendingWizard !== "") { const p = root.pendingWizard; root.pendingWizard = ""; root.openWizard(p === "full" ? "" : p) }
            }
            Binding { target: wizardHost.item; property: "ob"; value: root.ob || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "setup"; value: root.setup || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "live"; value: root.obLive; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "osName"; value: "windows"; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "busy"; value: root.busy; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "barExpanded"; value: true; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "suppress"; value: root.confirm !== null; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "maxCardHeight"; value: 720; when: wizardHost.item !== null }
            Connections {
                target: wizardHost.item
                function onSend(cmd, payload) { root.fromWizard(cmd, payload) }
                function onOpened() { bridge.consumeFirstRun() }
                function onOpenSettings(section) { root.openFullSettings(section) }      // the tour's "Set up"
                function onClosed(reason) { if (root.returnTo !== "") { const s = root.returnTo; root.returnTo = ""; root.openFullSettings(s) } }
            }
        }
    }

    // ---- the full settings window: the same SettingsAppBody.qml (sidebar, 14 pages, daemon wiring) as shell/SettingsApp.qml,
    // in its own OS window. Only the Quickshell host (FloatingWindow, the zenity picker) is replaced by this Window and
    // bridge.chooseAvatar(), which opens the native file dialog and returns a path ("" when cancelled).
    Window {
        id: settingsWin
        objectName: "settingsWin"
        visible: root.fullSettingsOpen
        title: "Nimbus settings"
        width: 960; height: 700
        minimumWidth: 640; minimumHeight: 480
        color: UI.Theme.bg
        onVisibleChanged: {
            if (!visible) { root.fullSettingsOpen = false; return }
            // winfix-r6: never open with the title bar off a monitor's work area (undraggable)
            // and open it on the monitor the bar is on, centred there
            if (typeof bridge.centerOnBar === "function") {
                const c = bridge.centerOnBar(width, height)
                if (c && c.length === 2) { x = c[0]; y = c[1] }
            }
            if (typeof bridge.fitWindow === "function") {
                const p = bridge.fitWindow(x, y, width, height)
                if (p && p.length === 2) { x = p[0]; y = p[1] }
            }
        }
        Loader {
            id: settingsLoader
            objectName: "settingsLoader"
            anchors.fill: parent
            active: settingsWin.visible
            sourceComponent: SettingsAppBody {
                ui: root
                onCloseRequested: root.fullSettingsOpen = false
                onChooseAvatarRequested: {
                    if (typeof bridge.chooseAvatar !== "function") return
                    const f = String(bridge.chooseAvatar() || "").trim()
                    if (f !== "") root.toClient({ cmd: "appearance", op: "avatar", path: f })
                }
            }
            onLoaded: { if (root.settingsStart !== "") item.openSection(root.settingsStart, ""); else item.section = "general" }
        }
    }
}
