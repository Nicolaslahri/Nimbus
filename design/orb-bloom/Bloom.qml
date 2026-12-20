// Nimbus "bloom" study: the orb is the whole interface. Whatever has to be said is drawn out of it by its own
// strands, on whichever side has room. Scripted states, simulated levels: no microphone, daemon or network.
//   click the orb: next state      drag the orb: move it (the pill picks a new side)
//   left / right: step             space: pause        [ and ]: orb size        B: backdrop        Esc: quit
import QtQuick
import "../../shell/arc" as Arc

Item {
    id: root
    width: 1280; height: 760
    focus: true

    property real orbD: 184
    property real ox: width / 2
    property real oy: height - orbD / 2 - 96
    property bool backdrop: false
    property bool paused: false
    property bool offline: false          // offscreen rendering: software canvas, fixed time step
    property real clock: 0
    property int beat: 0
    property string typed: ""
    readonly property var beats: [
        { scene: "ready",        ms: 2600, label: "", text: "" },
        { scene: "listening",    ms: 2600, label: "Listening", text: "Go ahead, I’m listening." },
        { scene: "userspeaking", ms: 3600, label: "Hearing you", say: "What is the weather in Lisbon tomorrow" },
        { scene: "thinking",     ms: 2400, label: "Thinking", text: "Checking the forecast…" },
        { scene: "speaking",     ms: 5200, label: "Nimbus", text: "Sunny in Lisbon tomorrow, around twenty-two degrees, with a light breeze from the west." },
        { scene: "vault",        ms: 5200, label: "Permission", text: "Move both clips to Archive?", actions: ["Deny", "Allow once"] },
        { scene: "complete",     ms: 2600, label: "Done", text: "Moved both clips to Archive." },
        // the orb becomes the widget, out of its own beads: nothing is drawn behind them
        { scene: "ready",        ms: 6500, label: "Focus timer", text: "I’ll tell you when it’s up.", actions: ["Cancel", "Pause"], timer: 1500 },
        { scene: "ready",        ms: 5600, label: "Lisbon · tomorrow", plain: true, value: "22°", sub: "Sunny spells  ·  high 24°  ·  low 15°", glyph: "partly" },
        { scene: "eq",           ms: 6500, label: "Now playing", text: "Heartless (Alex Wann Remix)", sub: "WhoMadeWho", transport: ["previous", "pause", "next"], song: [204, 345] },
        { scene: "complete",     ms: 4600, label: "18% of 240", plain: true, value: "43.2", actions: ["Copy"] },
        { scene: "fault",        ms: 4600, label: "Couldn’t finish", text: "The page did not load.", actions: ["Dismiss", "Try again"] },
        { scene: "ready",        ms: 6000, label: "", text: "", input: true },
        { scene: "ready",        ms: 2200, label: "", text: "" }
    ]
    readonly property var now: beats[beat]
    property real beatT: 0                // seconds into this beat
    function go(i) { beat = (i + beats.length) % beats.length; beatT = 0 }
    function env(t) { return Math.max(0, 0.42 + 0.3 * Math.sin(t * 7.3) * Math.sin(t * 2.1) + 0.18 * Math.sin(t * 13)) }

    FrameAnimation {
        running: !root.offline
        onTriggered: root.step(Math.min(0.05, frameTime))
    }
    function step(dt) {
        clock += dt
        if (!paused) { beatT += dt; if (beatT * 1000 >= now.ms && !(now.input && bubble.inputBusy)) go(beat + 1) }
        bubble.paint()
        beads.step(dt)
    }

    Keys.onPressed: e => {
        if (e.key === Qt.Key_Escape) Qt.quit()
        else if (e.key === Qt.Key_Right) go(beat + 1)
        else if (e.key === Qt.Key_Left) go(beat - 1)
        else if (e.key === Qt.Key_Space && !now.input) paused = !paused
        else if (e.key === Qt.Key_B && !now.input) backdrop = !backdrop
        else if (e.key === Qt.Key_BracketRight) orbD = Math.min(280, orbD + 16)
        else if (e.key === Qt.Key_BracketLeft) orbD = Math.max(96, orbD - 16)
        else return
        e.accepted = true
    }

    Rectangle { anchors.fill: parent; visible: root.backdrop; color: "#06070b" }
    // the shell's own typeface, when this machine has it
    FontLoader { id: face; source: "file:///etc/xdg/quickshell/caelestia/assets/google-sans-flex/GoogleSansFlex-VariableFont_GRAD,ROND,opsz,slnt,wdth,wght.ttf" }

    StrandPill {
        id: bubble
        cx: root.ox; cy: root.oy
        r: root.orbD / 2 * (root.now.timer ? 1.12 : root.now.glyph ? 1.06 : 1)      // the strands start at the figure's edge
        Behavior on r { NumberAnimation { duration: 400; easing.type: Easing.OutCubic } }
        clock: root.clock
        tint: orb.accent
        readonly property bool inputBusy: false
        readonly property string spoken: {
            if (!root.now.say) return ""
            const w = root.now.say.split(" ")
            return w.slice(0, Math.max(1, Math.min(w.length, Math.floor(root.beatT / 0.36) + 1))).join(" ")
        }
        label: root.now.input ? "Ask" : root.now.label
        text: root.now.say ? spoken : (root.now.text || "")
        actions: root.now.actions || []
        caps: root.now.plain !== true
        family: face.status === FontLoader.Ready ? face.font.family : "Rubik"
        value: root.now.value || ""
        sub: root.now.sub || ""
        transport: root.now.transport || []
        progress: root.now.song ? (root.now.song[0] + root.beatT) / root.now.song[1] : -1
        input: root.now.input === true
        shown: root.now.input === true || text !== "" || value !== ""
        onAction: root.go(root.beat + 1)
        onSubmitted: s => root.go(3)
    }

    Arc.ArcView {
        id: orb
        x: root.ox - width / 2; y: root.oy - height / 2
        // the orb is not always a globe: while it is a figure (numerals, the sky) the globe is gone, its beads are the figure
        opacity: beads.active ? 0 : 1
        Behavior on opacity { NumberAnimation { duration: beads.active ? 420 : 620; easing.type: Easing.InOutSine } }
        hero: true
        orbD: root.orbD
        showTitle: false
        shade: 0
        glow: 0.55
        forceImage: root.offline
        fixedDt: root.offline ? 1 / 30 : 0
        scene: root.now.scene
        micLevel: scene === "userspeaking" || scene === "listening" ? root.env(root.clock) : 0
        speakLevel: scene === "speaking" || scene === "eq" ? root.env(root.clock * 0.9) : 0
        progress: Math.min(1, root.beatT * 1000 / root.now.ms)
        extra: root.now.timer ? ({ cdLeft: root.now.timer - root.beatT, cdTotal: root.now.timer, fraction: root.beatT / root.now.timer })
                              : ({ cdLeft: Math.ceil(5 * (1 - progress)), cdTotal: 5, fraction: progress, filled: Math.floor(6 * progress) })
    }
    // the player: the cover sits inside the sound ring and turns slowly, like a record. A stand-in cover is painted
    // here; the real bar would show the track's own artwork, cut to the same circle.
    Canvas {
        id: cover
        readonly property bool on: root.now.song !== undefined
        width: Math.round(root.orbD * 0.66); height: width
        x: root.ox - width / 2; y: root.oy - height / 2
        opacity: on ? 1 : 0
        scale: 0.7 + 0.3 * opacity
        visible: opacity > 0.01
        rotation: (root.clock * 9) % 360
        Behavior on opacity { NumberAnimation { duration: 520; easing.type: Easing.InOutSine } }
        onWidthChanged: requestPaint()
        onPaint: {
            const g = getContext("2d"); g.reset()
            const w = width, c = w / 2
            g.beginPath(); g.arc(c, c, c - 1, 0, 2 * Math.PI); g.clip()
            g.fillStyle = "#b3202a"; g.fillRect(0, 0, w, w)
            const blobs = [[0.3, 0.35, 0.6, "#ff7a1a"], [0.72, 0.62, 0.55, "#ffc22e"], [0.25, 0.8, 0.45, "#e0265f"], [0.8, 0.2, 0.4, "#7a1fd1"], [0.5, 0.5, 0.25, "#fff1c9"]]
            for (const b of blobs) {
                const gr = g.createRadialGradient(b[0] * w, b[1] * w, 0, b[0] * w, b[1] * w, b[2] * w)
                gr.addColorStop(0, b[3]); gr.addColorStop(1, "rgba(0,0,0,0)")
                g.fillStyle = gr; g.fillRect(0, 0, w, w)
            }
            g.fillStyle = "#0a0b10"; g.beginPath(); g.arc(c, c, w * 0.045, 0, 2 * Math.PI); g.fill()      // the spindle hole
        }
    }
    BeadForm {
        id: beads
        x: root.ox - width / 2; y: root.oy - height / 2
        orbD: root.orbD
        clock: root.clock
        tint: orb.accent
        text: {
            if (!root.now.timer) return ""
            const left = Math.max(0, Math.ceil(root.now.timer - root.beatT))
            return Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0")
        }
        glyph: root.now.glyph || ""
        fraction: root.now.timer ? 1 - root.beatT / 20 : -1       // drains fast here so the track can be seen moving
    }
    MouseArea {
        x: root.ox - root.orbD / 2; y: root.oy - root.orbD / 2; width: root.orbD; height: root.orbD
        cursorShape: drag ? Qt.ClosedHandCursor : Qt.PointingHandCursor
        property bool drag: false
        property point at
        onPressed: m => { at = mapToItem(root, m.x, m.y); drag = false }
        onPositionChanged: m => {
            const p = mapToItem(root, m.x, m.y)
            if (!drag && Math.abs(p.x - at.x) + Math.abs(p.y - at.y) < 6) return
            drag = true
            root.ox = Math.max(root.orbD / 2, Math.min(root.width - root.orbD / 2, root.ox + p.x - at.x))
            root.oy = Math.max(root.orbD / 2, Math.min(root.height - root.orbD / 2, root.oy + p.y - at.y))
            at = p
        }
        onReleased: { if (!drag) root.go(root.beat + 1); drag = false }
    }
    Text {
        x: 18; y: root.height - height - 14
        text: "click orb: next   ·   drag orb: move   ·   ← →: step   ·   space: pause   ·   [ ]: size   ·   B: backdrop   ·   Esc: quit"
        color: "#8a90a8"; font.pixelSize: 12; opacity: 0.75
    }
}
