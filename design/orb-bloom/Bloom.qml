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
        // the orb becomes the widget: the value lives in it, the pill only adds the words and the actions
        { scene: "ready",        ms: 5200, label: "Focus timer", text: "25 minutes. I’ll tell you when it’s up.", actions: ["Cancel", "Pause"],
          card: { type: "timer", ends: 1500, total: 1500 } },
        { scene: "ready",        ms: 5200, label: "Lisbon tomorrow", text: "Sunny, high 24°, low 15°. Light breeze from the west.",
          card: { type: "weather", place: "Lisbon", temp: 22, code: 0, summary: "Sunny", high: 24, low: 15 } },
        { scene: "ready",        ms: 5200, label: "Now playing", text: "Heartless (Alex Wann Remix) · WhoMadeWho", actions: ["Previous", "Next", "Pause"],
          card: { type: "media", title: "Heartless", artist: "WhoMadeWho", playing: true, pos: 204, len: 345 } },
        { scene: "ready",        ms: 4200, label: "18% of 240", text: "That comes to 43.2.", actions: ["Copy"],
          card: { type: "calc", expr: "18% of 240", result: "43.2" } },
        { scene: "fault",        ms: 4600, label: "Couldn’t finish", text: "The page did not load.", actions: ["Dismiss", "Try again"] },
        { scene: "ready",        ms: 6000, label: "", text: "", input: true },
        { scene: "ready",        ms: 2200, label: "", text: "" }
    ]
    readonly property var now: beats[beat]
    // the card for the dial, with its times moved to the real clock when the beat starts
    property var card: null
    onBeatChanged: {
        const c = now.card
        if (!c) { card = null; return }
        const t = Date.now() / 1000, d = JSON.parse(JSON.stringify(c))
        if (d.type === "timer") d.ends = t + c.ends
        if (d.type === "media") d.t0 = t
        card = d
    }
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

    StrandPill {
        id: bubble
        cx: root.ox; cy: root.oy; r: root.orbD / 2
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
        input: root.now.input === true
        shown: root.now.input === true || text !== ""
        onAction: root.go(root.beat + 1)
        onSubmitted: s => root.go(3)
    }

    Arc.ArcView {
        id: orb
        x: root.ox - width / 2; y: root.oy - height / 2
        opacity: 1 - face.opacity
        hero: true
        orbD: root.orbD
        showTitle: false
        shade: 0
        glow: 0.55
        forceImage: root.offline
        fixedDt: root.offline ? 1 / 30 : 0
        scene: root.now.scene
        micLevel: scene === "userspeaking" || scene === "listening" ? root.env(root.clock) : 0
        speakLevel: scene === "speaking" ? root.env(root.clock * 0.9) : 0
        progress: Math.min(1, root.beatT * 1000 / root.now.ms)
        extra: ({ cdLeft: Math.ceil(5 * (1 - progress)), cdTotal: 5, fraction: progress, filled: Math.floor(6 * progress) })
    }
    Arc.ResultDial {
        id: face
        x: root.ox - width / 2; y: root.oy - height / 2
        width: root.orbD; height: root.orbD
        payload: root.card || kept
        property var kept: null
        onPayloadChanged: if (root.card) kept = root.card
        opacity: root.card ? 1 : 0
        scale: 0.84 + 0.16 * opacity
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 320; easing.type: Easing.InOutSine } }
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
