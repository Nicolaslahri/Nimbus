// ArcDemo: shows every arc scene on the orb, one after another, with its name as the caption.
//
//   ArcController { id: arc; ui: root }
//   ArcDemo { id: arcDemo; base: arc; ui: root }
//   HeroOrb { arc: arcDemo }          // anything that reads an ArcController can read this instead
//
// ArcDemo is a transparent proxy: while it is not running every property is the real controller's, so the orb behaves
// exactly as before. While it runs it feeds the orb the scenes of ArcScenes.js (all of them, in registry order) with
// synthetic levels and inputs (mic, speech, aim, countdown, code digits, progress), and `demoCaption` carries
// "<scene id> · <what it means>" for the orb's caption.
//
//   arcDemo.start()          // every scene once, holdMs each
//   arcDemo.show("thinking") // one scene, held for singleMs (or until stop())
//   arcDemo.stop()           // back to the real state (also: a real request or the talk hotkey ends it)
//
// Voice: "nimbus, show me your animations". Shell: `qs ipc call nimbus demo all|<scene>|stop`.
import QtQuick
import "ArcScenes.js" as Scenes

QtObject {
    id: d

    property var base: null                 // the real ArcController
    property var ui: null                   // the shell root: real work (busy, listening) ends the demo
    property int holdMs: 3200               // per scene in the full tour
    property int singleMs: 12000            // one scene shown on request
    readonly property var ids: Scenes.ids()

    // ---- state
    property bool running: false
    property string current: ""
    property int index: -1                  // position in the tour, -1 for a single scene
    property real t: 0                      // seconds into the current scene
    property int _seq: 0
    readonly property real frac: Math.min(1, t / (index >= 0 ? holdMs : singleMs) * 1000)
    readonly property string demoCaption: running ? current + " · " + Scenes.get(current).subtitle : ""
    readonly property string demoName: running ? current : ""
    signal finished()

    // ---- the ArcController surface (HeroOrb / ArcView read these)
    readonly property string scene: running ? current : (base ? base.scene : "ready")
    readonly property int seq: running ? 100000 + _seq : (base ? base.seq : 0)
    readonly property string toolLabel: running ? "" : (base ? base.toolLabel : "")
    readonly property bool muted: running ? current === "muted" : (base ? base.muted : false)
    readonly property bool reviewing: running ? false : (base ? base.reviewing : false)
    property real micLevel: base && !running ? base.micLevel : _mic
    property real speakLevel: base && !running ? base.speakLevel : _speak
    property real aimX: base && !running ? base.aimX : _aimX
    property real aimY: base && !running ? base.aimY : _aimY
    property int scrollDir: base && !running ? base.scrollDir : 1
    property int keyCount: base && !running ? base.keyCount : 3
    property real progress: base && !running ? base.progress : (current === "ota" || current === "ignition" || current === "clone" ? frac : 0)
    readonly property var extra: running ? _extra : (base ? base.extra : ({}))

    property real _mic: 0
    property real _speak: 0
    property real _aimX: 0.5
    property real _aimY: 0.5
    property var _extra: ({})

    function known(id) { return ids.indexOf(id) >= 0 }

    function _enter(id) {
        current = id
        t = 0
        _seq++
        _tick(0)
    }
    function start() {
        index = 0
        _enter(ids[0])
        running = true
    }
    // one scene by id ("thinking", "loop-scroll"); "all" or "" runs the tour; "stop" / "off" ends it. Returns what happened.
    function show(id) {
        id = String(id || "").trim().toLowerCase()
        if (id === "stop" || id === "off" || id === "end") { stop(); return "stopped" }
        if (id === "" || id === "all" || id === "tour") { start(); return "tour of " + ids.length + " scenes" }
        if (!known(id)) return "unknown scene '" + id + "'; known: " + ids.join(", ")
        index = -1
        _enter(id)
        running = true
        return "showing " + id
    }
    function stop() {
        if (!running) return
        running = false
        current = ""
        index = -1
        finished()
    }
    function _next() {
        if (index < 0) { stop(); return }
        if (index + 1 >= ids.length) { stop(); return }
        index++
        _enter(ids[index])
    }

    // synthetic inputs for the scenes that read a level or a number (same shapes as the daemon sends)
    function _tick(dt) {
        const s = current
        const x = t
        const syl = 0.5 + 0.5 * Math.sin(x * 17.0) * Math.sin(x * 4.3 + 1.2)
        const word = 0.35 + 0.65 * Math.max(0, Math.sin(x * 2.7))
        _speak = (s === "speaking" || s === "eq") ? Math.max(0, Math.min(1, 0.12 + 0.75 * syl * word)) : 0
        _mic = s === "userspeaking" ? 0.25 + 0.55 * Math.abs(Math.sin(x * 5.1)) * (0.6 + 0.4 * Math.sin(x * 1.7))
             : s === "listening" ? 0.04 * (1 + Math.sin(x * 3)) : 0
        _aimX = 0.5 + 0.32 * Math.sin(x * 1.3)
        _aimY = 0.5 + 0.25 * Math.sin(x * 1.9 + 0.8)
        const f = frac
        if (s === "countdown") _extra = { cdLeft: 12 * (1 - f), cdTotal: 12 }
        else if (s === "otp") _extra = { filled: Math.min(6, Math.floor(f * 7)) }
        else if (s === "clone") _extra = { fraction: f, speed: 0.6 }
        else _extra = ({})
    }

    property FrameAnimation _clock: FrameAnimation {
        running: d.running
        onTriggered: {
            d.t += frameTime
            d._tick(frameTime)
            if (d.t * 1000 >= (d.index >= 0 ? d.holdMs : d.singleMs)) d._next()
        }
    }

    // real work wins: a new request or the talk hotkey ends the demo
    property Connections _ui: Connections {
        target: d.ui
        ignoreUnknownSignals: true
        function onBusyChanged() { if (d.ui.busy) d.stop() }
        function onListeningChanged() { if (d.ui.listening) d.stop() }
        function onConfirmChanged() { if (d.ui.confirm) d.stop() }
    }
}
