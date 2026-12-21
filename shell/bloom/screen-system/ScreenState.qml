// ScreenState: the state behind the Screen and System beats of the bloom (shell/bloom/screen_beats.js). Host-agnostic, no drawing.
// It listens to the host's `daemonEvent(ev, data)` signal (shell.qml and bar.qml) and to ui.micMessage, and hands two things on:
// `ctx` (what screen_beats.js needs to pick a beat; only values that change rarely, so the beat is not rebuilt every frame) and the
// few fast values the overlays read directly (the fingertip, the pointer's target).
// Sources: subtitle, step / target (the pointer), region_select, draw (numbers on screen), card airdraw + airpointer, draw2 (marking up),
// camera, update_status / updated, offline (link flag), presence, wallet / shop (a locked wallet), mic messages, and the orb menu's widgets switch.
import QtQuick

QtObject {
    id: ss
    required property var ui

    // ---- Screen
    property var sub: null                          // {text, original, src, dst, error}
    property var ptr: null                          // {label, action, rect: [x, y, w, h] in desktop coordinates | null}
    property var region: null                       // {hint}
    property var badgeIds: ({})
    property int badgeN: 0
    property bool airOn: false
    property bool airDown: false
    property real airX: -1
    property real airY: -1
    property var inkIds: ({})
    property int ink: 0
    property bool pen: false
    property bool widgetsNote: false
    // ---- System
    property bool cam: false
    property bool _camWas: false
    property var update: null                       // {busy, version}
    property var net: null                          // {link}
    property var presence: null                     // {state}
    property bool walletAsk: false
    property var mic: ({ on: false, level: 0, noise: null, text: "", busy: false })

    readonly property var ctx: ({ sub: sub, ptr: ptr, spot: spot, region: region, badges: badgeN > 0 ? { n: badgeN } : null, air: airOn ? { on: true } : null,
                                  ink: ink, pen: pen, cam: cam, update: update, net: net, presence: presence, mic: mic,
                                  walletAsk: walletAsk, widgetsNote: widgetsNote })

    // ---- timers
    readonly property Timer subFade: Timer { id: subFade; interval: 4500; onTriggered: ss.sub = null }
    readonly property Timer ptrHide: Timer { interval: 1600; onTriggered: ss.ptr = null }
    property var spot: null                         // {rect, label}: what the answer is about, ringed while it shows ("spotlight")
    readonly property Timer spotHide: Timer { interval: 7000; onTriggered: ss.spot = null }
    readonly property Timer airHide: Timer { interval: 1600; onTriggered: { ss.airDown = false; ss.airX = -1 } }
    readonly property Timer badgeLapse: Timer { interval: 125000; onTriggered: { ss.badgeIds = ({}); ss.badgeN = 0 } }   // voice_click's overlay lapses by itself after 120 s without a clear event
    readonly property Timer camHide: Timer { interval: 6000; onTriggered: ss.cam = false }
    readonly property Timer widgetsHide: Timer { interval: 6000; onTriggered: ss.widgetsNote = false }
    readonly property Timer levelTick: Timer { interval: 250; repeat: true; running: ss.mic.on === true; onTriggered: ss.flushLevel() }
    property real _level: 0
    function flushLevel() {
        const q = Math.round(_level * 20) / 20
        if (q !== mic.level) mic = Object.assign({}, mic, { level: q })
    }

    // ---- daemon events
    function onEvent(ev, d) {
        d = d || {}
        switch (ev) {
        case "subtitle":
            if (d.clear) { sub = null; subFade.stop(); break }
            sub = { text: String(d.text || ""), original: String(d.original || ""), src: String(d.src || ""), dst: String(d.dst || ""), error: d.error ? String(d.error) : "" }
            subFade.interval = Math.max(3500, Math.min(9000, sub.text.length * 90)); subFade.restart()
            break
        case "step":
            if ((d.points || []).length > 0 && d.label) {
                ptr = { label: String(d.label), action: String(d.icon || ""), rect: ptr ? ptr.rect : null }
                ptrHide.restart()
            }
            break
        case "step_wait":
            if ((d.points || []).length > 0 && d.label) { ptr = { label: String(d.label), action: "", rect: null }; ptrHide.restart() }
            break
        case "target":
            if (d.clear) { if (ptr) ptr = { label: ptr.label, action: ptr.action, rect: null }; break }
            if (d.rect && d.rect.length === 4) {
                ptr = { label: String(d.label || (ptr ? ptr.label : "")), action: ptr ? ptr.action : "", rect: d.rect }
                ptrHide.restart()
            }
            break
        case "spotlight":
            if (d.clear || !d.rect || d.rect.length !== 4) { spot = null; spotHide.stop(); break }
            spot = { rect: d.rect, label: String(d.label || "") }
            spotHide.interval = Math.max(2000, Math.min(20000, Number(d.ms) || 7000)); spotHide.restart()
            break
        case "region_select": region = d.cancel ? null : { hint: String(d.hint || "") }; break
        case "region_waiting": region = null; break         // the drag is done: the daemon is waiting for the answer
        case "draw": drawEvent(d); break
        case "card":
            if (d.type === "airdraw") { airOn = d.state !== "removed"; if (!airOn) { airDown = false; airX = -1 } }
            break
        case "airpointer":
            if (d.on) { airOn = true; airDown = d.down === true; airX = Number(d.x); airY = Number(d.y); airHide.restart() }
            else { airDown = false; airX = -1 }
            break
        case "draw2": ink2(d); break
        case "camera": {
            const on = d.active === true && d.killed !== true
            if (on && !_camWas) { cam = true; camHide.restart() }
            else if (!on) cam = false
            _camWas = on
            break
        }
        case "update_status": update = { busy: String(d.busy || ""), version: update && update.version ? update.version : "" }; break
        case "updated": update = { busy: update ? update.busy : "", version: String(d.version || "") }; break
        case "offline": net = { link: d.link === false ? false : (d.link === true ? true : null) }; break
        case "presence": presence = { state: String(d.state || "") }; break
        case "wallet": case "shop":
            if (d.ok === false && /locked/i.test(String(d.error || "")) && !/unlock|create/.test(String(d.cmd || ""))) walletAsk = true
            else if (d.ok === true && /unlock|create/.test(String(d.cmd || ""))) walletAsk = false
            break
        }
    }
    // legacy "draw" events carry the numbers for voice click and the grid: text shapes with a box, one per number
    function drawEvent(d) {
        if (d.clear) {
            if (d.id !== undefined && d.id !== null && !badgeIds[String(d.id)]) return    // another overlay's single drawing went away, not the numbers
            badgeIds = ({}); badgeN = 0; badgeLapse.stop(); return
        }
        if (d.shape === "text" && d.box === true && /^\d+$/.test(String(d.text || ""))) {
            const m = Object.assign({}, badgeIds); m[String(d.id || badgeN)] = true
            badgeIds = m; badgeN = Object.keys(m).length; badgeLapse.restart()
        }
    }
    function ink2(e) {
        if (e.op === "upsert" && e.d && e.d.id !== undefined) { const m = Object.assign({}, inkIds); m[String(e.d.id)] = true; inkIds = m }
        else if ((e.op === "remove" || e.op === "hide") && e.id !== undefined) { const m = Object.assign({}, inkIds); delete m[String(e.id)]; inkIds = m }
        else if (e.op === "clear") inkIds = ({})
        else if (e.op === "pen") pen = e.on === true
        ink = Object.keys(inkIds).length
    }

    readonly property Connections hostEvents: Connections {
        target: ss.ui
        ignoreUnknownSignals: true
        function onDaemonEvent(ev, data) { ss.onEvent(ev, data) }
        function onMicMessage(m) { ss.onMic(m) }
        function onShowMicChanged() { ss.micOpen(ss.ui.showMic === true) }
        function onRegionOpenChanged() { if (ss.ui.regionOpen === false) ss.region = null }
        function onWidgetLayerVisibleChanged() { if (ss.ui.widgetLayerVisible === false) { ss.widgetsNote = true; ss.widgetsHide.restart() } else ss.widgetsNote = false }
    }

    // ---- the microphone setup: the meter runs while the beat is up (it used to run while MicCard was visible)
    function micSend(line) { if (ss.ui && ss.ui.micSend) ss.ui.micSend(line) }   // the host may not be bound yet
    function micOpen(on) {
        mic = ({ on: on, level: 0, noise: mic.noise, text: "", busy: false }); _level = 0
        if (on) { ss.micSend("mic list"); ss.micSend("mic meter on") } else ss.micSend("mic meter off")
    }
    function onMic(m) {
        if (!m || ss.ui.showMic !== true) return
        if (m.kind === "devices") { if (Number(m.floor) > 0) mic = Object.assign({}, mic, { noise: Math.round(20 * Math.log(Math.max(Number(m.floor), 1e-5)) / Math.LN10 * 10) / 10 }) }
        else if (m.kind === "level") _level = Math.max(0, Math.min(1, Number(m.level) || 0))
        else if (m.kind === "measuring") mic = Object.assign({}, mic, { busy: m.what === "test", text: m.what === "test" ? "" : mic.text })
        else if (m.kind === "floor") { mic = Object.assign({}, mic, { noise: Number(m.db), busy: false }); ss.micSend("mic meter on") }
        else if (m.kind === "speech") { mic = Object.assign({}, mic, { busy: false }); ss.micSend("mic meter on") }
        else if (m.kind === "test") { mic = Object.assign({}, mic, { busy: false, text: String(m.text || "") === "" ? "I heard nothing. Try again." : String(m.text) }); ss.micSend("mic meter on") }
        else if (m.kind === "error") mic = Object.assign({}, mic, { busy: false, text: String(m.error || "") })
    }

    // ---- what the pills and the marks do (intent kind "screen", data {op: ...}; see screen_intent.js for the host side)
    function act(d) {
        d = d || {}
        switch (d.op) {
        case "wallet_dismiss": walletAsk = false; break
        case "mic_test": ss.micSend("mic test"); break
        case "mic_close": ui.showMic = false; break
        }
    }
}
