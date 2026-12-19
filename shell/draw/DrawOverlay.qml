import Quickshell
import Quickshell.Wayland
import QtQuick
import "DrawMap.js" as DM

// Nimbus drawings, Linux host: one transparent layer-shell window per monitor (nimbus-draw).
//
// The window takes clicks ONLY where a drawing has a hit region (a Region per rect under `mask`, bound to the
// drawing's hits, so the mask follows motion); everywhere else clicks reach the app below. A hollow box passes
// clicks through its inside, and the spotlight's dim has no hit region at all.
//
// Feed it with handle(ev) for every "draw2" event the daemon emits. It writes back through `toDaemon`.
Scope {
    id: ov
    property string family: "sans-serif"
    property string mono: "monospace"
    property bool reducedMotion: false
    signal toDaemon(var msg)          // {cmd:"draw_click"|"draw_step"|"draw_expired"|"ink_done"|"pen_cancel", ...}

    property var shapes: ({})         // id -> payload
    property int rev: 0
    property bool penOn: false
    property string penScreen: ""
    property string hoverLabel: ""
    property var hoverAt: ({ x: 0, y: 0, screen: "" })

    // ------------------------------------------------------------ events from the daemon
    function handle(e) {
        if (e.op === "upsert") {
            const s = ov.shapes; s[e.d.id] = e.d; ov.shapes = s; ov.rev++
        } else if (e.op === "hide" || e.op === "remove") {
            // fade first, drop after the exit animation
            const s = ov.shapes
            if (s[e.id]) { s[e.id].leaving = true; ov.shapes = s; ov.rev++; dropTimer.pending.push(e.id); dropTimer.restart() }
        } else if (e.op === "clear") {
            const s = ov.shapes
            for (const k in s) { s[k].leaving = true; dropTimer.pending.push(k) }
            ov.shapes = s; ov.rev++; dropTimer.restart()
        } else if (e.op === "pen") {
            ov.penOn = !!e.on; ov.penScreen = e.screen || ""
        } else if (e.op === "pen_finish") {
            ov.finishPen = !ov.finishPen
        }
    }
    property bool finishPen: false
    Timer {
        id: dropTimer; interval: 260
        property var pending: []
        onTriggered: {
            const s = ov.shapes
            for (const id of pending) if (s[id] && s[id].leaving) delete s[id]
            pending = []; ov.shapes = s; ov.rev++
        }
    }
    // drawings with seconds > 0 report their own expiry so python never drifts
    Timer {
        interval: 1000; running: true; repeat: true
        onTriggered: {
            const now = Date.now()
            for (const k in ov.shapes) {
                const d = ov.shapes[k]
                if (d.seconds > 0 && d._t0 === undefined) d._t0 = now
                if (d.seconds > 0 && !d.leaving && now - d._t0 > d.seconds * 1000) {
                    ov.toDaemon({ cmd: "draw_expired", id: d.id }); ov.handle({ op: "remove", id: d.id })
                }
            }
        }
    }

    function list() { ov.rev; return Object.keys(ov.shapes).map(k => ov.shapes[k]) }
    function hitsFor(screenName) {
        ov.rev
        const out = []
        for (const d of list()) {
            if (d.screen !== screenName || d.leaving) continue
            for (const h of (d.hits || [])) out.push({ id: d.id, x: h[0], y: h[1], w: h[2], h: h[3], chip: false })
            if (d.chip && d.chip.rect) out.push({ id: d.id, x: d.chip.rect[0], y: d.chip.rect[1], w: d.chip.rect[2], h: d.chip.rect[3], chip: true })
        }
        return out.slice(0, 96)
    }

    // ------------------------------------------------------------ one window per monitor
    Variants {
        model: Quickshell.screens
        PanelWindow {
            id: win
            required property var modelData
            screen: modelData
            readonly property var mon: ({ x: modelData.x, y: modelData.y, w: modelData.width, h: modelData.height, dpr: 1 })
            readonly property var mine: ov.list().filter(d => d.screen === modelData.name)
            readonly property var hits: ov.hitsFor(modelData.name)
            anchors { top: true; bottom: true; left: true; right: true }
            color: "transparent"
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.namespace: "nimbus-draw"
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
            visible: mine.length > 0
            mask: Region { regions: hitRegions.instances }

            Variants {
                id: hitRegions
                model: win.hits
                Region {
                    required property var modelData
                    x: modelData.x - win.mon.x; y: modelData.y - win.mon.y; width: modelData.w; height: modelData.h
                }
            }

            Repeater {
                model: win.mine
                delegate: DrawShape {
                    required property var modelData
                    d: modelData; mon: win.mon
                    family: ov.family; mono: ov.mono; reduced: ov.reducedMotion
                    onAction: (o) => ov.toDaemon(o)
                    Component.onCompleted: if (modelData.leaving) fadeOut()
                }
            }

            // click / hover handling, one MouseArea per hit rect (the same rects the mask lets through)
            Repeater {
                model: win.hits.filter(h => !h.chip)
                delegate: MouseArea {
                    required property var modelData
                    x: modelData.x - win.mon.x; y: modelData.y - win.mon.y; width: modelData.w; height: modelData.h
                    hoverEnabled: true
                    acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
                    onClicked: (m) => ov.toDaemon({ cmd: "draw_click", id: modelData.id,
                                                    button: m.button === Qt.LeftButton ? "left" : m.button === Qt.RightButton ? "right" : "middle" })
                    onEntered: { hoverTimer.target = modelData.id; hoverTimer.x = modelData.x + modelData.w / 2; hoverTimer.y = modelData.y; hoverTimer.screenName = win.modelData.name; hoverTimer.restart() }
                    onExited: { hoverTimer.stop(); ov.hoverLabel = "" }
                }
            }
            // hover label: after 250 ms over a drawing that has one
            Timer {
                id: hoverTimer; interval: 250
                property string target: ""; property real x: 0; property real y: 0; property string screenName: ""
                onTriggered: { const d = ov.shapes[target]; ov.hoverLabel = d && d.label ? d.label : ""; ov.hoverAt = { x: x, y: y, screen: screenName } }
            }
            Rectangle {
                readonly property var p: DM.local(win.mon, ov.hoverAt.x, ov.hoverAt.y)
                visible: ov.hoverLabel !== "" && ov.hoverAt.screen === win.modelData.name
                x: Math.max(8, Math.min(win.width - width - 8, p.x - width / 2)); y: Math.max(8, p.y - height - 10)
                width: tip.implicitWidth + 24; height: tip.implicitHeight + 14; radius: 12
                color: DrawTokens.glass; border.width: 1; border.color: DrawTokens.hairline
                Text { id: tip; anchors.centerIn: parent; text: ov.hoverLabel; font.family: ov.family; font.pixelSize: 14; color: DrawTokens.ink }
            }
        }
    }

    // ------------------------------------------------------------ pen mode: full-screen only while drawing
    Variants {
        model: ov.penOn ? Quickshell.screens.filter(s => s.name === ov.penScreen || (ov.penScreen === "" && s === Quickshell.screens[0])) : []
        PanelWindow {
            id: penWin
            required property var modelData
            screen: modelData
            anchors { top: true; bottom: true; left: true; right: true }
            color: "transparent"
            exclusionMode: ExclusionMode.Ignore
            WlrLayershell.layer: WlrLayer.Overlay
            WlrLayershell.namespace: "nimbus-pen"
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.OnDemand   // Esc / Enter
            InkLayer {
                anchors.fill: parent
                origin: ({ x: penWin.modelData.x, y: penWin.modelData.y })
                screenName: penWin.modelData.name
                finishRequested: ov.finishPen
                onFinished: (strokes) => ov.toDaemon({ cmd: "ink_done", strokes: strokes, screen: penWin.modelData.name })
                onCancelled: ov.toDaemon({ cmd: "pen_cancel" })
            }
        }
    }
}
