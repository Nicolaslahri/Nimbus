// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// A separate overlay window (overlay.qml) draws the pointer, the target ring and annotations.
// Feedback: the same FeedbackState reducer and the same cards as shell/shell.qml (StatusLine in the CommandBar,
// TaskTray, FailureCard, ChangeReceipt, PermissionPrompt, RunControls, ConnectionNotice, BackgroundList), so the
// two hosts show the same thing for the same daemon events. No Windows-only colours or layouts.
import QtQuick
import QtQuick.Layouts
import QtQuick.Window
import "../shell/arc"
import "ui" as UI
import "ui/OnboardingWizard" as OB
import "../shell/HeroLogic.js" as HL


Item {
    id: root

    // Whether the icon font is installed, asked once here (Qt.fontFamilies() builds the whole font list every call).
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")

    // ---- settings (persisted by the bridge)
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property string askBefore: "deletes"     // "deletes" (default, asks only before deleting things) | "more"  // winfix-r5
    readonly property bool askDeletes: askBefore === "more"   // the older cards ask this way
    property var ptt: ({ enabled: true, key: "Super+Space", mode: "hold", supported: false })  // push-to-talk hotkey, from the daemon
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
    property bool startHandled: false        // the automatic first-run open was decided
    property bool settingsOpen: false
    property var dispatchState: null          // "dispatch" event payload (Settings > Phone, quick task page)
    property var behaviourState: ({})         // "behaviour_state" event payload (Settings > Behaviour)
    property var phoneDevices: null           // "phone_devices" payload (Settings > Phone)
    property var phoneReach: null             // "phone_reach" payload (can a phone really get here)
    property var phonePair: null              // "phone_pair_card" payload + recv, null = no pairing going on
    UI.WalletHost { id: walletHostObj; ui: root; onAttention: { root.expanded = true; root.wake() } }
    readonly property var walletHost: walletHostObj   // pay / approval / handoff cards and Settings > Wallet
    // The command bar's sliders button and "open settings" open the full settings window (the same SettingsAppBody.qml
    // pages as shell/SettingsApp.qml), here in a second OS window (settingsWin below). The older Settings card that only
    // hosts the Setup and Discover pages (settingsHost) is kept for those two ids.
    readonly property bool hasSettingsApp: true
    property bool fullSettingsOpen: false
    property string settingsSection: ""
    property string dockPos: "top"           // where running things sit (settings > General); the Windows column ignores it
    // Clipboard for the settings pages' "Copy" buttons (QML has no clipboard call of its own)
    function copyText(text) { clipHelper.text = String(text); clipHelper.selectAll(); clipHelper.copy(); clipHelper.text = "" }
    TextEdit { id: clipHelper; visible: false; width: 0; height: 0 }
    function openFullSettings(section, key) {
        if (wizardHost.item && wizardHost.item.open) wizardHost.item.closeWizard("later")
        root.showSettings = false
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
    property bool expanded: false
    // ---- look: the big orb alone until it is clicked (shared with the Linux shell; see shell/HeroOrb.qml).
    // heroOrb off, or alwaysShowBar on, is the old look: the small orb, and the bar when it is open.
    property bool heroOrb: true
    property bool alwaysShowBar: false
    property int orbSize: 112                // logical px, 80..160; Qt scales it with the screen's DPI
    property bool orbAdaptiveShade: true     // sample the wallpaper under the orb for the faint vignette
    property real orbLuma: -1                // wallpaper luminance under the orb, 0..1; -1 = not known (bar.py samples it)
    readonly property bool heroActive: heroOrb && !alwaysShowBar
    readonly property bool heroCollapsed: heroActive && !expanded    // the cards read this: they show beside a lone orb
    readonly property real orbShade: orbAdaptiveShade && orbLuma >= 0 ? HL.shadeFromLuma(orbLuma) : 0.40
    // Where the orb sits in the (always on-screen) window: off its middle near an edge or a corner (bridge.orbDX / orbDY,
    // from the default spot; see bar.py place()), and in the top half of a screen the bar hangs from the window's top.
    readonly property real orbDX: heroActive ? (bridge.orbDX || 0) : 0
    readonly property real orbDY: heroActive ? (bridge.orbDY || 0) : 0
    readonly property bool orbTop: heroActive && !!bridge.orbTop
    readonly property real orbInset: HL.orbInset(orbSize)   // orb centre, in from the bottom window edge (84 at 112 px)
    property bool showSettings: false
    property var schedJobs: []       // scheduler rows for JobsPanel
    property int schedCount: 0
    property bool showJobs: false    // the Scheduled panel
    onShowJobsChanged: if (showJobs) showSettings = false; else foldTimer.restart()
    function toggleJobs() { root.expanded = true; root.showJobs = !root.showJobs }
    function jobCmd(op, id, when) { toClient({ cmd: "job", op: op, id: id, when: when || undefined }) }
    property int page: 0
    readonly property var input: composer.field
    readonly property var repo: repoStack   // the "set up a repo" cards; RepoJobCard reads results through this
    readonly property bool showResults: !stack.settings.visible && !paletteCard.visible && !jobsPanel.visible && !confirm && !reviewLive && !repoStack.modal
    readonly property bool goalShown: goalPill.shown
    onShowSettingsChanged: if (showSettings) showJobs = false; else foldTimer.restart()
    readonly property var quickPalette: paletteModel   // quick actions (Ctrl+K), see PaletteModel.qml
    PaletteModel { id: paletteModel; ui: root }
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
        if (id === "open_settings") { root.page = 0; root.expanded = true; root.showSettings = true; return true }
        if (id === "retry" && feedback.lastText !== "" && !root.busy) { const t = feedback.lastText; Qt.callLater(() => root.send(t)); return true }
        return false
    }
    // The confirm card ran out of time: say so calmly (never "you said no").
    function confirmTimedOut(note) { feedback.confirmNote = note }
    function noticeFix(id) { if (!runFix(id)) toClient({ cmd: "fix", id: id, run: "" }) }
    function takeOver() { feedback.takeover(); root.answer(false) }
    // hovering the tray or the receipt holds their fade
    Binding { target: feedback; property: "hoverHold"; value: stack.tray.hovered || receiptCard.hovered }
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
        watchMask()
        try {
            const s = JSON.parse(bridge.loadSettings())
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.quiet = s.quiet === true
            root.reducedMotion = s.reducedMotion === true
            root.askBefore = (s.askBefore === "more" || (s.askBefore === undefined && s.askDeletes === true)) ? "more" : "deletes"
            root.setupHidden = s.setupHidden === true
            root.heroOrb = s.heroOrb !== false
            root.alwaysShowBar = s.alwaysShowBar === true
            root.orbSize = HL.snapOrbSize(s.orbSize)
            root.orbAdaptiveShade = s.orbAdaptiveShade !== false
            root.widgetLayerVisible = s.widgetLayerVisible !== false
            if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
            if (["quiet", "normal", "detailed"].indexOf(s.feedback) >= 0) root.feedbackLevel = s.feedback
            // An explicit answer wins. A settings file from before onboarding, with the mic on and no installer
            // hand-off file next to it, is someone who already uses Nimbus: they keep what they had.
            const fresh = Object.keys(JSON.parse(bridge.firstRunInfo())).length > 0
            root.micConsent = s.micConsent !== undefined ? s.micConsent === true : (!fresh && s.v >= 2 && s.alwaysOn === true)
        } catch (e) {}
        feedback.feedbackLevel = root.feedbackLevel
        bridge.setFeedback(root.feedbackLevel)
        try { root.hotkeyFailures = JSON.parse(bridge.hotkeyState()).failed || [] } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, model: root.model,
                                            alwaysOn: root.alwaysOn, askBefore: root.askBefore, askDeletes: root.askDeletes, quiet: root.quiet,
                                            reducedMotion: root.reducedMotion, setupHidden: root.setupHidden, micConsent: root.micConsent,
                                            feedback: root.feedbackLevel,
                                            heroOrb: root.heroOrb, alwaysShowBar: root.alwaysShowBar, orbSize: root.orbSize,
                                            orbAdaptiveShade: root.orbAdaptiveShade, dockPos: root.dockPos,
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
            if (root.lastText === "") { root.expanded = true; root.status = "Nothing to repeat yet" }
            else { root.expanded = true; root.send(root.lastText) }
        }
        else if (a === "askscreen") { root.expanded = true; root.send("What is this? Look at my screen and tell me what I am looking at.") }
        else if (a === "note") {
            root.expanded = true; root.showSettings = false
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

    // winfix-r6, r17: Enter must send the draft whatever has the keyboard. r6: the first Enter after a fresh start was lost
    // when something took focus from the field after the text went in. r17: on the laptop Enter did nothing even with the
    // cursor in the field (the arrow worked), so this window-level Enter is also on while the field has focus. It is safe:
    // the field's own handler and this one cannot both run for one key press (a Shortcut consumes the press, or the
    // field gets it), and send() ignores a second call (it clears the field and sets busy). Off while an IME is
    // composing (Enter commits the composition), while the quick-actions list is open (Enter runs the highlighted
    // action) and while a card that owns Enter is up (a permission or repo question).
    Shortcut {
        sequences: ["Return", "Enter"]
        context: Qt.WindowShortcut
        enabled: root.expanded && !root.busy && !root.wizardOpen && !root.settingsOpen && !root.confirm
                 && !(root.repo && root.repo.modal) && !paletteModel.open && !input.inputMethodComposing
                 && input.text.trim() !== ""
        onActivated: composer.submit()
    }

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
        root.returnTo = root.settingsOpen && step && step !== "all" ? root.settingsSection : ""   // one screen, then back to the page
        root.settingsOpen = false
        root.expanded = true
        bridge.raiseWindow()
        const w = wizardHost.item
        if (!w) { pendingWizard = step || "full"; return }
        w.openWizard(step && step !== "all" ? { mode: "single", step: step } : { mode: "full", showAll: step === "all" })
        for (const f of root.hotkeyFailures) root.routeLive("hotkey_result", f)
    }
    function openSettings(section) {
        // Setup and Discover are the two onboarding pages the older card hosts; everything else is the full window
        if (section !== "setup" && section !== "discover") { root.openFullSettings(section === "" ? "" : section); root.expanded = true; return }
        if (wizardHost.item && wizardHost.item.open) wizardHost.item.closeWizard("later")
        root.settingsSection = section || ""
        root.settingsOpen = true
        root.expanded = true
        bridge.raiseWindow()
    }
    function closeSettings() { root.settingsOpen = false; foldTimer.restart() }
    // Commands from the wizard. Two of them are about the microphone, which this process owns, so they go to the
    // voice process as well (it meters and switches devices; the daemon only keeps the choice).
    function fromWizard(cmd, p) {
        p = p || {}
        if (cmd === "mic_meter") toVoice(JSON.stringify({ cmd: "meter", on: p.on === true }))
        else if (cmd === "mic_select") toVoice(JSON.stringify({ cmd: "mic", id: p.id }))
        toClient(Object.assign({}, p, { cmd: cmd }))
    }

    // Something wants the bar. With the big orb it does not open it: cards, questions and the review pause show beside
    // the orb, and a voice request runs from the orb (a click opens the bar).
    function openBar() { if (!root.heroActive) root.expanded = true }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (paletteModel.open) { paletteModel.close(); return }
        if (sheet.shown) return
        if (root.wizardOpen) return            // the wizard asks "Finish later?" itself
        if (root.settingsOpen) { root.closeSettings(); return }
        if (root.reviewLive) { root.reviewAnswer("cancel"); return }     // one Esc ends the pause; two still stop the task
        if (stack.settings.enabled) { stack.settings.close(); return }
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !repoStack.modal) root.expanded = false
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

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        steps.clear()
        root.card = null
        root.lastText = t
        root.sayText = ""; root.errorText = ""; root.partial = t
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
            if (stack.resultCard.hovered) { restart(); return }
            liveUpsert(root.card); root.card = null
        }
    }

    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        feedback.onClient(line)   // the reducer sees every line first (heard, thinking, waits, failures, conn, bg...)
        const d = o.data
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
            root.openFullSettings("discover"); root.expanded = true
        } else if (o.ev === "status") {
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
                if (fresh || d.state === "preview") root.openBar()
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
            if (d.quiet) {   // an update for the pill strip only (a playing media card follows along)
                if (d.type === "media" && root.card?.type === "media") root.card = d
                if (lives) liveUpsert(d)
                return
            }
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) dockTimer.restart()
            root.openBar(); root.trayShown = true
            cardFade.interval = d.type === "job_countdown" ? ((d.countdown_s || 30) + 10) * 1000 : d.type === "job_held" || d.type === "job_missed" ? 60000 : d.type === "actions" ? 30000 : d.type === "sticky" ? (d.pinned ? 86400000 : 120000) : (d.type === "ring" || d.type === "scamguard" || d.type === "widget" || d.annotate) ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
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
        } else if (o.ev === "voice") {      // a line for the listener (speaking / task state / mute ...)
            if (d.line) toVoice(d.line)
        } else if (o.ev === "heard") {
            // what the user sees (live words, "Didn't catch that", "Ignored · reason") comes from the reducer; here only the actions
            if (d.consumed) { root.status = ""; return }   // a skill took the answer ("yes", "the second one")
            if (d.listener) return          // "stop listening for 10 minutes" and friends: already handled
            if (d.how === "wake") { root.openBar(); root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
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
            root.showSettings = false
            root.expanded = true                 // the debug report path needs the tray, so this opens the bar either way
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
            root.gesture = d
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
            root.diagnose = d; root.expanded = true; root.showSettings = false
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
            // The outcome decides the words, never ok alone. A stop is not an error; an exit with no reason still gets a
            // card from the reducer; raw error text stays in the log and never reaches the screen.
            root.rawExit = d
            const oc = d.outcome || (d.ok ? (d.verified === true ? "done" : "unverified") : "failed")
            root.finishRun(oc === "done" && d.verified === true ? "Done" + (d.ms ? "  ·  " + (d.ms / 1000).toFixed(1) + " s" : "") : "", oc, d.verified)
            // An answer or an error is text: the lone orb has nowhere to show it, so the bar opens for it (and folds
            // back by itself once it has been read).
            if (root.heroActive && !root.expanded && (root.errorText !== "" || (root.sayText !== "" && !(root.showResults && HL.dialKind(root.card))))) {   // a result with its own dial needs no text tray
                root.trayShown = true
                root.expanded = true
            }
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
        if (o.why !== undefined) { root.expanded = true; root.sayText = o.why; return }
        if (o.enroll !== undefined) {
            const e = o.enroll
            root.expanded = true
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
    Timer {
        id: cardFade; interval: 14000
        onTriggered: if (stack.resultCard.hovered || (root.heroCollapsed && orbHero.hovered)) restart(); else root.card = null
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (stack.tray.hovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    // something from the feedback layer is still on screen: a failure, a receipt, a notice, a run state: the bar stays
    readonly property bool feedbackBusy: feedback.failure !== null || connection.visible || (receiptSlot.visible && receiptCard.relevant && !receiptCard.parked)
                                         || ["stopped", "finished-verified", "finished-unverified", "queued", "heard-miss", "heard-ignored"].indexOf(feedback.runState) >= 0
    // May the open bar fold back to the orb right now? (the rule the Linux shell uses: shell/HeroLogic.js, plus what only this bar has)
    function canFold() {
        return HL.mayCollapse({ expanded: root.expanded, busy: root.busy, listening: root.listening, transcribing: root.transcribing,
            inputFocus: input.activeFocus, inputDrafted: input.text !== "", settingsOpen: root.showSettings, card: root.card,
            confirm: root.confirm, review: root.reviewLive, reviewSuggest: root.reviewSuggest,
            trayHasText: root.trayShown && (root.sayText !== "" || root.errorText !== "") })
            && !root.wizardOpen && !root.settingsOpen && !root.showJobs && !paletteModel.open && !repoStack.modal && !repoStack.showApps && !root.feedbackBusy
    }
    function fold() { root.expanded = false; root.showSettings = false }
    // 9 s idle as before; with the big orb, 4 s after a task ends.
    property bool taskEnded: false
    Timer { id: foldTimer; objectName: "foldTimer"; interval: root.heroActive && root.taskEnded ? 4000 : 9000
        onTriggered: if (root.canFold()) root.fold() }
    onBusyChanged: {
        wake()
        if (busy) { showSettings = false; trayShown = true; trayFade.stop(); foldTimer.stop(); taskEnded = false }
        else { taskEnded = true; fadeTray(); foldTimer.restart(); if (expanded) Qt.callLater(() => input.forceActiveFocus()) }
    }
    // Click-away: the bar had the keyboard, lost it, and the pointer has been outside it for 0.6 s: fold back to the orb.
    Timer {
        id: awayTimer
        interval: 150; repeat: true
        running: root.heroActive && root.expanded
        property real since: 0
        property bool hadFocus: false
        onRunningChanged: if (!running) { since = 0; hadFocus = false }
        onTriggered: {
            if (input.activeFocus) hadFocus = true
            const r = HL.clickAway({ hadFocus: hadFocus, inputFocus: input.activeFocus, since: since,
                pointerInside: barHover.hovered || stack.resultCard.hovered || stack.tray.hovered }, Date.now())
            since = r.since
            if (r.away && root.canFold()) root.fold()
        }
    }
    // The wallpaper under the orb sets how dark the faint vignette is (bar.py samples it; a bright wallpaper needs more).
    function sampleLuma() {
        if (!root.heroActive || !root.orbAdaptiveShade || root.expanded || !bridge.orbLuma) return
        root.orbLuma = bridge.orbLuma(orbHero.x + orbHero.width / 2, orbHero.y + orbHero.height / 2, root.orbSize)
    }
    Timer { interval: 4000; repeat: true; running: root.heroActive && root.orbAdaptiveShade && !bridge.moving; triggeredOnStart: true; onTriggered: root.sampleLuma() }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: {
        wake(); flyMask.n = 0; flyMask.restart()
        if (!expanded) { showSettings = false; showJobs = false } else if (!busy) foldTimer.restart()
        if (heroActive) heroMorph(expanded)
    }
    // ---- the orb-only look's state machine, the same as shell/shell.qml (HeroLogic.js has the rules). Expand: the orb flies
    // into the bar's avatar slot while the bar grows in 60 ms later. Collapse: the bar fades and shrinks (220 ms), the orb
    // flies home 80 ms after it started. The mask keeps the bar's shape while it folds, so there is no dead click zone.
    property bool barClosing: false           // the bar is still on screen while it folds
    property bool flyExpanded: false          // what HeroOrb is told: lags the collapse by 80 ms
    readonly property bool barShown: expanded || barClosing
    function heroMorph(open) {
        if (open) {
            flyTimer.stop(); closeDone.stop()
            const reopen = root.barClosing
            root.barClosing = false
            root.flyExpanded = true
            if (reopen) composer.reopen()
        } else {
            root.barClosing = true
            composer.fold()
            flyTimer.restart(); closeDone.restart()
        }
    }
    Timer { id: flyTimer; interval: 80; onTriggered: root.flyExpanded = false }
    Timer { id: closeDone; interval: 380; onTriggered: { root.barClosing = false; root.maskSoon() } }
    onHeroActiveChanged: { root.flyExpanded = root.expanded && root.heroActive; if (!root.heroActive) root.barClosing = false }
    // The big orb flies between its home and the bar's avatar slot (about 340 ms): follow it with the click mask.
    Timer { id: flyMask; interval: 40; repeat: true; property int n: 0; onTriggered: { root.maskSoon(); if (++n > 14) { stop(); n = 0 } } }

    // The window is a fixed size and click-through everywhere except these rectangles (see bar.py setMask).
    // Event-driven: a change of any piece's shape or place asks for a refresh, at most once per frame. (It used to
    // poll ten times a second for ever, which kept the bar from ever being idle.)
    // The shared cards (permission, result card, tray, settings, review pill ...) are CardStack's: stack.hitItems lists the visible ones.
    readonly property var maskItems: [orbOnly, wizardHost, settingsHost, liveStrip, repoStack, goalPill, cameraPill, cameraCard, jobStrip, failSlot, receiptSlot, controls, connection, paletteCard, jobsPanel, walletCards, premiereHostObj, loopSlot, composer, sheet]
    readonly property var stackParts: [stack.permission, stack.setup, stack.cardSlot, stack.reviewPill, stack.suggestCard, stack.tray, stack.settings]
    function maskSoon() { if (!maskTimer.running) maskTimer.start() }
    Timer {
        id: maskTimer
        interval: 16
        property string last: ""
        onTriggered: {
            const rects = []
            // [x, y, w, h] for a rectangle, [x, y, w, h, "e"] for an ellipse (the round orb and stop chip)
            const add = (it, round) => {
                if (!it || !it.visible || it.width <= 0 || it.height <= 0) return
                const p = it.mapToItem(root, 0, 0)
                const r = [Math.round(p.x), Math.round(p.y), Math.round(it.width), Math.round(it.height)]
                if (round) r.push("e")
                rects.push(r)
            }
            if (root.heroActive) {
                add(orbHero.hit, true)        // the bloom and the vignette around the orb are click-through
                add(orbHero.stopChip, true)
            }
            for (const it of root.maskItems) add(it, false)
            for (const it of stack.hitItems) add(it, false)
            const s = JSON.stringify(rects)
            if (s !== last) { last = s; bridge.setMask(s) }
        }
    }
    // Safety net while the bar is open: a slow check in case some move of a piece slipped past the signals.
    Timer { interval: 1500; repeat: true; running: root.expanded; onTriggered: root.maskSoon() }
    function watchMask() {
        for (const it of root.maskItems.concat(root.stackParts, [orbHero.hit, orbHero.stopChip])) {
            it.visibleChanged.connect(maskSoon); it.xChanged.connect(maskSoon); it.yChanged.connect(maskSoon)
            it.widthChanged.connect(maskSoon); it.heightChanged.connect(maskSoon); it.scaleChanged.connect(maskSoon)
        }
        stack.grid.xChanged.connect(maskSoon); stack.grid.yChanged.connect(maskSoon); stack.grid.heightChanged.connect(maskSoon)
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
        // the listener's state as a small dot on her shoulder (colours as in ListenChip)
        Rectangle {
            visible: root.lstate !== "listening" && root.lstate !== "loading"
            x: co.width - 15; y: co.height - 15; width: 9; height: 9; radius: 4.5
            color: ({ hearing: "#83e4fa", thinking: "#bdaaff", working: "#bdaaff", followup: "#8df0b4", speaking: "#ffd479",
                      muted: "#ff899c", privacy: "#ff899c", call: "#ff899c", paused: "#ff899c", recovering: "#ffd479",
                      enrolling: "#ffd479", ptt: "#b0b4ce" })[root.lstate] || "#5fb8cc"
            border.color: "#0b1020"; border.width: 1.5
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
    // The cards and the command bar are one stack, the same CardStack.qml as the Linux shell: it fills the (fixed size)
    // window, grows upward from the bottom, and with the lone orb it starts above the orb and its caption. This bar's own
    // cards sit in the same grid, in the order of the Linux column (rows 5 to 24; the shared ones keep rows 0 to 3, 97 to 99).
    CardStack {
        id: stack
        anchors.fill: parent
        ui: root
        down: root.orbTop                        // the orb sits in the top half of its screen: the bar and the cards open downward
        orbInset: root.orbInset
        gap: HL.cardGap(root.orbSize)            // the caption sits under the orb here, so it never pushes the cards
        edgeMargin: 8
        composerField: composer.field

        // Windows-only bits of the shared pieces, set from outside: the card column follows the Look scale, the settings
        // card has a Quit row, the task tray gets the feedback reducer, and the review pill and suggestion card are found
        // by name (the host tests do). The old setup card is gone: the wizard (wizardHost) replaced it.
        Binding { target: stack.grid; property: "width"; value: root.barWidth }
        Binding { target: stack.settings; property: "windows"; value: true }
        Connections { target: stack.settings; function onQuitRequested() { bridge.quit() } }
        Binding { target: stack.tray; property: "fb"; value: fbView }
        Binding { target: stack.tray; property: "includeStatus"; value: true }
        Binding { target: stack.setup; property: "visible"; value: false }
        Binding { target: stack.reviewPill; property: "objectName"; value: "reviewPill" }
        Binding { target: stack.suggestCard; property: "objectName"; value: "suggestCard" }
        Connections { target: stack; function onHitItemsChanged() { root.maskSoon() } }

        // ---- timers, reminders, now playing and background jobs, loops and schedules: the island's pills, in the column
        LiveStrip {
            id: liveStrip
            objectName: "liveStrip"
            Layout.row: stack.down ? 44 : 5
            ui: root
            items: live
            bg: feedback.bg
            Layout.fillWidth: true
            visible: root.expanded && root.showResults && liveStrip.pillCount > 0
        }

        // ---- the setup wizard (shell/ui/OnboardingWizard.qml), in the same column as the cards. It is always loaded: it
        // draws the wizard while it is open, the small "Finish setting up Nimbus" card when it was left early, and
        // nothing otherwise. It sits above the bar, so the orb and the bar stay where they are during setup.
        Loader {
            id: wizardHost
            objectName: "wizardHost"
            Layout.row: stack.down ? 43 : 6
            Layout.fillWidth: true
            Layout.preferredHeight: item && item.shown ? item.implicitHeight : 0
            visible: item !== null && item.shown
            source: "ui/OnboardingWizard.qml"
            onLoaded: {
                if (root.pendingWizard !== "") { const p = root.pendingWizard; root.pendingWizard = ""; root.openWizard(p === "full" ? "" : p) }
            }
            Binding { target: wizardHost.item; property: "ob"; value: root.ob || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "setup"; value: root.setup || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "live"; value: root.obLive; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "osName"; value: "windows"; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "busy"; value: root.busy; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "barExpanded"; value: root.expanded; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "suppress"; value: root.confirm !== null || root.settingsOpen; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "maxCardHeight"; value: Math.max(300, root.height - 150); when: wizardHost.item !== null }
            Connections {
                target: wizardHost.item
                function onSend(cmd, payload) { root.fromWizard(cmd, payload) }
                function onOpened() { bridge.consumeFirstRun() }
                function onOpenSettings(section) { root.openFullSettings(section) }      // the tour's "Set up"
                function onClosed(reason) { if (root.returnTo !== "") { const s = root.returnTo; root.returnTo = ""; root.openSettings(s) } else foldTimer.restart() }
            }
        }

        // Camera on: the same pill and card as the Linux island (shared files), in the bar's column.
        CameraDot {
            id: cameraPill
            Layout.row: stack.down ? 42 : 7
            ui: root
            open: cameraCard.visible
            Layout.alignment: Qt.AlignHCenter
            onActivated: cameraCard.shown = !cameraCard.shown
        }
        CameraCard {
            id: cameraCard
            Layout.row: stack.down ? 41 : 8
            property bool shown: false
            ui: root
            visible: shown && cameraPill.visible
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: 600
            Layout.preferredHeight: implicitHeight
            onDismissed: shown = false
        }

        GestureHud {
            Layout.row: stack.down ? 40 : 9
            ui: root
            pillHeight: 48
            Layout.alignment: Qt.AlignHCenter
        }
        RepoStack { id: repoStack; ui: root; Layout.row: stack.down ? 39 : 10 }

        GrantsCard { ui: root; Layout.row: stack.down ? 38 : 11 }
        UI.WalletCards { id: walletCards; ui: root; host: walletHostObj; Layout.row: stack.down ? 24 : 25 }
        UI.PremiereHost { id: premiereHostObj; ui: root; Layout.row: stack.down ? 22 : 27 }   // shows only while Premiere is the active app
        DiagnoseCard { ui: root; Layout.row: stack.down ? 37 : 12 }
        UsageCard { ui: root; Layout.row: stack.down ? 36 : 13 }
        ProfileChip { ui: root; Layout.row: stack.down ? 35 : 14 }

        GoalPill {
            id: goalPill
            Layout.row: stack.down ? 34 : 15
            ui: root
        }

        // the jobs strip (Windows only): background jobs as buttons above the cards
        ListView {
            id: jobStrip
            Layout.row: stack.down ? 45 : 4
            visible: root.expanded && root.showResults && count > 0
            Layout.fillWidth: true; implicitHeight: 34; orientation: ListView.Horizontal
            clip: true; spacing: 6
            Rectangle {
                anchors.fill: parent
                z: -1; radius: 12; color: root.glass
                border.color: root.hairline
            }
            model: Object.keys(root.jobs)
            delegate: NimbusButton {
                required property string modelData
                readonly property var entry: root.jobs[modelData] || ({})
                ui: root
                text: (entry.label || "") + " · " + (entry.stage || "")
                selected: !!root.card && root.card.id === modelData
                onClicked: { root.card = selected ? null : entry; cardFade.stop() }
            }
        }

        // ---- what went wrong, in plain words, with one fix (replaces the raw error line)
        Item {
            id: failSlot
            Layout.row: stack.down ? 33 : 16
            visible: stack.cardsOn && root.showResults && root.failData !== null && !root.busy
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

        Item {   // what is running (keep scrolling, skipping ads...) with a stop button
            id: loopSlot
            Layout.row: stack.down ? 32 : 17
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
            Layout.row: stack.down ? 31 : 18
            note: root.loopNote
            event: root.loopEvent
            running: root.loopList.length > 0
            theme: ({ cyan: root.cyan, violet: root.violet, ink: root.ink, dim: root.dim, danger: root.danger })
            Layout.alignment: Qt.AlignHCenter
        }

        // ---- what changed and whether it was confirmed (Undo while it can be)
        Item {
            id: receiptSlot
            Layout.row: stack.down ? 30 : 19
            visible: stack.cardsOn && root.showResults && !root.busy && root.card === null && root.failData === null
                     && receiptCard.relevant && root.rawChange !== null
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
            Layout.row: stack.down ? 29 : 20
            Layout.fillWidth: true
            ui: root
            live: root.busy && root.expanded && !root.confirm
            runState: feedback.controlState
        }

        QuickPalette {
            id: paletteCard
            Layout.row: stack.down ? 28 : 21
            ui: root
        }

        ConnectionNotice {
            id: connection
            Layout.row: stack.down ? 27 : 22
            ui: root
            conn: feedback.conn
            lost: feedback.restartLost
            backOnline: feedback.connBackOnline
            daemonNote: feedback.daemonNote
            voiceNote: root.voiceNote
            busyNote: root.busyNote
            onFixRequested: id => root.noticeFix(id)
        }

        JobsPanel {
            id: jobsPanel
            Layout.row: stack.down ? 26 : 23
            ui: root
            open: root.showJobs && root.expanded
            jobs: root.schedJobs
            onJob: (op, id, when) => root.jobCmd(op, id, when)
            onCloseRequested: root.showJobs = false
        }

        // ---- the listener's state / "ignored: TV audio" peek (collapsed bar only; the open bar has its status line)
        ListenChip {
            ui: root
            Layout.row: stack.down ? 25 : 24
            visible: !root.expanded && text !== ""
            Layout.alignment: Qt.AlignHCenter
        }

        // ---- the old look (hero orb off, or "always show the bar"): just the small orb while collapsed
        Item {
            id: orbOnly
            visible: !root.expanded && !root.heroActive
            Layout.row: 101
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: lone.width; implicitHeight: lone.height
            Orb { id: lone }
        }

        CommandBar {
            id: composer
            objectName: "composer"
            ui: root
            feedback: fbView
            visible: root.heroActive ? root.barShown : root.expanded
            Layout.row: stack.down ? 0 : 100
            Layout.fillWidth: true
            HoverHandler { id: barHover }
            // old look only: the face orb in its bordered disc, in the bar's left inset (the hero orb itself lands there otherwise)
            Orb { visible: !root.heroActive; x: 11; y: 6; size: 44 }
        }
    }

    // ---- Settings window (Windows hosts the Setup and Discover pages; the pages read and send through `bridge`)
    Loader {
        id: settingsHost
        active: root.settingsOpen
        visible: active && status === Loader.Ready
        z: 60
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.top: parent.top
        anchors.topMargin: 8
        width: Math.min(720, parent.width - 16)
        height: Math.min(560, parent.height - 130)
        source: "ui/SettingsWindow.qml"
        onLoaded: {
            let extra = []
            try { extra = JSON.parse(bridge.extraSections()) } catch (e) {}
            item.sections = extra
            item.current = root.settingsSection !== "" && extra.some(x => x.id === root.settingsSection) ? root.settingsSection : (extra.length ? extra[0].id : "")
            item.forceActiveFocus()
        }
        Connections {
            target: settingsHost.item
            ignoreUnknownSignals: true
            function onClose() { root.closeSettings() }
            function onNavigate(section) { root.settingsSection = section }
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

    // One confirmation surface for the daemon's `confirm` and for the Drive consent. It covers the window, so the
    // mask below opens the whole window while it shows.
    UI.ConfirmSheet {
        id: sheet
        anchors.fill: parent
        z: 100
        promptId: root.confirm ? root.confirm.id : ""
        risk: root.confirm ? (root.confirm.risk || "medium") : "medium"
        title: root.confirm ? qsTr("Allow this action?") : qsTr("Let Nimbus control this computer?")
        summary: root.confirm ? root.confirm.summary : qsTr("Nimbus will click, type and open things for you. Risky steps ask first, and you can stop it any time.")
        countdownS: root.confirm ? root.confirm.countdown : 0
        verb: root.confirm ? "" : qsTr("Allow")
        shown: root.confirm !== null   // last: the sheet reads the fields above when it opens
        onDecide: (id, allow, scope) => {
            if (root.confirm) root.answer(allow)   // the only thing it asks now: the few extreme actions the daemon flags
        }
    }

    // ---- the big orb: the arc animation itself, no disc, no ring, no card. It floats over the stack; click opens the
    // bar (it flies into the bar's avatar slot), and while the bar is open it is the avatar. The window never moves for
    // this: the orb's home is fixed in it, 84 px (more for big orbs) up from the bottom edge, centred.
    HeroOrb {
        id: orbHero
        visible: root.heroActive
        ui: root; arc: arc
        orbSize: root.orbSize
        idleFps: root.calm ? 12 : 30     // the resting orb is a JS-drawn Canvas: 60 fps for ever cost over a core on a laptop
        expanded: root.flyExpanded
        avatarSlot: composer.avatarSlot
        cardsDown: root.orbTop
        shade: root.orbShade
        // off-centre only while collapsed (the open bar is the same as ever, the orb flies into its avatar slot)
        x: Math.round((root.width - width) / 2 + (root.flyExpanded ? 0 : root.orbDX))
        y: Math.round((root.orbTop ? root.orbInset - height / 2 : root.height - root.orbInset - height / 2) + (root.flyExpanded ? 0 : root.orbDY))
        // The orb sees the button come up over itself after a drag (the window moved under the cursor), which is also a
        // click for it: the drag flag swallows that one. It is cleared a moment after the drop, from either side (the
        // orb's release, or Python's "the window was dropped", which can come first), so the release is never a click.
        onXChanged: root.maskSoon()      // a drop near an edge moves the orb inside the window: the click mask follows
        onYChanged: root.maskSoon()
        property bool dragged: false
        Timer { id: dragDone; interval: 160; onTriggered: orbHero.dragged = false }
        onClicked: { if (!dragged) { root.expanded ? root.talkDown() : root.toggle() } }
        onStopRequested: root.stop()
        // Windows moves the window itself and follows the cursor exactly (Python polls it), so the ghost is not needed
        onDragStarted: { dragged = true; dragDone.stop(); bridge.startMove() }
        onDragReleased: dragDone.restart()
        onResetRequested: bridge.resetPosition()
    }

    // Tell bar.py the look and the orb's size: they decide where a dropped orb may go (see place() there)
    Item {
        visible: false
        property bool hero: root.heroActive
        property int px: root.orbSize
        function push() {
            if (typeof bridge.setHero === "function") bridge.setHero(hero)
            if (typeof bridge.setOrbSize === "function") bridge.setOrbSize(px)
        }
        onHeroChanged: push()
        onPxChanged: push()
        Component.onCompleted: push()
    }

    // The window was dropped (bridge.moving went false, the position is saved): a new wallpaper is behind the orb now.
    Connections {
        target: bridge
        ignoreUnknownSignals: true
        function onMoveFinished() { if (orbHero.dragged) dragDone.restart(); root.sampleLuma() }
    }

    // Esc anywhere in the bar that no field took (the cards, the panel)
    Keys.onEscapePressed: root.pressEsc()
}
