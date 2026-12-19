// Windows: what the Linux shell draws over the screen (shell/shell.qml "pointer companion"): the flying pointer that
// shows where Nimbus is about to click, and the drawings (text, arrows, lines, circles, boxes) it puts on screen.
// One click-through window per monitor (windows/bar.py, class Overlay); `ov` is that monitor: ov.local(x, y) turns
// Nimbus's coordinates (physical pixels on the whole desktop) into this window's, with .on = false off this monitor.
import QtQuick
import "../shell" as Nimbus

Item {
    id: root

    property real px: 0
    property real py: 0
    property bool pointerOn: false        // the pointer is on this monitor
    property bool pointerShown: false
    property string pointerLabel: ""
    property int ripple: 0
    property bool busy: false

    readonly property bool active: (busy && pointerOn) || (pointerShown && pointerOn) || drawings.count > 0
    onActiveChanged: { if (!active) lastHits = ""; ov.setActive(active) }

    ListModel { id: drawings }   // {did, json} for drawings whose anchor is on this monitor
    function removeDrawing(id) {
        for (let i = 0; i < drawings.count; i++) if (drawings.get(i).did === id) { drawings.remove(i); return }
    }
    // A click on a drawing (a small hit window per drawing, windows/overlay_hits.py) dismisses it, like on Linux.
    function drawingExpired(id) { try { if (typeof bridge !== "undefined" && bridge) bridge.drawingGone(id, false) } catch (e) {} }  // winfix-r4:overlay-tests  safe once the window's context is gone (monitor change)
    function dismissDrawing(id) {
        removeDrawing(id)
        bridge.drawingGone(id, true)  // the bar tells the daemon when the last one is clicked away
    }
    Connections { target: ov; function onDismissed(id) { root.dismissDrawing(id) } }
    // Where each drawing can be clicked, pushed to the window layer only when it changes (text boxes settle after layout).
    property string lastHits: ""
    function pushHits() {
        const rs = []
        for (let i = 0; i < annos.count; i++) {
            const a = annos.itemAt(i)
            if (!a) continue
            const h = a.hit
            if (h.width > 0 && h.height > 0 && isFinite(h.x) && isFinite(h.y)) rs.push({ id: a.d.id, x: h.x, y: h.y, w: h.width, h: h.height })
        }
        const key = JSON.stringify(rs)
        if (key === lastHits) return
        lastHits = key
        ov.setHits(rs)
    }
    Connections { target: drawings; function onCountChanged() { Qt.callLater(root.pushHits) } }
    Timer { interval: 200; repeat: true; running: drawings.count > 0; triggeredOnStart: true; onTriggered: root.pushHits() }
    // Nimbus's coordinates -> this window's; sizes scale with the monitor's DPI.
    function loc(p) { return p ? ov.local(p[0], p[1]) : { x: 0, y: 0, on: false } }
    function sz(v) { return v / ov.dpr }

    Connections {
        target: bridge
        function onClient(line) {
            let o
            try { o = JSON.parse(line) } catch (e) { return }
            const d = o.data || {}
            if (o.ev === "status") {
                root.busy = true
            } else if (o.ev === "step") {
                const pts = d.points || []
                if (pts.length > 0) {
                    const p = loc(pts[0])
                    root.pointerOn = p.on
                    root.pointerLabel = d.label
                    root.pointerShown = true
                    pointerHide.stop()
                    root.px = p.x; root.py = p.y
                    if (d.icon === "ads_click") rippleTimer.restart()
                }
            } else if (o.ev === "result") {
                pointerHide.restart()
            } else if (o.ev === "draw") {
                if (d.clear) { drawings.clear(); return }
                if (!loc(d.at).on) return            // another monitor's window draws it
                // into this window's coordinates once, so the delegates stay simple
                const t = Object.assign({}, d)
                const a = loc(d.at); t.at = [a.x, a.y]
                if (d.to) { const b = loc(d.to); t.to = [b.x, b.y] }
                if (d.r) t.r = sz(d.r)
                if (d.size2) t.size2 = [sz(d.size2[0]), sz(d.size2[1])]
                if (d.size) t.size = sz(d.size)
                if (d.width) t.width = Math.max(2, sz(d.width))
                drawings.append({ did: d.id, json: JSON.stringify(t) })
            } else if (o.ev === "exit") {
                root.busy = false
                pointerHide.restart()
            }
        }
    }

    Timer { id: rippleTimer; interval: 480; onTriggered: root.ripple++ }
    Timer { id: pointerHide; interval: 1600; onTriggered: root.pointerShown = false }

    // ---- drawings
    Repeater {
        id: annos
        model: drawings
        delegate: Nimbus.Annotation {
            required property string json
            d: JSON.parse(json)
            family: "Segoe UI"
            mono: "Consolas"; serif: "Georgia"; stroke: 4; circleRadius: 40
            onExpired: { const did = d.id; root.removeDrawing(did); root.drawingExpired(did) }  // winfix-r2:draw read the id before the delegate goes; winfix-r4:overlay-tests `bridge` is not in scope inside the delegate, so go through root
        }
    }

    Nimbus.CursorGuide {
        ui: root
        family: "Segoe UI"
        shown: root.pointerShown && root.pointerOn
        x: root.px
        y: root.py
    }
}
