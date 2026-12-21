// Nimbus: a voice/typed desktop assistant for Hyprland (Quickshell bar + overlay).
// Talk (Super+Alt+Z: tap to start/stop, or hold while speaking) or type in the bar; the daemon (nimbusd.py)
// asks Claude, then clicks, types and draws, and a pointer flies to each target first.
// Colours follow the current Caelestia scheme.

import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import Quickshell.Hyprland
import Quickshell.Widgets
import "draw" as Draw
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Shapes
import QtQuick.Effects
import "arc"
import "bloom"
import "bloom/PartialText.js" as PartialText
import "bloom/cards_intent.js" as CardsIntent
import "bloom/RunGate.js" as RunGate
import "bloom/answers_intent.js" as AnswersIntent
import "bloom/screen_intent.js" as ScreenIntent
import "ui" as UI
import "ui/OnboardingWizard" as OB
import "HeroLogic.js" as HL

ShellRoot {
    id: root

    // Whether the icon font is installed, asked once here (Qt.fontFamilies() builds the whole font list every call).
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")
    readonly property string home: Quickshell.env("HOME")
    readonly property string shellDir: Quickshell.shellDir
    readonly property string dataOverride: Quickshell.env("NIMBUS_DATA") || ""   // a separate install (docs/WINDOWS.md)
    readonly property string stateDir: dataOverride !== "" ? dataOverride + "/state" : home + "/.local/state/nimbus"

    // ---- settings (persisted)
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: false
    property string askBefore: "deletes"     // "deletes" (default, asks only before deleting things) | "more"
    readonly property bool askDeletes: askBefore === "more"   // older name, kept for cards that still read it
    readonly property var onboardWizard: wizard      // bloom/onboarding-care/OnboardingFlow reads the real wizard through this
    readonly property bool wizardLive: wizard.visible              // the first-run wizard owns the setup nudge, so SetupCard stays hidden
    property var grants: null          // folder access state from nimbusd ("grants" event)
    property bool showGrants: false
    property var prompts: []           // saved prompt shortcuts ("prompts" event), for the "/" picker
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
    property var setup: null          // first-run checklist state from nimbusd ("setup" event)
    property var profile: null        // the current mode (Work, Gaming...) from nimbusd's "profile" event
    readonly property bool profilePtt: profile !== null && profile.voice === "ptt"
    property bool setupHidden: false
    property var diagnose: null       // "Test my setup" result from nimbusd ("diagnose" event); null = card closed
    property var usage: null          // token / cost summary from nimbusd ("usage" event)
    property bool showUsage: false
    // The monitor the bar lives on, bound to the live screen list: when a display sleeps or is unplugged, Quickshell
    // moves windows to a placeholder screen and, without this binding, never brings them back (the orb vanished).
    readonly property var homeScreen: Quickshell.screens.find(s => s.name === (Hyprland.focusedMonitor ? root.homeName : ""))
                                      || Quickshell.screens[0] || null
    property string homeName: Quickshell.screens.length ? Quickshell.screens[0].name : ""
    // Where the orb sits (its centre, in screen points), set by dragging it; -1 = bottom middle. In the top half of
    // the screen the bar hangs from the top and opens downward.
    property var ptt: ({ enabled: true, key: "Super+Space", mode: "hold", supported: false })  // push-to-talk hotkey, from the daemon
    property var galleryCatalog: []   // widget gallery for settings > Gallery (see widget_gallery/)
    property var galleryModels: []    // the widgets the user added, with live data
    property var galleryConfirm: null // {cmd, uid, action, args, message}: ask before deleting
    property string galleryMsg: ""
    // Camera layer (nimbusd "camera" and "camera_settings" events): the indicator state, when it last arrived (the pill hides
    // itself after 3 s of silence), and the settings page's feature list.
    property var camera: ({ active: false, level: "off", features: [], purposes: [], fps: 0, killed: false })
    property real cameraSeen: 0
    // Presence feature (nimbusd "presence" event, repeated once a second while it watches): the pill and its toast card.
    property var presence: ({ active: false, state: "off", toast: false })
    property real presenceSeen: 0
    property var cameraSettings: ({ features: [], killed: false, cloud_target: null, error: "" })
    function cameraTitle(id) {
        const f = (cameraSettings.features || []).find(x => x.id === id)
        if (f) return f.title
        const t = String(id).replace(/[-_]+/g, " ")
        return t.charAt(0).toUpperCase() + t.slice(1)
    }
    property var gesture: ({ state: "off" })   // last "gesture" event (shell/GestureHud.qml); not stored anywhere
    property var keys: []            // API-key providers for settings: [{id, name, has, hint, help, env}]
    property var widgetList: []      // desktop widgets for the settings list (widgets.py), kept by WidgetLayer
    property var widgetTemplates: []
    property var widgetConfirm: null // a yes/no the widget runtime is asking: {token, id, kind, prompt}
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
    property string connectMsg: ""   // result of "Connect a server" in settings
    property var mcp: []             // MCP servers for settings: [{name, type, enabled, what, state, error, tools}]
    property string mcpMsg: ""
    property var history: ({ items: [], total: 0, privacy: "full", days: 90 })   // the History page: rows + settings
    property string historyNote: ""
    property real orbCX: -1
    property real orbCY: -1
    property bool dragGhost: false   // while the orb is dragged, a copy follows the cursor; the bar moves on release
    // The pointer window (full screen, no input) is mapped as soon as the pointer is over the orb and stays mapped a while after,
    // so that starting a drag never maps a layer surface in the middle of the button grab.
    property bool pointerPreMap: false
    onOrbHoveredChanged: { if (orbHovered) { pointerPreMap = true; preMapOff.stop() } else preMapOff.restart() }
    Timer { id: preMapOff; interval: 2500; onTriggered: if (!root.orbHovered && !root.dragGhost) root.pointerPreMap = false }
    property real ghostX: 0
    property real ghostY: 0
    // Out of the way when idle: the orb fades out after a few quiet seconds and comes back on hover, voice or work.
    property bool orbHovered: false
    property bool idleHidden: false
    property bool idleDim: false      // orb-only look: the orb dims when idle instead of vanishing (idleHidden is for the old bar)
    readonly property bool orbActive: expanded || wizard.open || busy || listening || hearing || lstate === "muted" || lstate === "enrolling" || confirm !== null || reviewLive || orbHovered || dragGhost || (heroOn && (card !== null || reviewSuggest !== null))
    onOrbActiveChanged: { wakeCalm(); if (orbActive) { idleHidden = false; idleDim = false; hideTimer.stop() } else hideTimer.restart() }
    // The orb breathes (a one-pixel swell) for a few seconds after something happens, then keeps still: while it
    // animates the shell draws 60 frames a second, and a quiet bar should draw none.
    property bool calm: false
    function wakeCalm() { calm = false; calmTimer.restart() }
    Timer { id: calmTimer; interval: 8000; running: true; onTriggered: root.calm = true }
    onHearingChanged: wakeCalm()
    Timer { id: hideTimer; interval: 4000; running: true; onTriggered: if (!root.orbActive) { if (root.heroOn) root.idleDim = true; else root.idleHidden = true } }
    property real islandX: -1   // the island dragged to a spot (screen points); -1 = at dockPos
    property real islandY: -1
    property bool islandGhost: false  // the island being dragged: an outline follows the cursor
    property real islandGX: 0
    property real islandGY: 0
    property real islandGW: 0
    property real islandGH: 0
    property string dockPos: "top"     // where running things sit: top | top-right | bottom-right
    property bool hearing: false              // always-on: someone is speaking right now
    property bool followUp: false             // the follow-up window is open: listening for a reply, no wake word needed
    property string converseState: "idle"     // idle | speaking | listening (converse.py)
    // ---- what the listener (voice/listen.py) says about itself: state, and why it ignored the last thing
    property string lstate: "loading"         // loading listening hearing thinking followup speaking working muted privacy call paused recovering enrolling ptt
    property var lstateInfo: ({})             // {state, strict, only_me, until, have, need}
    property string peekLabel: ""             // "TV audio": shown for a few seconds as "ignored: TV audio"
    property real peekAt: 0
    Timer { id: peekClear; interval: 3600; onTriggered: root.peekLabel = "" }
    function showPeek(o) {
        const now = Date.now()
        if (now - root.peekAt < 900) return    // a burst of TV lines: one peek, not a flicker
        root.peekAt = now
        root.peekLabel = o.label || "not for me"
        peekClear.restart()
    }
    // [id, icon, name]; the daemon sends the full list (Claude plus any configured provider) when it starts
    property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]
    property bool expanded: false
    property string feedbackLevel: "normal"    // quiet | normal | detailed: how much Nimbus narrates (settings page)

    WidgetLayer { id: widgetLayer; ui: root }
    // ---- orb-only look (HeroOrb.qml): one big orb until clicked, then the bar grows out of it. Settings, Look page.
    property int orbSize: 112                 // logical px, 80..160 in steps of 8
    property bool orbAdaptiveShade: true      // sample the wallpaper behind the orb to size its faint shade
    property real orbShade: 0.40              // live vignette strength 0..1 (HeroOrb reads this)
    readonly property bool heroOn: true      // bloom is the only look; kept as a name other files still read
    readonly property bool heroCollapsed: heroOn && !expanded
    readonly property real heroInset: HL.orbInset(orbSize)   // orb centre, from the bar-side window edge
    readonly property real barInset: heroOn ? heroInset + HL.cardGap(orbSize) : 24   // the open bar's near edge, from the same window edge
    Behavior on orbShade { NumberAnimation { duration: 700; easing.type: Easing.InOutSine } }

    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool dictating: false   // dictation mode: speech is typed into the focused field, not sent as a task
    property bool dictOnce: false     // push-to-talk dictation: the next transcript is typed once
    property bool voiceReady: false
    property bool showMic: false        // the microphone setup card (MicCard.qml)
    signal micMessage(var m)            // a {"mic": ...} line from voice/listen.py
    function micSend(line) { voice.write(line + "\n") }
    property bool transcribing: false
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
    property var confirm: null                // {id, summary, countdown_s, t0}
    property bool paused: false               // the task is held: "You moved the mouse", Pause, or "pause"
    property string pauseReason: ""
    property var stepWait: null               // {id, label}: step mode is waiting for Next / Skip / Stop
    property bool stepMode: false
    property var dispatchState: null          // "dispatch" event payload (Settings > Phone, quick task page)
    property var behaviourState: ({})         // "behaviour_state" event payload (Settings > Behaviour)
    UI.WalletHost { id: walletHostObj; ui: root; onAttention: { root.expanded = true; root.wake() } }
    readonly property var walletHost: walletHostObj   // pay / approval / handoff cards and Settings > Wallet
    // Review pause (a short hold before the final send/post/submit; ReviewPill.qml, ReviewBadge.qml, settings page 3).
    // review: {id, category, label, short, seconds, t0 (ms), kind: pixel|web|keyboard|command, rect [x,y,w,h] in layout
    //          points | null, pointer [x,y] | null, canMouseCancel, instantHint, detail, ended: "" | outcome, source}
    // The pill answers through reviewAnswer("cancel"|"now"); the daemon ends the pause with review_end.
    property var review: null
    property var reviewSuggest: null          // {id, category, text, seconds}: the learning offer, shown as a small card
    property var reviewSettings: ({ enabled: true, seconds: 5, categories: ({}), hover: true, learn: true })
    readonly property bool reviewLive: review !== null && !(review.ended)
    property real talkDownAt: 0
    property real lastEsc: 0

    // ---- pointer companion (global logical points)
    property real px: 0
    property real py: 0
    property bool pointerShown: false
    property bool airLive: false   // Air draw is steering the pointer: follow it without easing
    property string pointerLabel: ""
    property int ripple: 0

    property var c: ({})
    // Nimbus has its own palette; these names are kept for the older parts (pointer, small components).
    readonly property var legacyPalette: ({ primary: "#5fe3ff", onPrimary: "#06212b", tertiary: "#a78bfa", onSurface: "#eef3ff",
                                       onSurfaceVariant: "#93a0bd", error: "#ff6b81", surfaceContainer: "#0e1220" })
    function col(name, fallback) { return root.legacyPalette[name] || fallback }

    // {cid, label, icon, st: queued|running|ok|fail|skip|not_run, detail, plain, progress (0 = none), waiting, waitStarted}
    ListModel { id: steps }

    // ---- BEGIN feedback wiring: what Nimbus heard, thinks, targets, waits for and changed (nimbus-feedback-design.md)
    // One reducer for the whole shell. Every daemon line goes through onClient, every voice line through onVoice;
    // the surfaces below only read it. Raw copies of the events the cards take as the daemon sent them are kept here.
    FeedbackState {
        id: feedback
        onCommand: cmd => client.write(JSON.stringify(cmd) + "\n")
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
        // The run ended in failure (the daemon's `fail`, or the reducer's own: no ack, agent died): the bar is free again.
        function onFailureChanged() {
            if (!feedback.failure) return
            root.trayShown = false
            if (root.busy) root.finishRun("", "failed", false)
        }
    }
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
    // hovering the tray or the receipt holds their fade
    Binding { target: feedback; property: "hoverHold"; value: bloomStage.pillHovered || receiptCard.hovered }
    function takeOver() { feedback.takeover(); root.answer(false) }
    // ---- END feedback wiring

    // ---- arc animation (shell/arc, ported from jarvis-arc): the orb shows what Nimbus is doing
    property alias stepsModel: steps
    property bool quiet: false                  // settings "Quiet": the arc shows the muted scene
    property bool arcOpen: false                // the large round arc view (middle-click the orb)
    property bool reducedMotionSetting: false
    readonly property bool reducedMotion: reducedMotionSetting || Quickshell.env("NIMBUS_REDUCED_MOTION") === "1"
    readonly property bool reconnecting: restartClient.running
    readonly property real screenW: homeScreen ? homeScreen.width : 1920
    readonly property real screenH: homeScreen ? homeScreen.height : 1080
    // NIMBUS-ORB: inputs the arc controller reads (see shell/arc/README.md, "Which state shows which scene")
    property bool extConnecting: false          // the browser extension is being installed
    property bool updating: false               // an update was just downloaded
    property bool loadingModel: false           // the speech model is loading (first 60 s of the voice process)
    property bool runningCommand: false         // a terminal step is running
    Timer { id: updatingClear; interval: 6000; onTriggered: root.updating = false }
    Timer { id: modelLoadClear; interval: 60000; onTriggered: root.loadingModel = false }
    ArcController { id: arc; ui: root }
    ArcDemo { id: arcDemo; base: arc; ui: root }     // "show me your animations": every scene on the orb (shell/arc/ArcDemo.qml)
    readonly property var arcCtl: arcDemo          // shared panels (TaskTray) read the scene from here

    FileView {
        path: root.home + "/.local/state/caelestia/scheme.json"
        watchChanges: true
        onFileChanged: reload()
        onLoaded: { try { root.c = JSON.parse(text()).colours } catch (e) {} }
    }

    FileView {
        id: settingsFile
        objectName: "settingsFile"
        path: root.stateDir + "/settings.json"
        printErrors: false
        onLoaded: {
            try {
                const s = JSON.parse(text())
                if (s.model) root.model = s.model
                root.alwaysOn = s.alwaysOn === true
                root.askBefore = (s.askBefore === "more" || (s.askBefore === undefined && s.askDeletes === true)) ? "more" : "deletes"
                root.quiet = s.quiet === true
                root.reducedMotionSetting = s.reducedMotion === true
                root.setupHidden = s.setupHidden === true
                if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
                if (typeof s.islandX === "number") { root.islandX = s.islandX; root.islandY = s.islandY }
                if (typeof s.orbCX === "number") root.orbCX = s.orbCX
                if (typeof s.orbCY === "number") root.orbCY = s.orbCY
                if (["quiet", "normal", "detailed"].indexOf(s.feedbackLevel) >= 0) { root.feedbackLevel = s.feedbackLevel; feedback.feedbackLevel = s.feedbackLevel }
                root.orbSize = HL.snapOrbSize(s.orbSize)
                root.orbAdaptiveShade = s.orbAdaptiveShade !== false
                root.widgetLayerVisible = s.widgetLayerVisible !== false
            } catch (e) {}
            root.settingsLoaded = true; root.fitModel()
        }
        onLoadFailed: { root.settingsLoaded = true; root.fitModel() }   // a new install: no settings yet
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ model: root.model, alwaysOn: root.alwaysOn, askBefore: root.askBefore, askDeletes: root.askDeletes, feedbackLevel: root.feedbackLevel, quiet: root.quiet, reducedMotion: root.reducedMotionSetting, setupHidden: root.setupHidden, dockPos: root.dockPos, islandX: root.islandX, islandY: root.islandY, orbCX: root.orbCX, orbCY: root.orbCY, orbSize: root.orbSize, orbAdaptiveShade: root.orbAdaptiveShade, widgetLayerVisible: root.widgetLayerVisible }))
    }
    Process { id: mkdir }

    // ---------------------------------------------------------------- onboarding
    OB.Router { id: onboard; ui: root }
    readonly property var obLive: onboard.live  // last payload per event name; the Audio page reads mic/output data from it
    Binding { target: OB.Look; property: "sans"; value: root.sans }
    Binding { target: OB.Look; property: "reducedMotion"; value: Quickshell.env("NIMBUS_REDUCE_MOTION") === "1" }
    // First run: open the wizard by itself, once, and open the bar so the first launch is visible.
    property bool wizardAutoOpened: false
    Connections {
        target: onboard
        function onOnboardingArrived(ob) {
            if (ob && ob.phase === "first_run" && !root.wizardAutoOpened && !wizard.open) {
                root.wizardAutoOpened = true
                root.expanded = true
                wizard.openWizard({ mode: "full" })
            }
        }
    }

    // The settings window (shell/ui): opens with `settingsApp`, or Ctrl+, in the window itself.
    SettingsApp { id: settingsApp; ui: root }
    // The command bar's sliders button opens this window; Windows has no full window, so there it keeps the popup.
    readonly property bool hasSettingsApp: true
    function openFullSettings(section) { settingsApp.open(section || "") }
    // Settings > General "Launch at login": what install.sh set up (the Hyprland exec line or the XDG autostart file), see autostart_linux.py
    property bool launchAtLogin: false
    function refreshLaunchAtLogin() { autostartProc.exec(["python3", root.shellDir + "/../autostart_linux.py", "status"]) }
    function setLaunchAtLogin(on) { launchAtLogin = on === true; autostartProc.exec(["python3", root.shellDir + "/../autostart_linux.py", on === true ? "on" : "off"]) }
    Process {
        id: autostartProc
        stdout: SplitParser { onRead: data => { try { root.launchAtLogin = JSON.parse(data).on === true } catch (e) {} } }
    }
    // The settings window's Copy buttons: the Wayland clipboard.
    Process { id: copier }
    function copyText(text) { copier.exec(["wl-copy", String(text)]) }
    GlobalShortcut {
        appid: "nimbus"; name: "settings"
        description: "Nimbus: open the settings window"
        onPressed: settingsApp.open("")
    }

    // ---------------------------------------------------------------- shortcuts
    GlobalShortcut {
        appid: "nimbus"; name: "talk"
        description: "Nimbus: tap to talk, tap again to send (or hold while speaking)"
        onPressed: root.talkDown()
        onReleased: root.talkUp()
    }
    GlobalShortcut {
        appid: "nimbus"; name: "dictate"
        description: "Nimbus: start or stop dictation (speech typed into the focused field)"
        onPressed: root.dictateToggle()
    }
    GlobalShortcut {
        appid: "nimbus"; name: "dictate-talk"
        description: "Nimbus: push to dictate (hold, speak, release: the words are typed into the focused field)"
        onPressed: root.dictDown()
        onReleased: root.dictUp()
    }
    GlobalShortcut {
        appid: "nimbus"; name: "esc"
        description: "Nimbus: Escape (twice stops everything); bound non-consuming"
        onPressed: root.pressEsc()
    }
    GlobalShortcut {
        appid: "nimbus"; name: "actions"
        description: "Nimbus: actions on the selected text, link or files"
        onPressed: root.actionsMenu()
    }
    GlobalShortcut {
        appid: "nimbus"; name: "toggle"
        description: "Nimbus: show or hide the prompt bar"
        onPressed: root.toggle()
    }
    GlobalShortcut { appid: "nimbus"; name: "stop"; description: "Nimbus: stop the task"; onPressed: root.hotkeyAction("stop") }
    GlobalShortcut { appid: "nimbus"; name: "repeat"; description: "Nimbus: repeat the last request"; onPressed: root.hotkeyAction("repeat") }
    GlobalShortcut { appid: "nimbus"; name: "askscreen"; description: "Nimbus: what is this on the screen?"; onPressed: root.hotkeyAction("askscreen") }
    GlobalShortcut { appid: "nimbus"; name: "note"; description: "Nimbus: quick note"; onPressed: root.hotkeyAction("note") }
    GlobalShortcut { appid: "nimbus"; name: "rewrite"; description: "Nimbus: rewrite the selected text"; onPressed: root.hotkeyAction("rewrite") }
    GlobalShortcut { appid: "nimbus"; name: "read-selection"; description: "Nimbus: read the selected text aloud"; onPressed: root.hotkeyAction("read_selection") }
    GlobalShortcut { appid: "nimbus"; name: "mute"; description: "Nimbus: mute or unmute listening"; onPressed: root.hotkeyAction("mute") }
    GlobalShortcut { appid: "nimbus"; name: "listen-only"; description: "Nimbus: listen to my voice only, or everyone"; onPressed: root.hotkeyAction("listen_only") }
    GlobalShortcut {
        appid: "nimbus"; name: "region"
        description: "Nimbus: circle part of the screen, then ask about it"
        onPressed: root.startRegion("")
    }
    IpcHandler {
        target: "nimbus"
        function hotkey(action: string): void { root.hotkeyAction(action) }
        function toggle(): void { if (root.hotkeyOn("toggle_bar")) root.toggle() }
        function talk(): void { if (root.hotkeyOn("push_to_talk")) { root.talkDown(); root.talkUp() } }
        function pttDown(): void { root.pttDown() }
        function pttUp(): void { root.pttUp() }
        function stop(): void { if (root.hotkeyOn("stop")) root.stop() }
        function region(): void { root.startRegion("") }
        function dictate(): void { root.dictateToggle() }
        function dictateTalk(): void { root.dictDown(); root.dictUp() }
        function esc(): void { root.pressEsc() }
        function quit(): void { root.quitApp() }
        function actions(): void { root.actionsMenu() }
        function ask(text: string): void { root.expanded = true; root.send(text) }
        function prompt(name: string): void { root.expanded = true; root.send("/" + name) }
        function debug(): void { client.write(JSON.stringify({ cmd: "debug" }) + "\n") }
        function snap(): void { root.reportBar(); client.write(JSON.stringify({ cmd: "snap" }) + "\n") }
        function meeting(): void { client.write(JSON.stringify({ cmd: "meeting", what: "toggle" }) + "\n") }
        function meetingMark(): void { client.write(JSON.stringify({ cmd: "meeting", what: "mark" }) + "\n") }
        function reloadExtension(): void { client.write(JSON.stringify({ cmd: "ext_reload" }) + "\n") }
        function settings(): void { root.page = 0; root.expanded = true; root.showSettings = true }
        function jobs(): void { root.toggleJobs() }
        function phone(): void { root.openPhone() }
        function pairPhone(): void { root.openPhone(); root.phoneCmd("pair_start", {}) }
        function settingsApp(section: string): void { settingsApp.open(section || "general") }
        // demo("all") tours every arc scene on the orb, demo("thinking") shows one, demo("stop") ends it; returns what it did
        function demo(scene: string): string { return arcDemo.show(scene) }
    }

    // ---- circle-ask: the dimmed drag overlay (shell/RegionSelect.qml), one per monitor
    property bool regionOpen: false
    property string regionHint: ""
    function startRegion(text) { client.write(JSON.stringify({ cmd: "region_start", text: text }) + "\n") }
    function regionDone(scr, x, y, w, h) {
        root.regionOpen = false
        client.write(JSON.stringify({ cmd: "region", x: Math.round(scr.x + x), y: Math.round(scr.y + y), w: Math.round(w), h: Math.round(h) }) + "\n")
    }
    function regionCancel() {
        root.regionOpen = false
        client.write(JSON.stringify({ cmd: "region_cancel" }) + "\n")
    }
    Variants {
        model: root.regionOpen ? Quickshell.screens : []
        PanelWindow {
            id: regionWin
            required property var modelData
            screen: modelData
            anchors { top: true; bottom: true; left: true; right: true }
            color: "transparent"
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.namespace: "nimbus-region"
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
            RegionSelect {
                anchors.fill: parent
                ui: root; hint: root.regionHint; showHint: regionWin.modelData !== root.homeScreen
                Component.onCompleted: forceActiveFocus()
                onPicked: (x, y, w, h) => root.regionDone(regionWin.modelData, x, y, w, h)
                onCancelled: root.regionCancel()
            }
        }
    }


    // ---- hotkeys page (hotkeys.py): the state the daemon sends, and what each action does
    property var hotkeys: ({ actions: [], supported: false, note: "", error: "", canForce: false })
    property string lastText: ""
    // ---- bloom intents: what the stage asks for, mapped onto the functions the old bar and cards called
    function bloomStageForTests() { return bloomStage }   // tests/morph reaches the stage through here
    function phonePairClose() {
        const p = root.phonePair
        if (!p) return
        if (p.state === "request") phoneCmd("pair_decision", { id: p.id, approve: false })
        else if (p.state === "waiting" || p.state === undefined) phoneCmd("pair_cancel", { id: p.id })
        phoneDismissPair()
    }
    function bloomIntent(kind, d) {
        d = d || {}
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
            if (d.dismiss === true) root.card = null       // a care card's button answers it and clears it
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
            else if (d.id === "newjob") settingsApp.open("")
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
    function hotkeyAction(a) {
        if (a === "toggle") { if (root.hotkeyOn("toggle_bar")) root.toggle() }
        else if (a === "talk") { if (root.hotkeyOn("push_to_talk")) { root.talkDown(); root.talkUp() } }
        else if (a === "stop") { if (root.hotkeyOn("stop")) root.stop() }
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
        else if (a === "mute") root.voiceMuteToggle()
        else if (a === "listen_only") {
            root.listenOnly = !root.listenOnly
            root.voiceSend("listen_only " + (root.listenOnly ? "on" : "off"))
            root.status = root.listenOnly ? "Listening to your voice only" : "Listening to everyone"
        }
    }
    property bool listenOnly: false     // "listen to me only", as last set from the Hotkeys page key
    function voiceMuteToggle() { if (root.voiceReady) voice.write(root.lstate === "muted" ? "unmute\n" : "mute\n") }
    function voiceSend(line) { if (root.voiceReady) voice.write(line + "\n") }

    // Modes (Work, Gaming, ...) can free a hotkey for other programs, and keep the mic to push-to-talk.
    function hotkeyOn(key) { return !(root.profile && root.profile.hotkeys_off && root.profile.hotkeys_off.includes(key)) }
    function setProfile(id) { toClient({ cmd: "profile", what: "set", name: id }) }
    function setAutoProfiles(on) { toClient({ cmd: "profile", what: "auto", on: on }) }
    function applyProfile(d) {
        root.profile = d
        if (d.model) root.model = d.model
        if (root.voiceReady) voice.write(root.alwaysOn && !root.profilePtt ? "auto on\n" : "auto off\n")
    }

    // Read the selection (the daemon does that) and show the action chips as a card.
    function actionsMenu() {
        root.expanded = true
        client.write(JSON.stringify({ cmd: "actions_menu" }) + "\n")
    }

    property bool askWanted: false   // the Ask box: only the user opens it (toggle / hotkey); a sent request or Esc closes it
    function toggle() {
        root.expanded = !root.expanded
        root.askWanted = root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    // Things that used to open the bar (a card, a voice request, a review pause) leave it closed in the orb-only look:
    // the orb shows what is happening and the cards pop out of it. Only the user (click, hotkey) opens the bar there.
    function wake() { if (!root.heroOn) root.expanded = true }

    function pressEsc() {
        root.askWanted = false
        if (arcDemo.running) { arcDemo.stop(); return }
        if (wizard.open) { wizard.handleEsc(); return }
        if (paletteModel.open) { paletteModel.close(); return }
        if (root.phonePair) { root.phonePairClose(); return }   // declines or cancels the pairing
        if (root.showPhone) { root.closePhone(); return }
        const act = HL.escAction({ busy: root.busy, listening: root.listening, expanded: root.expanded,
                                   settingsOpen: false, blocked: root.confirm !== null || repoStack.modal })
        if (act === "collapse") { root.expanded = false; return }
        if (act === "none") return
        if (act === "voice") { voice.write("cancel\n"); root.partial = ""; return }
        client.write(JSON.stringify({ cmd: "esc" }) + "\n")
        if (root.reviewLive) { root.lastEsc = Date.now(); return }   // one Esc ends the pause; a second within a second still stops the task
        const now = Date.now()
        root.status = (now - root.lastEsc < 1000) ? "Stopping…" : "Press Esc again to stop"
        root.lastEsc = now
    }

    function stop() {
        if (root.listening) { voice.write("cancel\n"); return }
        if (root.busy) { client.write(JSON.stringify({ cmd: "stop", replace: root.queued !== "" }) + "\n"); root.status = "Stopping…" }   // replace: a newer request is waiting, so this stop is not a failure
    }

    // ---------------------------------------------------------------- voice
    Process {
        id: voice
        running: true
        stdinEnabled: true
        command: ["sh", "-c", 'for p in "$NIMBUS_VENV" "$HOME/.local/share/nimbus/venv" "$HOME/AI/caller/.venv"; do [ -n "$p" ] && [ -x "$p/bin/python" ] && exec "$p/bin/python" "$0"; done; exec python3 "$0"', root.shellDir + "/../voice/listen.py"]
        stdout: SplitParser { onRead: data => root.onVoice(data) }
        stderr: SplitParser { onRead: data => {} }
        onExited: (code, status) => { root.voiceReady = false; root.listening = false; root.transcribing = false; root.loadingModel = false; root.voiceExited(code, status); if (!root.quitting) voiceRestart.start() }
        onRunningChanged: if (running) { root.loadingModel = true; modelLoadClear.restart() }
    }
    // The speech process is started again 3 s after it stops, and the notice appears with that restart, so a quick
    // flap is silent. Three stops within two minutes are called out as a real problem.
    Timer { id: voiceRestart; interval: 3000; onTriggered: { voice.running = true; if (!root.voiceReady && !root.voiceNote) root.voiceNote = root.voiceCrashes.length >= 3 ? { kind: "crash", text: "Speech recognition keeps stopping" } : { kind: "restart", text: "Speech recognition stopped  ·  restarting…" } } }
    property var voiceCrashes: []
    function voiceExited(code, status) {
        const t = Date.now()
        root.voiceCrashes = root.voiceCrashes.filter(x => t - x < 120000).concat([t])
        feedback.voiceReady = false
    }

    function onVoice(line) {
        onboard.voiceLine(line)
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ev === "mic_error") onboard._put("mic_error", o)
        feedback.onVoice(line)
        if (o.ev === "status") {   // the speech side talking about itself: a model download, a microphone problem, ready
            if (o.kind === "model_download") root.voiceNote = { kind: "download", text: o.text || "Downloading the speech model…" }
            else if (o.kind === "mic") root.voiceNote = { kind: "mic", text: "Nimbus can't reach the microphone" }
            else if (o.kind === "ready") root.voiceNote = null
            return
        }
        if (o.ev === "transcribing" || o.ev === "ignored") return
        if (o.ready) { root.voiceReady = true; root.loadingModel = false; root.voiceNote = null; root.voiceCrashes = []; if (root.alwaysOn && !root.profilePtt) voice.write("auto on\n") }
        if (o.mic !== undefined) { root.micMessage(o.mic); return }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0; client.write(JSON.stringify({ cmd: "voice", speaking: o.speaking }) + "\n") }
        if (o.bargein) { client.write(JSON.stringify({ cmd: "bargein" }) + "\n"); return }
        if (o.heard !== undefined) {
            client.write(JSON.stringify({ cmd: "heard", text: o.heard, pre: o.pre === true, maybe: o.maybe === true, verdict: o.verdict || "", barge: o.barge === true, p: o.p || 0 }) + "\n")
            return
        }
        if (o.lstate !== undefined) { root.lstate = o.lstate.state || "listening"; root.lstateInfo = o.lstate; return }
        if (o.ignored !== undefined) { root.showPeek(o); return }
        if (o.why !== undefined) {   // "why did you ignore that": the listener's own explanation
            root.expanded = true
            root.sayText = o.why
            return
        }
        if (o.enroll !== undefined) {   // "listen to me only": learning the voice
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

        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = PartialText.clean(o.partial)   // a looping preview shows once
        if (o.mic_notice) root.status = o.mic_notice
        if (o.error) { root.transcribing = false; root.listening = false }   // the reducer shows it in plain words; the raw text stays in the log
        if (o.final !== undefined) {
            root.transcribing = false
            const t = o.final.trim()
            root.partial = t
            if (t === "") { root.dictOnce = false; root.status = "Didn't catch that"; heardClear.interval = 3500; heardClear.restart(); return }
            if (root.dictOnce || root.dictating) {   // dictation: type it where the cursor is, do not run it as a task
                client.write(JSON.stringify({ cmd: "dictation", action: "text", text: t, once: root.dictOnce }) + "\n")
                root.dictOnce = false
                return
            }
            root.send(t)
        }
    }

    function talkDown() {
        root.wake()
        if (root.lstate === "muted") voice.write("unmute\n")   // pressing the key always brings the listener back
        if (root.transcribing) return
        if (root.listening) { finishTalk(); return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = root.voiceNote && root.voiceNote.kind === "download" ? root.voiceNote.text : "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        root.talkDownAt = Date.now()
        voice.write("start\n")
        root.listening = true
        root.status = "Listening…"
    }
    function talkUp() {
        // Held longer than a tap: release sends (push-to-talk). A tap keeps listening until the next tap.
        if (root.listening && Date.now() - root.talkDownAt > 600) finishTalk()
    }
    // Push-to-talk hotkey (Hyprland binds call these through `qs ipc call nimbus pttDown|pttUp`).
    function setPtt(change) { client.write(JSON.stringify({ cmd: "ptt", set: change }) + "\n") }
    property bool pttActive: false   // the hotkey itself started this listening (so only its release may end it)
    function pttDown() {
        if (!root.ptt.enabled) return
        if (root.ptt.mode === "hold" && (root.pttActive || root.listening || root.transcribing)) return   // key repeat
        const idle = !root.listening && !root.busy && !root.transcribing && root.voiceReady
        if (idle) voice.write("ptt down\n")
        root.talkDown()   // tap-style: the second press of toggle mode sends
        root.pttActive = idle && root.listening
        if (idle && !root.listening) voice.write("ptt up\n")   // it never started: do not leave the wake word muted
    }
    function pttUp() {
        // Only the release of a listening the hotkey started: Super+Alt+Z (tap to talk) also releases Super.
        const mine = root.pttActive
        root.pttActive = false
        if (mine && root.ptt.enabled && root.ptt.mode === "hold" && root.listening) finishTalk()
    }
    function dictateToggle() {
        client.write(JSON.stringify({ cmd: "dictation", action: "toggle" }) + "\n")
    }
    function dictDown() {   // like talkDown, but the bar stays closed so the field you dictate into keeps focus
        if (root.transcribing || root.busy) return
        if (root.listening) { finishTalk(); return }
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.partial = ""
        root.dictOnce = true
        root.talkDownAt = Date.now()
        voice.write("start\n")
        root.listening = true
        root.status = "Dictating…"
    }
    function dictUp() {
        if (root.listening && root.dictOnce && Date.now() - root.talkDownAt > 600) finishTalk()
    }
    function finishTalk() {
        voice.write("ptt up\n")
        voice.write("stop\n")
        root.transcribing = true
        root.status = "Transcribing…"
    }

    // ---------------------------------------------------------------- client
    Process {
        id: client
        objectName: "client"
        stdinEnabled: true
        stdout: SplitParser { onRead: data => root.onClient(data) }
        stderr: SplitParser { onRead: data => { if (data.trim() !== "") console.log("nimbus:", data) } }
        command: ["python3", root.shellDir + "/../nimbusd_boot.py"]
        running: true
        onExited: (code, status) => {
            root.phoneReset()
            if (root.busy) feedback.clientExited()   // a plain "agent stopped" failure card with Try again, never a raw error
            root.finishRun("", "failed", false)
            root.daemonLost()                         // what the old daemon said is not what the new one says
            restartClient.restart()
        }
    }
    Timer { id: restartClient; interval: 1500; onTriggered: if (!root.quitting) client.running = true }
    property bool bridgeUp: false
    property string bridgeError: ""   // why the bridge could not listen (port in use ...), from event bridge; "" while fine
    property var updateStatus: ({})   // event update_status: installed version, branch, update found, last check (Settings > System)
    property var bridgePair: null     // {code, ttl_s} from event bridge_pair (Settings > Integrations > Browser)
    property bool offline: false        // no internet: Nimbus works on this PC (local model, speech, voice)
    property int offlineQueued: 0           // requests waiting for the internet
    property string offlineHint: ""     // what the offline chip says on hover
    property string queued: ""   // said while a task ran: runs as soon as that task has stopped
    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status === "Listening…" || root.status.startsWith("Say ") || root.status.startsWith("Got it") || root.status.startsWith("Done.") || root.status.startsWith("Could not learn") || root.status.startsWith("Voice learning") || root.status === "Didn't catch that") root.status = "" }

    // A run ended. A step still open is closed by how the run ended, never by guesswork: only a verified finish
    // ticks it; a stop marks it "not run"; a failure marks it failed; anything else stays unticked.
    function finishRun(st, outcome, verified) {
        root.busy = false
        root.confirm = null
        root.paused = false; root.stepWait = null
        root.review = null
        pointerHide.restart()
        targetRing.clear()
        root.status = st
        root.busyNote = ""
        if (!root.listening && !root.transcribing) root.partial = ""   // the request's own words are not what the next "Listening" shows
        const closing = outcome === "stopped" ? "not_run" : (outcome === "failed" || outcome === "timeout") ? "fail"
                      : outcome === "done" && verified === true ? "ok" : "skip"
        for (let i = 0; i < steps.count; i++)
            if (steps.get(i).st === "running" || steps.get(i).st === "queued") steps.setProperty(i, "st", closing)
        if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
    }

    // @mentions: the daemon completes what is being typed (@tab, @tabs, @clipboard, @selection, @file:path)
    property var mentionItems: []
    function mentionQuery(t) {
        if (/(^|\s)@[^\s@]*$/.test(t || "")) client.write(JSON.stringify({ cmd: "mention", text: t }) + "\n")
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
        root.rawChange = null; root.rawExit = null; root.undoRes = null; root.busyNote = ""
        root.sayText = ""; root.errorText = ""; root.partial = t; root.briefMs = 0
        root.status = "Thinking…"
        root.busy = true
        feedback.startRun(t)   // "Thinking…" is on screen at once; the daemon's ack confirms it
        input.text = ""
        mentionItems = []
        if (!client.running) { root.busy = false; feedback.clientExited(); client.running = true; return }
        client.write(JSON.stringify({ cmd: "run", text: t, model: root.model, ask_before: root.askBefore, ask_deletes: root.askDeletes, step_mode: root.stepMode }) + "\n")
    }

    function stepFor(line) {
        const m = line.match(/^(\w+)\s*(.*)$/) || [line, line, ""]
        const verb = m[1], rest = m[2]
        const q = (rest.match(/"((?:[^"\\]|\\.)*)"/) || [null, rest])[1]
        switch (verb) {
        case "click": return { icon: "ads_click", label: rest.includes("right") ? "Right-click" : "Click" }
        case "double": return { icon: "ads_click", label: "Double-click" }
        case "move": return { icon: "arrow_selector_tool", label: "Move pointer" }
        case "drag": return { icon: "drag_pan", label: "Drag" }
        case "scroll": return { icon: "swap_vert", label: "Scroll" }
        case "type": return { icon: "keyboard", label: "Type “" + q + "”" }
        case "press": return { icon: "keyboard_command_key", label: "Press " + rest.split("+").map(k => k.length === 1 ? k.toUpperCase() : k.charAt(0).toUpperCase() + k.slice(1)).join("+") }
        case "hold": return { icon: "keyboard_command_key", label: "Hold " + rest }
        case "release": return { icon: "keyboard_command_key", label: "Release " + rest }
        case "open": return { icon: "open_in_new", label: "Open " + q }
        case "wait": return { icon: "hourglass_top", label: "Wait" }
        case "point": return { icon: "my_location", label: q }
        case "answer": case "card": case "label": return { icon: "chat", label: q }
        case "done": return { icon: "task_alt", label: q }
        default: return { icon: "bolt", label: line.length > 60 ? line.slice(0, 60) + "…" : line }
        }
    }
    function findStep(cid) { for (let i = 0; i < steps.count; i++) if (steps.get(i).cid === cid) return i; return -1 }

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
        onboard.event(o.ev, d)
        if (walletHostObj.handles(o.ev)) { walletHostObj.onEvent(o.ev, d); return }
        if (premiereHostObj.handles(o.ev)) { premiereHostObj.onEvent(o.ev, d); return }   // Premiere companion panel
        if (o.ev === "status") {
            root.status = d
            root.extConnecting = typeof d === "string" && d.indexOf("Installing the browser extension") === 0
        } else if (o.ev === "region_select") {
            if (d.cancel) { root.regionOpen = false } else {
                root.regionHint = d.hint || ""; root.regionOpen = true
                client.write(JSON.stringify({ cmd: "region_shown" }) + "\n")
            }
        } else if (o.ev === "region_waiting") {
            root.wake(); Qt.callLater(() => input.forceActiveFocus())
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
            if (typeof d === "string" && /extension connected/i.test(d)) root.extConnecting = false
            // orb-only mode: open the bar so a reply or a question is seen, not lost behind the closed orb
            else if (root.heroOn && typeof d === "string" && d.trim() !== "") root.expanded = true
        } else if (o.ev === "bg") {   // [bg-ui] background jobs, loops, schedules: the island pills and list
            root.bgJobs = (d && d.jobs) || []
        } else if (o.ev === "install_progress") {
            if (d.text) root.status = d.text
        } else if (o.ev === "install_done") {
            root.sayText = d.summary
        } else if (o.ev === "job") {
            const fresh = !liveHas(d.id)
            if (d.state === "removed") liveRemove(d.id)
            else liveUpsert(d)
            const current = root.card && root.card.id === d.id
            if (d.state === "removed") { if (current) root.card = null; return }
            const approving = !root.card && d.state === "queued" && d.index === 3
            if (current || fresh || approving || (!root.card && !root.busy && ["preview","failed","done"].includes(d.state))) {
                root.card = d
                cardFade.stop()
                if (fresh || d.state === "preview") root.wake()
            }
        } else if (o.ev === "card") {
            if (d.type === "airdraw") {   // the Air draw pill on the island; no card
                if (d.state === "removed") liveRemove("airdraw"); else liveUpsert(d)
                return
            }
            const cv = d.quiet ? { where: "pill", ms: 0 } : RunGate.card(root.runGate, o.run, d, root.busy)
            if (cv.where === "history") { root.toHistory(RunGate.line(d)); return }
            if (d.type === "cancelled") {
                arc.noteCard(d)
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "job_countdown") { root.showJobs = false; root.showSettings = false }
            if (d.type === "media") d.id = "media"
            arc.noteCard(d)
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media" || d.type === "posture" || d.type === "maker"
            if (d.quiet) {   // an update for the island only (a playing media card follows along)
                if (d.type === "media" && root.card?.type === "media") root.card = d
                if (lives && (d.type !== "media" || liveHas(d.id))) liveUpsert(d)
                return
            }
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives && !d.keep) {   // d.keep: an answer the user asked for ("what's playing") stays up, it is not docked after 3 s
                dockTimer.interval = root.heroCollapsed && root.showResults ? 10000 : 3000
                dockTimer.restart()
            }
            root.wake(); root.trayShown = true
            cardFade.interval = d.type === "job_countdown" ? ((d.countdown_s || 30) + 10) * 1000 : d.type === "job_held" || d.type === "job_missed" ? 60000 : d.type === "sticky" ? (d.pinned ? 86400000 : 120000) : (d.type === "ring" || d.type === "scamguard" || d.type === "widget" || d.annotate) ? 120000 : d.type === "actions" ? 30000 : (d.type === "break" || d.kind === "eye" || d.kind === "stretch" || d.kind === "water") ? 90000 : d.type === "timer" || d.type === "reminder" || d.type === "media" || d.type === "maker" ? 20000 : 8000   // an answer card: 8 s (owner: nothing stays up after its time)
            if (cv.ms > 0) cardFade.interval = Math.min(cardFade.interval, cv.ms)   // a late card of an older run: briefly
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "jobs") {
            // scheduler snapshot (scheduler/ui.py): rows for the Scheduled panel, optional open flag
            root.schedJobs = d.jobs || []; root.schedCount = d.count || 0
            if (d.open) { root.expanded = true; root.showSettings = false; root.showJobs = true }
        } else if (o.ev === "step") {
            root.stepWait = null
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, icon: d.icon, st: "running", detail: d.detail || "", plain: "",
                           progress: typeof d.progress === "number" ? d.progress : 0, waiting: d.waiting || "", waitStarted: d.waiting ? Date.now() : 0 })
            root.runningCommand = d.icon === "terminal"
            targetRing.settle()
            while (steps.count > 12) steps.remove(0)   // the tray shows the last four; a long run must not pile up rows
            const pts = d.points || []
            if (pts.length > 0) {
                root.pointerLabel = d.label
                root.pointerShown = true
                pointerHide.stop()
                root.px = pts[0][0]; root.py = pts[0][1]
                if (d.icon === "ads_click") rippleTimer.restart()
            }
        } else if (o.ev === "paused") {
            root.paused = true; root.pauseReason = d.reason || ""; root.expanded = true; root.trayShown = true
        } else if (o.ev === "step_mode") {
            root.stepMode = d.on === true
        } else if (o.ev === "resumed") {
            root.paused = false
        } else if (o.ev === "step_wait") {
            root.stepWait = { id: d.id, label: d.label }; root.expanded = true; root.trayShown = true
            const pts = d.points || []
            if (pts.length > 0) { root.pointerLabel = d.label; root.pointerShown = true; pointerHide.stop(); root.px = pts[0][0]; root.py = pts[0][1] }
        } else if (o.ev === "screenshot") {
            arc.noteScreenshot()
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
        } else if (o.ev === "settings_app") {      // "open settings" / "nimbus settings" (quick.py)
            settingsApp.open((d && d.section) || "")
        } else if (o.ev === "demo") {      // "show me your animations"
            arcDemo.show((d && d.scene) || "all")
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
            targetRing.settle()
            pointerHide.restart()
        } else if (o.ev === "palette") {
            paletteModel.onResults(d)
        } else if (o.ev === "target") {
            // what Nimbus is about to act on: a ring around it 350 ms before the action; the step's icon says click, type or other
            if (d.clear) targetRing.clear()
            else {
                const si = findStep(d.step)
                const ic = si >= 0 ? steps.get(si).icon : ""
                d.action = ic === "ads_click" ? "click" : ic === "keyboard" || ic === "keyboard_command_key" ? "type" : "other"
                targetRing.show(d)
            }
        } else if (o.ev === "fail") {
            targetRing.clear()
        } else if (o.ev === "change") {
            root.rawChange = d
        } else if (o.ev === "undo_result") {
            root.undoRes = d
        } else if (o.ev === "converse") {
            root.followUp = d.state === "listening"
            if (d.state !== root.converseState) {
                root.converseState = d.state
                voice.write((d.state === "speaking" && d.barge_in ? "tts on" : "tts off") + "\n")   // the mic watches for talking-over only while Nimbus speaks
            }
        } else if (o.ev === "dictation") {
            if (root.dictating !== (d.active === true)) {   // only on a change: every typed phrase reports too
                root.dictating = d.active === true
                root.status = root.dictating ? "Dictation on: speak, say “stop dictation” to end" : ""
                if (root.voiceReady) voice.write(root.dictating || root.alwaysOn ? "auto on\n" : "auto off\n")
            }
        } else if (o.ev === "voice") {      // a line for the listener (speaking / task state / mute ...)
            if (d.line) voice.write(d.line + "\n")
        } else if (o.ev === "heard") {
            // what the user sees (live words, "Didn't catch that", "Ignored · reason") comes from the reducer; here only the actions
            if (d.listener) return          // "stop listening for 10 minutes" and friends: already handled
            if (d.consumed) { root.status = ""; return }   // a skill took the answer ("yes", "the second one")
            if (d.how === "wake") { root.wake(); root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request) root.clearOldAnswer()   // the new words replace the old answer now, not when the run starts
            if (d.addressed && d.request && root.busy) {   // a new request replaces the running one: say so while it stops
                root.queued = d.request
                root.setBusyNote("Stopping, then running “" + root.clip(d.request, 48) + "”", 0)
                root.stop()
            }
            else if (d.addressed && d.request) { root.wake(); root.send(d.request) }
        } else if (o.ev === "subtitle") {
            subtitles.show(d)
        } else if (o.ev === "draw2") {   // drawing v2 (shell/draw/DrawOverlay.qml): upsert / remove / clear / pen
            drawOverlay.handle(d)
        } else if (o.ev === "draw") {   // voice click badges and grid (shell/VoiceClickOverlay.qml, click-through)
            voiceClickOverlay.handle(d)
        } else if (o.ev === "airpointer") {   // Air draw: the live fingertip, shown with the pointer ring
            if (d.on) {
                root.airLive = true; root.pointerLabel = d.down ? "Drawing" : ""
                root.pointerShown = true; pointerHide.restart()
                root.px = d.x + (pointerWin.screen ? pointerWin.screen.x : 0); root.py = d.y + (pointerWin.screen ? pointerWin.screen.y : 0)
            } else { root.airLive = false; root.pointerShown = false; root.pointerLabel = "" }
        } else if (o.ev === "debug") {
            root.showSettings = false
            root.expanded = true
            root.sayText = o.data.error ? "Debug report failed: " + o.data.error
                                      : "Debug report saved: " + o.data.path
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
            if (d.open && RunGate.verdict(root.runGate, "history", o.run) === "main") { root.page = 7; root.expanded = true; root.showSettings = true }   // an older run's reply never opens the page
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
        } else if (o.ev === "appearance") {
            root.onAppearance(d)
        } else if (o.ev === "grants") {
            root.grants = d
            if (d.show === true) root.showGrants = true
        } else if (o.ev === "prompts") {
            root.prompts = d
        } else if (o.ev === "camera") {
            root.camera = d; root.cameraSeen = Date.now()
        } else if (o.ev === "gesture") {
            root.gesture = Object.assign({ recv: Date.now() }, d || {})   // recv: the orb shows it for a moment (BloomBeats gestureBeat)
        } else if (o.ev === "confirm_done") {
            walletHostObj.confirmDone(d)
            if (root.confirm && d && root.confirm.id === d.id) root.confirm = null   // answered by a hand gesture, a phone, a timeout or Stop
        } else if (o.ev === "phone_pair_card") {
            // state "closed" (or no payload) removes the card; anything else shows it
            if (!d || d.state === "closed") root.phonePair = null
            else { root.phonePair = Object.assign({ recv: Date.now() }, d); root.showPhone = false; root.expanded = true }
        } else if (o.ev === "phone_devices") {
            root.phoneDevices = d || null
        } else if (o.ev === "phone_reach") {
            root.phoneReach = d || null
        } else if (o.ev === "dispatch") {
            root.dispatchState = d || null
        } else if (o.ev === "behaviour_state") {
            root.behaviourState = d || ({})
        } else if (o.ev === "open_discover") {   // "what can you do?"
            settingsApp.open("discover")
        } else if (o.ev === "phone_indicator") {
            root.phoneIndicator = d && d.active === true ? d : null
        } else if (o.ev === "presence") {
            root.presence = d; root.presenceSeen = Date.now()
        } else if (o.ev === "camera_settings") {
            root.cameraSettings = d
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "diagnose") {
            root.diagnose = d; root.expanded = true; root.showSettings = false
        } else if (o.ev === "ptt") {
            root.ptt = d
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
        } else if (o.ev === "ready" || o.ev === "bridge") {
            if (o.ev === "ready") { client.write(JSON.stringify({ cmd: "ptt" }) + "\n"); barReport.restart(); root.toClient({ cmd: "feedback", level: root.feedbackLevel }); if (o.data && o.data.models && o.data.models.length) { root.models = o.data.models; root.fitModel() }
                                    if (d.setup) root.setup = d.setup
                                    if (d.keys) root.keys = d.keys
                                    if (d.apis) root.apis = d.apis
                                    if (d.usage) root.usage = d.usage
                                    if (d.tts) root.onTtsEvent("tts", d.tts) }
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
            if (d.connected === true) root.bridgeError = ""
            else if (d.error) root.bridgeError = String(d.error)
            if (d.forgotten === true) root.bridgePair = null
            if (o.ev === "ready") root.toClient({ cmd: "widget_list" })
        } else if (o.ev === "update_status") {
            root.updateStatus = d || ({})
        } else if (o.ev === "bridge_pair") {
            root.bridgePair = d || null
        } else if (o.ev && o.ev.indexOf("widget") === 0) {
            widgetLayer.onEvent(o.ev, d)
        } else if (o.ev === "loops") {   // continuous loops: the pill's feed
            root.loopList = o.loops || []
            if (o.note) root.loopNote = o.note
            if (o.event) root.loopEvent = o.event
        } else if (o.ev === "goal" || o.ev === "goal_ask" || o.ev === "goal_end") {
            goalPill.feed(o.ev, d)
        } else if (o.ev === "mentions") {
            root.mentionItems = (d && d.items && /(^|\s)@[^\s@]*$/.test(input.text) && input.text.endsWith(d.token)) ? d.items : []
        } else if (o.ev === "confirm") {
            // intent: the plain sentence the `intent` event gave (the reducer has it already); summary stays the technical line
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.timeout_s || d.countdown_s || 60)), t0: Date.now(),
                             intent: feedback.intent, irreversible: !!(feedback.needs && feedback.needs.irreversible),
                             tone: feedback.needs ? feedback.needs.tone : "", takeover: d.takeover === true, kind: d.kind || "", always: d.always || "" }
            root.wake()
        } else if (o.ev === "review") {
            root.startReview(d)
        } else if (o.ev === "review_end") {
            root.endReview(d)
        } else if (o.ev === "review_settings") {
            root.reviewSettings = root.cleanReviewSettings(d)
        } else if (o.ev === "review_suggest") {
            if (d && d.id && d.text) { root.reviewSuggest = d; root.wake(); suggestFade.restart() }
        } else if (o.ev === "confirm_result") {
            if (root.confirm && (!d.id || d.id === root.confirm.id)) root.confirm = null
        } else if (o.ev === "orb") {                  // NIMBUS-ORB: the daemon asks for a scene (nimbusd.orb_note)
            arc.noteOrb(d && d.kind, d)
        } else if (o.ev === "updated") {
            root.updating = true; updatingClear.restart()
        } else if (o.ev === "exit") {
            if (!RunGate.exitIsCurrent(root.runGate, o.run)) return        // an older (or turned-away) run ended: the newest one goes on
            root.extConnecting = false; root.runningCommand = false
            if (d.ok) arc.noteOrb("offline", { on: false })
            // The outcome decides the words, never ok alone. A stop is not an error; an exit with no reason still gets a
            // card from the reducer; raw error text stays in the log and never reaches the screen.
            root.rawExit = d
            let oc = d.outcome || (d.ok ? (d.verified === true ? "done" : "unverified") : "failed")
            if (root.queued !== "" && (oc === "failed" || oc === "timeout")) oc = "stopped"   // cut off by the newer request, which runs next: not an error
            root.finishRun(oc === "done" && d.verified === true ? "Done" + (d.ms ? "  ·  " + (d.ms / 1000).toFixed(1) + " s" : "") : "", oc, d.verified)
        }
    }

    function answer(ok, always) {
        if (!root.confirm) return
        client.write(JSON.stringify({ cmd: "confirm", id: root.confirm.id, ok: ok, always: always === true }) + "\n")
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
        root.reviewSuggest = null
        root.review = {
            id: d.id, category: d.category || "", label: d.label || "", short: d.short || "",
            seconds: secs, t0: t0, kind: d.kind || "keyboard", detail: d.detail || "",
            rect: d.rect && d.rect.length === 4 ? d.rect : null,
            pointer: d.pointer && d.pointer.length === 2 ? d.pointer : null,
            canMouseCancel: d.can_mouse_cancel === true, instantHint: d.instant_hint === true,
            ended: "", source: ""
        }
        root.wake()
        reviewClear.stop()
        reviewGuard.interval = Math.round(secs * 1000) + 4000
        reviewGuard.restart()
    }
    function endReview(d) {
        if (!root.review || (d && d.id && d.id !== root.review.id)) return
        const outcome = d && d.outcome ? d.outcome : "fired"
        root.review = Object.assign({}, root.review, { ended: outcome, source: d && d.source ? d.source : "" })
        reviewGuard.stop()
        reviewClear.interval = outcome === "fired" ? 420 : 220      // the check shows a moment, then the card fades
        reviewClear.restart()
        if (outcome === "cancelled" && !(d && d.source === "stop")) {
            arc.noteHandoff()                           // NIMBUS-ORB: the user took over
            root.errorText = ""; root.sayText = "Cancelled"; root.trayShown = true; root.fadeTray()
        } else if (outcome === "target_lost") {
            root.sayText = ""; root.errorText = "The button moved, so I stopped."
        }
    }
    function reviewAnswer(what) {            // "cancel" | "now"
        if (!root.reviewLive) return
        client.write(JSON.stringify({ cmd: "review", id: root.review.id, "do": what }) + "\n")
        // The daemon answers with review_end; the guard clears a pill that never gets one.
        reviewGuard.interval = 2500; reviewGuard.restart()
    }
    // Keep only what the settings page knows how to show; unknown keys and wrong types fall back to defaults.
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
        client.write(JSON.stringify({ cmd: "review_settings", settings: patch }) + "\n")
    }
    function forgetReviewLearning() { client.write(JSON.stringify({ cmd: "review_settings", settings: { forget: true } }) + "\n") }
    function answerReviewSuggest(accept) {
        if (!root.reviewSuggest) return
        client.write(JSON.stringify({ cmd: "review_suggest_answer", id: root.reviewSuggest.id, accept: accept }) + "\n")
        root.reviewSuggest = null
        suggestFade.stop()
    }
    Timer { id: reviewGuard; interval: 9000; onTriggered: root.review = null }
    Timer { id: reviewClear; interval: 300; onTriggered: root.review = null }
    Timer { id: suggestFade; interval: 20000; onTriggered: root.reviewSuggest = null }

    Timer { id: rippleTimer; interval: 480; onTriggered: root.ripple++ }
    Timer { id: pointerHide; interval: 1600; onTriggered: { root.pointerShown = false; root.airLive = false } }

    // The review pause in the pointer window's own coordinates (layout points minus this screen's origin); null when
    // there is no button to rest on or it is on another screen.
    readonly property var reviewBadge: {
        const r = root.review
        if (!r || !r.rect || r.ended || !pointerWin.screen) return null
        const sx = pointerWin.screen.x, sy = pointerWin.screen.y
        const x = r.rect[0] - sx, y = r.rect[1] - sy
        if (x + r.rect[2] < 0 || y + r.rect[3] < 0 || x > pointerWin.screen.width || y > pointerWin.screen.height) return null
        return Object.assign({}, r, { rect: [x, y, r.rect[2], r.rect[3]], screenWidth: pointerWin.screen.width, screenHeight: pointerWin.screen.height })
    }
    // ---- drawing v2: one click-through overlay window per monitor; takes clicks only on a drawing's own hit regions
    Draw.DrawOverlay {
        id: drawOverlay
        family: root.sans
        onToDaemon: (msg) => client.write(JSON.stringify(msg) + "\n")
    }

    // ---- voice click: numbered badges / mouse grid, never takes a click
    VoiceClickOverlay {
        id: voiceClickOverlay
        family: root.sans
    }

    // ================================================================ phone is watching the screen
    // Its own always-on-top window, so it shows even when the bar is folded; it only goes away with the stream
    // (or Stop). Top left, because the island docks top centre / right.
    PanelWindow {
        id: phoneBanner
        screen: root.homeScreen
        visible: root.phoneIndicator !== null && root.phoneIndicator.active === true && bloomStage.beatId !== "phone-is-watching"    // the pill says it while it is up; this banner is the fail-closed backstop
        anchors { top: true; left: true }
        margins { top: 14; left: 16 }
        implicitWidth: phoneIndicatorPill.implicitWidth
        implicitHeight: phoneIndicatorPill.implicitHeight
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus-phone-indicator"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        PhoneIndicator { id: phoneIndicatorPill; ui: root }
    }

    // ================================================================ pointer companion
    PanelWindow {
        id: pointerWin
        objectName: "pointerWin"
        screen: root.homeScreen
        anchors { top: true; bottom: true; left: true; right: true }
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus-pointer"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        mask: Region {}   // the pointer window never takes clicks; drawings have their own windows (Draw.DrawOverlay)
        Rectangle {
            visible: root.islandGhost
            x: root.islandGX; y: root.islandGY
            width: root.islandGW; height: root.islandGH; radius: height / 2
            color: "#401b1d30"; border.color: root.cyan; border.width: 2
        }
        visible: root.busy || root.pointerShown || root.islandGhost || root.reviewBadge !== null || subtitles.visible 

        ReviewBadge {
            ui: root
            info: root.reviewBadge
        }

        Subtitles { id: subtitles; family: root.sans; visible: false }      // drawn by the bloom stage now (bloom/screen-system/ScreenOverlays.qml)

        // what Nimbus is about to act on: a ring 350 ms before the action (Quiet never shows it; Normal for clicks and typing)
        TargetRing {
            id: targetRing
            visible: false              // the ring is beads now, drawn by the bloom stage (bloom/screen-system/ScreenOverlays.qml)
            family: root.sans
            level: root.feedbackLevel
            origin: Qt.point(pointerWin.screen ? pointerWin.screen.x : 0, pointerWin.screen ? pointerWin.screen.y : 0)
        }

        CursorGuide {
            ui: root
            family: root.sans
            shown: root.pointerShown && !root.airLive
            showCaption: false          // the pill says what it is doing ("Pressing Export…")
            live: root.airLive
            x: root.px - (pointerWin.screen ? pointerWin.screen.x : 0)
            y: root.py - (pointerWin.screen ? pointerWin.screen.y : 0)
        }
    }

    // ================================================================ bar + cards (Nimbus look)
    FontLoader { id: sansFont; source: Qt.resolvedUrl("fonts/GoogleSansFlex.ttf") }
    readonly property string sans: sansFont.status === FontLoader.Ready ? sansFont.font.family : "Rubik"
    property bool showSettings: false
    // ---- phone access (PhonePairCard / PhoneDevices / PhoneIndicator), driven by phone_* events from nimbusd (phone/bridge.py)
    property var phonePair: null              // phone_pair_card payload + recv (ms), null = no pairing going on
    property var phoneDevices: null           // phone_devices payload
    property var phoneReach: null             // phone_reach payload: can a phone really get here (firewall, Tailscale, certificate)
    property var phoneIndicator: null         // phone_indicator payload; shown while active is true
    property bool showPhone: false            // the Phone access card is open
    readonly property bool reduceMotion: reducedMotion   // the name the phone cards use
    function phoneCmd(what, extra) { toClient(Object.assign({ cmd: "phone", what: what }, extra || {})) }
    function phoneDismissPair() { root.phonePair = null }
    function openPhone() { root.page = 0; root.showSettings = false; root.showJobs = false; root.showPhone = true; root.expanded = true }
    function closePhone() { root.showPhone = false; if (root.input) root.input.forceActiveFocus() }
    // The daemon went away: nothing it was showing is true any more. The screen banner goes first (fail closed).
    // Settings > Setup: "" = the full wizard where it was left, "all" = every step again, a step id = that screen only.
    function openWizard(step) {
        root.expanded = true
        wizard.openWizard(step && step !== "all" ? { mode: "single", step: step } : { mode: "full", showAll: step === "all" })
    }
    function phoneReset() { root.phoneIndicator = null; root.phonePair = null; root.phoneDevices = null; root.phoneReach = null; root.dispatchState = null }
    property var schedJobs: []       // scheduler rows for JobsPanel
    property int schedCount: 0
    property bool showJobs: false    // the Scheduled panel
    onShowJobsChanged: if (showJobs) showSettings = false; else foldTimer.restart()
    function toggleJobs() { root.expanded = true; root.showJobs = !root.showJobs }
    function jobCmd(op, id, when) { toClient({ cmd: "job", op: op, id: id, when: when || undefined }) }
    property int page: 0
    readonly property var quickPalette: paletteModel   // quick actions (Ctrl+K), see PaletteModel.qml
    PaletteModel { id: paletteModel; ui: root }
    readonly property var input: bloomStage.pillItem.inputField
    readonly property var repo: repoStack   // the "set up a repo" cards; RepoJobCard reads results through this
    readonly property bool showResults: !confirm && !reviewLive && !repoStack.modal
    readonly property bool goalShown: goalPill.shown
    onShowSettingsChanged: if (showSettings) { showJobs = false; showPhone = false } else foldTimer.restart()
    onListeningChanged: if (listening) { showSettings = false; paletteModel.close() }
    // A model that is not here (Claude chosen but not installed, a new install's default): take the first one that
    // is, so the first request works. A plan's or a server's models may still be arriving: those are kept.
    property bool settingsLoaded: false
    function fitModel() {
        if (!root.settingsLoaded || !root.models.length || root.models.some(m => m[0] === root.model)) return
        if (root.model.startsWith("cli:") || root.model.startsWith("srv:")) return
        chooseModel(root.models[0][0])
    }
    function chooseModel(id) {
        model = id
        saveSettings()
        toClient({ cmd: "model", model: id })
    }
    function setStepMode(on) { root.stepMode = on; toClient({ cmd: "step_mode", on: on }) }
    property bool quitting: false
    // "Quit Nimbus": stop the daemon and the voice process, then the shell itself (the daemon alone was restarted
    // by restartClient 1.5 s later, so the button looked dead)
    function quitApp() {
        root.quitting = true
        try { client.write(JSON.stringify({ cmd: "quit" }) + "\n") } catch (e) {}
        voice.running = false
        quitTimer.start()
    }
    Timer { id: quitTimer; interval: 400; onTriggered: Qt.quit() }
    function toClient(message) {
        if (message && message.cmd === "quit" && !message.restart) { root.quitApp(); return }
        if (message && message.cmd === "fix" && root.runFix(message.id)) return   // handled here, nothing to tell the daemon
        client.write(JSON.stringify(message) + "\n")
    }
    // Nimbus palette: deep navy glass, cyan to violet accent.
    // The look comes from the daemon (themes.py): accent colours, light/dark, size. These are the dark defaults.
    property var look: ({})
    readonly property bool canTop: true       // Windows keeps its bar at the bottom of a tall window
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
    // Rows for the cards shell.qml adds to the CardStack (CardStack's own cards use 0-3, 49-53 and 97-99). i = 1..12, far to near the bar.
    readonly property var extraCards: [grantsCard, diagnoseBox, micCard, goalPill, profileChip, repoStack, wizard, loopSlot, loopFeedback, receiptSlot, notice, phoneDevicesCard, premiereHostObj]
    readonly property var extraHit: extraCards.filter(i => i && i.visible && i !== wizard)     // the wizard is said by the orb (bloom/onboarding-care), not drawn here
    readonly property int barWidth: Math.round(640 * lk("scale", 1))
    readonly property string assistantName: lk("name", "Nimbus")
    readonly property string wakeName: lk("wake", "Nimbus")
    property var appearance: ({ settings: {}, presets: [] })   // the saved choices and the colour presets (settings page)
    property string appearanceError: ""
    function onAppearance(d) {
        if (!d || !d.look) return
        root.look = d.look; root.appearance = d; root.appearanceError = d.error || ""
        const p = d.look.position
        if (p !== root.lastPosition) { const first = root.lastPosition === ""; root.lastPosition = p; if (!first) root.applyPosition(p) }
    }
    property string lastPosition: ""
    // A named spot puts the orb there (the same arithmetic as themes.place_for); "custom" leaves it where it was dragged.
    function applyPosition(p) {
        if (p === "custom" || !bloomWin.screen) return
        const side = p.split("-").pop(), sw = bloomWin.sw, sh = bloomWin.sh
        root.orbCX = side === "left" ? 120 : side === "right" ? sw - 120 : sw / 2
        root.orbCY = p.startsWith("top") ? 76 : sh - 76
        saveSettings()
    }
    function appearanceSend(op, settings) { toClient({ cmd: "appearance", op: op, settings: settings || {} }) }
    // ---- accessibility: the daemon owns the settings (a11y.py) and sends them in an "a11y" event
    property real fs: 1.0            // text scale, 1.0 to 2.0
    property bool hc: false          // high-contrast theme
    function setA11y(d) {
        root.fs = Math.max(1, Math.min(2, d.text_scale || 1))
        root.hc = d.high_contrast === true
        root.readAnswers = d.read_answers === true
    }
    function a11y(op, dir) { toClient({ cmd: "a11y", op: op, dir: dir || 0 }) }
    Shortcut { sequences: ["Ctrl+=", "Ctrl++"]; onActivated: root.a11y("text_step", 1) }
    Shortcut { sequence: "Ctrl+-"; onActivated: root.a11y("text_step", -1) }
    Shortcut { sequence: "Ctrl+0"; onActivated: toClient({ cmd: "a11y", op: "text_set", value: 1.0 }) }
    Shortcut { sequence: "Ctrl+Shift+H"; onActivated: toClient({ cmd: "a11y", op: "contrast", on: !root.hc }) }
    Shortcut { sequence: "Ctrl+Shift+R"; onActivated: root.a11y("read") }
    Shortcut { sequence: "Ctrl+Shift+S"; onActivated: root.a11y("stop") }
    Shortcut { sequence: "Ctrl+Shift+A"; onActivated: root.a11y("autoread_toggle") }
    readonly property color cardTop: hc ? "#000000" : lk("glassHi", "#1b1d30")
    readonly property color cardBottom: hc ? "#000000" : lk("panelBot", "#171928")
    readonly property color cardSolid: hc ? "#000000" : "#141623"
    readonly property color chipOff: toggleOff
    readonly property color onCyan: onAccent
    readonly property color wash: Qt.rgba(1, 1, 1, 0.06)
    readonly property color washLine: Qt.rgba(1, 1, 1, 0.08)
    readonly property color tickOff: Qt.rgba(1, 1, 1, 0.25)
    readonly property color warn: "#ffca89"

    // Steps and replies fade away a few seconds after a task ends; the bar folds back to the orb when idle.
    property bool trayShown: true
    property var loopList: []    // running continuous loops (LoopPill.qml / LoopPanel.qml)
    property var loopNote: null
    property var loopEvent: null
    function loopCmd(op, id) { toClient({ cmd: "loop", op: op, id: id || "" }) }
    property var card: null      // result card from an instant command (ResultCard.qml)
    // Running things (timers, reminders, now playing) move from the centre into the island after a moment.
    ListModel { id: live }
    // what the orb's satellites show: the timers and music set aside, as plain objects (bloom/cards_Layer.qml reads this when liveRev moves)
    function liveItems() {
        const out = []
        for (let i = 0; i < live.count; i++) { const it = live.get(i); try { out.push({ key: it.key, kind: it.kind, d: JSON.parse(it.json) }) } catch (e) {} }
        return out
    }
    // a satellite was clicked: bring that card (or the job list) back
    function satelliteOpen(id) {
        if (id.indexOf("live:") === 0) {
            const key = id.slice(5)
            for (let i = 0; i < live.count; i++) if (live.get(i).key === key) { root.card = JSON.parse(live.get(i).json); liveRemove(key); return }
        } else jobCmd("list", "")
    }
    readonly property var premiereUi: premiereHostObj.model   // the Premiere companion's last snapshot (bloom/cards_beats.js)
    property var bgJobs: []      // [bg-ui] the jobs of the latest `bg` event
    property int liveRev: 0
    function liveHas(key) { for (let i = 0; i < live.count; i++) if (live.get(i).key === key) return true; return false }
    function liveUpsert(d) {
        const j = JSON.stringify(d)
        for (let i = 0; i < live.count; i++) if (live.get(i).key === d.id) { live.setProperty(i, "json", j); liveRev++; return }
        live.append({ key: d.id, kind: d.type, json: j }); liveRev++
    }
    function liveRemove(key) {
        for (let i = live.count - 1; i >= 0; i--) if (key ? live.get(i).key === key : live.get(i).kind !== "job") live.remove(i)
        liveRev++
    }
    Timer {
        id: dockTimer; interval: 3000
        onTriggered: if (root.card && (root.card.type === "timer" || root.card.type === "reminder" || root.card.type === "media" || root.card.type === "maker")) {
            if (bloomStage.pillHovered) { restart(); return }
            liveUpsert(root.card); root.card = null
        }
    }
    // timers and reminders whose time has passed leave (the daemon rings them); now playing is refreshed
    Timer {
        running: live.count > 0; interval: 4000; repeat: true
        onTriggered: {
            const now = Date.now() / 1000
            for (let i = live.count - 1; i >= 0; i--) {
                const x = JSON.parse(live.get(i).json)
                if ((x.type === "timer" && x.ends < now - 2) || (x.type === "reminder" && x.at < now - 2)) live.remove(i)
            }
            if (liveHas("media")) client.write(JSON.stringify({ cmd: "card", what: "media_poll" }) + "\n")
            liveRev++
        }
    }
    Timer {
        id: cardFade; interval: 8000
        onTriggered: if (bloomStage.pillHovered) restart(); else root.card = null
    }
    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        if (what === "job_dismiss") { root.card = null; return }
        if (what === "job_edit") { root.card = null; root.expanded = true; root.showJobs = true; return }
        client.write(JSON.stringify({ cmd: "card", what: what, arg: arg }) + "\n")
        cardFade.restart()
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    // owner 2026-12-21: no state left up after its time: 4-10 s to read, a question 15 s
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; const ms = Math.max(4000, Math.min(10000, 1500 + w * 300)); return /\?\s*$/.test(String(t || "")) ? Math.max(ms, 15000) : ms }
    function trayFadeMsForTests() { return trayFade.interval }
    function fadeTray() { trayFade.interval = root.briefMs > 0 ? root.briefMs : readMs(root.errorText || root.sayText); root.briefMs = 0; trayFade.restart() }
    // A reply that has had its time is spent: it must not come back when something else (a card, a pause) raises the tray again.
    // busy when it fires: check again shortly (it used to stop for good, and the reply stayed up until the next command)
    Timer { id: trayFade; interval: 6000; onTriggered: if (bloomStage.pillHovered || root.busy || root.confirm || root.reviewLive) { interval = 1500; restart() } else { root.trayShown = false; root.sayText = ""; root.errorText = ""; foldTimer.restart() } }
    // something from the feedback layer is still on screen: a failure, a receipt, a notice, a run state: the bar stays
    readonly property bool feedbackBusy: feedback.failure !== null || notice.visible || (receiptSlot.visible && receiptCard.relevant && !receiptCard.parked)
                                         || ["stopped", "finished-verified", "finished-unverified", "queued", "heard-miss", "heard-ignored"].indexOf(feedback.runState) >= 0
    // The bar folds back to the orb: 4 s after a task ends in the orb-only look, 9 s when nothing was done.
    function foldState() {
        return { expanded: root.expanded, busy: root.busy, listening: root.listening, transcribing: root.transcribing,
                 inputFocus: input.activeFocus, inputDrafted: input.text !== "",
                 // the jobs list and the quick palette count as an open panel; the wizard, a repo flow, the app list and a feedback
                 // notice count as a pinned card: any of them keeps the bar open
                 settingsOpen: root.showSettings || root.showJobs || paletteModel.open || root.showPhone || root.phonePair !== null,
                 card: root.card !== null || wizard.open || repoStack.modal || repoStack.showApps || root.feedbackBusy,
                 confirm: root.confirm !== null,
                 review: root.review !== null, reviewSuggest: root.reviewSuggest !== null,
                 trayHasText: root.trayShown && (root.sayText !== "" || root.errorText !== "") }
    }
    function armFold(ms) { foldTimer.interval = root.heroOn ? ms : 9000; foldTimer.restart() }
    Timer { id: foldTimer; interval: 9000; onTriggered: if (HL.mayCollapse(root.foldState())) { root.expanded = false; root.showSettings = false } }
    onBusyChanged: { if (busy) { showSettings = false; trayShown = true; trayFade.stop(); foldTimer.stop() } else { lastBusyEnd = Date.now(); fadeTray(); armFold(4000) } }
    onCardChanged: if (card === null && heroOn) armFold(4000)
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: {
        if (!expanded) { showSettings = false; showJobs = false; showPhone = false }
        if (expanded && !busy) armFold(9000)
        barReport.restart()
    }

    readonly property bool barShown: expanded

    property real lastBusyEnd: 0            // a task just ended
    // Click away folds the typing pill: the stage emits intent "dismiss" for Esc.

    // ================================================================ bloom: the one look
    // The whole interface is the orb (shell/bloom): one full-screen click-through overlay per home screen. The stage draws
    // the orb, its pills, the menu and the typing field; this file only feeds it (ui.*) and answers its intents (bloomIntent).
    LinuxHost { id: bloomHost; ui: root; win: bloomWin }
    PanelWindow {
        id: bloomWin
        objectName: "bloomWin"
        screen: root.homeScreen
        anchors { top: true; bottom: true; left: true; right: true }
        readonly property real sw: screen ? screen.width : 1920
        readonly property real sh: screen ? screen.height : 1080
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus-bloom"
        WlrLayershell.keyboardFocus: bloomHost.keyboardExclusive ? WlrKeyboardFocus.Exclusive
                                   : bloomHost.keyboardWanted || repoStack.wantsKeys || walletHostObj.wantsKeys || premiereHostObj.shown ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        // Clickable: the orb's ellipse, the pill, and (while the menu is open) the whole screen so a click away closes it.
        mask: Region {
            Region { shape: bloomStage.menuOpen ? RegionShape.Rect : RegionShape.Ellipse; item: bloomHost.hitItems.length > 0 ? bloomHost.hitItems[0] : null }
            Region { item: bloomHost.hitItems.length > 1 ? bloomHost.hitItems[1] : null }
            Region { item: bloomHost.hitItems.length > 2 ? bloomHost.hitItems[2] : null }
            Region { item: bloomHost.hitItems.length > 3 ? bloomHost.hitItems[3] : null }
            Region { item: bloomHost.hitItems.length > 4 ? bloomHost.hitItems[4] : null }
            Region { item: bloomHost.hitItems.length > 5 ? bloomHost.hitItems[5] : null }
            Region { item: bloomHost.hitItems.length > 6 ? bloomHost.hitItems[6] : null }
            Region { item: bloomHost.hitItems.length > 7 ? bloomHost.hitItems[7] : null }
        }
        BloomStage {
            id: bloomStage
            anchors.fill: parent
            ui: root
            host: bloomHost
            idleFps: 30
        }
    }

    // ---- cards that bloom does not draw yet (wallet, Premiere, grants, setup wizard, repo plan, loops, undo receipt ...).
    // They stack above the orb in their own small click-through window and keep working as before.
    PanelWindow {
        id: extraWin
        objectName: "extraWin"
        screen: root.homeScreen
        visible: root.extraHit.length > 0
        // Above the orb, or below it when the orb is in the top half (windows/bar.qml does the same): the column never runs off the screen.
        readonly property real sw: screen ? screen.width : 1920
        readonly property real sh: screen ? screen.height : 1080
        readonly property real orbMidY: root.orbCY < 0 ? sh - 96 - bloomStage.orbD / 2 : root.orbCY
        readonly property real orbTop: orbMidY - bloomStage.orbD / 2
        readonly property bool below: orbMidY < sh / 2
        anchors { bottom: !below; top: below; left: true }
        implicitWidth: 640
        implicitHeight: Math.max(1, Math.min(sh - 40, extraCol.implicitHeight))
        margins { left: Math.max(0, Math.min(sw - 640, (root.orbCX < 0 ? sw / 2 : root.orbCX) - 320)); bottom: Math.max(8, sh - orbTop + 16); top: Math.max(8, Math.min(sh - implicitHeight - 8, orbTop + bloomStage.orbD + 16)) }
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus"
        WlrLayershell.keyboardFocus: (repoStack.wantsKeys || wizard.open || premiereHostObj.shown) ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        mask: Region {
            Region { item: root.extraHit.length > 0 ? root.extraHit[0] : null }
            Region { item: root.extraHit.length > 1 ? root.extraHit[1] : null }
            Region { item: root.extraHit.length > 2 ? root.extraHit[2] : null }
            Region { item: root.extraHit.length > 3 ? root.extraHit[3] : null }
            Region { item: root.extraHit.length > 4 ? root.extraHit[4] : null }
            Region { item: root.extraHit.length > 5 ? root.extraHit[5] : null }
            Region { item: root.extraHit.length > 6 ? root.extraHit[6] : null }
            Region { item: root.extraHit.length > 7 ? root.extraHit[7] : null }
            Region { item: root.extraHit.length > 8 ? root.extraHit[8] : null }
            Region { item: root.extraHit.length > 9 ? root.extraHit[9] : null }
            Region { item: root.extraHit.length > 10 ? root.extraHit[10] : null }
            Region { item: root.extraHit.length > 11 ? root.extraHit[11] : null }
            Region { item: root.extraHit.length > 12 ? root.extraHit[12] : null }
            Region { item: root.extraHit.length > 13 ? root.extraHit[13] : null }
            Region { item: root.extraHit.length > 14 ? root.extraHit[14] : null }
            Region { item: root.extraHit.length > 15 ? root.extraHit[15] : null }
            Region { item: root.extraHit.length > 16 ? root.extraHit[16] : null }
            Region { item: root.extraHit.length > 17 ? root.extraHit[17] : null }
            Region { item: root.extraHit.length > 18 ? root.extraHit[18] : null }
        }
        ColumnLayout {
            id: extraCol
            anchors.bottom: extraWin.below ? undefined : parent.bottom
            anchors.top: extraWin.below ? parent.top : undefined
            width: 640
            spacing: 10

            UI.PremiereHost { id: premiereHostObj; ui: root;  }   // shows only while Premiere is the active app

            PhoneDevices {
                id: phoneDevicesCard
                ui: root
                visible: root.expanded && root.showPhone && root.phonePair === null
            }

            GrantsCard {
                id: grantsCard
                ui: root
                visible: false      // drawn by the orb's pill now (bloom/cards_beats.js "folder-access")
            }

            ColumnLayout {  // the "test my setup" result (the first-run checklist is now the onboarding wizard)
                id: diagnoseBox
                Layout.fillWidth: true; spacing: 10
                visible: false      // drawn by the orb's pill now (bloom/cards_beats.js "diagnose")
                DiagnoseCard { id: diagnoseCard; ui: root }
            }

            MicCard {
                id: micCard
                ui: root
                visible: false      // drawn by the orb's pill now (bloom/screen_beats.js "microphone-setup")
            }

            // ---- what went wrong, in plain words, with one fix (replaces the raw error line)

            GoalPill {
                id: goalPill
                ui: root
                bloom: true
            }


            ProfileChip {   // old-look mode strip: not part of bloom (a profile change shows as a toast from the orb)
                id: profileChip
                ui: root
                visible: false      // the switch is a toast now (bloom/cards_Layer.qml); Settings > Profiles picks one
            }

            RepoStack {
                id: repoStack
                ui: root
                bloom: true
            }

            // Setup: the first-run wizard, and the small "Finish setting up" nudge (replaces SetupCard).
            UI.OnboardingWizard {
                id: wizard
                Layout.fillWidth: true
                ob: onboard.live.onboarding || ({})
                setup: onboard.live.setup || root.setup || ({})
                live: onboard.live
                osName: "linux"
                busy: root.busy
                opacity: 0                // never drawn: the orb says each step (bloom/onboarding-care); the screens keep running unseen
                Layout.maximumHeight: 0
                barExpanded: true         // there is no bar: the wizard runs unseen and the orb says each step
                tourAfterSetup: false     // the tour is not part of the bloom setup: "All set" closes it
                suppress: root.busy || root.confirm !== null || root.showSettings
                // leave room for a result card or the task tray when a sample command runs inside the wizard
                maxCardHeight: 430
                onSend: (cmd, payload) => onboard.send(cmd, payload)
                onOpenSettings: id => settingsApp.open(id)      // the tour's "Set up"
            }

            Item {   // what is running (keep scrolling, skipping ads...) with a stop button, always visible
                id: loopSlot
                Layout.alignment: Qt.AlignHCenter
                visible: false      // drawn by the orb's "A repeating task" pill, one loop or several (bloom/design0_beats.js)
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
                visible: false          // what Nimbus heard and did is a toast now (bloom/modes-notices: loopNotice)
                note: root.loopNote
                event: root.loopEvent
                running: root.loopList.length > 0
                theme: ({ cyan: root.cyan, violet: root.violet, ink: root.ink, dim: root.dim, danger: root.danger })
                Layout.alignment: Qt.AlignHCenter
            }

            // ---- what changed and whether it was confirmed (Undo while it can be)
            Item {
                id: receiptSlot
                visible: false       // an unconfirmed or queued run is a toast, a change is the Done pill (bloom/modes-notices, design0_beats.js)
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
                voiceNote: null         // the voice process notes and the speech heard while busy are toasts now (bloom/modes-notices)
                busyNote: ""
                visible: false
                onFixRequested: id => root.noticeFix(id)
            }


        }
    }

    // Tell the daemon where the bar's visible parts are, so its screenshots hide only those (layout points).
    Timer { id: barReport; interval: 120; onTriggered: root.reportBar() }
    function reportBar() {
        if (!bloomWin.screen || !client.running) return
        const ox = bloomWin.screen.x, oy = bloomWin.screen.y
        const rects = []
        const add = (it) => {
            if (!it || !(it.width > 0)) return
            const p = it.mapToItem(null, 0, 0)
            rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + p.y), w: Math.round(it.width), h: Math.round(it.height) })
        }
        const c = bloomStage.orbCenter, d = bloomStage.orbD * 1.75
        rects.push({ x: Math.round(ox + c.x - d / 2), y: Math.round(oy + c.y - d / 2), w: Math.round(d), h: Math.round(d) })
        add(bloomStage.pillItem.hitBox)
        for (const it of root.extraHit) { const q = it.mapToItem(null, 0, 0); const e = extraWin; rects.push({ x: Math.round(ox + e.margins.left + q.x), y: Math.round(oy + (e.below ? e.margins.top : e.sh - e.margins.bottom - e.height) + q.y), w: Math.round(it.width), h: Math.round(it.height) }) }
        client.write(JSON.stringify({ cmd: "bar", rects: rects }) + "\n")
    }
    Connections {
        target: bloomStage
        function onOrbCenterChanged() { barReport.restart() }
        function onBeatEntered() { barReport.restart() }
    }
    onExtraHitChanged: barReport.restart()
    onOrbCXChanged: barReport.restart()
    onOrbSizeChanged: barReport.restart()

    function setAlwaysOn(on) {
        root.alwaysOn = on
        saveSettings()
        voice.write(on && !root.profilePtt ? "auto on\n" : "auto off\n")
    }

    function modelLabel() {
        const m = root.models.find(m => m[0] === root.model)
        return m ? m[2] : root.model
    }

    component Elevation: RectangularShadow {
        property Item target
        property int level: 2
        anchors.fill: target
        radius: target ? target.radius : 0
        color: Qt.rgba(0, 0, 0, 0.30)
        blur: [0, 3, 6, 10][level]
        spread: 0
        offset.y: [0, 1, 2, 3][level]
    }

    // The Nimbus orb: her face in a circle. Breathes when idle; a cyan ring swells with your voice; a violet arc spins
    // while she works.
    component CloudOrb: Item {
        id: co
        property real size: 44
        property bool big: false
        width: size; height: size
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: root.expanded ? "Nimbus, press Enter to fold the bar" : "Nimbus, press Enter to open the bar"
        Keys.onReturnPressed: root.toggle()
        Keys.onSpacePressed: root.toggle()
        Rectangle {
            visible: co.activeFocus; anchors.centerIn: parent; width: parent.width + 6; height: width; radius: width / 2
            color: "transparent"; border.width: root.hc ? 4 : 2; border.color: root.ink
        }
        readonly property real voice: Math.min(1, root.level * 1.8)
        // glow behind the face
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 10 + 10 * co.voice; height: width; radius: width / 2
            color: "transparent"
            border.color: root.cyan; border.width: 2
            opacity: root.listening || root.hearing ? 0.35 + 0.65 * co.voice : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
            Behavior on width { NumberAnimation { duration: 90 } }
        }
        // the arc animation takes over the disc while Nimbus is doing something; the face returns when idle
        readonly property bool arcOn: arc.scene !== "ready" && arc.scene !== "paired" && arc.scene !== "dormant"
        // Follow-up window: Nimbus is listening for a reply without the wake word. A calm pulsing ring until it runs out.
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 14; height: width; radius: width / 2
            color: "transparent"; border.color: root.cyan; border.width: 2
            visible: opacity > 0
            opacity: root.followUp && !root.listening && !root.hearing ? ringPulse.v : 0
            Behavior on opacity { NumberAnimation { duration: 180 } }
            QtObject { id: ringPulse; property real v: 0.35
                SequentialAnimation on v { loops: Animation.Infinite; running: root.followUp
                    NumberAnimation { from: 0.35; to: 0.95; duration: 700; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.95; to: 0.35; duration: 700; easing.type: Easing.InOutSine } } }
        }
        ClippingRectangle {
            id: face
            anchors.centerIn: parent
            width: co.size; height: co.size; radius: co.size / 2
            color: root.hc ? "#000000" : "#0b1020"
            border.color: root.listening ? root.cyan : Qt.rgba(1, 1, 1, 0.18); border.width: 1
            scale: 1 + breathe.v
            QtObject { id: breathe; property real v: 0
                SequentialAnimation on v { loops: Animation.Infinite; running: co.visible && !root.calm && !root.idleHidden
                    NumberAnimation { from: 0; to: 0.025; duration: 1800; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.025; to: 0; duration: 1800; easing.type: Easing.InOutSine } } }
            ArcView {
                anchors.fill: parent
                z: 1
                preset: "orb"
                faceColor: root.hc ? "#000000" : "#0b1020"
                visible: opacity > 0.01
                opacity: co.arcOn ? 1 : 0
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                animate: co.arcOn
                showFace: true
                reducedMotion: root.reducedMotion
                scene: arc.scene; seq: arc.seq
                micLevel: arc.micLevel; speakLevel: arc.speakLevel
                aimX: arc.aimX; aimY: arc.aimY; scrollDir: arc.scrollDir; keyCount: arc.keyCount
                progress: arc.progress; muted: arc.muted
            }
            Image {
                opacity: co.arcOn ? 0 : 1
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                anchors.fill: parent
                source: root.lk("avatarUrl", "") !== "" ? root.lk("avatarUrl", "") : Qt.resolvedUrl("assets/avatar.png")
                fillMode: Image.PreserveAspectCrop
                smooth: true; mipmap: true
                sourceSize: Qt.size(256, 256)
            }
        }
        // the listener's state as a small dot on her shoulder (colours as in ListenChip)
        Rectangle {
            visible: root.lstate !== "listening" && root.lstate !== "loading"
            x: co.size - 11; y: co.size - 11; width: 9; height: 9; radius: 4.5
            color: ({ hearing: "#83e4fa", thinking: "#bdaaff", working: "#bdaaff", followup: "#8df0b4", speaking: "#ffd479",
                      muted: "#ff899c", privacy: "#ff899c", call: "#ff899c", paused: "#ff899c", recovering: "#ffd479",
                      enrolling: "#ffd479", ptt: "#b0b4ce" })[root.lstate] || "#5fb8cc"
            border.color: "#0b1020"; border.width: 1.5
        }
        // working: a violet arc spinning around her
        Shape {
            visible: root.busy && !co.arcOn
            anchors.centerIn: parent
            width: co.size + 8; height: width
            layer.enabled: root.busy; layer.samples: 4
            RotationAnimation on rotation { running: root.busy; loops: Animation.Infinite; from: 0; to: 360; duration: 1100 }
            ShapePath {
                strokeWidth: 2.5; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                strokeColor: root.violet
                PathAngleArc { centerX: (co.size + 8) / 2; centerY: (co.size + 8) / 2; radiusX: (co.size + 8) / 2 - 1.5; radiusY: radiusX; startAngle: 0; sweepAngle: 120 }
            }
        }
    }
}
