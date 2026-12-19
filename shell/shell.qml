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
import "ui" as UI
import "ui/OnboardingWizard" as OB

ShellRoot {
    id: root

    readonly property string home: Quickshell.env("HOME")
    readonly property string shellDir: Quickshell.shellDir
    readonly property string stateDir: home + "/.local/state/nimbus"

    // ---- settings (persisted)
    property string mode: "drive"            // "dry-run" | "drive" (Drive just works: OS permissions are asked when a feature first needs them)
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: false
    property string askBefore: "extreme"     // "extreme" (default, only extreme things ask) | "more"
    property var setup: null          // first-run checklist state from nimbusd ("setup" event)
    property bool setupHidden: false
    // The monitor the bar lives on, bound to the live screen list: when a display sleeps or is unplugged, Quickshell
    // moves windows to a placeholder screen and, without this binding, never brings them back (the orb vanished).
    readonly property var homeScreen: Quickshell.screens.find(s => s.name === (Hyprland.focusedMonitor ? root.homeName : ""))
                                      || Quickshell.screens[0] || null
    property string homeName: Quickshell.screens.length ? Quickshell.screens[0].name : ""
    // Where the orb sits (its centre, in screen points), set by dragging it; -1 = bottom middle. In the top half of
    // the screen the bar hangs from the top and opens downward.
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
    property string keyMsg: ""
    property string connectMsg: ""   // result of "Connect a server" in settings
    property real orbCX: -1
    property real orbCY: -1
    property bool dragGhost: false   // while the orb is dragged, a copy follows the cursor; the bar moves on release
    property real ghostX: 0
    property real ghostY: 0
    // Out of the way when idle: the orb fades out after a few quiet seconds and comes back on hover, voice or work.
    property bool orbHovered: false
    property bool idleHidden: false
    readonly property bool orbActive: expanded || wizard.open || busy || listening || hearing || lstate === "muted" || lstate === "enrolling" || confirm !== null || reviewLive || orbHovered || dragGhost
    onOrbActiveChanged: { if (orbActive) { idleHidden = false; hideTimer.stop() } else hideTimer.restart() }
    Timer { id: hideTimer; interval: 4000; running: true; onTriggered: if (!root.orbActive) root.idleHidden = true }
    property real islandX: -1   // the island dragged to a spot (screen points); -1 = at dockPos
    property real islandY: -1
    property bool islandGhost: false  // the island being dragged: an outline follows the cursor
    property real islandGX: 0
    property real islandGY: 0
    property real islandGW: 0
    property real islandGH: 0
    property string dockPos: "top"     // where running things sit: top | top-right | bottom-right
    property bool hearing: false              // always-on: someone is speaking right now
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

    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool voiceReady: false
    property bool transcribing: false
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    property string errorText: ""
    property var confirm: null                // {id, summary, countdown_s, t0}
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
    readonly property var palette: ({ primary: "#5fe3ff", onPrimary: "#06212b", tertiary: "#a78bfa", onSurface: "#eef3ff",
                                       onSurfaceVariant: "#93a0bd", error: "#ff6b81", surfaceContainer: "#0e1220" })
    function col(name, fallback) { return root.palette[name] || fallback }

    ListModel { id: steps }   // {cid, label, icon, st: queued|running|ok|fail, detail}

    // ---- arc animation (shell/arc, ported from jarvis-arc): the orb shows what Nimbus is doing
    property alias stepsModel: steps
    property bool quiet: false                  // settings "Quiet": the arc shows the muted scene
    property bool arcOpen: false                // the large round arc view (middle-click the orb)
    property bool reducedMotionSetting: false
    readonly property bool reducedMotion: reducedMotionSetting || Quickshell.env("NIMBUS_REDUCED_MOTION") === "1"
    readonly property bool reconnecting: restartClient.running
    readonly property real screenW: homeScreen ? homeScreen.width : 1920
    readonly property real screenH: homeScreen ? homeScreen.height : 1080
    ArcController { id: arc; ui: root }
    readonly property var arcCtl: arc          // shared panels (TaskTray) read the scene from here

    FileView {
        path: root.home + "/.local/state/caelestia/scheme.json"
        watchChanges: true
        onFileChanged: reload()
        onLoaded: { try { root.c = JSON.parse(text()).colours } catch (e) {} }
    }

    FileView {
        id: settingsFile
        path: root.stateDir + "/settings.json"
        printErrors: false
        onLoaded: {
            try {
                const s = JSON.parse(text())
                root.mode = s.mode === "dry-run" ? "dry-run" : "drive"
                if (s.model) root.model = s.model
                root.alwaysOn = s.alwaysOn === true
                root.askBefore = (s.askBefore === "more" || (s.askBefore === undefined && s.askDeletes === true)) ? "more" : "extreme"
                root.quiet = s.quiet === true
                root.reducedMotionSetting = s.reducedMotion === true
                root.setupHidden = s.setupHidden === true
                if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
                if (typeof s.islandX === "number") { root.islandX = s.islandX; root.islandY = s.islandY }
                if (typeof s.orbCX === "number") root.orbCX = s.orbCX
                if (typeof s.orbCY === "number") root.orbCY = s.orbCY
            } catch (e) {}
            root.settingsLoaded = true; root.fitModel()
        }
        onLoadFailed: { root.settingsLoaded = true; root.fitModel() }   // a new install: no settings yet
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ mode: root.mode, model: root.model, alwaysOn: root.alwaysOn, askBefore: root.askBefore, quiet: root.quiet, reducedMotion: root.reducedMotionSetting, setupHidden: root.setupHidden, dockPos: root.dockPos, islandX: root.islandX, islandY: root.islandY, orbCX: root.orbCX, orbCY: root.orbCY }))
    }
    Process { id: mkdir }

    // ---------------------------------------------------------------- onboarding
    OB.Router { id: onboard; ui: root }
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
    IpcHandler {
        target: "nimbus"
        function toggle(): void { root.toggle() }
        function talk(): void { root.talkDown(); root.talkUp() }
        function stop(): void { root.stop() }
        function esc(): void { root.pressEsc() }
        function actions(): void { root.actionsMenu() }
        function ask(text: string): void { root.expanded = true; root.send(text) }
        function setMode(m: string): void { root.setMode(m) }
        function debug(): void { client.write(JSON.stringify({ cmd: "debug" }) + "\n") }
        function snap(): void { root.reportBar(); client.write(JSON.stringify({ cmd: "snap" }) + "\n") }
        function reloadExtension(): void { client.write(JSON.stringify({ cmd: "ext_reload" }) + "\n") }
        function settings(): void { root.page = 0; root.expanded = true; root.showSettings = true }
        function settingsApp(section: string): void { settingsApp.open(section || "general") }
    }

    // Read the selection (the daemon does that) and show the action chips as a card.
    function actionsMenu() {
        root.expanded = true
        client.write(JSON.stringify({ cmd: "actions_menu" }) + "\n")
    }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (wizard.open) { wizard.handleEsc(); return }
        if (settingsCard.enabled) { settingsCard.close(); return }
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !repoStack.modal) root.expanded = false
            return
        }
        if (root.listening) { voice.write("cancel\n"); root.partial = ""; return }
        client.write(JSON.stringify({ cmd: "esc" }) + "\n")
        if (root.reviewLive) { root.lastEsc = Date.now(); return }   // one Esc ends the pause; a second within a second still stops the task
        const now = Date.now()
        root.status = (now - root.lastEsc < 1000) ? "Stopping…" : "Press Esc again to stop"
        root.lastEsc = now
    }

    function stop() {
        if (root.listening) { voice.write("cancel\n"); return }
        if (root.busy) { client.write(JSON.stringify({ cmd: "stop" }) + "\n"); root.status = "Stopping…" }
    }

    function setMode(m) {
        if (root.busy) return
        root.mode = m
        saveSettings()
    }

    // ---------------------------------------------------------------- voice
    Process {
        id: voice
        running: true
        stdinEnabled: true
        command: ["sh", "-c", 'for p in "$NIMBUS_VENV" "$HOME/.local/share/nimbus/venv" "$HOME/AI/caller/.venv"; do [ -n "$p" ] && [ -x "$p/bin/python" ] && exec "$p/bin/python" "$0"; done; exec python3 "$0"', root.shellDir + "/../voice/listen.py"]
        stdout: SplitParser { onRead: data => root.onVoice(data) }
        stderr: SplitParser { onRead: data => {} }
        onExited: (code, status) => { root.voiceReady = false; root.listening = false; voiceRestart.start() }
    }
    Timer { id: voiceRestart; interval: 3000; onTriggered: voice.running = true }

    function onVoice(line) {
        onboard.voiceLine(line)
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) { root.voiceReady = true; if (root.alwaysOn) voice.write("auto on\n") }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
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
            root.expanded = true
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

    function talkDown() {
        root.expanded = true
        if (root.lstate === "muted") voice.write("unmute\n")   // pressing the key always brings the listener back
        if (root.transcribing) return
        if (root.listening) { finishTalk(); return }
        if (root.busy) return
        if (!root.voiceReady) { root.status = "Loading speech model…"; return }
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
    function finishTalk() {
        voice.write("stop\n")
        root.transcribing = true
        root.status = "Transcribing…"
    }

    // ---------------------------------------------------------------- client
    Process {
        id: client
        stdinEnabled: true
        stdout: SplitParser { onRead: data => root.onClient(data) }
        stderr: SplitParser { onRead: data => { if (data.trim() !== "") console.log("nimbus:", data) } }
        command: ["python3", root.shellDir + "/../nimbusd.py"]
        running: true
        onExited: (code, status) => {
            root.finishRun("")
            if (root.busy) root.errorText = "The agent stopped; restarting it"
            restartClient.restart()
        }
    }
    Timer { id: restartClient; interval: 1500; onTriggered: client.running = true }
    property bool bridgeUp: false
    property string queued: ""   // said while a task ran: runs as soon as that task has stopped
    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status === "Listening…" || root.status.startsWith("Say ") || root.status.startsWith("Got it") || root.status.startsWith("Done.") || root.status.startsWith("Could not learn") || root.status.startsWith("Voice learning")) root.status = "" }

    function finishRun(st) {
        {
            root.busy = false
            root.confirm = null
            root.review = null
            pointerHide.restart()
            root.status = st
            if (root.queued !== "") { const q = root.queued; root.queued = ""; Qt.callLater(() => root.send(q)) }
            for (let i = 0; i < steps.count; i++)
                if (steps.get(i).st === "running" || steps.get(i).st === "queued") steps.setProperty(i, "st", d_ok(i))
        }
    }
    function d_ok(i) { return root.status.startsWith("Done") ? "ok" : "skip" }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        steps.clear()
        root.card = null
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        if (!client.running) { root.busy = false; root.errorText = "The agent is starting, try again"; client.running = true; return }
        client.write(JSON.stringify({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_before: root.askBefore }) + "\n")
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

    function onClient(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        const d = o.data
        if (repoStack.handle(o.ev, d)) return   // repo setup: questions, installed apps
        onboard.event(o.ev, d)
        if (o.ev === "status") {
            root.status = d
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "say") {
            root.sayText = d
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
                if (fresh || d.state === "preview") root.expanded = true
            }
        } else if (o.ev === "card") {
            if (d.type === "airdraw") {   // the Air draw pill on the island; no card
                if (d.state === "removed") liveRemove("airdraw"); else liveUpsert(d)
                return
            }
            if (d.type === "cancelled") {
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media" || d.type === "posture" || d.type === "maker"
            if (d.quiet) { if (lives) liveUpsert(d); return }   // an update for the island only
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) dockTimer.restart()
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : d.type === "actions" ? 30000 : d.type === "timer" || d.type === "reminder" || d.type === "media" || d.type === "maker" ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, icon: d.icon, st: "running", detail: "" })
            const pts = d.points || []
            if (pts.length > 0) {
                root.pointerLabel = d.label
                root.pointerShown = true
                pointerHide.stop()
                root.px = pts[0][0]; root.py = pts[0][1]
                if (d.icon === "ads_click") rippleTimer.restart()
            }
        } else if (o.ev === "screenshot") {
            arc.noteScreenshot()
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
            pointerHide.restart()
        } else if (o.ev === "voice") {      // a line for the listener (speaking / task state / mute ...)
            if (d.line) voice.write(d.line + "\n")
        } else if (o.ev === "heard") {
            if (d.listener) return          // "stop listening for 10 minutes" and friends: already handled
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }   // a new request replaces the running one
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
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
        } else if (o.ev === "presence") {
            root.presence = d; root.presenceSeen = Date.now()
        } else if (o.ev === "camera_settings") {
            root.cameraSettings = d
        } else if (o.ev === "setup") {
            root.setup = d
        } else if (o.ev === "ready" || o.ev === "bridge") {
            if (o.ev === "ready") { barReport.restart(); if (o.data && o.data.models && o.data.models.length) { root.models = o.data.models; root.fitModel() }
                                    if (d.setup) root.setup = d.setup
                                    if (d.keys) root.keys = d.keys }
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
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
            if (d && d.id && d.text) { root.reviewSuggest = d; root.expanded = true; suggestFade.restart() }
        } else if (o.ev === "exit") {
            if (!d.ok && d.error) root.errorText = d.error
            root.finishRun(d.ok ? "Done" + (d.ms ? " · " + (d.ms / 1000).toFixed(1) + " s" : "") : "")
        }
    }

    function answer(ok) {
        if (!root.confirm) return
        client.write(JSON.stringify({ cmd: "confirm", id: root.confirm.id, ok: ok }) + "\n")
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
        root.expanded = true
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

    // ================================================================ pointer companion
    PanelWindow {
        id: pointerWin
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
        CloudOrb {
            visible: root.dragGhost
            x: root.ghostX - size / 2; y: root.ghostY - size / 2
            size: 44; opacity: 0.9
        }
        visible: root.busy || root.pointerShown || root.dragGhost || root.islandGhost || root.reviewBadge !== null

        ReviewBadge {
            ui: root
            info: root.reviewBadge
        }

        CursorGuide {
            ui: root
            family: root.sans
            shown: root.pointerShown
            live: root.airLive
            x: root.px - (pointerWin.screen ? pointerWin.screen.x : 0)
            y: root.py - (pointerWin.screen ? pointerWin.screen.y : 0)
        }
    }

    // ================================================================ bar + cards (Nimbus look)
    FontLoader { id: sansFont; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }
    readonly property string sans: sansFont.status === FontLoader.Ready ? sansFont.font.family : "Rubik"
    property bool showSettings: false
    property int page: 0
    readonly property var input: composer.field
    readonly property var repo: repoStack   // the "set up a repo" cards; RepoJobCard reads results through this
    readonly property bool showResults: !settingsCard.visible && !confirm && !reviewLive && !repoStack.modal
    onShowSettingsChanged: if (!showSettings) foldTimer.restart()
    onListeningChanged: if (listening) showSettings = false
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
    function toClient(message) { client.write(JSON.stringify(message) + "\n") }
    // Nimbus palette: deep navy glass, cyan to violet accent.
    readonly property color glass: "#f51b1d30"
    readonly property color glassHi: "#1b1d30"
    readonly property color hairline: "#24ffffff"
    readonly property color cyan: "#83e4fa"
    readonly property color violet: "#bdaaff"
    readonly property color ink: "#f5f5ff"
    // surfaces and washes the older cards (SetupCard, AssistantPanel, ResultCard) draw with; windows/bar.qml derives them from Theme
    readonly property color cardTop: "#1b1d30"
    readonly property color cardBottom: "#171928"
    readonly property color cardSolid: "#141623"
    readonly property color field: "#101220"
    readonly property color chipOff: "#46495d"
    readonly property color onCyan: "#161a2c"
    readonly property color wash: Qt.rgba(1, 1, 1, 0.06)
    readonly property color washLine: Qt.rgba(1, 1, 1, 0.08)
    readonly property color tickOff: Qt.rgba(1, 1, 1, 0.25)
    readonly property color warn: "#ffc986"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"

    // Steps and replies fade away a few seconds after a task ends; the bar folds back to the orb when idle.
    property bool trayShown: true
    property var card: null      // result card from an instant command (ResultCard.qml)
    // Running things (timers, reminders, now playing) move from the centre into the island after a moment.
    ListModel { id: live }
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
            if (resultCard.hovered) { restart(); return }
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
    Island { ui: root; items: live }
    // The big round arc view, opened with a middle-click on the orb; click it to close.
    PanelWindow {
        id: arcWin
        screen: root.homeScreen
        visible: root.arcOpen
        implicitWidth: 384; implicitHeight: 384
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus-arc"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        mask: Region { item: arcFull }
        ArcFullView {
            id: arcFull
            anchors.centerIn: parent
            controller: arc
            reducedMotion: root.reducedMotion
            onClosed: root.arcOpen = false
        }
    }
    Timer {
        id: cardFade; interval: 14000
        onTriggered: if (resultCard.hovered) restart(); else root.card = null
    }
    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        client.write(JSON.stringify({ cmd: "card", what: what, arg: arg }) + "\n")
        cardFade.restart()
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (bubble.hovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    Timer { id: foldTimer; interval: 9000; onTriggered: if (!(root.trayShown && (root.sayText !== "" || root.errorText !== "")) && !root.showSettings && !wizard.open && !root.card && !root.busy && !root.listening && !root.confirm && !root.review && !root.reviewSuggest && !repoStack.modal && !repoStack.showApps && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
    onBusyChanged: { if (busy) { showSettings = false; trayShown = true; trayFade.stop(); foldTimer.stop() } else { fadeTray(); foldTimer.restart() } }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) fadeTray() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; fadeTray() }
    onExpandedChanged: { if (!expanded) showSettings = false; if (expanded && !busy) foldTimer.restart(); barReport.restart() }

    PanelWindow {
        id: barWin
        screen: root.homeScreen
        // Drag the orb to move the bar; right-click it to put it back in the middle. The panel (640 wide) sits 60 px
        // inside this 760-wide window, so these limits keep the opened bar fully on screen.
        anchors { bottom: !barWin.top; top: barWin.top; left: true }
        readonly property real sw: screen ? screen.width : 1920
        readonly property real sh: screen ? screen.height : 1080
        readonly property real cx: root.orbCX < 0 ? sw / 2 : root.orbCX
        readonly property real cy: root.orbCY < 0 ? sh - 76 : root.orbCY
        readonly property bool top: cy < sh / 2
        // The closed orb sits 380 in from the window's left and 54 in from its bar-side edge.
        margins {
            left: Math.max(-60, Math.min(barWin.cx - 380, barWin.sw - 700))
            bottom: barWin.top ? 0 : Math.max(-16, Math.min(barWin.sh - barWin.cy - 54, barWin.sh - 620))
            top: barWin.top ? Math.max(-16, Math.min(barWin.cy - 54, barWin.sh - 620)) : 0
        }
        readonly property real winY: top ? margins.top : sh - margins.bottom - implicitHeight
        implicitWidth: 760
        implicitHeight: 620   // fixed: resizing the layer made everything jump; the mask keeps clicks going through
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus"
        WlrLayershell.keyboardFocus: (root.confirm || repoStack.wantsKeys) ? WlrKeyboardFocus.Exclusive
                                   : (root.expanded && !root.busy) ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        mask: Region { item: root.expanded ? panel : capsule }

        // A one-column grid rather than a column, so the order can flip: bar last when it sits low (things stack
        // above it), bar first when it hangs from the top (things stack below it).
        GridLayout {
            id: panel
            readonly property bool down: barWin.top
            anchors.bottom: down ? undefined : parent.bottom
            anchors.top: down ? parent.top : undefined
            anchors.bottomMargin: 24
            anchors.topMargin: 24
            anchors.horizontalCenter: parent.horizontalCenter
            width: 640
            columns: 1
            rowSpacing: 10

            PermissionPrompt {
                id: permission
                ui: root
                Layout.row: panel.down ? 54 : 0
            }

            RepoStack {
                id: repoStack
                ui: root
                Layout.row: panel.down ? 53 : 1
            }

            // Setup: the first-run wizard, and the small "Finish setting up" nudge (replaces SetupCard).
            UI.OnboardingWizard {
                id: wizard
                Layout.fillWidth: true
                Layout.row: panel.down ? 52 : 2
                ob: onboard.live.onboarding || ({})
                setup: onboard.live.setup || root.setup || ({})
                live: onboard.live
                osName: "linux"
                busy: root.busy
                barExpanded: root.expanded
                suppress: root.busy || root.confirm !== null || root.showSettings
                // leave room for a result card or the task tray when a sample command runs inside the wizard
                maxCardHeight: Math.max(240, 430 - (cardSlot.visible ? cardSlot.height + 10 : 0) - (bubble.visible ? bubble.height + 10 : 0))
                onSend: (cmd, payload) => onboard.send(cmd, payload)
                onOpened: root.expanded = true
            }

            // ---- result card (weather, timer, now playing, system, maths...)
            Item {
                Layout.row: panel.down ? 51 : 3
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

            // ---- review pause: the countdown card right above the command bar, then the learning offer. Neither
            // takes keyboard focus (Exclusive above is tied to the confirm and consent cards only).
            ReviewPill {
                id: reviewPill
                ui: root
                Layout.row: panel.down ? 1 : 98
            }

            Rectangle {
                id: suggestCard
                Layout.row: panel.down ? 2 : 97
                visible: root.expanded && root.reviewSuggest !== null && !root.review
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

            TaskTray {
                id: bubble
                ui: root
                entries: steps
                Layout.row: panel.down ? 50 : 4
            }

            AssistantPanel {
                id: settingsCard
                Layout.row: panel.down ? 49 : 99
                transformOrigin: panel.down ? Item.Top : Item.Bottom
                ui: root
                field: composer.field
            }

            Item {
                Layout.row: panel.down ? 0 : 100
                Layout.fillWidth: true
                implicitHeight: root.expanded ? composer.implicitHeight : 60
                Item {
                    id: capsule
                    anchors.centerIn: parent
                    width: root.expanded ? 640 : 60
                    height: parent.height
                    opacity: root.idleHidden ? 0 : 1
                    scale: root.idleHidden ? 0.7 : 1
                    Behavior on opacity { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
                    HoverHandler { onHoveredChanged: root.orbHovered = hovered }

                    Rectangle {
                        anchors.centerIn: parent; width: 60; height: 60; radius: 30
                        color: root.glass; border.color: root.hairline
                        visible: !root.expanded
                    }
                    Elevation { target: composer; level: 3; visible: composer.visible }
                    CommandBar {
                        id: composer
                        ui: root
                        visible: root.expanded
                        anchors.centerIn: parent
                        width: 640
                        transformOrigin: panel.down ? Item.Top : Item.Bottom
                    }
                    ListenChip {
                        ui: root
                        visible: !root.expanded && text !== ""
                        x: 66; y: (parent.height - height) / 2
                        z: 5
                    }
                    CloudOrb {
                        id: orb
                        x: root.expanded ? 17 : 8; y: root.expanded ? 12 : 8
                        size: 44
                        opacity: root.dragGhost ? 0.25 : 1
                        MouseArea {
                            id: orbDrag
                            anchors.fill: parent
                            cursorShape: dragging ? Qt.ClosedHandCursor : Qt.PointingHandCursor
                            property point start            // press point, in window coordinates
                            property bool dragging: false
                            // The window stays put while dragging (moving it under the cursor made every step land late
                            // and the bar drifted); a ghost orb follows the cursor and the bar jumps there on release.
                            function winPos() { return Qt.point(barWin.margins.left, barWin.winY) }
                            onPressed: m => { start = orbDrag.mapToItem(null, m.x, m.y); dragging = false }
                            onPositionChanged: m => {
                                if (!(m.buttons & Qt.LeftButton)) return
                                const q = orbDrag.mapToItem(null, m.x, m.y)
                                if (!dragging && Math.abs(q.x - start.x) + Math.abs(q.y - start.y) < 6) return
                                dragging = true
                                const w = winPos()
                                root.ghostX = w.x + q.x; root.ghostY = w.y + q.y
                                root.dragGhost = true
                            }
                            onReleased: m => {
                                if (!dragging) return
                                const q = orbDrag.mapToItem(null, m.x, m.y)
                                const w = winPos()
                                const c = orb.mapToItem(null, orb.width / 2, orb.height / 2)   // the orb's centre now
                                // where the closed orb's centre lands: its x is the window's middle, its y the orb's
                                root.orbCX = Math.max(320, Math.min(w.x + 380 + q.x - start.x, barWin.sw - 320))
                                root.orbCY = Math.max(40, Math.min(w.y + c.y + q.y - start.y, barWin.sh - 40))
                                root.dragGhost = false
                                saveSettings()
                            }
                            acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                            onClicked: m => {
                                if (m.button === Qt.MiddleButton) { root.arcOpen = !root.arcOpen; return }
                                if (m.button === Qt.RightButton) { root.orbCX = -1; root.orbCY = -1; saveSettings(); return }
                                if (!dragging) root.expanded ? root.talkDown() : root.toggle()
                            }
                        }
                    }

                }
            }
        }
    }

    // Tell the daemon where the bar's visible parts are, so its screenshots hide only those (layout points).
    Timer { id: barReport; interval: 120; onTriggered: root.reportBar() }
    function reportBar() {
        if (!barWin.screen || !client.running) return
        const ox = barWin.screen.x + barWin.margins.left
        const oy = barWin.screen.y + barWin.winY
        const rects = []
        const it = root.expanded ? panel : capsule
        const p = it.mapToItem(null, 0, 0)
        rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + p.y), w: Math.round(it.width), h: Math.round(it.height) })
        client.write(JSON.stringify({ cmd: "bar", rects: rects }) + "\n")
    }
    Connections { target: panel; function onHeightChanged() { barReport.restart() } function onWidthChanged() { barReport.restart() } }
    Connections { target: barWin; function onWinYChanged() { barReport.restart() } }
    onOrbCXChanged: barReport.restart()

    function setAlwaysOn(on) {
        root.alwaysOn = on
        saveSettings()
        voice.write(on ? "auto on\n" : "auto off\n")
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
        ClippingRectangle {
            id: face
            anchors.centerIn: parent
            width: co.size; height: co.size; radius: co.size / 2
            color: "#0b1020"
            border.color: root.listening ? root.cyan : Qt.rgba(1, 1, 1, 0.18); border.width: 1
            scale: 1 + breathe.v
            QtObject { id: breathe; property real v: 0
                SequentialAnimation on v { loops: Animation.Infinite; running: true
                    NumberAnimation { from: 0; to: 0.025; duration: 1800; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 0.025; to: 0; duration: 1800; easing.type: Easing.InOutSine } } }
            ArcView {
                anchors.fill: parent
                z: 1
                preset: "orb"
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
                source: Qt.resolvedUrl("assets/avatar.png")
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
            layer.enabled: true; layer.samples: 4
            RotationAnimation on rotation { running: root.busy; loops: Animation.Infinite; from: 0; to: 360; duration: 1100 }
            ShapePath {
                strokeWidth: 2.5; fillColor: "transparent"; capStyle: ShapePath.RoundCap
                strokeColor: root.violet
                PathAngleArc { centerX: (co.size + 8) / 2; centerY: (co.size + 8) / 2; radiusX: (co.size + 8) / 2 - 1.5; radiusY: radiusX; startAngle: 0; sweepAngle: 120 }
            }
        }
    }
}
