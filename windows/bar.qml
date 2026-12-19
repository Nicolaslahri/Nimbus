// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// A separate overlay window draws annotations and the cursor guide.
import QtQuick
import QtQuick.Layouts
import "../shell/arc"
import "ui" as UI
import "ui/OnboardingWizard" as OB


Item {
    id: root

    // ---- settings (persisted by the bridge)
    property string mode: "drive"            // "dry-run" | "drive" (Drive just works: OS permissions are asked when a feature first needs them)
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property string askBefore: "extreme"     // "extreme" (default, only extreme things ask) | "more"
    property var setup: null
    property bool setupHidden: false         // old setup-card flag, kept so saved settings round-trip
    // ---- onboarding (the wizard lives in shell/ui/OnboardingWizard.qml; this file only hosts it)
    property var ob: null                    // latest `onboarding` object from the daemon {phase, current, steps[], ...}
    readonly property var live: obRouter.live  // last payload per event name, for the wizard's steps (live.mic_level ...)
    readonly property bool wizardOpen: wizardHost.item ? wizardHost.item.open : false
    property bool startHandled: false        // the automatic first-run open was decided
    property bool settingsOpen: false
    property string settingsSection: ""
    property var hotkeyFailures: []          // [{combo, ok:false, conflict_with, alternative, action}]: shown until fixed
    // The microphone stays closed until the user has said yes in the mic step (or already used Nimbus before).
    property bool micConsent: false
    property bool bridgeUp: false
    // [id, icon, name]; the daemon sends the full list when it starts
    property var models: [["claude-sonnet-5-5", "", "Sonnet 5.5"], ["claude-opus-5-5", "", "Opus 5.5"], ["claude-haiku-5-5", "", "Haiku 5.5"]]
    property bool expanded: false
    property bool showSettings: false
    property int page: 0
    readonly property var input: composer.field
    readonly property var repo: repoStack   // the "set up a repo" cards; RepoJobCard reads results through this
    readonly property bool showResults: !settingsCard.visible && !confirm && !reviewLive && !repoStack.modal
    onShowSettingsChanged: if (!showSettings) foldTimer.restart()
    onListeningChanged: if (listening) showSettings = false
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
        toVoice(on ? "auto on" : "auto off")
        saveSettings()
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
    property string keyMsg: ""
    property string connectMsg: ""

    property var jobs: ({})
    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool voiceReady: false
    property bool transcribing: false
    property bool hearing: false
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
    property var card: null
    property bool trayShown: true
    property real lastEsc: 0
    property real talkAt: 0

    // ---- look: the shared Theme tokens (shell/ui/Theme.qml); the older cards read these through `ui`
    readonly property string sans: UI.Type.sans
    readonly property color glass: UI.Theme.surface
    readonly property color glassHi: UI.Theme.surfaceRaised
    readonly property color hairline: UI.Theme.stroke
    readonly property color cyan: UI.Theme.accent
    readonly property color violet: "#bdaaff"
    readonly property color ink: UI.Theme.text
    // the older cards' surfaces and washes, from the scheme (the light scheme must not leave light text on a light card)
    readonly property color cardTop: UI.Theme.surfaceRaised
    readonly property color cardBottom: UI.Theme.surfaceBase
    readonly property color cardSolid: UI.Theme.surfaceBase
    readonly property color field: UI.Theme.surfaceInput
    readonly property color chipOff: UI.Theme.strokeStrong
    readonly property color onCyan: UI.Theme.textOnAccent
    readonly property color wash: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(0, 0, 0, 0.05)
    readonly property color washLine: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.08) : Qt.rgba(0, 0, 0, 0.09)
    readonly property color tickOff: UI.Theme.dark ? Qt.rgba(1, 1, 1, 0.25) : Qt.rgba(0, 0, 0, 0.2)
    readonly property color warn: UI.Theme.warning
    readonly property color dim: UI.Theme.textDim
    readonly property color danger: UI.Theme.danger

    // Steps of the running task, in the shape UI.TaskTray wants: {id, label, status, elapsed, detail, error}
    property var stepArr: []
    readonly property string barStatus: {
        if (errorText !== "" && !busy) return "error"
        if (confirm) return "awaiting"
        if (listening) return hearing ? "hearing" : "listening"
        if (transcribing) return "transcribing"
        if (busy) return stepArr.length > 0 ? "acting" : "thinking"
        return "idle"
    }
    function setStep(i, patch) {
        const a = stepArr.slice()
        a[i] = Object.assign({}, a[i], patch)
        stepArr = a
    }

    ListModel { id: steps }   // {cid, label, st: queued|running|ok|fail|skip, detail}
    // arc animation (shared with the Linux shell): the controller reads the same state names
    property alias stepsModel: steps
    property bool quiet: false
    property bool reducedMotion: false
    readonly property bool reconnecting: false
    ArcController { id: arc; ui: root }
    readonly property var arcCtl: arc

    // Running things (timers, reminders, now playing) stay on screen as small chips after their card has gone,
    // like the Linux bar's island. {key, kind, json}
    ListModel { id: liveItems }
    property real nowS: Date.now() / 1000
    function liveHas(key) { for (let i = 0; i < liveItems.count; i++) if (liveItems.get(i).key === key) return true; return false }
    function liveUpsert(d) {
        const j = JSON.stringify(d)
        for (let i = 0; i < liveItems.count; i++) if (liveItems.get(i).key === d.id) { liveItems.setProperty(i, "json", j); return }
        liveItems.append({ key: d.id, kind: d.type, json: j })
    }
    function liveRemove(key) {
        for (let i = liveItems.count - 1; i >= 0; i--) if (key ? liveItems.get(i).key === key : liveItems.get(i).kind !== "job") liveItems.remove(i)
    }
    function isLive(c) { return !!c && (c.type === "timer" || c.type === "reminder" || c.type === "media") }
    function clock(s) {
        s = Math.max(0, Math.round(s))
        const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60
        return (h > 0 ? h + ":" + (m < 10 ? "0" : "") : "") + m + ":" + (x < 10 ? "0" : "") + x
    }
    function liveText(json, now) {
        let x
        try { x = JSON.parse(json) } catch (e) { return "" }
        if (x.type === "timer") return (x.label || "Timer") + " · " + clock(x.ends - now)
        if (x.type === "reminder") return (x.label || "Reminder") + " · in " + clock(x.at - now)
        if (x.type === "media") return x.title || "Now playing"
        return x.label || ""
    }
    // timers and reminders whose time has passed leave (the daemon rings them); now playing is refreshed
    Timer {
        running: liveItems.count > 0; interval: 1000; repeat: true
        property int n: 0
        onTriggered: {
            root.nowS = Date.now() / 1000
            for (let i = liveItems.count - 1; i >= 0; i--) {
                const x = JSON.parse(liveItems.get(i).json)
                if ((x.type === "timer" && x.ends < root.nowS - 2) || (x.type === "reminder" && x.at < root.nowS - 2)) liveItems.remove(i)
            }
            if (++n % 4 === 0 && root.liveHas("media")) root.toClient({ cmd: "card", what: "media_poll" })
        }
    }

    // ---------------------------------------------------------------- bridge
    Connections {
        target: bridge
        function onClient(line) { root.onClient(line) }
        function onVoice(line) { root.onVoice(line) }
        function onToggled() { root.toggle() }
        function onTalkPressed() { root.talkDown() }
        function onShown() { if (root.expanded && !root.busy) composer.focusInput() }
        function onOpenWizard(step) { root.openWizard(step) }
        function onOpenSettings(section) { root.openSettings(section) }
    }

    Component.onCompleted: {
        try {   // the Windows look: accent, text scale, transparency and high contrast follow the system
            const t = JSON.parse(bridge.themeInfo())
            if (t.accent) UI.Theme.accentOS = t.accent
            if (t.textScale) UI.Type.scale = t.textScale
            if (t.reduceTransparency !== undefined) UI.Theme.reduceTransparency = t.reduceTransparency
            if (t.highContrast !== undefined) UI.Theme.osHighContrast = t.highContrast
        } catch (e) {}
        try {
            const s = JSON.parse(bridge.loadSettings())
            root.mode = s.mode === "dry-run" ? "dry-run" : "drive"
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.quiet = s.quiet === true
            root.reducedMotion = s.reducedMotion === true
            root.askBefore = (s.askBefore === "more" || (s.askBefore === undefined && s.askDeletes === true)) ? "more" : "extreme"
            root.setupHidden = s.setupHidden === true
            // An explicit answer wins. A settings file from before onboarding, with the mic on and no installer
            // hand-off file next to it, is someone who already uses Nimbus: they keep what they had.
            const fresh = Object.keys(JSON.parse(bridge.firstRunInfo())).length > 0
            root.micConsent = s.micConsent !== undefined ? s.micConsent === true : (!fresh && s.v >= 2 && s.alwaysOn === true)
        } catch (e) {}
        try { root.hotkeyFailures = JSON.parse(bridge.hotkeyState()).failed || [] } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, mode: root.mode, model: root.model,
                                            alwaysOn: root.alwaysOn, askBefore: root.askBefore, quiet: root.quiet, reducedMotion: root.reducedMotion,
                                            setupHidden: root.setupHidden, micConsent: root.micConsent }))
    }

    function toClient(o) { bridge.send(JSON.stringify(o)) }
    function toVoice(s) { bridge.voiceSend(s) }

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
            ob: root.ob || ({}), tips: root.live.tips || null,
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

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (sheet.shown) return
        if (root.wizardOpen) return            // the wizard asks "Finish later?" itself
        if (root.settingsOpen) { root.closeSettings(); return }
        if (root.reviewLive) { root.reviewAnswer("cancel"); return }     // one Esc ends the pause; two still stop the task
        if (settingsCard.enabled) { settingsCard.close(); return }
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

    function setMode(m) {
        if (root.busy) return
        root.mode = m
        saveSettings()
    }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        steps.clear()
        root.stepArr = []
        root.card = null
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        toClient({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_before: root.askBefore })
    }

    function finishRun(st) {
        root.busy = false
        root.confirm = null
        root.review = null
        reviewGuard.stop(); reviewClear.stop()
        root.status = st
        const a = stepArr.map(x => (x.status === "running" || x.status === "queued")
                                   ? Object.assign({}, x, { status: st.startsWith("Done") ? "done" : "skipped" }) : x)
        stepArr = a
        if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
    }

    function findStep(cid) {
        for (let i = 0; i < stepArr.length; i++) if (stepArr[i].id === cid) return i
        return -1
    }

    // ---------------------------------------------------------------- events from nimbusd.py
    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        const d = o.data
        if (repoStack.handle(o.ev, d)) return   // repo setup: questions, installed apps
        root.routeLive(o.ev, d)
        if (o.ev === undefined && o.error) {      // a message from bar.py itself (the agent or voice process would not start)
            root.errorText = o.error
        } else if (o.ev === "onboarding") {
            root.setOb(d)
        } else if (o.ev === "hotkey_result") {
            root.noteHotkey(d)
        } else if (o.ev === "open_discover") {   // "What can you do?" by voice
            root.openSettings("discover")
        } else if (o.ev === "status") {
            root.status = d
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "say") {
            root.sayText = d
        } else if (o.ev === "job") {
            const fresh = !root.jobs[d.id]
            const rows = Object.assign({}, root.jobs)
            if (d.state === "removed") delete rows[d.id]
            else rows[d.id] = d
            root.jobs = rows
            const current = root.card && root.card.id === d.id
            if (d.state === "removed") { if (current) root.card = null; return }
            const approving = !root.card && d.state === "queued" && d.index === 3
            if (current || fresh || approving || (!root.card && !root.busy && ["preview","failed","done"].includes(d.state))) {
                root.card = d
                cardFade.stop()
                if (fresh || d.state === "preview") root.expanded = true
            }
        } else if (o.ev === "card") {
            if (d.type === "cancelled") { if (root.card && (!d.id || root.card.id === d.id)) root.card = null; root.liveRemove(d.id || ""); return }
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            if (d.type === "ring") root.liveRemove(d.id)
            if (root.isLive(d)) root.liveUpsert(d)
            if (d.quiet) return                       // an update for the chips only
            root.card = d
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : d.type === "actions" ? 30000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            const a = stepArr.map(x => x.status === "running" ? Object.assign({}, x, { status: "done" }) : x)
            a.push({ id: d.id, label: d.label, status: "running", elapsed: 0, detail: "", error: "" })
            stepArr = a
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                setStep(i, d.ok ? { status: "done" } : { status: "failed", error: d.error || "" })
            }
        } else if (o.ev === "voice") {      // a line for the listener (speaking / task state / mute ...)
            if (d.line) toVoice(d.line)
        } else if (o.ev === "heard") {
            if (d.listener) return          // "stop listening for 10 minutes" and friends: already handled
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "debug") {
            root.showSettings = false
            root.expanded = true
            root.sayText = d.error ? "Debug report failed: " + d.error : "Debug report saved: " + d.path
        } else if (o.ev === "connected") {
            root.connectMsg = d.ok ? "Added: " + d.models + " model" + (d.models === 1 ? "" : "s") + " now in the list" : d.error
        } else if (o.ev === "keys") {
            root.keys = d || []
        } else if (o.ev === "apikey") {
            root.keyMsg = d.ok ? (d.removed ? "Removed." + (d.note || "") : "Saved: " + d.models + " " + d.name + " model" + (d.models === 1 ? "" : "s") + " now in the list")
                               : d.error
        } else if (o.ev === "models") {
            if (d.models && d.models.length) { root.models = d.models; root.fitModel() }
        } else if (o.ev === "camera") {
            root.camera = d; root.cameraSeen = Date.now()
        } else if (o.ev === "gesture") {
            root.gesture = d
        } else if (o.ev === "confirm_done") {
            if (root.confirm && root.confirm.id === d.id) root.confirm = null   // answered by a hand gesture
        } else if (o.ev === "camera_settings") {
            root.cameraSettings = d
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "bridge") {
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
        } else if (o.ev === "ready") {
            if (d && d.models && d.models.length) { root.models = d.models; root.fitModel() }
            if (d && d.setup) root.setup = d.setup
            if (d && d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d && d.keys) root.keys = d.keys
            if (d && d.onboarding) root.setOb(d.onboarding)
        } else if (o.ev === "confirm") {
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.countdown_s || 60)), t0: Date.now() }
            root.expanded = true
        } else if (o.ev === "review") {
            root.startReview(d)
        } else if (o.ev === "review_end") {
            root.endReview(d)
        } else if (o.ev === "review_settings") {
            root.reviewSettings = root.cleanReviewSettings(d)
        } else if (o.ev === "review_suggest") {
            if (d && d.id && d.text) { root.reviewSuggest = d; suggestFade.restart() }
        } else if (o.ev === "exit") {
            if (!d.ok && d.error) root.errorText = d.error
            root.finishRun(d.ok ? "Done" + (d.ms ? " · " + (d.ms / 1000).toFixed(1) + " s" : "") : "")
        }
        // draw: windows/overlay.qml; snap: the bar is hidden from screen capture, so there is nothing to report
    }

    function answer(ok) {
        if (!root.confirm) return
        toClient({ cmd: "confirm", id: root.confirm.id, ok: ok })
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
        toClient({ cmd: "card", what: what, arg: arg })
        cardFade.restart()
    }

    // ---------------------------------------------------------------- events from voice/listen.py
    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (obRouter.voiceLine(line)) { if (o.ev === "voice_status") return }   // level lines go on: the orb moves too
        else if (o.ev === "mic_error") { obRouter._put("mic_error", o); return }
        if (o.ready === false) { root.voiceReady = false; root.transcribing = false }   // the speech side exited; bar.py restarts it
        if (o.ready) {
            root.voiceReady = true
            if (root.alwaysOn && root.micConsent) toVoice("auto on")
            root.status = root.alwaysOn && root.micConsent ? "Ready: just say “Nimbus, …”" : "Ready: Ctrl+Alt+Space to talk"
            heardClear.interval = 6000; heardClear.restart()
        }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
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
        if (o.error) { root.transcribing = false; root.listening = false; root.errorText = o.error }
        if (o.final !== undefined) {
            root.transcribing = false
            const t = o.final.trim()
            root.partial = t
            if (t === "") { root.status = "Didn't catch that"; return }
            root.send(t)
        }
    }

    // Tap to start, tap again to send.
    function talkDown() {
        root.expanded = true
        if (root.lstate === "muted") toVoice("unmute")   // pressing the key always brings the listener back
        if (root.transcribing) return
        if (root.listening) { toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"; return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        toVoice("start")
        root.status = "Listening…"
    }

    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status.startsWith("Ready") || root.status === "Listening…" || root.status.startsWith("Say ") || root.status.startsWith("Got it") || root.status.startsWith("Done.") || root.status.startsWith("Could not learn") || root.status.startsWith("Voice learning")) root.status = "" }
    Timer {
        id: cardFade; interval: 14000
        onTriggered: if (resultCard.hovered) restart(); else root.card = null
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (bubble.paused) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    Timer { id: foldTimer; interval: 9000
        onTriggered: if (!(root.trayShown && (root.sayText !== "" || root.errorText !== "")) && !root.showSettings && !root.wizardOpen && !root.settingsOpen && !root.card && !root.busy && !root.listening && !root.confirm && !root.reviewLive && !root.reviewSuggest && !repoStack.modal && !repoStack.showApps && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
    onBusyChanged: {
        if (busy) { showSettings = false; trayShown = true; trayFade.stop(); foldTimer.stop() }
        else { fadeTray(); foldTimer.restart(); if (expanded) Qt.callLater(() => input.forceActiveFocus()) }
    }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: { if (!expanded) showSettings = false; else if (!busy) foldTimer.restart() }

    // The window is a fixed size and click-through everywhere except these rectangles (see bar.py setMask).
    Timer {
        id: maskTimer
        interval: 100; repeat: true; running: true
        property string last: ""
        onTriggered: {
            const rects = []
            for (const it of [orbOnly, wizardHost, settingsHost, liveStrip, repoStack, jobStrip, cardSlot, bubble, settingsCard, reviewPill, suggestCard, composer, sheet]) {
                if (!it.visible || it.width <= 0 || it.height <= 0) continue
                const p = it.mapToItem(root, 0, 0)
                rects.push([Math.round(p.x), Math.round(p.y), Math.round(it.width), Math.round(it.height)])
            }
            const s = JSON.stringify(rects)
            if (s !== last) { last = s; bridge.setMask(s) }
        }
    }

    // ---------------------------------------------------------------- pieces
    // The orb: Nimbus's face in a circle; a cyan ring swells with your voice, a violet arc spins while she works.
    component Orb: Item {
        id: co
        property real size: 44
        readonly property real voice: Math.min(1, root.level * 1.8)
        readonly property bool arcOn: arc.scene !== "ready" && arc.scene !== "paired" && arc.scene !== "dormant"
        width: size + 12; height: size + 12
        Rectangle {
            anchors.centerIn: parent
            width: co.size + 8 + 10 * co.voice; height: width; radius: width / 2
            color: "transparent"; border.color: root.cyan; border.width: 2
            opacity: root.listening || root.hearing ? 0.35 + 0.65 * co.voice : 0
            Behavior on opacity { NumberAnimation { duration: 120 } }
            Behavior on width { NumberAnimation { duration: 90 } }
        }
        Item {
            id: face
            anchors.centerIn: parent
            width: co.size; height: co.size
            scale: 1 + breathe.v
            QtObject { id: breathe; property real v: 0
                SequentialAnimation on v { loops: Animation.Infinite; running: true
                    NumberAnimation { from: 0; to: 0.025; duration: 1800; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.025; to: 0; duration: 1800; easing.type: Easing.InOutSine } } }
            Rectangle { anchors.fill: parent; radius: width / 2; color: "#0b1020"
                border.color: root.listening ? root.cyan : Qt.rgba(1, 1, 1, 0.18); border.width: 1 }
            // Clip once at high resolution, including on Qt's software renderer.
            Canvas {
                anchors.centerIn: parent
                width: 128; height: 128; scale: co.size / 128
                Component.onCompleted: loadImage(bridge.avatarUrl)
                onImageLoaded: requestPaint()
                onPaint: {
                    if (!isImageLoaded(bridge.avatarUrl)) return
                    const c = getContext("2d")
                    c.reset()
                    c.beginPath()
                    c.arc(64, 64, 64, 0, Math.PI * 2)
                    c.clip()
                    c.drawImage(bridge.avatarUrl, 0, 0, 128, 128)
                }
                opacity: co.arcOn ? 0 : 1
                Behavior on opacity { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
            }
            // the arc animation takes over the disc while Nimbus is doing something
            ArcView {
                anchors.fill: parent
                preset: "orb"; showFace: true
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
        width: 640
        spacing: 10

        // ---- the setup wizard (shell/ui/OnboardingWizard.qml), in the same column as the cards. It is always loaded: it
        // draws the wizard while it is open, the small "Finish setting up Nimbus" card when it was left early, and
        // nothing otherwise. It sits above the bar, so the orb and the bar stay where they are during setup.
        Loader {
            id: wizardHost
            objectName: "wizardHost"
            Layout.fillWidth: true
            Layout.preferredHeight: item && item.shown ? item.implicitHeight : 0
            visible: item !== null && item.shown
            source: "ui/OnboardingWizard.qml"
            onLoaded: {
                if (root.pendingWizard !== "") { const p = root.pendingWizard; root.pendingWizard = ""; root.openWizard(p === "full" ? "" : p) }
            }
            Binding { target: wizardHost.item; property: "ob"; value: root.ob || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "setup"; value: root.setup || ({}); when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "live"; value: root.live; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "osName"; value: "windows"; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "busy"; value: root.busy; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "barExpanded"; value: root.expanded; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "suppress"; value: root.confirm !== null || root.settingsOpen; when: wizardHost.item !== null }
            Binding { target: wizardHost.item; property: "maxCardHeight"; value: Math.max(300, root.height - 150); when: wizardHost.item !== null }
            Connections {
                target: wizardHost.item
                function onSend(cmd, payload) { root.fromWizard(cmd, payload) }
                function onOpened() { bridge.consumeFirstRun() }
                function onClosed(reason) { if (root.returnTo !== "") { const s = root.returnTo; root.returnTo = ""; root.openSettings(s) } else foldTimer.restart() }
            }
        }

        // Camera on: the same pill and card as the Linux island (shared files), in the bar's column.
        CameraDot {
            id: cameraPill
            ui: root
            open: cameraCard.visible
            Layout.alignment: Qt.AlignHCenter
            onActivated: cameraCard.shown = !cameraCard.shown
        }
        CameraCard {
            id: cameraCard
            property bool shown: false
            ui: root
            visible: shown && cameraPill.visible
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: 600
            Layout.preferredHeight: implicitHeight
            onDismissed: shown = false
        }

        GestureHud {
            ui: root
            pillHeight: 48
            Layout.alignment: Qt.AlignHCenter
        }
        RepoStack { id: repoStack; ui: root }

        // running timers, reminders and now playing (the Linux bar keeps these in its island)
        ListView {
            id: liveStrip
            visible: root.showResults && count > 0 && !settingsCard.visible
            Layout.alignment: Qt.AlignHCenter
            Layout.preferredWidth: Math.min(640, contentWidth + 12)
            implicitHeight: 34; orientation: ListView.Horizontal
            clip: true; spacing: 6
            Rectangle {
                anchors.fill: parent
                z: -1; radius: 12; color: root.glass
                border.color: root.hairline
            }
            model: liveItems
            delegate: NimbusButton {
                required property string json
                required property string key
                ui: root
                text: root.liveText(json, root.nowS)
                selected: !!root.card && root.card.id === key
                onClicked: {
                    if (selected) { root.card = null; return }
                    root.card = JSON.parse(json)
                    root.expanded = true
                    cardFade.restart()
                }
            }
        }
        ListView {
            id: jobStrip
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

        UI.TaskTray {
            id: bubble
            Layout.fillWidth: true
            visible: root.expanded && root.showResults && root.trayShown && (root.stepArr.length > 0 || root.busy || root.sayText !== "" || root.errorText !== "")
            title: root.partial
            steps: root.stepArr
            reply: root.sayText
            busy: root.busy
            error: root.errorText
            onStop: root.stop()
            onDismiss: { root.trayShown = false; root.sayText = ""; root.errorText = "" }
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

        // ---- the listener's state / "ignored: TV audio" peek (collapsed bar only; the open bar has its status line)
        ListenChip {
            ui: root
            visible: !root.expanded && text !== ""
            Layout.alignment: Qt.AlignHCenter
        }

        // ---- collapsed: just the orb
        Item {
            id: orbOnly
            visible: !root.expanded
            Layout.alignment: Qt.AlignHCenter
            implicitWidth: lone.width; implicitHeight: lone.height
            Orb { id: lone }
        }

        UI.BarShell {
            id: composer
            objectName: "composer"
            visible: root.expanded
            Layout.fillWidth: true
            status: root.barStatus
            level: root.level
            heard: root.listening || root.transcribing ? root.partial : ""
            reply: root.sayText
            mode: root.mode === "drive" ? "drive" : "dry"
            request: root.busy ? root.partial : ""
            dock: "bottom"
            panelOpen: settingsCard.enabled
            onRun: text => root.send(text)
            onStop: root.pressEsc()
            onToggleMode: root.setMode(root.mode === "drive" ? "dry-run" : "drive")
            onToggleListen: root.talkDown()
            onOpenSettings: root.showSettings = true
            onFolded: f => { if (f) root.expanded = false }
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

    // One confirmation surface for the daemon's `confirm` and for the Drive consent. It covers the window, so the
    // mask below opens the whole window while it shows.
    UI.ConfirmSheet {
        id: sheet
        anchors.fill: parent
        z: 100
        promptId: root.confirm ? root.confirm.id : ""
        risk: root.confirm ? (root.confirm.risk || "medium") : "medium"
        title: root.confirm ? qsTr("Allow this action?") : qsTr("Let Nimbus control this computer?")
        summary: root.confirm ? root.confirm.summary : qsTr("In Drive mode Nimbus clicks, types and opens things for you. Dry run only shows what it would do.")
        countdownS: root.confirm ? root.confirm.countdown : 0
        verb: root.confirm ? "" : qsTr("Allow Drive")
        shown: root.confirm !== null   // last: the sheet reads the fields above when it opens
        onDecide: (id, allow, scope) => {
            if (root.confirm) root.answer(allow)   // the only thing it asks now: the few extreme actions the daemon flags
        }
    }

    // Esc anywhere in the bar that no field took (the cards, the panel)
    Keys.onEscapePressed: root.pressEsc()
}
