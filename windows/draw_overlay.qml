// Windows host for Nimbus drawings v2: the same shapes as the Linux shell (shell/draw/DrawShape.qml), one instance per
// monitor. `ov` is windows/draw_hits.py DrawScreen:
//   ov.mon        {name, x, y, w, h, dpr} physical px (the daemon's units); notifies when the screen's DPI/rect changes
//   ov.setActive  show/hide this monitor's window (hidden when nothing is drawn on it)
//   ov.setHits    window-local DIP rects -> QWindow mask ("mask" route) or tiny alpha-1 hit windows ("windows" route)
//   ov.send       back-channel to the daemon: draw_click, draw_step, draw_expired, draw_cleared
//   ov.known      ids shown here (so an unplugged monitor can report them cleared)
//   ov.pen        pen-mode events (windows/ink_window.py PenHost does the work; one per process)
// Differences from the Linux host: window flags, the click mechanism, DrawMap's dpr, Segoe UI/Consolas, and the
// step chip is clicked through its hit window on the "windows" route (the render view takes no input there).
import QtQuick
import "../shell/draw" as Draw
import "../shell/draw/DrawMap.js" as DM

Item {
    id: root
    property var shapes: ({})
    property int rev: 0
    property string hoverLabel: ""
    property var hoverAt: ({ x: 0, y: 0 })        // window-local DIPs
    readonly property var mine: { root.rev; return Object.keys(root.shapes).map(k => root.shapes[k]).filter(d => d.screen === ov.mon.name) }
    readonly property bool active: mine.length > 0
    readonly property bool maskRoute: ov.routeName === "mask"
    onActiveChanged: ov.setActive(active)

    function push() {
        ov.known(root.mine.map(d => d.id))
        ov.setHits(root.hits())
    }
    function handle(e) {
        const s = root.shapes
        if (e.op === "upsert") { s[e.d.id] = e.d; delete s[e.d.id].leaving }
        else if (e.op === "remove" || e.op === "hide") {
            if (!s[e.id]) return
            s[e.id].leaving = true; dropTimer.pending.push(e.id); dropTimer.restart()
        }
        else if (e.op === "clear") { for (const k in s) { s[k].leaving = true; dropTimer.pending.push(k) } dropTimer.restart() }
        else if (e.op === "pen") { ov.pen("pen", !!e.on, e.screen || ""); return }
        else if (e.op === "pen_finish") { ov.pen("pen_finish", true, ""); return }
        else return
        root.shapes = s; root.rev++
        root.push()
    }
    // every draw2 event from the daemon (bridge "client" line)
    Connections {
        target: bridge
        function onClient(line) {
            let o
            try { o = JSON.parse(line) } catch (e) { return }
            if (o.ev === "exit") { root.handle({ op: "clear" }); return }     // the daemon died: its drawings are gone
            if (o.ev === "draw2") root.handle(o.data || {})
        }
    }
    // a shape that is fading out is dropped after its exit animation; it stops being clickable at once (hits skip it)
    Timer {
        id: dropTimer; interval: 260
        property var pending: []
        onTriggered: {
            const s = root.shapes
            for (const id of pending) if (s[id] && s[id].leaving) delete s[id]
            pending = []; root.shapes = s; root.rev++; root.push()
        }
    }
    // seconds > 0: the overlay reports expiry itself so python never drifts (same as the Linux host)
    Timer {
        interval: 1000; running: root.active; repeat: true
        onTriggered: {
            const now = Date.now()
            for (const k in root.shapes) {
                const d = root.shapes[k]
                if (d.seconds > 0 && d._t0 === undefined) d._t0 = now
                if (d.seconds > 0 && !d.leaving && now - d._t0 > d.seconds * 1000) {
                    ov.send({ cmd: "draw_expired", id: d.id }); root.handle({ op: "remove", id: d.id })
                }
            }
        }
    }
    // the screen's DPI or rect changed: every rect and path is re-mapped by the bindings, the mask needs a resend
    Connections { target: ov; function onMonChanged() { root.rev++; root.push() } }

    function hits() {
        const out = []
        for (const d of root.mine) {
            if (d.leaving) continue
            for (const h of (d.hits || [])) { const r = DM.rect(ov.mon, h); out.push({ id: d.id, did: d.id, x: r.x, y: r.y, w: r.width, h: r.height }) }
            // the chip is a fixed 190 x 38 DIP card (StepChip.qml) whatever the DPR: only its corner is mapped
            if (d.chip && d.chip.x !== undefined) { const p = DM.local(ov.mon, d.chip.x, d.chip.y); out.push({ id: d.id + "#chip", did: d.id, x: p.x, y: p.y, w: 190, h: 38, chip: true }) }
        }
        return out
    }
    readonly property var hitRects: { root.rev; return root.hits() }

    Repeater {
        model: root.mine
        delegate: Draw.DrawShape {
            required property var modelData
            d: modelData; mon: ov.mon
            family: "Segoe UI"; mono: "Consolas"
            onAction: (o) => ov.send(o)
            Component.onCompleted: if (modelData.leaving) fadeOut()
        }
    }

    // "mask" route: the window is masked to these same rects, so it only ever receives a click that lands on a drawing
    // (the step chip has its own buttons inside DrawShape, hence visible: !chip). Hover shows the label.
    Repeater {
        model: root.maskRoute ? root.hitRects : []
        delegate: MouseArea {
            required property var modelData
            x: modelData.x; y: modelData.y; width: modelData.w; height: modelData.h
            visible: !modelData.chip
            hoverEnabled: true
            acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
            onClicked: (m) => ov.send({ cmd: "draw_click", id: modelData.did,
                                       button: m.button === Qt.LeftButton ? "left" : m.button === Qt.RightButton ? "right" : "middle" })
            onEntered: root.hover(modelData.did, true, modelData.x + modelData.w / 2, modelData.y)
            onExited: root.hover(modelData.did, false, 0, 0)
        }
    }

    // "windows" route: the hit windows report; the chip rect is split into Back / Next by where it was clicked
    Connections {
        target: ov
        function onHoverChanged(rid, on, x, y) { root.hover(rid.replace("#chip", ""), on, x, y) }
        function onChipClicked(rid, relX) {
            const d = root.shapes[rid.replace("#chip", "")]
            if (!d || !d.chip) return
            const w = 190
            if (relX >= w - 68) ov.send({ cmd: "draw_step", group: d.chip.group, dir: 1 })
            else if (d.chip.prev && relX >= w - 126) ov.send({ cmd: "draw_step", group: d.chip.group, dir: -1 })
        }
    }

    function hover(id, on, x, y) {
        if (!on) { hoverTimer.stop(); root.hoverLabel = ""; return }
        hoverTimer.target = id; hoverTimer.x = x; hoverTimer.y = y; hoverTimer.restart()
    }
    Timer {
        id: hoverTimer; interval: 250
        property string target: ""; property real x: 0; property real y: 0
        onTriggered: { const d = root.shapes[target]; root.hoverLabel = d && d.label ? d.label : ""; root.hoverAt = { x: x, y: y } }
    }
    Rectangle {
        visible: root.hoverLabel !== ""
        x: Math.max(8, Math.min(root.width - width - 8, root.hoverAt.x - width / 2)); y: Math.max(8, root.hoverAt.y - height - 10)
        width: tip.implicitWidth + 24; height: tip.implicitHeight + 14; radius: 12
        color: Draw.DrawTokens.glass; border.width: 1; border.color: Draw.DrawTokens.hairline
        Text { id: tip; anchors.centerIn: parent; text: root.hoverLabel; font.family: "Segoe UI"; font.pixelSize: 14; color: Draw.DrawTokens.ink }
    }
}
