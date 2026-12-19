// Windows host for Nimbus drawings v2: the same shapes as the Linux shell (shell/draw/DrawShape.qml), one instance per
// monitor. `ov` is the per-monitor helper from windows/bar.py (class Overlay): ov.mon = {x, y, w, h, dpr} in physical
// pixels, ov.setActive(bool), ov.setHits(rects) (window-local DIPs: bar.py turns them into a QWindow mask or tiny
// topmost hit windows; spike on real Windows first, see docs/drawing.md) and ov.send(obj) -> daemon.
// It differs from the Linux host only in window flags, the click mask mechanism and DrawMap's dpr.
import QtQuick
import "../shell/draw" as Draw
import "../shell/draw/DrawMap.js" as DM

Item {
    id: root
    property var shapes: ({})
    property int rev: 0
    readonly property var mine: { root.rev; return Object.keys(root.shapes).map(k => root.shapes[k]).filter(d => d.screen === ov.mon.name) }
    readonly property bool active: mine.length > 0
    onActiveChanged: ov.setActive(active)

    // every draw2 event from the daemon (bridge "client" line)
    Connections {
        target: bridge
        function onClient(line) {
            let o
            try { o = JSON.parse(line) } catch (e) { return }
            if (o.ev !== "draw2") return
            const e = o.data || {}, s = root.shapes
            if (e.op === "upsert") s[e.d.id] = e.d
            else if (e.op === "remove" || e.op === "hide") delete s[e.id]
            else if (e.op === "clear") { for (const k in s) delete s[k] }
            else return
            root.shapes = s; root.rev++
            ov.setHits(root.hits())
        }
    }
    readonly property var hitRects: { root.rev; return root.hits() }
    function hits() {
        const out = []
        for (const d of root.mine) {
            for (const h of (d.hits || [])) { const r = DM.rect(ov.mon, h); out.push({ id: d.id, x: r.x, y: r.y, w: r.width, h: r.height }) }
            if (d.chip && d.chip.rect) { const r = DM.rect(ov.mon, d.chip.rect); out.push({ id: d.id, x: r.x, y: r.y, w: r.width, h: r.height, chip: true }) }
        }
        return out
    }
    Repeater {
        model: root.mine
        delegate: Draw.DrawShape {
            required property var modelData
            d: modelData; mon: ov.mon
            family: "Segoe UI"; mono: "Consolas"
            onAction: (o) => ov.send(o)
        }
    }
    // clicks: the window is masked to these same rects (QWindow.setMask, windows/draw_hits.py), so it only ever
    // receives a click that lands on a drawing; everything else reaches the app below.
    Repeater {
        model: root.hitRects
        delegate: MouseArea {
            required property var modelData
            x: modelData.x; y: modelData.y; width: modelData.w; height: modelData.h
            visible: !modelData.chip
            acceptedButtons: Qt.LeftButton | Qt.RightButton | Qt.MiddleButton
            onClicked: (m) => ov.send({ cmd: "draw_click", id: modelData.id,
                                       button: m.button === Qt.LeftButton ? "left" : m.button === Qt.RightButton ? "right" : "middle" })
        }
    }
}
