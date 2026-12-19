// Nimbus bar for Windows: a simplified version of shell/shell.qml in plain QtQuick (no Quickshell).
// Hosted by windows/bar.py, which provides `bridge` (talks to nimbusd.py and voice/listen.py) and builds
// ResultCard.qml next to this file from ../shell/ResultCard.qml, so there is one copy of the cards.
// A separate overlay window draws annotations and the cursor guide.
import QtQuick
import QtQuick.Layouts
import "ui" as UI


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
    property bool showSettings: false
    property int page: 0
    readonly property var input: composer.field
    readonly property bool showResults: !settingsCard.visible && !askConsent && !confirm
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
    readonly property color dim: UI.Theme.textDim
    readonly property color danger: UI.Theme.danger

    // Steps of the running task, in the shape UI.TaskTray wants: {id, label, status, elapsed, detail, error}
    property var stepArr: []
    readonly property string barStatus: {
        if (errorText !== "" && !busy) return "error"
        if (confirm || askConsent) return "awaiting"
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


    // ---------------------------------------------------------------- bridge
    Connections {
        target: bridge
        function onClient(line) { root.onClient(line) }
        function onVoice(line) { root.onVoice(line) }
        function onToggled() { root.toggle() }
        function onTalkPressed() { root.talkDown() }
        function onShown() { if (root.expanded && !root.busy) composer.focusInput() }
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
            root.driveConsent = s.driveConsent === true
            if (s.model) root.model = s.model
            // Settings saved before always-listening became the default (no "v") start with it on once.
            root.alwaysOn = s.v >= 2 ? s.alwaysOn === true : true
            root.askDeletes = s.askDeletes === true
            root.setupHidden = s.setupHidden === true
        } catch (e) {}
    }
    function saveSettings() {
        bridge.saveSettings(JSON.stringify({ v: 2, mode: root.mode, driveConsent: root.driveConsent, model: root.model,
                                            alwaysOn: root.alwaysOn, askDeletes: root.askDeletes, setupHidden: root.setupHidden }))
    }

    function toClient(o) { bridge.send(JSON.stringify(o)) }
    function toVoice(s) { bridge.voiceSend(s) }

    function toggle() {
        root.expanded = !root.expanded
        if (root.expanded && !root.busy) Qt.callLater(() => input.forceActiveFocus())
    }

    function pressEsc() {
        if (sheet.shown) return
        if (settingsCard.enabled) { settingsCard.close(); return }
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
        if (m === "drive" && !root.driveConsent) { root.askConsent = true; root.expanded = true; return }
        root.mode = m
        saveSettings()
    }

    function send(t) {
        t = (t || "").trim()
        if (t === "" || root.busy) return
        if (root.mode === "drive" && !root.driveConsent) { root.pendingText = t; root.askConsent = true; return }
        root.stepArr = []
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
                if (fresh || d.state === "preview") root.expanded = true
            }
        } else if (o.ev === "card") {
            if (d.type === "cancelled") { if (root.card && (!d.id || root.card.id === d.id)) root.card = null; return }
            if (d.quiet) return                       // updates for the Linux island only
            d.t0 = Date.now() / 1000
            if (d.type === "media") d.id = "media"
            root.card = d
            root.expanded = true; root.trayShown = true
            cardFade.interval = d.type === "ring" ? 120000 : (d.type === "timer" || d.type === "reminder" || d.type === "media") ? 20000 : 14000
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
        } else if (o.ev === "heard") {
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
            root.expanded = true
        } else if (o.ev === "exit") {
            if (!d.ok && d.error) root.errorText = d.error
            root.finishRun(d.ok ? "Done" + (d.ms ? " · " + (d.ms / 1000).toFixed(1) + " s" : "") : "")
        }
        // draw, bridge, snap: nothing to show on Windows yet
    }

    function answer(ok) {
        if (!root.confirm) return
        toClient({ cmd: "confirm", id: root.confirm.id, ok: ok })
        root.confirm = null
    }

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
        root.expanded = true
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
        onTriggered: if (resultCard.hovered) restart(); else root.card = null
    }
    // Time to read what is shown: ~3 words a second plus a pause, at least 6 s, at most 15 s (hover holds it, a click dismisses it)
    function readMs(t) { const w = String(t || "").trim().split(/\s+/).filter(x => x).length; return Math.max(6000, Math.min(15000, 2500 + w * 330)) }
    function fadeTray() { trayFade.interval = readMs(root.errorText || root.sayText); trayFade.restart() }
    Timer { id: trayFade; interval: 6000; onTriggered: if (bubble.paused) restart(); else if (!root.busy && !root.confirm) { root.trayShown = false; foldTimer.restart() } }
    Timer { id: foldTimer; interval: 9000
        onTriggered: if (!(root.trayShown && (root.sayText !== "" || root.errorText !== "")) && !root.showSettings && !root.card && !root.busy && !root.listening && !root.confirm && !root.askConsent && !input.activeFocus && input.text === "") { root.expanded = false; root.showSettings = false } }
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
            for (const it of [orbOnly, jobStrip, cardSlot, bubble, settingsCard, composer, sheet]) {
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
            }
        }
        // working: a violet arc around the face
        Rectangle {
            visible: root.busy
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

        SetupCard { ui: root }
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

    // One confirmation surface for the daemon's `confirm` and for the Drive consent. It covers the window, so the
    // mask below opens the whole window while it shows.
    UI.ConfirmSheet {
        id: sheet
        anchors.fill: parent
        z: 100
        promptId: root.confirm ? root.confirm.id : "consent"
        risk: root.confirm ? (root.confirm.risk || "medium") : "medium"
        title: root.confirm ? qsTr("Allow this action?") : qsTr("Let Nimbus control this computer?")
        summary: root.confirm ? root.confirm.summary : qsTr("In Drive mode Nimbus clicks, types and opens things for you. Dry run only shows what it would do.")
        countdownS: root.confirm ? root.confirm.countdown : 0
        verb: root.confirm ? "" : qsTr("Allow Drive")
        shown: root.confirm !== null || root.askConsent   // last: the sheet reads the fields above when it opens
        onDecide: (id, allow, scope) => {
            if (root.confirm) { root.answer(allow); return }
            const pending = root.pendingText
            root.pendingText = ""
            root.askConsent = false
            if (allow) { root.driveConsent = true; root.mode = "drive"; root.saveSettings() }
            if (allow && pending) root.send(pending)
        }
    }

    // Esc anywhere in the bar that no field took (the cards, the panel)
    Keys.onEscapePressed: root.pressEsc()
}
