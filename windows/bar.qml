// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// A separate overlay window draws annotations and the cursor guide.
import QtQuick
import QtQuick.Layouts
import "../shell/arc"
import "../shell/HeroLogic.js" as HL


Item {
    id: root

    // ---- settings (persisted by the bridge)
    property string mode: "drive"            // "dry-run" | "drive" (Drive asks for consent once, at the first task)
    property bool driveConsent: false
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: true      // always listening, like on Linux; off in settings
    property bool askDeletes: false
    property var setup: null
    property bool setupHidden: false
    property bool bridgeUp: false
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
    readonly property real orbInset: HL.orbInset(orbSize)   // orb centre, in from the bottom window edge (84 at 112 px)
    property bool showSettings: false
    property int page: 0
    readonly property var input: composer.field
    readonly property bool showResults: !stack.settings.visible && !askConsent && !confirm && !reviewLive
    onShowSettingsChanged: if (!showSettings) foldTimer.restart()
    onAskConsentChanged: if (askConsent) {
        showSettings = false
    }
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
        toVoice(on ? "auto on" : "auto off")
        saveSettings()
    }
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
    property var card: null
    property bool trayShown: true
    property real lastEsc: 0
    property real talkAt: 0

    // ---- look (same palette as the Linux bar); ResultCard reads these through `ui`
    readonly property string sans: "Segoe UI"
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"

    ListModel { id: steps }   // {cid, label, st: queued|running|ok|fail|skip, detail}
    // arc animation (shared with the Linux shell): the controller reads the same state names
    property alias stepsModel: steps
    property bool quiet: false
    property bool reducedMotion: false
    readonly property bool reconnecting: false
    ArcController { id: arc; ui: root }
    readonly property var arcCtl: arc

    // ---------------------------------------------------------------- bridge
    Connections {
        target: bridge
        function onClient(line) { root.onClient(line) }
        function onVoice(line) { root.onVoice(line) }
        function onToggled() { root.toggle() }
        function onTalkPressed() { root.talkDown() }
        function onShown() { if (root.expanded && !root.busy) input.forceActiveFocus() }
    }

    Component.onCompleted: {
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
            root.heroOrb = s.heroOrb !== false
            root.alwaysShowBar = s.alwaysShowBar === true
            root.orbSize = HL.snapOrbSize(s.orbSize)
            root.orbAdaptiveShade = s.orbAdaptiveShade !== false
        } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, mode: root.mode, driveConsent: root.driveConsent, model: root.model,
                                            alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, quiet: root.quiet, reducedMotion: root.reducedMotion, setupHidden: root.setupHidden,
                                            heroOrb: root.heroOrb, alwaysShowBar: root.alwaysShowBar, orbSize: root.orbSize,
                                            orbAdaptiveShade: root.orbAdaptiveShade }))
    }

    function toClient(o) { bridge.send(JSON.stringify(o)) }
    function toVoice(s) { bridge.voiceSend(s) }

    // Something wants the bar. With the big orb it does not open it: cards, questions and the review pause show beside
    // the orb, and a voice request runs from the orb (a click opens the bar).
    function openBar() { if (!root.heroActive) root.expanded = true }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (root.reviewLive) { root.reviewAnswer("cancel"); return }     // one Esc ends the pause; two still stop the task
        if (stack.settings.enabled) { stack.settings.close(); return }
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
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.openBar(); return }
        root.mode = m
        saveSettings()
    }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        if (root.mode === "drive" && !root.driveConsent) { root.pendingText = t; root.askConsent = true; return }
        steps.clear()
        root.card = null
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        toClient({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_deletes: root.askDeletes })
    }

    function finishRun(st) {
        root.busy = false
        root.confirm = null
        root.review = null
        reviewGuard.stop(); reviewClear.stop()
        root.status = st
        for (let i = 0; i < steps.count; i++)
            if (steps.get(i).st === "running" || steps.get(i).st === "queued")
                steps.setProperty(i, "st", st.startsWith("Done") ? "ok" : "skip")
        if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
    }

    function findStep(cid) {
        for (let i = 0; i < steps.count; i++) if (steps.get(i).cid === cid) return i
        return -1
    }

    // ---------------------------------------------------------------- events from nimbusd.py
    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        const d = o.data
        if (o.ev === "status") {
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
                if (fresh || d.state === "preview") root.openBar()
            }
        } else if (o.ev === "card") {
            if (d.type === "cancelled") { if (root.card && (!d.id || root.card.id === d.id)) root.card = null; return }
            if (d.quiet) return                       // updates for the Linux island only
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            root.card = d
            root.openBar(); root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, st: "running", detail: "" })
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
        } else if (o.ev === "heard") {
            if (d.how === "wake") { root.openBar(); root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }
            else if (d.addressed && d.request) { root.openBar(); root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "debug") {
            root.showSettings = false
            root.expanded = true                 // the debug report path needs the tray, so this opens the bar either way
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
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "bridge") {
            if (d.connected !== undefined) root.bridgeUp = d.connected
        } else if (o.ev === "ready") {
            if (d && d.models && d.models.length) { root.models = d.models; root.fitModel() }
            if (d && d.setup) { root.setup = d.setup; root.bridgeUp = d.bridge === true }
            if (d && d.keys) root.keys = d.keys
        } else if (o.ev === "confirm") {
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.countdown_s || 60)), t0: Date.now() }
            root.openBar()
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
            // An answer or an error is text: the lone orb has nowhere to show it, so the bar opens for it (and folds
            // back by itself once it has been read).
            if (root.heroActive && !root.expanded && (root.sayText !== "" || root.errorText !== "")) {
                root.trayShown = true
                root.expanded = true
            }
        }
        // draw, bridge, snap: nothing to show on Windows yet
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
        toClient({ cmd: "card", what: what, arg: arg })
        cardFade.restart()
    }

    // ---------------------------------------------------------------- events from voice/listen.py
    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) {
            root.voiceReady = true
            if (root.alwaysOn) toVoice("auto on")
            root.status = root.alwaysOn ? "Ready: just say “Nimbus, …”" : "Ready: Ctrl+Alt+Space to talk"
            heardClear.interval = 6000; heardClear.restart()
        }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
        if (o.heard !== undefined) { toClient({ cmd: "heard", text: o.heard }); return }
        if (o.status !== undefined) { root.status = o.status; return }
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
        root.openBar()
        if (root.transcribing) return
        if (root.listening) { toVoice("stop"); root.transcribing = true; root.status = "Transcribing…"; return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
        root.errorText = ""; root.sayText = ""; root.partial = ""
        toVoice("start")
        root.status = "Listening…"
    }

    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status.startsWith("Ready") || root.status === "Listening…") root.status = "" }
    Timer {
        id: cardFade; interval: 14000
        onTriggered: if (stack.resultCard.hovered) restart(); else root.card = null
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (stack.tray.hovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    // May the open bar fold back to the orb right now? (the same rule the Linux shell uses: shell/HeroLogic.js)
    function canFold() {
        return HL.mayCollapse({ expanded: root.expanded, busy: root.busy, listening: root.listening, transcribing: root.transcribing,
            inputFocus: input.activeFocus, inputDrafted: input.text !== "", settingsOpen: root.showSettings, card: root.card,
            confirm: root.confirm, askConsent: root.askConsent, review: root.reviewLive, reviewSuggest: root.reviewSuggest,
            trayHasText: root.trayShown && (root.sayText !== "" || root.errorText !== "") })
    }
    function fold() { root.expanded = false; root.showSettings = false }
    // 9 s idle as before; with the big orb, 4 s after a task ends.
    property bool taskEnded: false
    Timer { id: foldTimer; objectName: "foldTimer"; interval: root.heroActive && root.taskEnded ? 4000 : 9000
        onTriggered: if (root.canFold()) root.fold() }
    onBusyChanged: {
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
    onExpandedChanged: { if (!expanded) showSettings = false; else if (!busy) foldTimer.restart() }

    // The window is a fixed size and click-through everywhere except these rectangles (see bar.py setMask).
    Timer {
        id: maskTimer
        interval: 100; repeat: true; running: true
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
            add(orbOnly, false)
            for (const it of stack.hitItems) add(it, false)
            add(jobStrip, false)
            add(composer, false)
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
    // The cards and the command bar are one stack, the same CardStack.qml as the Linux shell: it fills the (fixed size)
    // window, grows upward from the bottom, and with the lone orb it starts above the orb and its caption.
    CardStack {
        id: stack
        anchors.fill: parent
        ui: root
        down: false
        orbInset: root.orbInset
        gap: HL.cardGap(root.orbSize)            // the caption sits under the orb here, so it never pushes the cards
        edgeMargin: 8
        composerField: composer.field

        // Windows-only bits of the shared pieces, set from outside: the settings card has a Quit row, and the review
        // pill and suggestion card are found by name (the host tests do).
        Binding { target: stack.settings; property: "windows"; value: true }
        Connections { target: stack.settings; function onQuitRequested() { bridge.quit() } }
        Binding { target: stack.reviewPill; property: "objectName"; value: "reviewPill" }
        Binding { target: stack.suggestCard; property: "objectName"; value: "suggestCard" }

        // the jobs strip (Windows only): background jobs as buttons above the cards
        ListView {
            id: jobStrip
            Layout.row: 4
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
            visible: root.expanded
            Layout.row: 100
            Layout.fillWidth: true
            HoverHandler { id: barHover }
            // where the big orb lands when the bar opens (the same 50 px square the Linux bar publishes)
            Item { id: avatarSlot; x: 14; y: 9; width: 50; height: 50 }
            Orb { x: 11; y: 6; size: 44; visible: !root.heroActive }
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
        expanded: root.expanded
        avatarSlot: avatarSlot
        cardsDown: false
        shade: root.orbShade
        x: Math.round((root.width - width) / 2)
        y: Math.round(root.height - root.orbInset - height / 2)
        // The orb sees the button come up over itself after a drag (the window moved under the cursor), which is also a
        // click for it: the drag flag swallows that one. It is cleared a moment after the drop, from either side (the
        // orb's release, or Python's "the window was dropped", which can come first), so the release is never a click.
        property bool dragged: false
        Timer { id: dragDone; interval: 160; onTriggered: orbHero.dragged = false }
        onClicked: { if (!dragged) { root.expanded ? root.talkDown() : root.toggle() } }
        onStopRequested: root.stop()
        // Windows moves the window itself and follows the cursor exactly (Python polls it), so the ghost is not needed
        onDragStarted: { dragged = true; dragDone.stop(); bridge.startMove() }
        onDragReleased: dragDone.restart()
        onResetRequested: bridge.resetPosition()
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
