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

ShellRoot {
    id: root

    // Whether the icon font is installed, asked once here (Qt.fontFamilies() builds the whole font list every call).
    readonly property bool iconFont: Qt.fontFamilies().includes("Material Symbols Rounded")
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
    property var keys: []            // API-key providers for settings: [{id, name, has, hint, help, env}]
    property var widgetList: []      // desktop widgets for the settings list (widgets.py), kept by WidgetLayer
    property var widgetTemplates: []
    property var widgetConfirm: null // a yes/no the widget runtime is asking: {token, id, kind, prompt}
    property string keyMsg: ""
    property var apis: []            // connected REST APIs for settings: [{name, base_url, auth, has_secret, ops, writes}]
    property string apiMsg: ""
    property string providerMsg: ""  // result of Add / Test / Find local models in settings
    property string connectMsg: ""   // result of "Connect a server" in settings
    property var mcp: []             // MCP servers for settings: [{name, type, enabled, what, state, error, tools}]
    property string mcpMsg: ""
    property var history: ({ items: [], total: 0, privacy: "full", days: 90 })   // the History page: rows + settings
    property string historyNote: ""
    property real orbCX: -1
    property real orbCY: -1
    property bool dragGhost: false   // while the orb is dragged, a copy follows the cursor; the bar moves on release
    property real ghostX: 0
    property real ghostY: 0
    // Out of the way when idle: the orb fades out after a few quiet seconds and comes back on hover, voice or work.
    property bool orbHovered: false
    property bool idleHidden: false
    readonly property bool orbActive: expanded || busy || listening || hearing || confirm !== null || reviewLive || askConsent || orbHovered || dragGhost
    onOrbActiveChanged: { wake(); if (orbActive) { idleHidden = false; hideTimer.stop() } else hideTimer.restart() }
    // The orb breathes (a one-pixel swell) for a few seconds after something happens, then keeps still: while it
    // animates the shell draws 60 frames a second, and a quiet bar should draw none.
    property bool calm: false
    function wake() { calm = false; calmTimer.restart() }
    Timer { id: calmTimer; interval: 8000; running: true; onTriggered: root.calm = true }
    onHearingChanged: wake()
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
    // [id, icon, name]; the daemon sends the full list (Claude plus any configured provider) when it starts
    property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]
    property bool expanded: false

    WidgetLayer { id: widgetLayer; ui: root }

    // ---- live state
    property bool busy: false
    property bool listening: false
    property bool voiceReady: false
    property bool showMic: false        // the microphone setup card (MicCard.qml)
    signal micMessage(var m)            // a {"mic": ...} line from voice/listen.py
    function micSend(line) { voice.write(line + "\n") }
    property bool transcribing: false
    property real level: 0
    property string partial: ""
    property string status: ""
    property string sayText: ""
    property string errorText: ""
    property string pendingText: ""          // waits for the drive consent card
    property bool askConsent: false
    property var confirm: null                // {id, summary, countdown_s, t0}
    property bool paused: false               // the task is held: "You moved the mouse", Pause, or "pause"
    property string pauseReason: ""
    property var stepWait: null               // {id, label}: step mode is waiting for Next / Skip / Stop
    property bool stepMode: false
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
            } catch (e) {}
            root.settingsLoaded = true; root.fitModel()
        }
        onLoadFailed: { root.settingsLoaded = true; root.fitModel() }   // a new install: no settings yet
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ mode: root.mode, driveConsent: root.driveConsent, model: root.model, alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, quiet: root.quiet, reducedMotion: root.reducedMotionSetting, setupHidden: root.setupHidden, dockPos: root.dockPos, islandX: root.islandX, islandY: root.islandY, orbCX: root.orbCX, orbCY: root.orbCY }))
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
    GlobalShortcut { appid: "nimbus"; name: "stop"; description: "Nimbus: stop the task"; onPressed: root.hotkeyAction("stop") }
    GlobalShortcut { appid: "nimbus"; name: "repeat"; description: "Nimbus: repeat the last request"; onPressed: root.hotkeyAction("repeat") }
    GlobalShortcut { appid: "nimbus"; name: "askscreen"; description: "Nimbus: what is this on the screen?"; onPressed: root.hotkeyAction("askscreen") }
    GlobalShortcut { appid: "nimbus"; name: "note"; description: "Nimbus: quick note"; onPressed: root.hotkeyAction("note") }
    IpcHandler {
        target: "nimbus"
        function hotkey(action: string): void { root.hotkeyAction(action) }
        function toggle(): void { if (root.hotkeyOn("toggle_bar")) root.toggle() }
        function talk(): void { if (root.hotkeyOn("push_to_talk")) { root.talkDown(); root.talkUp() } }
        function pttDown(): void { root.pttDown() }
        function pttUp(): void { root.pttUp() }
        function stop(): void { if (root.hotkeyOn("stop")) root.stop() }
        function esc(): void { root.pressEsc() }
        function ask(text: string): void { root.expanded = true; root.send(text) }
        function setMode(m: string): void { root.setMode(m) }
        function debug(): void { client.write(JSON.stringify({ cmd: "debug" }) + "\n") }
        function snap(): void { root.reportBar(); client.write(JSON.stringify({ cmd: "snap" }) + "\n") }
        function reloadExtension(): void { client.write(JSON.stringify({ cmd: "ext_reload" }) + "\n") }
        function settings(): void { root.page = 0; root.expanded = true; root.showSettings = true }
    }


    // ---- hotkeys page (hotkeys.py): the state the daemon sends, and what each action does
    property var hotkeys: ({ actions: [], supported: false, note: "", error: "", canForce: false })
    property string lastText: ""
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
    }

    // Modes (Work, Gaming, ...) can free a hotkey for other programs, and keep the mic to push-to-talk.
    function hotkeyOn(key) { return !(root.profile && root.profile.hotkeys_off && root.profile.hotkeys_off.includes(key)) }
    function setProfile(id) { toClient({ cmd: "profile", what: "set", name: id }) }
    function setAutoProfiles(on) { toClient({ cmd: "profile", what: "auto", on: on }) }
    function applyProfile(d) {
        root.profile = d
        if (d.model) root.model = d.model
        if (root.voiceReady) voice.write(root.alwaysOn && !root.profilePtt ? "auto on\n" : "auto off\n")
    }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (paletteModel.open) { paletteModel.close(); return }
        if (settingsCard.enabled) { settingsCard.close(); return }
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !root.askConsent) root.expanded = false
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
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.expanded = true; return }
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
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) { root.voiceReady = true; if (root.alwaysOn && !root.profilePtt) voice.write("auto on\n") }
        if (o.mic !== undefined) { root.micMessage(o.mic); return }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
        if (o.heard !== undefined) { client.write(JSON.stringify({ cmd: "heard", text: o.heard }) + "\n"); return }
        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = o.partial
        if (o.mic_notice) root.status = o.mic_notice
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
    function finishTalk() {
        voice.write("ptt up\n")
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
        command: ["python3", root.shellDir + "/../nimbusd_boot.py"]
        running: true
        onExited: (code, status) => {
            root.finishRun("")
            if (root.busy) root.errorText = "The agent stopped; restarting it"
            restartClient.restart()
        }
    }
    Timer { id: restartClient; interval: 1500; onTriggered: client.running = true }
    property bool bridgeUp: false
    property bool offline: false        // no internet: Nimbus works on this PC (local model, speech, voice)
    property int offlineQueued: 0           // requests waiting for the internet
    property string offlineHint: ""     // what the offline chip says on hover
    property string queued: ""   // said while a task ran: runs as soon as that task has stopped
    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status === "Listening…") root.status = "" }

    function finishRun(st) {
        {
            root.busy = false
            root.confirm = null
            root.paused = false; root.stepWait = null; root.review = null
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
        root.lastText = t
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        if (!client.running) { root.busy = false; root.errorText = "The agent is starting, try again"; client.running = true; return }
        client.write(JSON.stringify({ cmd: "run", text: t, mode: root.mode, model: root.model, ask_deletes: root.askDeletes, step_mode: root.stepMode }) + "\n")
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
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "a11y") {
            root.setA11y(d)
        } else if (o.ev === "say") {
            root.sayText = d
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
            if (d.type === "cancelled") {
                if (root.card && (!d.id || root.card.id === d.id)) root.card = null
                liveRemove(d.id || ""); return
            }
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            if (d.type === "ring") liveRemove(d.id)
            const lives = d.type === "timer" || d.type === "reminder" || d.type === "media"
            if (d.quiet) { if (lives) liveUpsert(d); return }   // an update for the island only
            if (lives && liveHas(d.id)) liveUpsert(d)
            root.card = d
            dockTimer.stop()
            if (lives) dockTimer.restart()
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "sticky" ? (d.pinned ? 86400000 : 120000) : (d.type === "ring" || d.type === "widget" || d.annotate) ? 120000 : d.type === "timer" || d.type === "reminder" || d.type === "media" ? 20000 : 14000
            cardFade.restart(); foldTimer.restart()
        } else if (o.ev === "step") {
            root.stepWait = null
            for (let i = 0; i < steps.count; i++) if (steps.get(i).st === "running") steps.setProperty(i, "st", "ok")
            steps.append({ cid: d.id, label: d.label, icon: d.icon, st: "running", detail: "" })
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
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
            pointerHide.restart()
        } else if (o.ev === "palette") {
            paletteModel.onResults(d)
        } else if (o.ev === "heard") {
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }   // a new request replaces the running one
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "subtitle") {
            subtitles.show(d)
        } else if (o.ev === "draw2") {   // drawing v2 (shell/draw/DrawOverlay.qml): upsert / remove / clear / pen
            drawOverlay.handle(d)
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
            if (d.open) { root.page = 7; root.expanded = true; root.showSettings = true }
        } else if (o.ev === "hotkeys") {
            root.hotkeys = d || root.hotkeys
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
        } else if (o.ev === "appearance") {
            root.onAppearance(d)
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
        } else if (o.ev === "ready" || o.ev === "bridge") {
            if (o.ev === "ready") { client.write(JSON.stringify({ cmd: "ptt" }) + "\n"); barReport.restart(); if (o.data && o.data.models && o.data.models.length) { root.models = o.data.models; root.fitModel() }
                                    if (d.setup) root.setup = d.setup
                                    if (d.keys) root.keys = d.keys
                                    if (d.apis) root.apis = d.apis
                                    if (d.usage) root.usage = d.usage }
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
            if (o.ev === "ready") root.toClient({ cmd: "widget_list" })
        } else if (o.ev && o.ev.indexOf("widget") === 0) {
            widgetLayer.onEvent(o.ev, d)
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
        visible: root.busy || root.pointerShown || root.dragGhost || root.islandGhost || root.reviewBadge !== null || subtitles.visible

        ReviewBadge {
            ui: root
            info: root.reviewBadge
        }

        Subtitles { id: subtitles; family: root.sans }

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
    readonly property var palette: paletteModel   // quick actions (Ctrl+K), see PaletteModel.qml
    PaletteModel { id: paletteModel; ui: root }
    function toClient(o) { client.write(JSON.stringify(o) + "\n") }
    readonly property var input: composer.field
    readonly property bool showResults: !settingsCard.visible && !paletteCard.visible && !askConsent && !confirm && !reviewLive
    onShowSettingsChanged: if (!showSettings) foldTimer.restart()
    onAskConsentChanged: if (askConsent) {
        showSettings = false
    }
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
    function toClient(message) { client.write(JSON.stringify(message) + "\n") }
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
        if (p === "custom" || !barWin.screen) return
        const side = p.split("-").pop(), sw = barWin.sw, sh = barWin.sh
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
    }
    function a11y(op, dir) { toClient({ cmd: "a11y", op: op, dir: dir || 0 }) }
    Shortcut { sequences: ["Ctrl+=", "Ctrl++"]; onActivated: root.a11y("text_step", 1) }
    Shortcut { sequence: "Ctrl+-"; onActivated: root.a11y("text_step", -1) }
    Shortcut { sequence: "Ctrl+0"; onActivated: toClient({ cmd: "a11y", op: "text_set", value: 1.0 }) }
    Shortcut { sequence: "Ctrl+Shift+H"; onActivated: toClient({ cmd: "a11y", op: "contrast", on: !root.hc }) }
    Shortcut { sequence: "Ctrl+Shift+R"; onActivated: root.a11y("read") }
    Shortcut { sequence: "Ctrl+Shift+S"; onActivated: root.a11y("stop") }
    Shortcut { sequence: "Ctrl+Shift+A"; onActivated: root.a11y("autoread_toggle") }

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
    Timer { id: foldTimer; interval: 9000; onTriggered: if (!(root.trayShown && (root.sayText !== "" || root.errorText !== "")) && !root.showSettings && !paletteModel.open && !root.card && !root.busy && !root.listening && !root.confirm && !root.review && !root.reviewSuggest && !root.askConsent && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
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
        implicitHeight: Math.round(620 * (1 + (root.fs - 1) * 0.6))   // fixed (taller only for large text): resizing the layer made everything jump; the mask keeps clicks going through
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus"
        WlrLayershell.keyboardFocus: (root.confirm || root.askConsent) ? WlrKeyboardFocus.Exclusive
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
            width: root.barWidth
            columns: 1
            rowSpacing: 10

            PermissionPrompt {
                id: permission
                ui: root
                Layout.row: panel.down ? 53 : 0
            }

            ColumnLayout {  // first-run checklist and the "test my setup" result share one slot
                Layout.fillWidth: true; spacing: 10
                visible: setupCard.visible || diagnoseCard.visible
                Layout.row: panel.down ? 52 : 1
                SetupCard { id: setupCard; ui: root }
                DiagnoseCard { id: diagnoseCard; ui: root }
            }

            MicCard {
                ui: root
                Layout.row: panel.down ? 52 : 1
            }

            UsageCard {
                ui: root
                Layout.row: panel.down ? 48 : 98
            }

            ProfileChip {
                ui: root
                Layout.row: panel.down ? 47 : 97
                ui: root
                Layout.row: panel.down ? 48 : 98
            }

            // ---- result card (weather, timer, now playing, system, maths...)
            Item {
                Layout.row: panel.down ? 51 : 2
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
                Layout.row: panel.down ? 50 : 3
            }

            QuickPalette {
                id: paletteCard
                Layout.row: panel.down ? 48 : 98
                transformOrigin: panel.down ? Item.Top : Item.Bottom
                ui: root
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
                    width: root.expanded ? root.barWidth : 60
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
                        width: root.barWidth
                        transformOrigin: panel.down ? Item.Top : Item.Bottom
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
