// Nimbus: a voice/typed desktop assistant for Hyprland (Quickshell bar + overlay).
// Talk (Super+Alt+Z: tap to start/stop, or hold while speaking) or type in the bar; the daemon (nimbusd.py)
// asks Claude, then clicks, types and draws, and a pointer flies to each target first.
// Colours follow the current Caelestia scheme.

import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import Quickshell.Hyprland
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
    readonly property var models: [["claude-sonnet-5-5", "neurology", "Sonnet 5.5"], ["claude-opus-5-5", "neurology", "Opus 5.5"], ["claude-haiku-5-5", "bolt", "Haiku 5.5"]]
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
    function col(name, fallback) { return root.c[name] ? "#" + root.c[name] : fallback }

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
            } catch (e) {}
        }
    }
    function saveSettings() {
        mkdir.exec(["mkdir", "-p", root.stateDir])
        settingsFile.setText(JSON.stringify({ mode: root.mode, driveConsent: root.driveConsent, model: root.model }))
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
        command: [root.home + "/AI/caller/.venv/bin/python", root.shellDir + "/../voice/listen.py"]
        stdout: SplitParser { onRead: data => root.onVoice(data) }
        stderr: SplitParser { onRead: data => {} }
        onExited: (code, status) => { root.voiceReady = false; root.listening = false; voiceRestart.start() }
    }
    Timer { id: voiceRestart; interval: 3000; onTriggered: voice.running = true }

    function onVoice(line) {
        let o
        try { o = JSON.parse(line) } catch (e) { return }
        if (o.ready) root.voiceReady = true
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

    function finishRun(st) {
        {
            root.busy = false
            root.confirm = null
            pointerHide.restart()
            root.status = st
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
        root.sayText = ""; root.errorText = ""; root.partial = t
        root.status = "Thinking…"
        root.busy = true
        input.text = ""
        if (!client.running) { root.busy = false; root.errorText = "The agent is starting, try again"; client.running = true; return }
        client.write(JSON.stringify({ cmd: "run", text: t, mode: root.mode, model: root.model }) + "\n")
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
        } else if (o.ev === "draw") {
            if (d.clear) drawings.clear()
            else drawings.append({ did: d.id, json: JSON.stringify(d) })
        } else if (o.ev === "ready" || o.ev === "bridge") {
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
        visible: root.busy || root.pointerShown || drawings.count > 0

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

                // text
                Rectangle {
                    visible: dw.d.shape === "text"
                    readonly property real pad: dw.d.box ? (dw.d.size || 60) * 0.35 : 0
                    width: txt.implicitWidth + pad * 2; height: txt.implicitHeight + pad
                    radius: height / 2
                    x: dw.d.at ? dw.d.at[0] - (dw.d.align === "left" ? 0 : width / 2) : 0
                    y: dw.d.at ? dw.d.at[1] - height / 2 : 0
                    color: dw.d.box ? Qt.rgba(0, 0, 0, 0.72) : "transparent"
                    scale: 0.85
                    Component.onCompleted: scale = 1
                    Behavior on scale { NumberAnimation { duration: 420; easing.type: Easing.OutBack } }
                    Text {
                        id: txt
                        anchors.centerIn: parent
                        text: dw.d.text || ""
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

    // ================================================================ bar + cards
    FontLoader { id: sansFont; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }
    readonly property string sans: sansFont.status === FontLoader.Ready ? sansFont.font.family : "Rubik"
    property bool showSettings: false
    readonly property color glass: Qt.alpha(root.col("surfaceContainer", "#131b1a"), 0.94)
    readonly property color hairline: Qt.alpha(root.col("onSurface", "#dce8e6"), 0.08)

    PanelWindow {
        id: barWin
        anchors { bottom: true }
        margins { bottom: 26 }
        implicitWidth: 680
        implicitHeight: panel.implicitHeight + 40
        color: "transparent"
        exclusionMode: ExclusionMode.Ignore
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "nimbus"
        // Typing goes to the bar only when nothing runs: during a run every key belongs to the apps it drives.
        WlrLayershell.keyboardFocus: (root.confirm || root.askConsent) ? WlrKeyboardFocus.Exclusive
                                   : (root.expanded && !root.busy) ? WlrKeyboardFocus.OnDemand : WlrKeyboardFocus.None
        mask: Region { item: panel }

        ColumnLayout {
            id: panel
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 20
            anchors.horizontalCenter: parent.horizontalCenter
            width: 600
            spacing: 8

            // ---- drive consent
            GlassCard {
                id: consentCard
                visible: root.askConsent && root.expanded
                icon: "mouse"; title: "Let Nimbus drive?"; accent: root.col("tertiary", "#d5efff")
                focus: visible
                Keys.onReturnPressed: yes()
                Keys.onEscapePressed: no()
                function yes() {
                    root.driveConsent = true; root.mode = "drive"; root.askConsent = false; saveSettings()
                    if (root.pendingText) { const t = root.pendingText; root.pendingText = ""; root.send(t) }
                }
                function no() { root.askConsent = false; root.pendingText = "" }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; lineHeight: 1.15
                    font.family: root.sans; font.pixelSize: 13; color: root.col("onSurfaceVariant", "#a2adac")
                    text: "Nimbus will move your mouse, click, scroll and type in any app, and send screenshots of your screen to Claude (your Claude plan).\n" +
                          "It asks before deleting anything · Esc twice stops · move the mouse to take over"
                }
                RowLayout {
                    Layout.alignment: Qt.AlignRight; spacing: 8
                    Pill { label: "Not now"; onClicked: consentCard.no() }
                    Pill { label: "Allow"; primary: true; onClicked: consentCard.yes() }
                }
            }

            // ---- confirmation from the safety gate
            GlassCard {
                id: confirmCard
                visible: root.confirm !== null && root.expanded
                icon: "shield"; title: "Allow this step?"; accent: root.col("tertiary", "#d5efff")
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
                    font.family: root.sans; font.pixelSize: 14; color: root.col("onSurface", "#dce8e6")
                }
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    Rectangle {
                        Layout.fillWidth: true; height: 3; radius: 2
                        color: root.hairline
                        Rectangle { width: parent.width * confirmCard.remain; height: parent.height; radius: 2; color: root.col("tertiary", "#d5efff") }
                    }
                    Pill { label: "Deny"; hint: "N"; onClicked: root.answer(false) }
                    Pill { label: "Allow"; hint: "↵"; primary: true; onClicked: root.answer(true) }
                }
            }

            // ---- settings (behind the tune button)
            Item {
                visible: root.showSettings && root.expanded && !root.busy
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: setRow.implicitWidth + 16; implicitHeight: 44
                Elevation { target: setBg }
                Rectangle { id: setBg; anchors.fill: parent; radius: 22; color: root.glass; border.color: root.hairline; border.width: 1 }
                RowLayout {
                    id: setRow
                    anchors.centerIn: parent; spacing: 6
                    Segmented {
                        options: [["dry-run", "visibility", "Dry run"], ["drive", "mouse", "Drive"]]
                        value: root.mode
                        onPicked: v => root.setMode(v)
                    }
                    Rectangle { width: 1; height: 20; color: root.hairline }
                    Segmented {
                        options: root.models
                        value: root.model
                        onPicked: v => { root.model = v; saveSettings() }
                    }
                }
            }

            // ---- reply / error bubble
            Item {
                visible: root.expanded && (root.sayText !== "" || root.errorText !== "")
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: Math.min(bubbleText.implicitWidth + 60, 600)
                implicitHeight: bubbleText.implicitHeight + 24
                Elevation { target: bubbleBg }
                Rectangle { id: bubbleBg; anchors.fill: parent; radius: 20; color: root.glass; border.color: root.hairline; border.width: 1 }
                Text {
                    x: 16; y: 12 + 1
                    text: root.errorText !== "" ? "error" : "auto_awesome"
                    font.family: "Material Symbols Rounded"; font.pixelSize: 16
                    color: root.errorText !== "" ? root.col("error", "#fa746f") : root.col("primary", "#9bd0cc")
                }
                Text {
                    id: bubbleText
                    x: 42; y: 12
                    width: Math.min(implicitWidth, 600 - 60)
                    text: root.errorText !== "" ? root.errorText : root.sayText
                    wrapMode: Text.Wrap; textFormat: root.errorText !== "" ? Text.PlainText : Text.MarkdownText
                    font.family: root.sans; font.pixelSize: 14
                    color: root.col("onSurface", "#dce8e6")
                }
                MouseArea { anchors.fill: parent; onClicked: { root.errorText = ""; root.sayText = "" } }
            }

            // ---- steps: floating pills, newest at the bottom
            Repeater {
                model: steps
                delegate: Item {
                    id: stepItem
                    required property int index
                    required property string label
                    required property string icon
                    required property string st
                    required property string detail
                    readonly property bool shown: root.expanded && index >= steps.count - 4
                    visible: shown
                    Layout.alignment: Qt.AlignHCenter
                    implicitWidth: Math.min(stepRow.implicitWidth + 28, 600)
                    implicitHeight: 36
                    opacity: st === "running" ? 1 : (index === steps.count - 1 ? 0.95 : 0.7)
                    Behavior on opacity { NumberAnimation { duration: 200 } }
                    Elevation { target: stepBg }
                    Rectangle {
                        id: stepBg
                        anchors.fill: parent; radius: 18
                        color: root.glass
                        border.width: 1
                        border.color: stepItem.st === "running" ? Qt.alpha(root.col("primary", "#9bd0cc"), 0.6)
                                    : stepItem.st === "fail" ? Qt.alpha(root.col("error", "#fa746f"), 0.6) : root.hairline
                    }
                    RowLayout {
                        id: stepRow
                        anchors.centerIn: parent; spacing: 8
                        Text {
                            text: stepItem.st === "ok" ? "check_circle" : stepItem.st === "fail" ? "cancel"
                                : stepItem.st === "running" ? "progress_activity" : stepItem.st === "skip" ? "do_not_disturb_on" : stepItem.icon
                            font.family: "Material Symbols Rounded"; font.pixelSize: 17
                            color: stepItem.st === "fail" ? root.col("error", "#fa746f")
                                 : stepItem.st === "queued" || stepItem.st === "skip" ? root.col("onSurfaceVariant", "#a2adac") : root.col("primary", "#9bd0cc")
                            RotationAnimation on rotation { running: stepItem.st === "running"; loops: Animation.Infinite; from: 0; to: 360; duration: 900 }
                        }
                        Text {
                            Layout.maximumWidth: 520
                            text: stepItem.detail !== "" ? stepItem.label + "  ·  " + stepItem.detail : stepItem.label
                            elide: Text.ElideRight
                            font.family: root.sans; font.pixelSize: 13
                            color: root.col("onSurface", "#dce8e6")
                        }
                    }
                }
            }

            // ---- the capsule
            Item {
                id: capsule
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: root.expanded ? 600 : 52
                implicitHeight: 52
                Behavior on implicitWidth { NumberAnimation { duration: 320; easing.type: Easing.OutQuint } }

                Elevation { target: capBg; level: 3 }
                Rectangle {
                    id: capBg
                    anchors.fill: parent; radius: 26
                    color: root.glass
                    border.width: 1
                    border.color: root.listening ? Qt.alpha(root.col("primary", "#9bd0cc"), 0.7)
                                : root.busy ? Qt.alpha(root.col("primary", "#9bd0cc"), 0.35) : root.hairline
                    Behavior on border.color { ColorAnimation { duration: 200 } }
                }

                // The orb: idle sparkle, spinning while it works, a live waveform while listening.
                Item {
                    id: orb
                    x: 8; y: 8; width: 36; height: 36
                    Rectangle {
                        anchors.fill: parent; radius: 18
                        gradient: Gradient {
                            orientation: Gradient.Horizontal
                            GradientStop { position: 0; color: root.col("primary", "#9bd0cc") }
                            GradientStop { position: 1; color: root.col("tertiary", "#d5efff") }
                        }
                        opacity: root.listening ? 1 : 0.9
                        RotationAnimation on rotation { running: root.busy || root.transcribing; loops: Animation.Infinite; from: 0; to: 360; duration: 1600 }
                    }
                    Text {
                        visible: !root.listening
                        anchors.centerIn: parent
                        text: root.busy ? "progress_activity" : root.transcribing ? "graphic_eq" : "auto_awesome"
                        font.family: "Material Symbols Rounded"; font.pixelSize: 20
                        color: root.col("onPrimary", "#0d4845")
                        RotationAnimation on rotation { running: root.busy; loops: Animation.Infinite; from: 0; to: 360; duration: 1000 }
                        onTextChanged: if (!root.busy) rotation = 0
                    }
                    Row {
                        visible: root.listening
                        anchors.centerIn: parent; spacing: 3
                        Repeater {
                            model: 5
                            Rectangle {
                                required property int index
                                readonly property real k: [0.55, 0.85, 1, 0.8, 0.5][index]
                                width: 3; radius: 1.5
                                height: 4 + Math.min(1, root.level * 1.6) * 18 * k * (0.7 + 0.3 * Math.sin(Date.now() / 90 + index))
                                anchors.verticalCenter: parent.verticalCenter
                                color: root.col("onPrimary", "#0d4845")
                                Behavior on height { NumberAnimation { duration: 70 } }
                            }
                        }
                    }
                    MouseArea {
                        anchors.fill: parent; cursorShape: Qt.PointingHandCursor
                        onClicked: root.expanded ? root.talkDown() : root.toggle()
                    }
                    ToolTip.visible: false
                }

                // text / transcript / status
                Item {
                    visible: root.expanded
                    opacity: root.expanded ? 1 : 0
                    Behavior on opacity { NumberAnimation { duration: 200 } }
                    anchors.left: orb.right; anchors.leftMargin: 12
                    anchors.right: actions.left; anchors.rightMargin: 8
                    anchors.top: parent.top; anchors.bottom: parent.bottom
                    clip: true
                    TextField {
                        id: input
                        anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        visible: !root.busy && !root.listening && !root.transcribing
                        background: null; leftPadding: 0
                        placeholderText: root.status !== "" ? root.status : "Ask Nimbus, or press Super+Alt+Z and talk"
                        placeholderTextColor: root.col("onSurfaceVariant", "#a2adac")
                        color: root.col("onSurface", "#dce8e6")
                        font.family: root.sans; font.pixelSize: 15
                        onAccepted: root.send(text)
                        Keys.onEscapePressed: root.expanded = false
                    }
                    ColumnLayout {
                        anchors.left: parent.left; anchors.right: parent.right; anchors.verticalCenter: parent.verticalCenter
                        visible: !input.visible
                        spacing: 1
                        Text {
                            Layout.fillWidth: true; elide: Text.ElideLeft
                            text: root.partial !== "" ? root.partial : (root.listening ? "Listening…" : root.status)
                            font.family: root.sans; font.pixelSize: 15
                            color: root.col("onSurface", "#dce8e6")
                        }
                        Text {
                            Layout.fillWidth: true; elide: Text.ElideRight
                            visible: text !== ""
                            text: root.listening ? "Tap Super+Alt+Z to send · Esc cancels"
                                : (root.busy && root.partial !== "") ? root.status : ""
                            font.family: root.sans; font.pixelSize: 11; color: root.col("onSurfaceVariant", "#a2adac")
                        }
                    }
                }

                // right: mode badge, settings, send/stop
                RowLayout {
                    id: actions
                    visible: root.expanded
                    anchors.right: parent.right; anchors.rightMargin: 8
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    Rectangle {
                        visible: !root.busy
                        height: 26; radius: 13; width: modeLbl.implicitWidth + 36
                        color: root.mode === "drive" ? Qt.alpha(root.col("tertiary", "#d5efff"), 0.16) : root.hairline
                        RowLayout {
                            anchors.centerIn: parent; spacing: 4
                            Text { text: root.mode === "drive" ? "mouse" : "visibility"; font.family: "Material Symbols Rounded"; font.pixelSize: 14
                                   color: root.mode === "drive" ? root.col("tertiary", "#d5efff") : root.col("onSurfaceVariant", "#a2adac") }
                            Text { id: modeLbl; text: root.mode === "drive" ? "Drive" : "Dry run"; font.family: root.sans; font.pixelSize: 12
                                   color: root.mode === "drive" ? root.col("tertiary", "#d5efff") : root.col("onSurfaceVariant", "#a2adac") }
                        }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: root.setMode(root.mode === "drive" ? "dry-run" : "drive") }
                    }
                    IconButton {
                        visible: !root.busy
                        icon: "tune"; active: root.showSettings
                        onClicked: root.showSettings = !root.showSettings
                    }
                    IconButton {
                        readonly property bool stopping: root.busy || root.listening
                        icon: stopping ? "stop" : (input.text.trim() !== "" ? "arrow_upward" : "mic")
                        filled: true
                        tint: stopping ? root.col("error", "#fa746f") : root.col("primary", "#9bd0cc")
                        onClicked: stopping ? root.stop() : (input.text.trim() !== "" ? root.send(input.text) : root.talkDown())
                    }
                }
            }
        }
    }

    component Elevation: RectangularShadow {
        property Item target
        property int level: 2
        anchors.fill: target
        radius: target ? target.radius : 0
        color: Qt.rgba(0, 0, 0, 0.55)
        blur: [0, 4, 10, 18][level]
        spread: 0
        offset.y: [0, 1, 3, 6][level]
    }

    component GlassCard: Item {
        id: card
        property string icon
        property string title
        property color accent
        default property alias content: body.data
        Layout.fillWidth: true
        implicitHeight: body.implicitHeight + head.implicitHeight + 42
        Elevation { target: cardBg; level: 3 }
        Rectangle { id: cardBg; anchors.fill: parent; radius: 22; color: root.glass; border.color: Qt.alpha(card.accent, 0.35); border.width: 1 }
        RowLayout {
            id: head
            x: 18; y: 16; spacing: 8
            Text { text: card.icon; font.family: "Material Symbols Rounded"; font.pixelSize: 19; color: card.accent }
            Text { text: card.title; font.family: root.sans; font.pixelSize: 15; font.weight: Font.Medium; color: root.col("onSurface", "#dce8e6") }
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
        color: primary ? root.col("primary", "#9bd0cc") : (pma.containsMouse ? Qt.alpha(root.col("onSurface", "#dce8e6"), 0.12) : root.hairline)
        RowLayout {
            id: pr
            anchors.centerIn: parent; spacing: 6
            Text { text: pill.label; font.family: root.sans; font.pixelSize: 13; font.weight: Font.Medium
                   color: pill.primary ? root.col("onPrimary", "#0d4845") : root.col("onSurface", "#dce8e6") }
            Text { visible: pill.hint !== ""; text: pill.hint; font.family: root.sans; font.pixelSize: 11
                   color: pill.primary ? Qt.alpha(root.col("onPrimary", "#0d4845"), 0.6) : root.col("onSurfaceVariant", "#a2adac") }
        }
        MouseArea { id: pma; anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.PointingHandCursor; onClicked: pill.clicked() }
    }
}
