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
import "HeroLogic.js" as HL

ShellRoot {
    id: root

    readonly property string home: Quickshell.env("HOME")
    readonly property string shellDir: Quickshell.shellDir
    readonly property string stateDir: home + "/.local/state/nimbus"

    // ---- settings (persisted)
    property string mode: "drive"            // "dry-run" | "drive" (Drive asks for consent once, at the first task)
    property bool driveConsent: false
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: false
    property bool askDeletes: false
    property var setup: null          // first-run checklist state from nimbusd ("setup" event)
    property bool setupHidden: false
    // The monitor the bar lives on, bound to the live screen list: when a display sleeps or is unplugged, Quickshell
    // moves windows to a placeholder screen and, without this binding, never brings them back (the orb vanished).
    readonly property var homeScreen: Quickshell.screens.find(s => s.name === (Hyprland.focusedMonitor ? root.homeName : ""))
                                      || Quickshell.screens[0] || null
    property string homeName: Quickshell.screens.length ? Quickshell.screens[0].name : ""
    // Where the orb sits (its centre, in screen points), set by dragging it; -1 = bottom middle. In the top half of
    // the screen the bar hangs from the top and opens downward.
    property var keys: []            // API-key providers for settings: [{id, name, has, hint, help, env}]
    property string keyMsg: ""
    property string connectMsg: ""   // result of "Connect a server" in settings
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
    readonly property bool orbActive: expanded || busy || listening || hearing || confirm !== null || reviewLive || askConsent || orbHovered || dragGhost || (heroOn && (card !== null || reviewSuggest !== null))
    onOrbActiveChanged: { if (orbActive) { idleHidden = false; idleDim = false; hideTimer.stop() } else hideTimer.restart() }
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
    // [id, icon, name]; the daemon sends the full list (Claude plus any configured provider) when it starts
    property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]
    property bool expanded: false
    // ---- orb-only look (HeroOrb.qml): one big orb until clicked, then the bar grows out of it. Settings, Look page.
    property bool heroOrb: true               // "Orb only": idle and working show just the orb
    property bool alwaysShowBar: false        // the old look: the 60 px capsule and the bar, no hero orb
    property int orbSize: 112                 // logical px, 80..160 in steps of 8
    property bool orbAdaptiveShade: true      // sample the wallpaper behind the orb to size its faint shade
    property real orbShade: 0.40              // live vignette strength 0..1 (HeroOrb reads this)
    readonly property bool heroOn: heroOrb && !alwaysShowBar
    readonly property bool heroCollapsed: heroOn && !expanded
    readonly property real heroInset: HL.orbInset(orbSize)   // orb centre, from the bar-side window edge
    Behavior on orbShade { NumberAnimation { duration: 700; easing.type: Easing.InOutSine } }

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
    property string pendingText: ""          // waits for the drive consent card
    property bool askConsent: false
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
    // NIMBUS-ORB: inputs the arc controller reads (see shell/arc/README.md, "Which state shows which scene")
    property bool extConnecting: false          // the browser extension is being installed
    property bool updating: false               // an update was just downloaded
    property bool loadingModel: false           // the speech model is loading (first 60 s of the voice process)
    property bool runningCommand: false         // a terminal step is running
    property bool offline: false                // hosts may set this to force the offline scene (the daemon sends "orb" offline events)
    Timer { id: updatingClear; interval: 6000; onTriggered: root.updating = false }
    Timer { id: modelLoadClear; interval: 60000; onTriggered: root.loadingModel = false }
    ArcController { id: arc; ui: root }
    ArcDemo { id: arcDemo; base: arc; ui: root }     // "show me your animations": every scene on the orb (shell/arc/ArcDemo.qml)
    readonly property var arcCtl: arc          // shared panels (TaskTray) read the scene from here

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
                root.mode = s.mode === "dry-run" ? "dry-run" : "drive"
                root.driveConsent = s.driveConsent === true
                if (s.model) root.model = s.model
                root.alwaysOn = s.alwaysOn === true
                root.askDeletes = s.askDeletes === true
                root.quiet = s.quiet === true
                root.reducedMotionSetting = s.reducedMotion === true
                root.setupHidden = s.setupHidden === true
                if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
                if (typeof s.islandX === "number") { root.islandX = s.islandX; root.islandY = s.islandY }
                if (typeof s.orbCX === "number") root.orbCX = s.orbCX
                if (typeof s.orbCY === "number") root.orbCY = s.orbCY
                root.heroOrb = s.heroOrb !== false
                root.alwaysShowBar = s.alwaysShowBar === true
                root.orbSize = HL.snapOrbSize(s.orbSize)
                root.orbAdaptiveShade = s.orbAdaptiveShade !== false
            } catch (e) {}
            root.settingsLoaded = true; root.fitModel()
        }
        onLoadFailed: { root.settingsLoaded = true; root.fitModel() }   // a new install: no settings yet
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ mode: root.mode, driveConsent: root.driveConsent, model: root.model, alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, quiet: root.quiet, reducedMotion: root.reducedMotionSetting, setupHidden: root.setupHidden, dockPos: root.dockPos, islandX: root.islandX, islandY: root.islandY, orbCX: root.orbCX, orbCY: root.orbCY, heroOrb: root.heroOrb, alwaysShowBar: root.alwaysShowBar, orbSize: root.orbSize, orbAdaptiveShade: root.orbAdaptiveShade }))
    }
    Process { id: mkdir }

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
        function ask(text: string): void { root.expanded = true; root.send(text) }
        function setMode(m: string): void { root.setMode(m) }
        function debug(): void { client.write(JSON.stringify({ cmd: "debug" }) + "\n") }
        function snap(): void { root.reportBar(); client.write(JSON.stringify({ cmd: "snap" }) + "\n") }
        function reloadExtension(): void { client.write(JSON.stringify({ cmd: "ext_reload" }) + "\n") }
        function settings(): void { root.page = 0; root.expanded = true; root.showSettings = true }
        // demo("all") tours every arc scene on the orb, demo("thinking") shows one, demo("stop") ends it; returns what it did
        function demo(scene: string): string { return arcDemo.show(scene) }
    }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    // Things that used to open the bar (a card, a voice request, a review pause) leave it closed in the orb-only look:
    // the orb shows what is happening and the cards pop out of it. Only the user (click, hotkey) opens the bar there.
    function wake() { if (!root.heroOn) root.expanded = true }

    function pressEsc() {
        if (arcDemo.running) { arcDemo.stop(); return }
        const act = HL.escAction({ busy: root.busy, listening: root.listening, expanded: root.expanded,
                                   settingsOpen: stack.settings.enabled, blocked: root.confirm !== null || root.askConsent })
        if (act === "settings") { stack.settings.close(); return }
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
        if (root.busy) { client.write(JSON.stringify({ cmd: "stop" }) + "\n"); root.status = "Stopping…" }
    }

    function setMode(m) {
        if (root.busy) return
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.wake(); return }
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
        onExited: (code, status) => { root.voiceReady = false; root.listening = false; root.loadingModel = false; voiceRestart.start() }
        onRunningChanged: if (running) { root.loadingModel = true; modelLoadClear.restart() }
    }
    Timer { id: voiceRestart; interval: 3000; onTriggered: voice.running = true }

    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) { root.voiceReady = true; root.loadingModel = false; if (root.alwaysOn) voice.write("auto on\n") }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
        if (o.heard !== undefined) { client.write(JSON.stringify({ cmd: "heard", text: o.heard }) + "\n"); return }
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
        root.wake()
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
        objectName: "client"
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
    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status === "Listening…") root.status = "" }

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
        if (root.mode === "drive" && !root.driveConsent) { root.pendingText = t; root.askConsent = true; return }
        steps.clear()
        root.card = null
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        if (!client.running) { root.busy = false; root.errorText = "The agent is starting, try again"; client.running = true; return }
        client.write(JSON.stringify({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_deletes: root.askDeletes }) + "\n")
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
        if (o.ev === "status") {
            root.status = d
            root.extConnecting = typeof d === "string" && d.indexOf("Installing the browser extension") === 0
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "say") {
            root.sayText = d
            if (typeof d === "string" && /extension connected/i.test(d)) root.extConnecting = false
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
            if (d.type === "cancelled") {
                arc.noteCard(d)
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            arc.noteCard(d)
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media"
            if (d.quiet) { if (lives) liveUpsert(d); return }   // an update for the island only
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) dockTimer.restart()
            root.wake(); root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : d.type === "timer" || d.type === "reminder" || d.type === "media" ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, icon: d.icon, st: "running", detail: "" })
            root.runningCommand = d.icon === "terminal"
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
        } else if (o.ev === "demo") {      // "show me your animations"
            arcDemo.show((d && d.scene) || "all")
        } else if (o.ev === "result") {
            root.runningCommand = false
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
            pointerHide.restart()
        } else if (o.ev === "heard") {
            if (d.how === "wake") { root.wake(); root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }   // a new request replaces the running one
            else if (d.addressed && d.request) { root.wake(); root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "draw2") {   // drawing v2 (shell/draw/DrawOverlay.qml): upsert / remove / clear / pen
            drawOverlay.handle(d)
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
            root.wake()
        } else if (o.ev === "review") {
            root.startReview(d)
        } else if (o.ev === "review_end") {
            root.endReview(d)
        } else if (o.ev === "review_settings") {
            root.reviewSettings = root.cleanReviewSettings(d)
        } else if (o.ev === "review_suggest") {
            if (d && d.id && d.text) { root.reviewSuggest = d; root.wake(); suggestFade.restart() }
        } else if (o.ev === "orb") {                  // NIMBUS-ORB: the daemon asks for a scene (nimbusd.orb_note)
            arc.noteOrb(d && d.kind, d)
        } else if (o.ev === "updated") {
            root.updating = true; updatingClear.restart()
        } else if (o.ev === "exit") {
            root.extConnecting = false; root.runningCommand = false
            if (d.ok) arc.noteOrb("offline", { on: false })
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
    Timer { id: pointerHide; interval: 1600; onTriggered: root.pointerShown = false }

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
        CloudOrb {
            visible: root.dragGhost && !root.heroOn
            x: root.ghostX - size / 2; y: root.ghostY - size / 2
            size: 44; opacity: 0.9
        }
        HeroOrb {           // the orb-only look's live drag copy: the same orb, at the cursor (grab offset kept), cross-fading with the real one
            opacity: root.dragGhost ? 1 : 0
            Behavior on opacity { NumberAnimation { duration: 140 } }
            visible: root.heroOn && opacity > 0.01
            ghost: true
            ui: root; arc: arcDemo
            orbSize: root.orbSize
            x: root.ghostX - width / 2; y: root.ghostY - height / 2
        }
        visible: root.busy || root.pointerShown || root.dragGhost || root.islandGhost || root.reviewBadge !== null || (root.heroOn && root.pointerPreMap)

        ReviewBadge {
            ui: root
            info: root.reviewBadge
        }

        CursorGuide {
            ui: root
            family: root.sans
            shown: root.pointerShown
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
    readonly property bool showResults: !stack.settings.visible && !askConsent && !confirm && !reviewLive
    onShowSettingsChanged: if (!showSettings) foldTimer.restart()
    onAskConsentChanged: if (askConsent) {
        showSettings = false
    }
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
        onTriggered: if (root.card && (root.card.type === "timer" || root.card.type === "reminder" || root.card.type === "media")) {
            if (stack.resultCard.hovered) { restart(); return }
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
        onTriggered: if (stack.resultCard.hovered) restart(); else root.card = null
    }
    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        client.write(JSON.stringify({ cmd: "card", what: what, arg: arg }) + "\n")
        cardFade.restart()
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (stack.tray.hovered) restart(); else if (!root.busy && !root.confirm && !root.reviewLive) { root.trayShown = false; foldTimer.restart() } }
    // The bar folds back to the orb: 4 s after a task ends in the orb-only look, 9 s when nothing was done.
    function foldState() {
        return { expanded: root.expanded, busy: root.busy, listening: root.listening, transcribing: root.transcribing,
                 inputFocus: input.activeFocus, inputDrafted: input.text !== "", settingsOpen: root.showSettings,
                 card: root.card !== null, confirm: root.confirm !== null, askConsent: root.askConsent,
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
        if (!expanded) showSettings = false
        if (expanded && !busy) armFold(9000)
        barReport.restart()
        if (heroOn) heroMorph(expanded)
    }

    // ---- the orb-only look's state machine (HeroLogic.js has the rules, tests/morph the checks)
    // Expand: the orb flies into the bar's avatar slot (340 ms) while the bar grows in 60 ms later. Collapse: the bar fades
    // and shrinks (220 ms), the orb flies home 80 ms after it started (300 ms). The window mask keeps the bar's shape
    // until the flight is 90 % done so there is never a dead click zone mid-flight.
    property bool barClosing: false           // the bar is still on screen while it folds
    property bool flyExpanded: false          // what HeroOrb is told: lags the collapse by 80 ms
    readonly property bool barShown: expanded || barClosing
    function heroMorph(open) {
        if (open) {
            flyTimer.stop(); closeDone.stop()
            const reopen = root.barClosing
            root.barClosing = false
            root.flyExpanded = true
            root.barHadFocus = false
            if (reopen) composer.reopen()
        } else {
            root.barClosing = true
            composer.fold()
            flyTimer.restart(); closeDone.restart()
        }
    }
    Timer { id: flyTimer; interval: 80; onTriggered: root.flyExpanded = false }
    Timer { id: closeDone; interval: 380; onTriggered: root.barClosing = false }
    onHeroOnChanged: { root.flyExpanded = root.expanded && root.heroOn; if (!root.heroOn) { root.barClosing = false; root.idleDim = false }; barReport.restart() }

    // Click away: the bar folds when it has had the keyboard once, lost it, and the pointer rests outside it.
    property bool barHadFocus: false
    property real awaySince: 0
    property real lastBusyEnd: 0            // a task just ended: the 4 s fold timer owns the bar, click-away waits
    Connections { target: root.input; function onActiveFocusChanged() { if (root.input.activeFocus) root.barHadFocus = true } }
    Timer {
        interval: 200; repeat: true; running: root.heroOn && root.expanded && !root.barClosing
        onTriggered: {
            const st = root.foldState()
            if (Date.now() - root.lastBusyEnd < 4000) { root.awaySince = 0; return }
            const r = HL.clickAway({ hadFocus: root.barHadFocus, inputFocus: st.inputFocus, pointerInside: barHover.hovered || root.orbHovered || root.dragGhost, since: root.awaySince }, Date.now())
            root.awaySince = r.since
            if (r.away && HL.mayCollapse(Object.assign(st, { inputFocus: false }))) { root.awaySince = 0; root.expanded = false }
        }
    }

    // Wallpaper behind the orb, probed at low rate while the orb is alone: the vignette strength follows its brightness.
    function probeCmd() {
        const g = HL.probeRegion(barWin.cx, barWin.cy, barWin.sw, barWin.sh, root.orbSize)
        const ox = barWin.screen ? barWin.screen.x : 0, oy = barWin.screen ? barWin.screen.y : 0
        const py = "import sys,re\nd=sys.stdin.buffer.read()\nm=re.match(rb'P6\\s+(\\d+)\\s+(\\d+)\\s+\\d+\\s',d)\n" +
                   "w,h=int(m[1]),int(m[2]);o=m.end();gw,gh=float(sys.argv[1]),float(sys.argv[2]);t=n=0\n" +
                   "for p in sys.argv[3:]:\n x,y=map(float,p.split(','));cx=int(x/gw*w);cy=int(y/gh*h)\n" +
                   " for j in range(max(0,cy-2),min(h,cy+3)):\n  for i in range(max(0,cx-2),min(w,cx+3)):\n   k=o+(j*w+i)*3;t+=.2126*d[k]+.7152*d[k+1]+.0722*d[k+2];n+=1\n" +
                   "print(t/n/255 if n else '')"
        return ["sh", "-c", 'grim -g "$1" -s 0.5 -t ppm - 2>/dev/null | python3 -c "$2" "${@:3}"', "sh",
                (g.x + ox) + "," + (g.y + oy) + " " + g.w + "x" + g.h, py, String(g.w), String(g.h)].concat(g.points.map(q => q[0] + "," + q[1]))
    }
    Process {
        id: shadeProbe
        objectName: "shadeProbe"
        stdout: SplitParser { onRead: data => { const l = parseFloat(data); if (isFinite(l)) root.orbShade = HL.shadeFromLuma(l) } }
    }
    Timer {
        interval: 3000; repeat: true; triggeredOnStart: true
        running: root.heroCollapsed && root.orbAdaptiveShade && !root.dragGhost && barWin.screen !== null && !root.reducedMotion
        onTriggered: if (!shadeProbe.running) { shadeProbe.command = root.probeCmd(); shadeProbe.running = true }
    }
    onOrbAdaptiveShadeChanged: if (!orbAdaptiveShade) orbShade = 0.40

    PanelWindow {
        id: barWin
        objectName: "barWin"
        screen: root.homeScreen
        // Drag the orb to move the bar; right-click it to put it back in the middle. The panel (640 wide) sits 60 px
        // inside this 760-wide window, so these limits keep the opened bar fully on screen.
        anchors { bottom: !barWin.top; top: barWin.top; left: true }
        readonly property real sw: screen ? screen.width : 1920
        readonly property real sh: screen ? screen.height : 1080
        readonly property var home: HL.defaultCenter(sw, sh, root.orbSize)
        readonly property real cx: root.orbCX < 0 ? sw / 2 : root.orbCX
        readonly property real cy: root.orbCY < 0 ? (root.heroOn ? home.y : sh - 76) : root.orbCY
        readonly property bool top: cy < sh / 2
        // The closed orb sits 380 in from the window's left. Its distance from the bar-side edge: 54 for the old capsule,
        // 84 (more for big orbs) for the hero orb.
        readonly property real inset: root.heroOn ? root.heroInset : 54
        readonly property var m: HL.windowMargins(cx, cy, sw, sh, inset, implicitHeight)
        margins {
            left: barWin.m.left
            bottom: barWin.m.bottomMargin
            top: barWin.m.topMargin
        }
        readonly property real winY: top ? margins.top : sh - margins.bottom - implicitHeight
        implicitWidth: 760
        implicitHeight: root.heroOn ? HL.WIN_H : HL.LEGACY_H   // fixed: resizing the layer made everything jump; the mask keeps clicks going through
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus"
        WlrLayershell.keyboardFocus: (root.confirm || root.askConsent) ? WlrKeyboardFocus.Exclusive
                                   : (root.expanded && !root.busy) ? WlrKeyboardFocus.OnDemand
                                   : (root.heroOn && root.orbHovered) ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        // Clickable: the orb's ellipse (never its glow), its stop chip and every visible card, plus the bar while it is open.
        // Old look: the 60 px capsule, or the whole bar and its cards when opened. Eight slots cover the card stack.
        mask: Region {
            // explicit geometry, bound to the orb's own position: an item-only Region kept the spot from before the orb settled, so clicks fell through
            Region {
                shape: RegionShape.Ellipse
                x: root.heroOn ? orb.x + orb.hit.x : 0
                y: root.heroOn ? orb.y + orb.hit.y : 0
                width: root.heroOn ? orb.hit.width : 0
                height: root.heroOn ? orb.hit.height : 0
            }
            Region { item: root.heroOn ? orb.stopChip : null }
            Region { item: root.barShown ? composer : (root.heroOn ? null : capsule) }
            Region { item: stack.hitItems.length > 0 ? stack.hitItems[0] : null }
            Region { item: stack.hitItems.length > 1 ? stack.hitItems[1] : null }
            Region { item: stack.hitItems.length > 2 ? stack.hitItems[2] : null }
            Region { item: stack.hitItems.length > 3 ? stack.hitItems[3] : null }
            Region { item: stack.hitItems.length > 4 ? stack.hitItems[4] : null }
            Region { item: stack.hitItems.length > 5 ? stack.hitItems[5] : null }
            Region { item: stack.hitItems.length > 6 ? stack.hitItems[6] : null }
            Region { item: stack.hitItems.length > 7 ? stack.hitItems[7] : null }
        }

        HoverHandler { id: barHover; enabled: root.barShown }

        // The cards: one column above the bar (or the orb) when it sits low, below it when it hangs from the top.
        CardStack {
            id: stack
            anchors.fill: parent
            ui: root
            down: barWin.top
            orbInset: root.heroInset
            gap: HL.cardGap(root.orbSize)
            edgeMargin: 24 + 116 + 10      // the open bar's height and gap, so cards sit just above it
            composerField: composer.field
        }

        // The bar's place: 640 wide, 24 in from the bar-side edge. The old capsule shrinks to the 60 px orb disc here.
        Item {
            id: capsule
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: barWin.top ? undefined : parent.bottom
            anchors.top: barWin.top ? parent.top : undefined
            anchors.bottomMargin: 24
            anchors.topMargin: 24
            width: root.heroOn || root.expanded ? 640 : 60
            height: root.heroOn || root.expanded ? 116 : 60
            opacity: root.idleHidden ? 0 : 1
            scale: root.idleHidden ? 0.7 : 1
            Behavior on opacity { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
            Behavior on scale { NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
            HoverHandler { enabled: !root.heroOn; onHoveredChanged: if (!root.heroOn) root.orbHovered = hovered }

            Rectangle {
                anchors.centerIn: parent; width: 60; height: 60; radius: 30
                color: root.glass; border.color: root.hairline
                visible: !root.heroOn && !root.expanded
            }
            Elevation { target: composer; level: 3; visible: composer.visible; opacity: composer.opacity }
            CommandBar {
                id: composer
                ui: root
                visible: root.heroOn ? root.barShown : root.expanded
                anchors.centerIn: parent
                width: 640
                transformOrigin: barWin.top ? Item.Top : Item.Bottom
            }
            // old look only: the face orb in its bordered disc, draggable
            CloudOrb {
                id: legacyOrb
                visible: !root.heroOn
                x: root.expanded ? 17 : 8; y: root.expanded ? 12 : 8
                size: 44
                opacity: root.dragGhost ? 0.25 : 1
                MouseArea {
                    id: orbDrag
                    enabled: !root.heroOn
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
                        const c = legacyOrb.mapToItem(null, legacyOrb.width / 2, legacyOrb.height / 2)   // the orb's centre now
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

        // The orb-only look: one big orb, no disc, no ring. It flies into the bar's avatar slot when the bar opens.
        HeroOrb {
            id: orb
            objectName: "heroOrb"
            visible: root.heroOn
            ui: root
            arc: arcDemo
            orbSize: root.orbSize
            expanded: root.flyExpanded
            avatarSlot: composer.avatarSlot
            cardsDown: barWin.top
            x: barWin.implicitWidth / 2 - width / 2
            y: (barWin.top ? root.heroInset : barWin.implicitHeight - root.heroInset) - height / 2
            opacity: HL.idleOpacity(root.idleDim, root.expanded)
            Behavior on opacity { NumberAnimation { duration: 600; easing.type: Easing.InOutSine } }
            onHoveredChanged: root.orbHovered = hovered
            onClicked: root.expanded ? root.talkDown() : root.toggle()
            onStopRequested: root.stop()
            // the bar window stays put while the button is down; the live copy in pointerWin carries the orb, clamped like the drop
            onDragMoved: (cx, cy) => {
                const c = HL.dragLanding(barWin.margins.left, barWin.winY, cx, cy, barWin.sw, barWin.sh, root.orbSize)
                root.ghostX = c.x; root.ghostY = c.y; root.dragGhost = true
            }
            onDragReleased: (cx, cy) => {
                const c = HL.dragLanding(barWin.margins.left, barWin.winY, cx, cy, barWin.sw, barWin.sh, root.orbSize)
                root.orbCX = c.x; root.orbCY = c.y
                root.dragGhost = false
                saveSettings()
            }
            onResetRequested: { root.orbCX = -1; root.orbCY = -1; saveSettings() }
        }
    }

    // Tell the daemon where the bar's visible parts are, so its screenshots hide only those (layout points).
    Timer { id: barReport; interval: 120; onTriggered: root.reportBar() }
    function reportBar() {
        if (!barWin.screen || !client.running) return
        const ox = barWin.screen.x + barWin.margins.left
        const oy = barWin.screen.y + barWin.winY
        const rects = []
        const add = (it, px, py, w, h) => {
            const p = it.mapToItem(null, px, py)
            rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + p.y), w: Math.round(w), h: Math.round(h) })
        }
        if (!root.heroOn) {
            const it = capsule
            const p = it.mapToItem(null, 0, 0)
            if (root.expanded) {
                // the bar and the cards above it, as one box (as before)
                const top = stack.hitItems.length ? Math.min(p.y, stack.mapToItem(null, 0, stack.hitRect.y).y) : p.y
                const bot = Math.max(p.y + it.height, stack.hitItems.length ? stack.mapToItem(null, 0, stack.hitRect.y + stack.hitRect.height).y : 0)
                rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + top), w: Math.round(it.width), h: Math.round(bot - top) })
            } else rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + p.y), w: Math.round(it.width), h: Math.round(it.height) })
        } else {
            if (root.barShown) add(composer, 0, 0, composer.width, composer.height)
            else {
                // the orb with its glow (1.75 x) and its caption
                const s = root.orbSize * 1.75
                add(orb, (orb.width - s) / 2, (orb.height - s) / 2, s, s)
                if (orb.caption.width > 0) add(orb.caption, 0, 0, orb.caption.width, orb.caption.height)
            }
            for (const it of stack.hitItems) add(it, 0, 0, it.width, it.height)
        }
        client.write(JSON.stringify({ cmd: "bar", rects: rects }) + "\n")
    }
    Connections { target: stack; function onHitRectChanged() { barReport.restart() } }
    Connections { target: barWin; function onWinYChanged() { barReport.restart() } }
    onOrbCXChanged: barReport.restart()
    onOrbSizeChanged: barReport.restart()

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
