// A bare test rig for the bloom stage: a mock `ui`, a default host, and the prototype's beats mapped to real beats.
// Driven from tests/morph/bloom_stills.py (go(i), step(dt)); nothing here talks to a daemon.
import QtQuick
import "../../shell/bloom"
import "bloom_proto_beats.js" as Proto

Item {
    id: rig
    width: 1280; height: 760
    property int index: 0
    property bool offscreen: true
    property bool hc: false
    property bool gpu: true
    property bool hostVisible: true
    property real bg: 0
    readonly property var protoBeats: Proto.beats
    readonly property int count: Proto.beats.length
    property var cur: null
    readonly property string hitRectsJson: stage.hitRects
    readonly property string beatNow: stage.beatId
    readonly property var beatIds: stage.snapshotBeats()
    function slug(n) { return n.toLowerCase().replace(/[’':]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") }
    function map(b) {
        const steps = b.steps ? b.steps.map((t, i) => ({ text: t[0], state: i === 0 ? "now" : "todo" })) : null
        const nowMs = Date.now()
        return {
            id: slug(b.n), group: b.g, scene: b.scene2 || b.scene, label: b.label || (b.input ? "Ask" : ""), text: b.say || b.text || "", sub: b.sub || "", value: b.value || "", glyph: b.glyph || "",
            figure: b.figure || "", plain: b.plain === true, hint: b.hint || "", rows: steps || b.rows || [], acts: (b.actions || []).map(t => ({ t: t, k: "x", d: {} })),
            transport: (b.transport || []).map(n => ({ n: n, k: "x", d: {} })), input: b.input === true, secret: b.secret === true, panel: b.panel || "",
            countdown: b.count ? { end: nowMs + b.ms * 0.8, total: b.ms / 1000, text: b.count } : null,
            timer: b.timer ? { end: nowMs / 1000 + b.timer, total: Math.max(b.timer, 1500) } : null,
            job: b.job ? { pct: 64 } : null, media: b.song ? { pos: b.song[0], len: b.song[1], t0: 0, playing: false } : null, cover: "",
            qr: b.qr ? Proto.qrSample : null, eyes: b.eyes === true, menu: b.menu === true, needsAnswer: false, exclusive: false, wantsKeys: false, dismissable: false, hold: 0
        }
    }
    function go(i) {
        index = (i + count) % count
        const b = protoBeats[index]
        cur = map(b)
        stage.openMenu(b.menu === true)
        stage.nowMs = Date.now()
    }
    function step(dt) { stage.step(dt) }

    Rectangle { anchors.fill: parent; color: rig.bg > 0.5 ? "#c7d6ee" : "#06070b" }
    QtObject {
        id: mockUi
        property int orbSize: 112
        property bool hc: rig.hc
        property color cyan: "#00e5ff"
        property bool reducedMotion: false
        property bool idleDim: false
        property var arcCtl: null
        property bool busy: false
        property bool listening: false
        property bool expanded: false
    }
    BloomFont { id: face }
    BloomHost { id: host; gpuDraw: rig.gpu; visible: rig.hostVisible; fontFamily: face.family; screenW: rig.width; screenH: rig.height }
    BloomStage { id: stage; anchors.fill: parent; ui: mockUi; host: host; offscreen: rig.offscreen; beatOverride: rig.cur }
}
