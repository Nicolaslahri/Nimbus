// The Cards group's layer over the stage (shell/bloom/cards-widgets/): the profile notice (Toast), what keeps running (Satellites) and the amber ring
// for a beat that is `hot`. One instance in BloomStage; everything it shows comes from `ui` (profile, liveItems(), bgJobs).
import QtQuick
import "../cards_beats.js" as CW

Item {
    id: layer
    required property var stage                 // the BloomStage
    readonly property var ui: stage.ui
    readonly property bool offscreen: stage.offscreen
    property color tint: "#83e4fa"

    // ---- the notice: a change of profile, said once
    property var note: null
    property real t0: 0
    property var prevProfile: null
    readonly property real age: stage._clock - t0
    function say(n) { note = n; t0 = stage._clock }
    Connections {
        target: layer.ui
        ignoreUnknownSignals: true
        function onProfileChanged() {
            const p = layer.ui.profile
            const n = CW.profileToast(p, layer.prevProfile)
            layer.prevProfile = p
            if (n) layer.say(n)
        }
    }
    onAgeChanged: if (note !== null && age > toast.life + 0.7) note = null
    Toast {
        id: toast
        anchors.fill: parent
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: stage.orbD / 2
        tint: layer.tint; family: stage.host.fontFamily; clock: stage._clock; hc: stage.ui.hc === true
        offscreen: layer.offscreen
        note: layer.note
        t: layer.age
        onAction: { layer.note = null; stage.emit("cards", { op: "settings", section: "profiles" }) }
    }

    // ---- what keeps running
    property real nowS: Date.now() / 1000
    readonly property var running: { layer.ui.liveRev; layer.ui.bgJobs; return CW.satellites(layer.ui.liveItems ? layer.ui.liveItems() : [], layer.ui.bgJobs || []) }
    readonly property string showing: layer.ui.card && layer.ui.card.id ? "live:" + layer.ui.card.id : ""
    readonly property bool idle: stage.beatId === "resting" || stage.beatId === "idle-the-eyes"
    readonly property var items: running.filter(x => x.id !== showing && (x.kind !== "failed" || idle))
    readonly property bool calm: stage.active && !stage.menuOpen && !stage.typing && stage.panel === ""
    Timer { interval: 1000; repeat: true; running: layer.items.length > 0 && stage.active; onTriggered: layer.nowS = Date.now() / 1000 }
    Satellites {
        id: sats
        anchors.fill: parent
        cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: stage.orbD / 2
        tint: layer.tint; family: stage.host.fontFamily; clock: stage._clock; hc: stage.ui.hc === true
        mirrored: stage.pillSide === "left"
        offscreen: layer.offscreen
        nowS: layer.nowS
        shown: layer.calm
        items: layer.items
        onChosen: id => stage.emit("cards", { op: "satellite", id: id })
    }

    // ---- a beat that needs your eye now
    HotRing { anchors.fill: parent; cx: stage.orbCenter.x; cy: stage.orbCenter.y; r: stage.orbD / 2; clock: stage._clock; on: stage.beat.hot === true; offscreen: layer.offscreen }

    // ---- for the stage: is anything moving, and where do clicks land
    readonly property bool moving: note !== null || (items.length > 0 && calm) || stage.beat.hot === true
    readonly property var hitItems: { sats.count; const l = (toast.visible ? [toast.capsule] : []).concat(sats.capsules()); return l }
    function hitRects() {
        const l = []
        for (const it of hitItems) { if (it && it.width > 0) l.push([it.x, it.y, it.width, it.height]) }
        return l
    }
}
