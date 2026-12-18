// Nimbus: a voice/typed desktop assistant for Hyprland (Quickshell bar + overlay).
// Talk (Super+Alt+Z: tap to start/stop, or hold while speaking) or type in the bar; the daemon (nimbusd.py)
// asks Claude, then clicks, types and draws, and a pointer flies to each target first.
// Colours follow the current Caelestia scheme.

import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import Quickshell.Hyprland
import Quickshell.Widgets
import QtQuick
import QtQuick.Layouts
import QtQuick.Controls
import QtQuick.Shapes
import QtQuick.Effects

ShellRoot {
    id: root

    readonly property string home: Quickshell.env("HOME")
    readonly property string shellDir: Quickshell.shellDir
    readonly property string stateDir: home + "/.local/state/nimbus"

    // ---- settings (persisted)
    property string mode: "dry-run"          // "dry-run" | "drive"
    property bool driveConsent: false
    property string model: "claude-sonnet-5-5"
    property bool alwaysOn: false
    property bool askDeletes: false
    // Where the orb sits (its centre, in screen points), set by dragging it; -1 = bottom middle. In the top half of
    // the screen the bar hangs from the top and opens downward.
    property string connectMsg: ""   // result of "Connect a server" in settings
    property real orbCX: -1
    property real orbCY: -1
    property bool dragGhost: false   // while the orb is dragged, a copy follows the cursor; the bar moves on release
    property real ghostX: 0
    property real ghostY: 0
    // Out of the way when idle: the orb fades out after a few quiet seconds and comes back on hover, voice or work.
    property bool orbHovered: false
    property bool idleHidden: false
    readonly property bool orbActive: expanded || busy || listening || hearing || confirm !== null || askConsent || orbHovered || dragGhost
    onOrbActiveChanged: { if (orbActive) { idleHidden = false; hideTimer.stop() } else hideTimer.restart() }
    Timer { id: hideTimer; interval: 4000; running: true; onTriggered: if (!root.orbActive) root.idleHidden = true }
    property string dockPos: "top"     // where running things sit: top | top-right | bottom-right
    property bool hearing: false              // always-on: someone is speaking right now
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
    property string pendingText: ""          // waits for the drive consent card
    property bool askConsent: false
    property var confirm: null                // {id, summary, countdown_s, t0}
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
                root.mode = s.mode === "drive" ? "drive" : "dry-run"
                root.driveConsent = s.driveConsent === true
                if (s.model) root.model = s.model
                root.alwaysOn = s.alwaysOn === true
                root.askDeletes = s.askDeletes === true
                if (["top", "top-right", "bottom-right"].indexOf(s.dockPos) >= 0) root.dockPos = s.dockPos
                if (typeof s.orbCX === "number") root.orbCX = s.orbCX
                if (typeof s.orbCY === "number") root.orbCY = s.orbCY
            } catch (e) {}
        }
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ mode: root.mode, driveConsent: root.driveConsent, model: root.model, alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, dockPos: root.dockPos, orbCX: root.orbCX, orbCY: root.orbCY }))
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
        function settings(): void { root.expanded = true; root.showSettings = true }
    }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (!root.busy && !root.listening) {
            if (root.expanded && !root.confirm && !root.askConsent) root.expanded = false
            return
        }
        if (root.listening) { voice.write("cancel\n"); root.partial = ""; return }
        client.write(JSON.stringify({ cmd: "esc" }) + "\n")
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
        if (o.ready) { root.voiceReady = true; if (root.alwaysOn) voice.write("auto on\n") }
        if (o.speaking !== undefined) { root.hearing = o.speaking; if (!o.speaking && !root.listening) root.level = 0 }
        if (o.heard !== undefined) { client.write(JSON.stringify({ cmd: "heard", text: o.heard }) + "\n"); return }
        if (o.level !== undefined) root.level = o.level
        if (o.listening !== undefined) { root.listening = o.listening; if (!o.listening) root.level = 0 }
        if (o.partial !== undefined) root.partial = o.partial
        if (o.error) root.errorText = o.error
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
    Timer { id: heardClear; interval: 3500; onTriggered: if (root.status.startsWith("Heard") || root.status === "Listening…") root.status = "" }

    function finishRun(st) {
        {
            root.busy = false
            root.confirm = null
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
        } else if (o.ev === "think") {
            root.status = "Working…"
        } else if (o.ev === "say") {
            root.sayText = d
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
            cardFade.interval = d.type === "ring" ? 120000 : d.type === "timer" || d.type === "reminder" || d.type === "media" ? 20000 : 14000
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
        } else if (o.ev === "result") {
            const i = findStep(d.id)
            if (i >= 0) {
                steps.setProperty(i, "st", d.ok ? "ok" : "fail")
                if (!d.ok) steps.setProperty(i, "detail", d.error || "")
            }
            pointerHide.restart()
        } else if (o.ev === "heard") {
            if (d.how === "wake") { root.expanded = true; root.status = "Listening…"; heardClear.interval = 10000; heardClear.restart(); return }
            if (d.addressed && d.request && root.busy) { root.queued = d.request; root.stop() }   // a new request replaces the running one
            else if (d.addressed && d.request) { root.expanded = true; root.send(d.request) }
            else if (!root.busy) { root.status = "Heard “" + d.text + "”, not for me"; heardClear.interval = 3500; heardClear.restart() }
        } else if (o.ev === "draw") {
            if (d.clear) drawings.clear()
            else drawings.append({ did: d.id, json: JSON.stringify(d) })
        } else if (o.ev === "debug") {
            root.expanded = true
            root.sayText = o.data.error ? "Debug report failed: " + o.data.error
                                      : "Debug report saved: " + o.data.path
        } else if (o.ev === "connected") {
            root.connectMsg = d.ok ? "Added: " + d.models + " model" + (d.models === 1 ? "" : "s") + " now in the list" : d.error
            if (d.ok) srvInput.text = ""
        } else if (o.ev === "models") {
            if (d.models && d.models.length) root.models = d.models
        } else if (o.ev === "ready" || o.ev === "bridge") {
            if (o.ev === "ready") { barReport.restart(); if (o.data && o.data.models && o.data.models.length) root.models = o.data.models }
            if (d.bridge !== undefined) root.bridgeUp = d.bridge
            if (d.connected !== undefined) root.bridgeUp = d.connected
        } else if (o.ev === "confirm") {
            root.confirm = { id: d.id, summary: d.summary, countdown: Math.max(10, Math.min(120, d.countdown_s || 60)), t0: Date.now() }
            root.expanded = true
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

    Timer { id: rippleTimer; interval: 480; onTriggered: root.ripple++ }
    Timer { id: pointerHide; interval: 1600; onTriggered: root.pointerShown = false }

    ListModel { id: drawings }
    function removeDrawing(id) {
        for (let i = 0; i < drawings.count; i++) if (drawings.get(i).did === id) { drawings.remove(i); return }
    }

    // ================================================================ pointer companion
    PanelWindow {
        id: pointerWin
        anchors { top: true; bottom: true; left: true; right: true }
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus-pointer"
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        mask: Region {}   // never takes a click
        CloudOrb {
            visible: root.dragGhost
            x: root.ghostX - size / 2; y: root.ghostY - size / 2
            size: 44; opacity: 0.9
        }
        visible: root.busy || root.pointerShown || drawings.count > 0 || root.dragGhost

        // ---- drawings (text, arrows, circles, boxes) the agent puts over the screen
        Repeater {
            model: drawings
            delegate: Item {
                id: dw
                required property var model
                required property int index
                readonly property var d: JSON.parse(model.json)
                readonly property real ox: pointerWin.screen ? pointerWin.screen.x : 0
                readonly property real oy: pointerWin.screen ? pointerWin.screen.y : 0
                anchors.fill: parent
                opacity: 0
                Component.onCompleted: opacity = 1
                Behavior on opacity { NumberAnimation { duration: 260; easing.type: Easing.OutCubic } }

                // text: wraps to the screen's width, shrinks if it would still be too tall, and stays on screen
                Rectangle {
                    id: tbox
                    visible: dw.d.shape === "text"
                    readonly property real pad: dw.d.box ? (dw.d.size || 60) * 0.35 : 0
                    readonly property real margin: 24
                    readonly property real maxW: dw.width - 2 * margin - 2 * pad
                    readonly property real maxH: dw.height - 2 * margin - pad
                    width: txt.width + pad * 2; height: txt.height + pad
                    radius: Math.min(height / 2, (dw.d.size || 60) * 0.6)
                    x: dw.d.at ? Math.max(margin, Math.min(dw.width - width - margin, dw.d.at[0] - (dw.d.align === "left" ? 0 : width / 2))) : 0
                    y: dw.d.at ? Math.max(margin, Math.min(dw.height - height - margin, dw.d.at[1] - height / 2)) : 0
                    color: dw.d.box ? Qt.rgba(0, 0, 0, 0.72) : "transparent"
                    scale: 0.85
                    Component.onCompleted: scale = 1
                    Behavior on scale { NumberAnimation { duration: 420; easing.type: Easing.OutBack } }
                    TextMetrics { id: tm; font: txt.font; text: dw.d.text || "" }
                    Text {
                        id: txt
                        anchors.centerIn: parent
                        text: dw.d.text || ""
                        width: Math.min(tm.advanceWidth + 4, tbox.maxW)
                        height: Math.min(implicitHeight, tbox.maxH)
                        wrapMode: Text.WordWrap
                        horizontalAlignment: dw.d.align === "left" ? Text.AlignLeft : Text.AlignHCenter
                        fontSizeMode: Text.VerticalFit
                        minimumPixelSize: 14
                        color: dw.d.color || "white"
                        font.family: dw.d.font === "serif" ? "serif" : dw.d.font === "mono" ? "monospace" : root.sans
                        font.pixelSize: Math.max(8, dw.d.size || 60)
                        font.weight: Font.Black
                        style: dw.d.box ? Text.Normal : Text.Outline
                        styleColor: Qt.rgba(0, 0, 0, 0.85)
                    }
                }
                // arrow / line / circle / box
                Shape {
                    visible: dw.d.shape !== "text"
                    anchors.fill: parent
                    layer.enabled: true; layer.samples: 4
                    ShapePath {
                        strokeColor: dw.d.color || "#ff4d4d"
                        strokeWidth: dw.d.width || 6
                        capStyle: ShapePath.RoundCap; joinStyle: ShapePath.RoundJoin
                        fillColor: dw.d.shape === "box" && dw.d.fill ? Qt.alpha(dw.d.color || "#ff4d4d", 0.22) : "transparent"
                        PathSvg {
                            path: {
                                const d = dw.d, a = d.at || [0, 0]
                                if (d.shape === "line" || d.shape === "arrow") {
                                    let p = `M ${a[0]} ${a[1]} L ${d.to[0]} ${d.to[1]}`
                                    if (d.shape === "arrow") {
                                        const ang = Math.atan2(d.to[1] - a[1], d.to[0] - a[0]), L = 16 + (d.width || 6) * 3
                                        for (const s of [-0.5, 0.5])
                                            p += ` M ${d.to[0]} ${d.to[1]} L ${d.to[0] - L * Math.cos(ang + s)} ${d.to[1] - L * Math.sin(ang + s)}`
                                    }
                                    return p
                                }
                                if (d.shape === "circle") {
                                    const r = d.r || 60
                                    return `M ${a[0] - r} ${a[1]} A ${r} ${r} 0 1 0 ${a[0] + r} ${a[1]} A ${r} ${r} 0 1 0 ${a[0] - r} ${a[1]}`
                                }
                                if (d.shape === "box") {
                                    const w = d.size2[0], h = d.size2[1]
                                    return `M ${a[0]} ${a[1]} h ${w} v ${h} h ${-w} Z`
                                }
                                return ""
                            }
                        }
                    }
                }
                // a label at the arrow's tail
                Text {
                    visible: (dw.d.shape === "arrow" || dw.d.shape === "line") && (dw.d.text || "") !== ""
                    x: dw.d.at ? dw.d.at[0] - implicitWidth / 2 : 0
                    y: dw.d.at ? dw.d.at[1] - implicitHeight - 6 : 0
                    text: dw.d.text || ""; color: dw.d.color || "white"
                    font.family: root.sans; font.pixelSize: 30; font.weight: Font.Bold
                    style: Text.Outline; styleColor: Qt.rgba(0, 0, 0, 0.85)
                }
                Timer {
                    running: (dw.d.seconds || 0) > 0
                    interval: (dw.d.seconds || 30) * 1000
                    onTriggered: root.removeDrawing(dw.d.id)
                }
            }
        }

        Item {
            id: companion
            // The window's origin is the monitor's layout position.
            x: root.px - (pointerWin.screen ? pointerWin.screen.x : 0)
            y: root.py - (pointerWin.screen ? pointerWin.screen.y : 0)
            opacity: root.pointerShown ? 1 : 0
            Behavior on x { NumberAnimation { duration: 460; easing.type: Easing.OutCubic } }
            Behavior on y { NumberAnimation { duration: 460; easing.type: Easing.OutCubic } }
            Behavior on opacity { NumberAnimation { duration: 220 } }

            // Click ripple
            Rectangle {
                id: rip
                property real s: 0
                width: 64 * s; height: width; radius: width / 2
                x: -width / 2; y: -height / 2
                color: "transparent"
                border.color: root.col("primary", "#9bd0cc"); border.width: 3
                opacity: 1 - s
                Connections { target: root; function onRippleChanged() { ripAnim.restart() } }
                NumberAnimation on s { id: ripAnim; from: 0; to: 1; duration: 520; easing.type: Easing.OutCubic; running: false }
            }
            // Soft glow
            Rectangle {
                width: 46; height: 46; radius: 23
                x: -23; y: -23
                color: root.col("primary", "#9bd0cc")
                opacity: 0.22
                SequentialAnimation on scale {
                    loops: Animation.Infinite; running: companion.opacity > 0
                    NumberAnimation { from: 0.85; to: 1.15; duration: 700; easing.type: Easing.InOutSine }
                    NumberAnimation { from: 1.15; to: 0.85; duration: 700; easing.type: Easing.InOutSine }
                }
            }
            // The arrow, tip at (0, 0)
            Shape {
                x: 0; y: 0
                layer.enabled: true; layer.samples: 4
                ShapePath {
                    fillColor: root.col("primary", "#9bd0cc")
                    strokeColor: root.col("onPrimary", "#0d4845"); strokeWidth: 1.5
                    joinStyle: ShapePath.RoundJoin
                    startX: 0; startY: 0
                    PathLine { x: 0; y: 22 }
                    PathLine { x: 6; y: 16.5 }
                    PathLine { x: 10.5; y: 26 }
                    PathLine { x: 14.5; y: 24 }
                    PathLine { x: 10; y: 15 }
                    PathLine { x: 17.5; y: 15 }
                    PathLine { x: 0; y: 0 }
                }
            }
            // What it is about to do
            Rectangle {
                visible: root.pointerLabel !== ""
                x: 22; y: 22
                width: Math.min(lbl.implicitWidth + 20, 380); height: 28; radius: 14
                color: root.col("primary", "#9bd0cc")
                Text {
                    id: lbl
                    anchors.centerIn: parent; width: parent.width - 20
                    text: root.pointerLabel; elide: Text.ElideRight; horizontalAlignment: Text.AlignHCenter
                    font.family: "Rubik"; font.pixelSize: 13; font.weight: Font.Medium
                    color: root.col("onPrimary", "#0d4845")
                }
            }
        }
    }

    // ================================================================ bar + cards (Nimbus look)
    FontLoader { id: sansFont; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }
    readonly property string sans: sansFont.status === FontLoader.Ready ? sansFont.font.family : "Rubik"
    property bool showSettings: false
    // Nimbus palette: deep navy glass, cyan to violet accent.
    readonly property color glass: Qt.rgba(0.06, 0.08, 0.14, 0.42)
    readonly property color glassHi: Qt.rgba(0.08, 0.10, 0.17, 0.58)
    readonly property color hairline: Qt.rgba(1, 1, 1, 0.09)
    readonly property color cyan: "#5fe3ff"
    readonly property color violet: "#a78bfa"
    readonly property color ink: "#eef3ff"
    readonly property color dim: "#93a0bd"
    readonly property color danger: "#ff6b81"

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
        for (let i = live.count - 1; i >= 0; i--) if (!key || live.get(i).key === key) live.remove(i)
        liveRev++
    }
    Timer {
        id: dockTimer; interval: 3000
        onTriggered: if (root.card && (root.card.type === "timer" || root.card.type === "reminder" || root.card.type === "media")) {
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
    Timer { id: cardFade; interval: 14000; onTriggered: root.card = null }
    function cardAction(what, arg) {
        if (what === "dismiss") { root.card = null; return }
        client.write(JSON.stringify({ cmd: "card", what: what, arg: arg }) + "\n")
        cardFade.restart()
    }
    Timer { id: trayFade; interval: 4500; onTriggered: if (!root.busy && !root.confirm) root.trayShown = false }
    Timer { id: foldTimer; interval: 9000; onTriggered: if (!root.card && !root.busy && !root.listening && !root.confirm && !root.askConsent && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
    onBusyChanged: { if (busy) { trayShown = true; trayFade.stop(); foldTimer.stop() } else { trayFade.restart(); foldTimer.restart() } }
    onSayTextChanged: if (sayText !== "") { trayShown = true; if (!busy) trayFade.restart() }
    onErrorTextChanged: if (errorText !== "") { trayShown = true; trayFade.interval = 8000; trayFade.restart() }
    onExpandedChanged: { if (expanded && !busy) foldTimer.restart(); barReport.restart() }

    PanelWindow {
        id: barWin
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
        WlrLayershell.keyboardFocus: (root.confirm || root.askConsent) ? WlrKeyboardFocus.Exclusive
                                   : (root.expanded && !root.busy) ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        mask: Region { item: panel; Region { item: settingsCard } }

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

            // ---- drive consent
            GlassCard {
                Layout.row: panel.down ? 53 : 0
                id: consentCard
                visible: root.askConsent && root.expanded
                icon: "mouse"; title: "Let Nimbus drive?"
                focus: visible
                Keys.onReturnPressed: yes()
                Keys.onEscapePressed: no()
                function yes() {
                    root.driveConsent = true; root.mode = "drive"; root.askConsent = false; saveSettings()
                    if (root.pendingText) { const t = root.pendingText; root.pendingText = ""; root.send(t) }
                }
                function no() { root.askConsent = false; root.pendingText = "" }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; lineHeight: 1.2
                    font.family: root.sans; font.pixelSize: 13; color: root.dim
                    text: "Nimbus moves your mouse, clicks, scrolls and types in any app, and sends screenshots to the model you picked.\n" +
                          "It asks before deleting anything · Esc twice stops"
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight; spacing: 8
                    Pill { label: "Not now"; onClicked: consentCard.no() }
                    Pill { label: "Allow"; primary: true; onClicked: consentCard.yes() }
                }
            }

            // ---- confirmation (deleting something)
            GlassCard {
                Layout.row: panel.down ? 52 : 1
                id: confirmCard
                visible: root.confirm !== null && root.expanded
                icon: "shield"; title: "Allow this?"
                focus: visible
                Keys.onReturnPressed: root.answer(true)
                Keys.onPressed: ev => { if (ev.key === Qt.Key_N || ev.key === Qt.Key_Backspace) { root.answer(false); ev.accepted = true } }
                property real remain: 1
                Timer {
                    running: confirmCard.visible; interval: 100; repeat: true
                    onTriggered: {
                        if (!root.confirm) return
                        confirmCard.remain = Math.max(0, 1 - (Date.now() - root.confirm.t0) / (root.confirm.countdown * 1000))
                        if (confirmCard.remain <= 0) root.answer(false)
                    }
                }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap
                    text: root.confirm ? root.confirm.summary : ""
                    font.family: root.sans; font.pixelSize: 15; color: root.ink
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Rectangle {
                        Layout.fillWidth: true; height: 3; radius: 2; color: root.hairline
                        Rectangle {
                            width: parent.width * confirmCard.remain; height: parent.height; radius: 2
                            gradient: Gradient { orientation: Gradient.Horizontal
                                GradientStop { position: 0; color: root.cyan } GradientStop { position: 1; color: root.violet } }
                        }
                    }
                    Pill { label: "Deny"; hint: "N"; onClicked: root.answer(false) }
                    Pill { label: "Allow"; hint: "↵"; primary: true; onClicked: root.answer(true) }
                }
            }

            // ---- result card (weather, timer, now playing, system, maths...)
            Item {
                Layout.row: panel.down ? 51 : 2
                id: cardSlot
                visible: root.expanded && root.card !== null
                Layout.fillWidth: true
                implicitHeight: resultCard.implicitHeight
                Elevation { target: resultCard }
                ResultCard {
                    id: resultCard
                    width: parent.width
                    ui: root
                    d: root.card
                    onAction: (what, arg) => root.cardAction(what, arg)
                    opacity: cardSlot.visible ? 1 : 0
                    scale: cardSlot.visible ? 1 : 0.96
                    Behavior on opacity { NumberAnimation { duration: 180 } }
                    Behavior on scale { NumberAnimation { duration: 220; easing.type: Easing.OutBack } }
                }
            }

            // ---- reply / error bubble
            Item {
                Layout.row: panel.down ? 50 : 3
                visible: root.expanded && root.trayShown && (root.errorText !== "" || (root.sayText !== "" && (root.card === null || root.sayText === "Copied" || root.sayText === "Cancelled")))
                Layout.alignment: Qt.AlignLeft
                implicitWidth: Math.min(bubbleText.implicitWidth + 62, 640)
                implicitHeight: bubbleText.implicitHeight + 26
                Elevation { target: bubbleBg }
                Rectangle { id: bubbleBg; anchors.fill: parent; radius: 20; color: root.glass; border.color: root.hairline; border.width: 1 }
                Text {
                    x: 16; y: 13
                    text: root.errorText !== "" ? "error" : "auto_awesome"
                    font.family: "Material Symbols Rounded"; font.pixelSize: 18
                    color: root.errorText !== "" ? root.danger : root.cyan
                }
                Text {
                    id: bubbleText
                    x: 44; y: 13
                    width: Math.min(implicitWidth, 640 - 62)
                    text: root.errorText !== "" ? root.errorText : root.sayText
                    wrapMode: Text.Wrap; textFormat: root.errorText !== "" ? Text.PlainText : Text.MarkdownText
                    font.family: root.sans; font.pixelSize: 14; color: root.ink
                }
                MouseArea { anchors.fill: parent; onClicked: { root.errorText = ""; root.sayText = "" } }
            }

            // ---- steps: small chips stacked above the bar, left aligned, newest at the bottom
            Repeater {
                model: steps
                delegate: Item {
                    id: stepItem
                    required property int index
                    required property string label
                    required property string icon
                    required property string st
                    required property string detail
                    Layout.row: panel.down ? 1 + (steps.count - 1 - index) : 4 + index   // newest next to the bar
                    visible: root.expanded && root.trayShown && index >= steps.count - 4 && (root.card === null || stepItem.icon !== "bolt")
                    Layout.alignment: Qt.AlignLeft
                    Layout.leftMargin: 6
                    implicitWidth: Math.min(stepRow.implicitWidth + 24, 520)
                    implicitHeight: 34
                    opacity: st === "running" ? 1 : 0.86
                    Rectangle {
                        id: stepBg
                        anchors.fill: parent; radius: 12
                        color: root.glass
                        border.width: 1
                        border.color: stepItem.st === "running" ? Qt.alpha(root.cyan, 0.55)
                                    : stepItem.st === "fail" ? Qt.alpha(root.danger, 0.6) : root.hairline
                    }
                    RowLayout {
                        id: stepRow
                        anchors.left: parent.left; anchors.leftMargin: 9; anchors.verticalCenter: parent.verticalCenter
                        spacing: 9
                        Rectangle {
                            width: 18; height: 18; radius: 9
                            color: stepItem.st === "fail" ? root.danger : stepItem.st === "skip" ? root.hairline : root.cyan
                            opacity: stepItem.st === "running" ? 0.25 : 1
                            Text {
                                anchors.centerIn: parent
                                text: stepItem.st === "fail" ? "close" : stepItem.st === "skip" ? "remove" : "check"
                                visible: stepItem.st !== "running"
                                font.family: "Material Symbols Rounded"; font.pixelSize: 13; font.weight: Font.Bold
                                color: "#06212b"
                            }
                        }
                        Text {
                            visible: stepItem.st === "running"
                            Layout.leftMargin: -27; Layout.preferredWidth: 18
                            horizontalAlignment: Text.AlignHCenter
                            text: "progress_activity"; font.family: "Material Symbols Rounded"; font.pixelSize: 16; color: root.cyan
                            RotationAnimation on rotation { running: stepItem.st === "running"; loops: Animation.Infinite; from: 0; to: 360; duration: 900 }
                        }
                        Text {
                            Layout.maximumWidth: 470
                            text: stepItem.detail !== "" ? stepItem.label + "  ·  " + stepItem.detail : stepItem.label
                            elide: Text.ElideRight
                            font.family: root.sans; font.pixelSize: 13; color: root.ink
                        }
                    }
                }
            }

            // ---- bar row: the capsule, and the settings card above its right end
            Item {
                Layout.row: panel.down ? 0 : 100
                id: barRow
                Layout.fillWidth: true
                implicitHeight: 60

                Item {
                    id: capsule
                    anchors.horizontalCenter: parent.horizontalCenter
                    anchors.verticalCenter: parent.verticalCenter
                    width: root.expanded ? 640 : 60
                    height: 60
                    opacity: root.idleHidden ? 0 : 1
                    scale: root.idleHidden ? 0.7 : 1
                    Behavior on opacity { NumberAnimation { duration: 400; easing.type: Easing.OutCubic } }
                    Behavior on scale { NumberAnimation { duration: 400; easing.type: Easing.OutCubic } }
                    HoverHandler { onHoveredChanged: root.orbHovered = hovered }
                    Behavior on width { NumberAnimation { duration: 360; easing.type: Easing.OutQuint } }

                    Rectangle {
                        id: capBg
                        anchors.fill: parent; radius: 30
                        color: root.glass
                        border.width: 1
                        border.color: root.listening ? Qt.alpha(root.cyan, 0.65) : root.busy ? Qt.alpha(root.violet, 0.45) : root.hairline
                        Behavior on border.color { ColorAnimation { duration: 220 } }
                    }

                    CloudOrb {
                        id: orb
                        x: 8; anchors.verticalCenter: parent.verticalCenter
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
                            acceptedButtons: Qt.LeftButton | Qt.RightButton
                            onClicked: m => {
                                if (m.button === Qt.RightButton) { root.orbCX = -1; root.orbCY = -1; saveSettings(); return }
                                if (!dragging) root.expanded ? root.talkDown() : root.toggle()
                            }
                        }
                    }

                    // text / transcript / status
                    Item {
                        visible: root.expanded
                        opacity: root.expanded ? 1 : 0
                        Behavior on opacity { NumberAnimation { duration: 220 } }
                        anchors.left: orb.right; anchors.leftMargin: 14
                        anchors.right: actions.left; anchors.rightMargin: 10
                        anchors.top: parent.top; anchors.bottom: parent.bottom
                        clip: true
                        TextField {
                            id: input
                            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            visible: !root.busy && !root.listening && !root.transcribing
                            background: null; leftPadding: 0
                            placeholderText: root.status !== "" ? root.status : "Ask Nimbus…"
                            placeholderTextColor: root.dim
                            color: root.ink
                            font.family: root.sans; font.pixelSize: 16
                            onAccepted: root.send(text)
                            onTextChanged: foldTimer.restart()
                            Keys.onEscapePressed: root.expanded = false
                        }
                        ColumnLayout {
                            anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                            visible: !input.visible
                            spacing: 1
                            Text {
                                Layout.fillWidth: true; elide: Text.ElideLeft
                                text: root.partial !== "" ? root.partial : (root.listening ? "Listening…" : root.status)
                                font.family: root.sans; font.pixelSize: 16; color: root.ink
                            }
                            Text {
                                Layout.fillWidth: true; elide: Text.ElideRight
                                visible: text !== ""
                                text: (root.busy && root.partial !== "") ? root.status : ""
                                font.family: root.sans; font.pixelSize: 11; color: root.dim
                            }
                        }
                    }

                    RowLayout {
                        id: actions
                        visible: root.expanded
                        anchors.right: parent.right; anchors.rightMargin: 10
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: 8
                        // model chip: opens settings
                        Rectangle {
                            visible: !root.busy
                            height: 32; radius: 16; width: chipRow.implicitWidth + 26
                            color: chipMa.containsMouse || root.showSettings ? root.glassHi : "transparent"
                            border.color: root.hairline; border.width: 1
                            RowLayout {
                                id: chipRow
                                anchors.centerIn: parent; spacing: 4
                                Rectangle { visible: root.mode === "drive"; width: 6; height: 6; radius: 3; color: root.cyan }
                                Text { text: root.modelLabel(); font.family: root.sans; font.pixelSize: 13; color: root.ink }
                                Text { text: root.showSettings ? "expand_less" : "expand_more"; font.family: "Material Symbols Rounded"; font.pixelSize: 16; color: root.dim }
                            }
                            MouseArea { id: chipMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                        onClicked: root.showSettings = !root.showSettings }
                        }
                        // mic / send / stop
                        Rectangle {
                            id: micBtn
                            readonly property bool stopping: root.busy || root.listening
                            width: 40; height: 40; radius: 20
                            color: stopping ? Qt.alpha(root.danger, 0.9) : micMa.containsMouse ? root.glassHi : Qt.rgba(1, 1, 1, 0.06)
                            border.color: stopping ? "transparent" : root.hairline; border.width: 1
                            Behavior on color { ColorAnimation { duration: 160 } }
                            Text {
                                anchors.centerIn: parent
                                text: micBtn.stopping ? "stop" : (input.text.trim() !== "" ? "arrow_upward" : "mic")
                                font.family: "Material Symbols Rounded"; font.pixelSize: 21
                                color: micBtn.stopping ? "white" : root.ink
                            }
                            MouseArea { id: micMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                        onClicked: micBtn.stopping ? root.stop() : (input.text.trim() !== "" ? root.send(input.text) : root.talkDown()) }
                        }
                    }
                }
            }
        }

        // ---- settings card, floating above the model chip
        Item {
            id: settingsCard
            visible: root.showSettings && root.expanded && !root.busy
            width: 270
            height: setCol.implicitHeight + 32
            anchors.right: panel.right; anchors.rightMargin: 6
            anchors.bottom: panel.down ? undefined : panel.bottom; anchors.bottomMargin: 72
            anchors.top: panel.down ? panel.top : undefined; anchors.topMargin: 72
            Elevation { target: setBg; level: 3 }
            Rectangle { id: setBg; anchors.fill: parent; radius: 20; color: root.glassHi; border.color: root.hairline; border.width: 1 }
            ColumnLayout {
                id: setCol
                x: 16; y: 16; width: parent.width - 32
                spacing: 12
                RowLayout {
                    spacing: 8
                    Text { text: "tune"; font.family: "Material Symbols Rounded"; font.pixelSize: 18; color: root.ink }
                    Text { text: "Settings"; font.family: root.sans; font.pixelSize: 15; font.weight: Font.Medium; color: root.ink }
                }
                // Drive / Dry run
                Rectangle {
                    Layout.fillWidth: true; height: 36; radius: 18
                    color: Qt.rgba(1, 1, 1, 0.05); border.color: root.hairline; border.width: 1
                    Row {
                        anchors.fill: parent; anchors.margins: 3
                        Repeater {
                            model: [["drive", "Drive"], ["dry-run", "Dry run"]]
                            Rectangle {
                                required property var modelData
                                readonly property bool on: root.mode === modelData[0]
                                width: (parent.width) / 2; height: parent.height; radius: height / 2
                                gradient: on ? onGrad : null
                                color: "transparent"
                                Text { anchors.centerIn: parent; text: modelData[1]; font.family: root.sans; font.pixelSize: 13
                                       font.weight: on ? Font.Medium : Font.Normal; color: on ? "#06212b" : root.dim }
                                MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.setMode(modelData[0]) }
                            }
                        }
                    }
                    Gradient { id: onGrad; orientation: Gradient.Horizontal
                        GradientStop { position: 0; color: root.cyan } GradientStop { position: 1; color: Qt.lighter(root.violet, 1.15) } }
                }
                // Always listening
                RowLayout {
                    Layout.fillWidth: true; spacing: 10
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 1
                        Text { text: "Always listening"; font.family: root.sans; font.pixelSize: 13; color: root.ink }
                        Text { text: "Acts only when you talk to it"; font.family: root.sans; font.pixelSize: 11; color: root.dim }
                    }
                    Rectangle {
                        width: 42; height: 24; radius: 12
                        color: root.alwaysOn ? root.cyan : Qt.rgba(1, 1, 1, 0.12)
                        Behavior on color { ColorAnimation { duration: 150 } }
                        Rectangle {
                            width: 18; height: 18; radius: 9; y: 3
                            x: root.alwaysOn ? parent.width - width - 3 : 3
                            color: root.alwaysOn ? "#06212b" : root.ink
                            Behavior on x { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                        }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.setAlwaysOn(!root.alwaysOn) }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 10
                    ColumnLayout {
                        Layout.fillWidth: true; spacing: 1
                        Text { text: "Ask before deleting"; font.family: root.sans; font.pixelSize: 13; color: root.ink }
                        Text { text: "Off: it never stops to ask"; font.family: root.sans; font.pixelSize: 11; color: root.dim }
                    }
                    Rectangle {
                        width: 42; height: 24; radius: 12
                        color: root.askDeletes ? root.cyan : Qt.rgba(1, 1, 1, 0.12)
                        Behavior on color { ColorAnimation { duration: 150 } }
                        Rectangle {
                            width: 18; height: 18; radius: 9; y: 3
                            x: root.askDeletes ? parent.width - width - 3 : 3
                            color: root.askDeletes ? "#06212b" : root.ink
                            Behavior on x { NumberAnimation { duration: 150; easing.type: Easing.OutCubic } }
                        }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { root.askDeletes = !root.askDeletes; saveSettings() } }
                    }
                }
                Text { text: "Timers & music sit"; Layout.fillWidth: true; font.family: root.sans; font.pixelSize: 13; color: root.ink }
                RowLayout {
                    Layout.fillWidth: true; Layout.topMargin: -4; spacing: 6
                    Repeater {
                        model: [["top", "Top"], ["top-right", "Top right"], ["bottom-right", "Bottom right"]]
                        Rectangle {
                            required property var modelData
                            implicitWidth: dpT.implicitWidth + 18; implicitHeight: 26; radius: 13
                            color: root.dockPos === modelData[0] ? root.cyan : Qt.rgba(1, 1, 1, 0.08)
                            Text { id: dpT; anchors.centerIn: parent; text: parent.modelData[1]; font.family: root.sans; font.pixelSize: 12
                                   color: root.dockPos === parent.modelData[0] ? "#06212b" : root.ink }
                            MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { root.dockPos = parent.modelData[0]; saveSettings() } }
                        }
                    }
                }
                // a model server: home server, Ollama/LM Studio on another PC, OpenRouter... (address, then key if any)
                Text { text: "Connect a server"; Layout.fillWidth: true; font.family: root.sans; font.pixelSize: 13; color: root.ink }
                RowLayout {
                    Layout.fillWidth: true; Layout.topMargin: -4; spacing: 6
                    Rectangle {
                        Layout.fillWidth: true; implicitHeight: 30; radius: 10
                        color: Qt.rgba(1, 1, 1, 0.06); border.width: 1
                        border.color: srvInput.activeFocus ? Qt.alpha(root.cyan, 0.6) : root.hairline
                        TextInput {
                            id: srvInput
                            anchors { fill: parent; leftMargin: 10; rightMargin: 8 }
                            verticalAlignment: TextInput.AlignVCenter; clip: true
                            font.family: root.sans; font.pixelSize: 12; color: root.ink
                            selectionColor: root.cyan
                            onAccepted: srvGo.go()
                        }
                        Text {
                            anchors { left: parent.left; leftMargin: 10; verticalCenter: parent.verticalCenter }
                            visible: srvInput.text === "" && !srvInput.activeFocus
                            text: "192.168.0.62:8090  (key)"; font.family: root.sans; font.pixelSize: 12; color: root.dim
                        }
                    }
                    Rectangle {
                        id: srvGo
                        function go() { if (srvInput.text.trim() !== "") { root.connectMsg = "Checking…"; client.write(JSON.stringify({ cmd: "connect", text: srvInput.text }) + "\n") } }
                        implicitWidth: 56; implicitHeight: 30; radius: 10; color: root.cyan
                        Text { anchors.centerIn: parent; text: "Add"; font.family: root.sans; font.pixelSize: 12; font.weight: Font.DemiBold; color: "#06212b" }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: srvGo.go() }
                    }
                }
                Text {
                    visible: root.connectMsg !== ""; Layout.fillWidth: true; wrapMode: Text.WordWrap
                    text: root.connectMsg; font.family: root.sans; font.pixelSize: 11; color: root.dim
                }
                Rectangle {
                    Layout.fillWidth: true; implicitHeight: 34; radius: 10
                    color: dbgMa.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06)
                    Text {
                        anchors.centerIn: parent
                        text: "Save debug report"
                        font.family: root.sans; font.pixelSize: 13; color: root.ink
                    }
                    MouseArea {
                        id: dbgMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                        onClicked: client.write(JSON.stringify({ cmd: "debug" }) + "\n")
                    }
                }
                Text { text: "Model"; font.family: root.sans; font.pixelSize: 12; color: root.dim }
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: modelList.implicitHeight + 8
                    radius: 14; color: Qt.rgba(1, 1, 1, 0.04); border.color: root.hairline; border.width: 1
                    ColumnLayout {
                        id: modelList
                        x: 4; y: 4; width: parent.width - 8; spacing: 2
                        Repeater {
                            model: root.models
                            Rectangle {
                                required property var modelData
                                readonly property bool on: root.model === modelData[0]
                                Layout.fillWidth: true; height: 34; radius: 10
                                color: on ? Qt.alpha(root.cyan, 0.14) : mlMa.containsMouse ? Qt.rgba(1, 1, 1, 0.05) : "transparent"
                                RowLayout {
                                    anchors.fill: parent; anchors.leftMargin: 10; anchors.rightMargin: 10; spacing: 8
                                    Text { text: on ? "check" : modelData[1]; font.family: "Material Symbols Rounded"; font.pixelSize: 16
                                           color: on ? root.cyan : root.dim }
                                    Text { Layout.fillWidth: true; text: modelData[2]; font.family: root.sans; font.pixelSize: 13; color: root.ink }
                                }
                                MouseArea { id: mlMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor
                                            onClicked: { root.model = modelData[0]; saveSettings() } }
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
        const ox = barWin.screen.x + (barWin.screen.width - barWin.width) / 2
        const oy = barWin.screen.y + barWin.screen.height - barWin.height - 22
        const rects = []
        for (const it of [panel, settingsCard]) {
            if (!it.visible) continue
            const p = it.mapToItem(null, 0, 0)
            rects.push({ x: Math.round(ox + p.x), y: Math.round(oy + p.y), w: Math.round(it.width), h: Math.round(it.height) })
        }
        client.write(JSON.stringify({ cmd: "bar", rects: rects }) + "\n")
    }
    Connections { target: panel; function onHeightChanged() { barReport.restart() } function onWidthChanged() { barReport.restart() } }
    Connections { target: settingsCard; function onVisibleChanged() { barReport.restart() } }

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

    component GlassCard: Item {
        id: card
        property string icon
        property string title
        property color accent: root.cyan
        default property alias content: body.data
        Layout.fillWidth: true
        implicitHeight: body.implicitHeight + head.implicitHeight + 42
        Elevation { target: cardBg; level: 3 }
        Rectangle { id: cardBg; anchors.fill: parent; radius: 22; color: root.glassHi; border.color: Qt.alpha(card.accent, 0.35); border.width: 1 }
        RowLayout {
            id: head
            x: 18; y: 16; spacing: 8
            Text { text: card.icon; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: card.accent }
            Text { text: card.title; font.family: root.sans; font.pixelSize: 15; font.weight: Font.Medium; color: root.ink }
        }
        ColumnLayout {
            id: body
            x: 18; y: head.y + head.implicitHeight + 10
            width: parent.width - 36
            spacing: 12
        }
    }

    component IconButton: Rectangle {
        id: ib
        property string icon
        property bool filled: false
        property bool active: false
        property color tint: root.col("primary", "#9bd0cc")
        signal clicked
        width: 36; height: 36; radius: 18
        color: filled ? ib.tint : (ib.active ? Qt.alpha(ib.tint, 0.18) : (ibMa.containsMouse ? root.hairline : "transparent"))
        Behavior on color { ColorAnimation { duration: 150 } }
        Text {
            anchors.centerIn: parent; text: ib.icon
            font.family: "Material Symbols Rounded"; font.pixelSize: 20
            color: ib.filled ? root.col("onPrimary", "#0d4845") : (ib.active ? ib.tint : root.col("onSurfaceVariant", "#a2adac"))
        }
        MouseArea { id: ibMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: ib.clicked() }
    }

    component Segmented: Row {
        id: seg
        property var options: []     // [[value, icon, label]]
        property string value
        property bool busy: false
        signal picked(string v)
        spacing: 2
        Repeater {
            model: seg.options
            Rectangle {
                required property var modelData
                readonly property bool on: seg.value === modelData[0]
                height: 30; radius: 15; width: segRow.implicitWidth + 22
                color: on ? Qt.alpha(root.col("primary", "#9bd0cc"), 0.18) : (segMa.containsMouse ? root.hairline : "transparent")
                RowLayout {
                    id: segRow
                    anchors.centerIn: parent; spacing: 5
                    Text { text: on && seg.busy ? "progress_activity" : modelData[1]; font.family: "Material Symbols Rounded"; font.pixelSize: 15
                           color: on ? root.col("primary", "#9bd0cc") : root.col("onSurfaceVariant", "#a2adac") }
                    Text { text: modelData[2]; font.family: root.sans; font.pixelSize: 12
                           color: on ? root.col("onSurface", "#dce8e6") : root.col("onSurfaceVariant", "#a2adac") }
                }
                MouseArea { id: segMa; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: seg.picked(modelData[0]) }
            }
        }
    }

    component Pill: Rectangle {
        id: pill
        property string label
        property string hint: ""
        property bool primary: false
        signal clicked
        implicitWidth: pr.implicitWidth + 28; implicitHeight: 32; radius: 16
        color: primary ? root.cyan : (pma.containsMouse ? Qt.rgba(1, 1, 1, 0.12) : Qt.rgba(1, 1, 1, 0.06))
        RowLayout {
            id: pr
            anchors.centerIn: parent; spacing: 6
            Text { text: pill.label; font.family: root.sans; font.pixelSize: 13; font.weight: Font.Medium
                   color: pill.primary ? "#06212b" : root.ink }
            Text { visible: pill.hint !== ""; text: pill.hint; font.family: root.sans; font.pixelSize: 11
                   color: pill.primary ? Qt.alpha("#06212b", 0.6) : root.dim }
        }
        MouseArea { id: pma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.clicked() }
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
            Image {
                anchors.fill: parent
                source: Qt.resolvedUrl("assets/avatar.png")
                fillMode: Image.PreserveAspectCrop
                smooth: true; mipmap: true
                sourceSize: Qt.size(256, 256)
            }
        }
        // working: a violet arc spinning around her
        Shape {
            visible: root.busy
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
