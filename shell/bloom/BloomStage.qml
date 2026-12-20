// BloomStage: the whole bloom scene. The orb is the interface: whatever has to be said is drawn out of it by its own
// strands (StrandPill), the menu is five beads on its rim, idle it grows eyes, and it turns into numerals, a code or a record.
// API v1 (docs/bloom-port.md section 3.2). Host-agnostic: no Quickshell, no bridge calls. Everything host-specific goes
// through `host` (BloomHost); everything daemon-side comes in through `ui` (read-only here).
import QtQuick
import "../arc" as Arc
import "BloomLogic.js" as BL
import "BloomBeats.js" as BB
import "onboarding-care" as OC
import "onboarding-care/care_beats.js" as Care
import "modes_Beats.js" as MB
import "modes-notices" as MN
import "screen_beats.js" as SB
import "screen-system" as SS
import "cards-widgets" as Cards

Item {
    id: stage
    focus: true

    // ---- inputs
    required property var ui                    // the host's root state object (shell.qml root / bar.qml root)
    required property BloomHost host
    property bool active: host.visible && !host.screenLocked
    property int idleFps: 30
    property int maxFps: 60       // the orb's ceiling in every scene (the host lowers it where frames are costly)
    property bool offscreen: false              // software canvases, no wall-clock animation (stills, tests)
    property real fixedDt: 0
    property var beatOverride: null             // a prototype-style beat: draws it instead of what `ui` says (stills, design tests)

    // ---- outputs
    readonly property var beat: beatOverride || bstate.beat
    readonly property string beatId: beat ? beat.id : "resting"
    readonly property real orbD: host.orbPx(ui.orbSize || 112)
    readonly property rect wa: host.workArea
    readonly property point orbCenter: _orbC
    readonly property string pillSide: pill.side
    readonly property bool menuOpen: _menuOpen
    readonly property bool typing: pill.input && pill.shown
    readonly property var hitItems: host.hitItems
    readonly property string hitRects: host.hitRects
    readonly property real clock: _clock
    readonly property var pillItem: pill
    readonly property var camBeadObj: camBead       // the camera-in-use bead, for tests
    readonly property var modesObj: modes          // Modes and Notices state (shell/bloom/modes-notices), for tests
    readonly property var design0Obj: d0           // the design0_beats.js state (asleep, waking, looking, choice ...), for tests
    readonly property var orbView: orb
    readonly property var beadsItem: beads
    readonly property var eyesItem: eyes
    readonly property bool pillHovered: pill.hovered || (glance !== null && orbHover.hovered)
    readonly property var glance: beat?.glance || null
    property bool details: false
    readonly property bool compact: !!glance && !details
    // Keep the animated envelope / calendar next to its list of entries.
    readonly property bool showDial: compact || (!!glance && beatId === "your-day")
    // Keep details open through position and playback updates to the same song.
    readonly property string resultKey: glance ? JSON.stringify([beatId, glance.id, glance.title, glance.expr, glance.result, glance.from, glance.to, glance.label, glance.text]) : ""
    onResultKeyChanged: details = false
    function openTyping() { _menuOpen = false; panel = ""; intent("toggle", { open: true }) }
    function openMenu(on) { _menuOpen = on !== false; if (_menuOpen) Qt.callLater(() => menu.focusBead(0)) }
    function closeBeat() { if (beat.closeOp) { scr.act(beat.closeOp); emit("screen", beat.closeOp) } else emit("dismiss", {}) }
    function closeAll() {
        if (_menuOpen) { _menuOpen = false; return }
        if (details) { details = false; return }
        if (d0.dismiss()) return                   // design0_beats: the Done receipt goes, a password is left
        if (panel !== "") { panel = ""; intent("dismiss", {}); return }
        if (beat.closeOp) { closeBeat(); return }
        intent("dismiss", {})
    }
    function snapshotBeats() { return BB.BEAT_IDS.slice() }
    // stills and tests drive time by hand
    function step(dt) { _clock += dt; pill.paint(); beads.step(dt) }
    signal intent(string kind, var data)
    signal beatEntered(string id)   // the spec called this beatChanged: that clashes with the `beat` property's own change signal
    signal settingsRequested(string section)
    signal orbDragged(real cx, real cy)
    signal orbDropped(real cx, real cy)

    // ---- local UI state
    property string panel: ""                   // "" | quick | model | jobs | cost (the orb menu's panels)
    property bool _menuOpen: false
    property bool menuTail: false
    on_MenuOpenChanged: { menuTail = true; menuTailTimer.restart() }
    Timer { id: menuTailTimer; interval: 900; onTriggered: stage.menuTail = false }
    property real _clock: 0
    property real nowMs: Date.now()
    property string notice: ""                  // a transient system notice: "offline" | "muted"
    property bool eyesOn: false
    property point _dragAt: Qt.point(-1, -1)    // the orb centre while it is dragged / just dropped
    property bool dragging: false
    readonly property point _orbC: {
        const home = _dragAt.x >= 0 ? _dragAt : host.orbHome
        const c = BL.orbCenter(home, orbD, { x: wa.x, y: wa.y, w: wa.width, h: wa.height })
        return Qt.point(c.x, c.y)
    }
    onBeatIdChanged: { if (beatId !== "idle-the-eyes" && beatId !== "asleep") eyesOn = false; if (beatId !== "resting") eyesTimer.stop(); else if (!eyesOn) eyesTimer.restart(); if (beatId !== "idle-the-eyes" && beatId !== "asleep") d0.asleep = false; beatEntered(beatId) }
    Connections {
        target: host
        function onFocusRequested() { stage.openTyping() }
        function onMenuRequested() { stage.openMenu(true) }
        function onScreenChanged() { stage._dragAt = Qt.point(-1, -1) }
        function onOrbHomeChanged() { stage._dragAt = Qt.point(-1, -1) }
        function onPointerChanged() { d0.asleep = false }      // the pointer wakes the sleeping eyes
    }

    // The Ask box shows only when the user opened it (click on the orb, the hotkey). Left empty for 10 s it closes.
    // (live 2026-12-21: it sat open, idle, after requests from IPC, voice and other paths.)
    Timer {
        id: askIdle
        interval: 10000
        running: stage.beatId === "typing-a-request"
        onTriggered: { if (pill.typed === "" && stage.ui.askWanted !== undefined) stage.ui.askWanted = false; else restart() }
    }
    Connections { target: pill; function onTypedChanged() { if (askIdle.running) askIdle.restart() } }

    BloomState {
        id: bstate
        ui: stage.ui
        now: stage.nowMs
        ctx: ({ typing: stage.ui.expanded === true && stage.ui.askWanted !== false, panel: stage.panel, eyes: stage.eyesOn, notice: stage.notice, modes: modes.ctx, sys: scr.ctx, d0: d0.ctx, asleep: d0.asleep, deselected: stage.deselected, grantSel: stage.grantSel, addingFolder: stage.addingFolder, onb: onb.beat, care: stage.ui.card ? Care.fromCard(stage.ui.card, stage.nowMs) : null })
    }
    // the design's Asleep, Waking, Looking, A choice, repeating task, goal, install plan, bank check, paying and Done pills (design0_beats.js)
    D0State { id: d0; ui: stage.ui; beat: stage.beat; onIntent: (kind, data) => stage.emit(kind, data) }
    Timer { id: asleepTimer; interval: 45000; running: stage.beatId === "idle-the-eyes"; onTriggered: d0.asleep = true }
    // first-run setup: the wizard (shell/ui/OnboardingWizard) said by the orb
    OC.OnboardingFlow { id: onb; ui: stage.ui }
    readonly property var onboardingFlow: onb      // tests and the host read the setup state through this
    // Screen and System (screen_beats.js): subtitles, the pointer it guides, circle to ask, numbers to say, air draw, marking up, the update, the camera, away ...
    SS.ScreenState { id: scr; ui: stage.ui }
    readonly property var screenState: scr         // tests read it through this
    readonly property var screenKinds: SB.overlays(ui, ({ sys: scr.ctx }))
    // transient notices: shown once when they start, then they fade
    Connections {
        target: stage.ui
        ignoreUnknownSignals: true
        function onOfflineChanged() { if (stage.ui.offline) { stage.notice = "offline"; noticeTimer.restart() } else if (stage.notice === "offline") stage.notice = "" }
        function onLstateChanged() { if (stage.ui.lstate === "muted" || stage.ui.lstate === "privacy") { stage.notice = "muted"; noticeTimer.restart() } else if (stage.notice === "muted") stage.notice = "" }
    }
    Timer { id: noticeTimer; interval: 6000; onTriggered: stage.notice = "" }
    // the eyes are the idle look (the user: "idle animation should be eyes"): a moment of rest first, then the eyes
    // (the eyes beat itself must not switch the eyes off again: that looped resting -> eyes -> resting every 1.5 s, live 2026-12-21)
    Timer { id: eyesTimer; interval: 1500; running: stage.beatId === "resting" && !stage._menuOpen && !stage.eyesOn; onTriggered: stage.eyesOn = true }
    Timer { id: panelTimer; interval: 14000; running: stage.panel !== "" && stage.panel !== "quick" && !pill.hovered; onTriggered: stage.panel = "" }
    // wall-clock for countdowns and timers: only ticks while one is on screen
    readonly property bool live: !!(beat && (beat.countdown || beat.timer || beat.media || beat.elapsed || beat.tick || beat.subClock || beatId.startsWith("pairing")))
    Timer { interval: 250; repeat: true; running: stage.live && stage.active; onTriggered: stage.nowMs = Date.now() }

    // ---- the shared animation clock: one FrameAnimation, only while something moves
    readonly property bool moving: pill.t > 0.002 || beads.m > 0.01 || eyes.active || _menuOpen || code.grow > 0.01 || cover.opacity > 0.01 || menuTail || modes.toastOn || ring.visible || cardsLayer.moving || screenKinds.length > 0
    // Paced: a FrameAnimation ticks at the display rate (240 Hz here), and while it runs the whole window renders on every
    // tick. A timer at the rate the drawing needs lets the scene rest between frames: beads, strands and menu at 60 fps at
    // most, and idle (only the eyes move, nothing is being said) at 30.
    readonly property bool calm: eyes.active && !pill.shown && !_menuOpen && !modes.toastOn && !ring.visible && !cardsLayer.moving && cover.opacity < 0.01 && code.grow < 0.01
    property int idleEyesFps: 30
    property real _lastTick: 0
    Timer {
        id: pace
        repeat: true
        interval: stage.calm ? Math.round(1000 / stage.idleEyesFps) : 16
        running: stage.active && stage.moving && !stage.offscreen && stage.maxFps >= 60
        onRunningChanged: stage._lastTick = 0
        onTriggered: {
            const now = Date.now()
            const dt = stage._lastTick > 0 ? Math.min(0.05, (now - stage._lastTick) / 1000) : 1 / 60
            stage._lastTick = now
            stage.step(dt * (stage.ui.reducedMotion ? 0.3 : 1))
        }
    }
    // A host with a frame ceiling (Windows: every frame of the full-screen layered window is copied whole) gets a timer at
    // that rate instead: a running FrameAnimation makes the window render at the display rate (60-240 Hz) even when the
    // step itself changes little, and the idle eyes keep `moving` true for good.
    Timer {
        property real last: 0
        running: stage.active && stage.moving && !stage.offscreen && stage.maxFps < 60
        repeat: true
        interval: Math.max(8, Math.round(1000 / Math.max(1, stage.maxFps)))
        onRunningChanged: last = 0
        onTriggered: {
            const now = Date.now(), dt = last > 0 ? (now - last) / 1000 : interval / 1000
            last = now
            stage.step(Math.min(0.1, dt) * (stage.ui.reducedMotion ? 0.3 : 1))
        }
    }

    // ---- what the beat says, with the live parts filled in
    readonly property var cd: beat ? beat.countdown : null
    readonly property real cdLeft: cd ? Math.max(0, (cd.end - nowMs) / 1000) : 0
    function leftText(s) { s = Math.ceil(s); return s >= 60 ? Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") : s + " s" }
    readonly property var tk: beat ? beat.tick : null          // a live clock inside the text or sub (design0_beats.js)
    readonly property string tickLive: tk ? tk.pre + MB.clockText(tk.dir > 0 ? nowMs / 1000 - tk.t0 : Math.ceil(tk.t0 - nowMs / 1000)) + tk.post : ""
    readonly property string textLive: tk && tk.field === "text" ? tickLive : (beat.text || "")
    readonly property string clockSub: beat.subClock ? beat.subClock.prefix + MB.clockText(nowMs / 1000 - beat.subClock.t0) : ""      // "for 2:14" (phone is watching)
    readonly property string subLive: (tk && tk.field === "sub" ? tickLive : (beat.sub || "")) + (cd ? ((beat.sub ? "  ·  " : "") + cd.text + " " + leftText(cdLeft)) : "") + (clockSub ? ((beat.sub ? "  ·  " : "") + clockSub) : "")
    readonly property real timerLeft: beat && beat.timer ? (beat.timer.paused ? Math.max(0, Math.ceil(beat.timer.left)) : Math.max(0, Math.ceil(beat.timer.end - nowMs / 1000))) : 0
    readonly property string figureText: {
        if (!beat) return ""
        if (beat.figure) return beat.figure
        if (beat.job) return beat.job.indeterminate ? "" : Math.min(99, Math.round(beat.job.pct)) + "%"
        if (beat.elapsed) return MB.clockText(nowMs / 1000 - beat.elapsed.t0)
        if (beat.timer) return Math.floor(timerLeft / 60) + ":" + String(timerLeft % 60).padStart(2, "0")
        return ""
    }
    readonly property real mediaProgress: {
        const m = beat ? beat.media : null
        if (!m || !(m.len > 0)) return -1
        return Math.max(0, Math.min(1, (m.pos + (m.playing && m.t0 > 0 ? nowMs / 1000 - m.t0 : 0)) / m.len))
    }
    function env(t) { return Math.max(0, 0.42 + 0.3 * Math.sin(t * 7.3) * Math.sin(t * 2.1) + 0.18 * Math.sin(t * 13)) }

    // ---- routing what the pill and the menu emit
    function emit(kind, data) { intent(kind, data); host.intent(kind, data) }
    property var grantSel: ({})            // Folder access rows picked for Remove: { path: true }
    property bool addingFolder: false      // Folder access is asking for a path
    property var deselected: ({})          // screen timeline rows the person put aside: { id: true }
    function runAct(a) {
        if (!a) return
        if (a.k === "modes") { modes.act(a.d); return }
        if (a.k === "onb") { onb.act(a.d || {}); return }
        if (a.k === "d0") { d0.act(a.d || {}); return }
        if (a.k === "panel" && a.d && a.d.op) { pill.panelAct(a.d.op); return }       // the open panel answers it itself (answers_beats.js)
        if (a.k === "panel") { panel = a.d.id; emit("menu", { id: a.d.id }); return }        // "Choose model" on the offline pill: the orb menu's own panel
        if (a.k === "screen") { scr.act(a.d); emit("screen", a.d || {}); return }            // Screen and System buttons (screen_intent.js is the host side)
        if (a.k === "copy") { host.copyText(a.d && a.d.text !== undefined ? a.d.text : ""); return }
        if (a.k === "tsel") { const m = Object.assign({}, deselected); if (m[a.d.id]) delete m[a.d.id]; else m[a.d.id] = true; deselected = m; return }     // a timeline moment put aside / picked again
        if (a.k === "gsel") { const m = Object.assign({}, grantSel); if (m[a.d.path]) delete m[a.d.path]; else m[a.d.path] = true; grantSel = m; return }     // a folder picked / put back in Folder access
        if (a.k === "gadd") { addingFolder = a.d.on === true; return }       // Folder access: the path field opens / closes
        if (a.k === "pick" && a.d && a.d.via === "model") panel = ""
        emit(a.k, a.d || {})
    }
    function actByName(name) { for (const a of (beat.acts || [])) if (a.t === name) return a; return null }
    function transportByName(name) { for (const t of (beat.transport || [])) if (t.n === name) return t; return null }

    // ---- the strand pill
    StrandPill {
        id: pill
        anchors.fill: parent
        wa: stage.wa
        cx: stage.orbCenter.x; cy: stage.orbCenter.y
        r: stage.orbD / 2 * (code.on ? 1.22 : beads.text.length > 4 ? 1.12 : beads.active ? 1.02 : 1)
        Behavior on r { enabled: !stage.offscreen; NumberAnimation { duration: 400; easing.type: Easing.OutCubic } }
        clock: stage._clock
        tint: stage.ui.hc ? stage.ui.cyan : orb.accent
        hc: stage.ui.hc === true
        offscreen: stage.offscreen
        reduced: stage.ui.reducedMotion === true
        family: stage.host.fontFamily
        label: stage.beat.label || ""
        text: stage.textLive
        sub: stage.subLive
        value: stage.beat.value || ""
        rows: stage.beat.rows || []
        actions: (stage.beat.acts || []).map(a => a.t)
        transport: (stage.beat.transport || []).map(t => t.n)
        panel: stage.beat.panel || ""
        panelData: stage.beat.panelData || null
        onPanelIntent: (k, d) => stage.emit(k, d)
        input: stage.beat.input === true
        secret: stage.beat.secret === true
        placeholder: stage.beat.hint || "Ask Nimbus anything…"
        caps: stage.beat.plain !== true
        progress: stage.mediaProgress
        countdown: stage.cd ? Math.max(0, Math.min(1, stage.cdLeft / stage.cd.total)) : -1
        dismissable: stage.beat.dismissable === true
        enabled: shown
        shown: stage.active && !stage.compact && (input || text !== "" || value !== "" || rows.length > 0 || panel !== "" || label !== "" || transport.length > 0)
        onAction: name => { const t = stage.transportByName(name); stage.runAct(t || stage.actByName(name)) }
        onPicked: i => { const r = (stage.beat.rows || [])[i]; if (r && r.pick) stage.runAct(r.pick) }
        onSubmitted: s => {
            if (stage.beat.onb) onb.submit(s)
            else if (stage.beat.walletUnlock) stage.emit("screen", { op: "wallet_unlock", value: s })
            else if (stage.beat.cvvTask !== undefined) stage.emit("screen", { op: "cvv", task: stage.beat.cvvTask, value: s })
            else if (stage.beat.addFolder) { if (s.trim() !== "") stage.emit("cards", { op: "grants", msg: { op: "add", path: s.trim() } }); stage.addingFolder = false }
            else if (stage.beat.secret) stage.emit("secret", { id: stage.beat.secretId, value: s })
            else if (stage.beat.search) stage.emit("palette", { run: true })
            else if (s.trim() !== "") stage.emit("submit", { text: s })
        }
        onClicked: if (stage.beat.dismissable && !d0.dismiss()) stage.closeBeat()
        onEscaped: stage.closeAll()
        onShownChanged: if (shown && input) Qt.callLater(() => pill.inputField.forceActiveFocus())
        onInputChanged: if (input && shown) Qt.callLater(() => pill.inputField.forceActiveFocus())
        Connections {
            target: pill.inputField
            function onTextChanged() { if (stage.beat.search) stage.emit("palette", { q: pill.inputField.text }) }
            function onCursorPositionChanged() {}
        }
    }

    readonly property string noteScene: modes.toastOn && modes.current && modes.current.scene ? String(modes.current.scene) : ""   // the orb's scene while a notice is up (Blocked an action: the vault)
    // ---- Modes and Notices (shell/bloom/modes-notices): the take-over ring, the notice toast, the state behind both
    MN.ModesState { id: modes; ui: stage.ui; panelOpen: stage.panel === "notices" }
    Connections { target: modes; function onHistoryRequested() { stage.panel = "notices" } }
    MN.ModesRing {
        id: ring
        on: stage.active && (modes.hot || stage.beat.hot === true)
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: pill.r
        clock: stage._clock
        offscreen: stage.offscreen
    }
    MN.ModesToast {
        id: toast
        anchors.fill: parent; z: 5
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: pill.r; tint: orb.accent; clock: stage._clock
        family: stage.host.fontFamily
        hc: stage.ui.hc === true
        note: modes.current; more: modes.moreText; serial: modes.serial
        onAction: { const a = modes.current ? modes.current.act : null; if (a) stage.runAct({ k: a.k, d: a.d }); modes.advance() }
        onExpired: modes.advance()
        onOpened: { modes.historyRequested(); modes.advance() }
    }

    // ---- the marks over the screen: subtitles, the ring round the target, the fingertip, the hidden-widgets hint
    SS.ScreenOverlays {
        id: screenMarks
        anchors.fill: parent; z: 3
        scr: scr
        kinds: stage.screenKinds
        origin: stage.host.origin
        level: stage.ui.feedbackLevel !== undefined ? String(stage.ui.feedbackLevel).toLowerCase() : "normal"
        tint: stage.ui.hc ? stage.ui.cyan : orb.accent
        family: stage.host.fontFamily
        clock: stage._clock
        hc: stage.ui.hc === true
        offscreen: stage.offscreen
    }

    // ---- the camera-in-use bead: on while any camera feature holds the camera (daemon "camera" event), Stop in its capsule
    CameraBead {
        id: camBead
        anchors.fill: parent; z: 6
        ui: stage.ui
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: pill.r
        family: stage.host.fontFamily
        hc: stage.ui.hc === true
        offscreen: stage.offscreen
        clock: stage._clock
        onStopRequested: modes.act({ "do": "camera_stop" })
    }

    // ---- the orb: the arc engine's globe, or beads forming a figure / eyes / a code / a record
    readonly property var arc: ui.arcCtl || null
    readonly property bool sim: beatOverride !== null || arc === null
    Arc.ArcView {
        id: orb
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        opacity: (stage.showDial || beads.active || code.on || eyes.active ? 0 : 1) * (stage.ui.idleDim === true && stage.beatId === "resting" ? 0.78 : 1)
        Behavior on opacity { enabled: !stage.offscreen; NumberAnimation { duration: beads.active ? 420 : 620; easing.type: Easing.InOutSine } }
        hero: true
        orbD: stage.orbD
        showTitle: false
        shade: 0
        glow: 0.55
        idleFps: stage.idleFps
        maxFps: stage.maxFps
        forceImage: stage.offscreen
        fixedDt: stage.fixedDt > 0 ? stage.fixedDt : (stage.offscreen ? 1 / 30 : 0)
        animate: stage.active && opacity > 0.01
        reducedMotion: stage.ui.reducedMotion === true
        scene: stage.beat.scene ? stage.beat.scene : (stage.noteScene !== "" ? stage.noteScene : (stage.arc && !stage.sim ? stage.arc.scene : "ready"))
        seq: stage.arc && !stage.sim ? stage.arc.seq : 0
        micLevel: stage.sim ? (scene === "userspeaking" || scene === "listening" ? stage.env(stage._clock) : 0) : stage.arc.micLevel
        speakLevel: stage.sim ? (scene === "speaking" || scene === "eq" ? stage.env(stage._clock * 0.9) : 0) : stage.arc.speakLevel
        aimX: stage.arc && !stage.sim ? stage.arc.aimX : 0.5
        aimY: stage.arc && !stage.sim ? stage.arc.aimY : 0.5
        scrollDir: stage.arc && !stage.sim ? stage.arc.scrollDir : 1
        keyCount: stage.arc && !stage.sim ? stage.arc.keyCount : 2
        muted: stage.arc && !stage.sim ? stage.arc.muted : false
        progress: stage.arc && !stage.sim ? stage.arc.progress : 0
        extra: stage.cd ? ({ cdLeft: stage.cdLeft, cdTotal: stage.cd.total, fraction: 1 - stage.cdLeft / stage.cd.total, filled: Math.floor(6 * (1 - stage.cdLeft / stage.cd.total)) })
               : (stage.arc && !stage.sim ? stage.arc.extra : ({}))
    }
    // One renderer for glanceable results on both hosts. Keep the previous
    // face alive only through the exit so the last frame can dissolve.
    Arc.ResultDial {
        id: dial
        objectName: "glanceDial"
        width: stage.orbD; height: width
        anchors.centerIn: orb
        family: stage.host.fontFamily
        maxFps: stage.maxFps
        reduced: stage.ui.reducedMotion === true || stage.offscreen
        paused: !stage.active || stage.offscreen
        interactive: stage.compact
        property var previous: null
        onOpacityChanged: if (opacity === 0 && !stage.showDial) previous = null
        payload: stage.showDial ? stage.glance : previous
        onPayloadChanged: if (stage.showDial) previous = payload
        opacity: stage.showDial ? 1 : 0
        visible: opacity > .001 && stage.active
        scale: .80 + .20 * opacity
        Behavior on opacity { enabled: !dial.reduced; NumberAnimation { duration: 320; easing.type: Easing.InOutSine } }
    }
    // idle: two small eyes instead of the globe; they follow the pointer while it moves
    property real lastMove: -10
    Connections { target: host; function onPointerChanged() { stage.lastMove = stage._clock } }
    BeadEyes {
        id: eyes
        active: stage.active && stage.beat.eyes === true
        asleep: stage.beat.asleep === true
        gpu: stage.host.gpuDraw
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        orbD: stage.orbD; clock: stage._clock; tint: orb.accent
        following: stage.host.pointer.x >= 0 && stage._clock - stage.lastMove < 2.5
        lookX: BL.look(stage.host.pointer.x, stage.host.pointer.y, stage.orbCenter.x, stage.orbCenter.y).x
        lookY: BL.look(stage.host.pointer.x, stage.host.pointer.y, stage.orbCenter.x, stage.orbCenter.y).y
    }
    // a code to scan: the orb's beads fly into the squares and settle on a pale tile a phone camera can read
    Item {
        id: code
        readonly property var m: stage.beat.qr || []
        readonly property bool on: m.length > 0
        readonly property real side: Math.round(stage.orbD * 1.18)
        property real grow: on ? 1 : 0
        Behavior on grow { enabled: !stage.offscreen; NumberAnimation { duration: code.on ? 1100 : 380; easing.type: Easing.InOutSine } }
        x: stage.orbCenter.x - side / 2; y: stage.orbCenter.y - side / 2; width: side; height: side
        visible: grow > 0.01
        Rectangle { anchors.fill: parent; radius: 22; color: "#f3f4ff"; opacity: Math.max(0, code.grow * 2.2 - 1.2); scale: 0.86 + 0.14 * code.grow }
        Canvas {
            anchors.fill: parent
            property real g: code.grow
            onGChanged: requestPaint()
            property var matrix: code.m
            onMatrixChanged: requestPaint()
            property color glow: orb.accent
            renderTarget: stage.offscreen ? Canvas.Image : Canvas.FramebufferObject
            renderStrategy: stage.offscreen ? Canvas.Cooperative : Canvas.Threaded
            onPaint: {
                const g = getContext("2d"); g.reset()
                const m = matrix, n = m.length
                if (n === 0) return
                const pad = 16, cell = (width - 2 * pad) / n, mid = width / 2
                const settled = Math.max(0, code.grow * 2.2 - 1.2)             // 0: loose glowing beads, 1: crisp dark squares
                g.fillStyle = settled > 0.5 ? "#0b1020" : String(glow)
                for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
                    if (m[y].charAt(x) !== "1") continue
                    const tx = pad + (x + 0.5) * cell, ty = pad + (y + 0.5) * cell
                    const far = Math.hypot(tx - mid, ty - mid) / (width * 0.7)
                    let k = Math.max(0, Math.min(1, code.grow * 1.9 - far * 0.9)); k = 1 - Math.pow(1 - k, 3)
                    if (k <= 0) continue
                    const px = mid + (tx - mid) * k, py = mid + (ty - mid) * k
                    const half = cell / 2 * (0.45 + 0.57 * settled), rr = half * (1 - settled) + 0.6 * settled
                    g.globalAlpha = 0.35 + 0.65 * k
                    g.beginPath(); g.roundedRect(px - half, py - half, 2 * half, 2 * half, rr, rr); g.fill()
                }
            }
        }
    }
    // the player: the cover turns inside the sound ring like a record
    Canvas {
        id: cover
        readonly property string src: stage.beat.cover || ""
        property bool loaded: false       // a shop's product photo only shows once it is really there; the player keeps its gradient record
        readonly property bool on: !stage.compact && (stage.beatId === "now-playing" || (src !== "" && loaded))
        width: Math.round(stage.orbD * 0.66); height: width
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        opacity: on ? 1 : 0
        scale: 0.7 + 0.3 * opacity
        visible: opacity > 0.01
        rotation: (stage._clock * 9) % 360
        renderTarget: stage.offscreen ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: stage.offscreen ? Canvas.Cooperative : Canvas.Threaded
        Behavior on opacity { enabled: !stage.offscreen; NumberAnimation { duration: 520; easing.type: Easing.InOutSine } }
        onWidthChanged: requestPaint()
        onSrcChanged: { loaded = false; if (src !== "") loadImage(src); requestPaint() }
        onImageLoaded: { loaded = src !== "" && isImageLoaded(src); requestPaint() }
        onOnChanged: if (on) requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            const w = width, c = w / 2
            g.beginPath(); g.arc(c, c, c - 1, 0, 2 * Math.PI); g.clip()
            if (src !== "" && isImageLoaded(src)) g.drawImage(src, 0, 0, w, w)
            else {
                g.fillStyle = "#b3202a"; g.fillRect(0, 0, w, w)
                const blobs = [[0.3, 0.35, 0.6, "#ff7a1a"], [0.72, 0.62, 0.55, "#ffc22e"], [0.25, 0.8, 0.45, "#e0265f"], [0.8, 0.2, 0.4, "#7a1fd1"], [0.5, 0.5, 0.25, "#fff1c9"]]
                for (const b of blobs) {
                    const gr = g.createRadialGradient(b[0] * w, b[1] * w, 0, b[0] * w, b[1] * w, b[2] * w)
                    gr.addColorStop(0, b[3]); gr.addColorStop(1, "rgba(0,0,0,0)")
                    g.fillStyle = gr; g.fillRect(0, 0, w, w)
                }
            }
            g.fillStyle = "#0a0b10"; g.beginPath(); g.arc(c, c, w * 0.045, 0, 2 * Math.PI); g.fill()      // the spindle hole
        }
    }
    BeadForm {
        id: beads
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        orbD: stage.orbD
        clock: stage._clock
        tint: orb.accent
        gpu: stage.host.gpuDraw
        text: stage.compact ? "" : stage.figureText
        glyph: stage.compact ? "" : stage.beat.glyph || ""
        level: stage.beat.level !== undefined ? stage.beat.level : -1
        fraction: stage.beat.timer ? Math.max(0, Math.min(1, stage.timerLeft / stage.beat.timer.total)) : stage.beat.job && !stage.beat.job.indeterminate ? Math.min(0.99, stage.beat.job.pct / 100) : -1
    }

    // ---- the Cards group: the profile notice, what keeps running beside the orb, the ring for a beat that needs your eye
    Cards.Layer { id: cardsLayer; stage: stage; anchors.fill: parent; tint: stage.ui.hc ? stage.ui.cyan : orb.accent }

    // ---- the orb's menu
    MouseArea { id: catcher; anchors.fill: parent; enabled: stage._menuOpen; z: -1; onClicked: stage._menuOpen = false }     // click away
    OrbMenu {
        id: menu
        anchors.fill: parent
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: stage.orbD / 2; tint: stage.ui.hc ? stage.ui.cyan : orb.accent; clock: stage._clock
        family: stage.host.fontFamily
        wa: stage.wa
        hc: stage.ui.hc === true
        open: stage._menuOpen
        widgetsHidden: stage.ui.widgetLayerVisible === false
        onChosen: id => {
            stage._menuOpen = false
            if (id === "widgets") { stage.emit("cards", { op: "widgets_toggle" }); return }
            if (id === "settings") { stage.settingsRequested(""); stage.host.openSettings(""); stage.emit("menu", { id: "settings" }) }
            else { stage.panel = id; stage.emit("menu", { id: id }) }
        }
        Keys.onEscapePressed: stage._menuOpen = false
    }

    // ---- the orb's own mouse: click, hold or right-click for the menu, drag to move
    Item {
        id: orbHit
        x: stage.orbCenter.x - width / 2; y: stage.orbCenter.y - height / 2
        width: Math.round(stage.orbD * 0.92); height: width
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: "Nimbus orb, " + (stage.beat.label || stage.beatId.replace(/-/g, " "))
        Accessible.description: stage.glance ? (stage.compact ? "Show details" : "Hide details") : ""
        HoverHandler { id: orbHover }
        Accessible.onPressAction: stage.orbClick()
        Keys.onReturnPressed: stage.orbClick()
        Keys.onSpacePressed: stage.orbClick()
        Keys.onMenuPressed: stage.openMenu(!stage._menuOpen)
        Rectangle { anchors.fill: parent; radius: width / 2; color: "transparent"; visible: orbHit.activeFocus; border.width: 2; border.color: stage.ui.hc ? "#ffffff" : Qt.lighter(orb.accent, 1.3) }
        MouseArea {
            id: orbMouse
            anchors.fill: parent
            cursorShape: drag ? Qt.ClosedHandCursor : Qt.PointingHandCursor
            acceptedButtons: Qt.LeftButton | Qt.RightButton
            property bool drag: false
            property point at
            property string pressedKey
            function inside(x, y) { const r = width / 2, dx = x - r, dy = y - r; return dx * dx + dy * dy <= r * r }
            onPressAndHold: if (!drag && inside(mouseX, mouseY)) { stage._menuOpen = true; drag = true }
            onPressed: m => {
                if (!inside(m.x, m.y)) { m.accepted = false; return }
                pressedKey = stage.resultKey
                at = mapToItem(stage, m.x, m.y); drag = false
                if (m.button === Qt.RightButton) { stage._menuOpen = !stage._menuOpen; drag = true }
            }
            onPositionChanged: m => {
                if (!pressed) return
                const p = mapToItem(stage, m.x, m.y)
                if (stage._menuOpen || !drag && Math.abs(p.x - at.x) + Math.abs(p.y - at.y) < 6) return
                drag = true; stage.dragging = true
                const c = stage.orbCenter
                const n = BL.clampOrb(c.x + p.x - at.x, c.y + p.y - at.y, stage.orbD, { x: stage.wa.x, y: stage.wa.y, w: stage.wa.width, h: stage.wa.height })
                stage._dragAt = Qt.point(n.x, n.y)
                at = p
                stage.orbDragged(n.x, n.y)
            }
            onReleased: {
                if (stage.dragging) {
                    stage.dragging = false
                    stage.orbDropped(stage._dragAt.x, stage._dragAt.y); stage.host.orbMoved(stage._dragAt.x, stage._dragAt.y)
                } else if (!drag && pressedKey === stage.resultKey) {
                    const pt = mapToItem(dial, mouseX, mouseY)
                    const a = stage.compact && dial.opacity > .9 ? dial.actionAt(pt.x, pt.y) : null
                    if (a && a[0] === "copy") { stage.runAct(stage.actByName("Copy")); dial.showCopied() }
                    else if (a && a[0] === "media") stage.emit("card", { name: "media", arg: a[1] })
                    else stage.orbClick()
                }
                drag = false
            }
            onDoubleClicked: { stage._dragAt = Qt.point(-1, -1); stage.host.orbMoved(-1, -1) }
        }
    }
    function orbClick() {
        if (_menuOpen) { _menuOpen = false; return }
        if (ui.busy === true) { emit("stop", {}); return }
        if (glance && ui.listening !== true) { details = !details; return }
        if (ui.listening === true || ui.expanded === true) { emit("talk", {}); return }
        emit("toggle", {})
    }

    // ---- what the host needs to know: where clicks land, whether it needs the keyboard
    readonly property var _hits: stage._menuOpen ? [catcher] : [orbHit, pill.hitBox, toast.hitBox, camBead.hitBox].concat(cardsLayer.hitItems)
    Binding { target: stage.host; property: "hitItems"; value: stage._hits }
    Binding { target: stage.host; property: "hitRects"; value: stage._rects() }
    function _rects() {
        const l = []
        if (_menuOpen) l.push([0, 0, width, height])
        else {
            const o = BL.orbHit(orbCenter.x, orbCenter.y, orbD); l.push(o)
            if (pill.hitBox.width > 0) l.push([pill.hitBox.x, pill.hitBox.y, pill.hitBox.width, pill.hitBox.height])
            if (toast.hitBox.width > 0) l.push([toast.hitBox.x, toast.hitBox.y, toast.hitBox.width, toast.hitBox.height])
            if (camBead.hitBox.width > 0) l.push([camBead.hitBox.x, camBead.hitBox.y, camBead.hitBox.width, camBead.hitBox.height])
            for (const r of cardsLayer.hitRects()) l.push(r)
        }
        return JSON.stringify(BB.hitList(l))
    }
    Binding { target: stage.host; property: "keyboardWanted"; value: stage.typing || stage._menuOpen || stage.beat.wantsKeys === true }
    // Exclusive keyboard focus blocks every other window on Hyprland until the pill goes (live 2026-12-21: "it wont let me
    // click anywhere on my pc till press done"). Only a field the user is typing a secret into (password, code) takes it.
    Binding { target: stage.host; property: "keyboardExclusive"; value: stage.beat.exclusive === true && (stage.beat.secret === true || stage.beat.input === true) }

    Keys.onReleased: e => { if (onb.keyUp(e)) e.accepted = true }
    Keys.onPressed: e => {
        if (onb.keyDown(e)) { e.accepted = true; return }
        if (beatId === "your-turn" && modes.key(e.key, beat.stepId)) { e.accepted = true; return }
        if (e.key === Qt.Key_Escape) { closeAll(); e.accepted = true }
        else if (e.key === Qt.Key_Comma && (e.modifiers & Qt.ControlModifier)) { openMenu(true); e.accepted = true }
    }
}
