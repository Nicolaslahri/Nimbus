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
    property string stepLabel: ""
    property bool ringCaption: false      // the target ring is naming the element, so the pointer stays quiet (no two pills on top of each other)
    readonly property string pointerLabel: ringCaption ? "" : stepLabel
    property int ripple: 0
    property bool busy: false
    property string feedbackLevel: bridge.feedback     // quiet | normal | detailed: the bar's `Feedback` setting

    // Review pause badge: the draining ring beside the parked pointer (ReviewBadge.qml, shared with Linux).
    // `review` is the pause in THIS window's coordinates: rect [x,y,w,h] in device-independent pixels (null when the
    // pause has no button to rest on or the button is on another monitor), plus the window size so the badge can flip
    // to the left near the right edge. Same property names the Linux shell's `ui` has, so one ReviewBadge.qml serves both.
    property var review: null
    readonly property string sans: "Segoe UI"
    readonly property color cyan: "#83e4fa"
    readonly property color ink: "#f5f5ff"
    readonly property color dim: "#b0b4ce"
    readonly property color danger: "#ff899c"
    readonly property color violet: "#bdaaff"
    readonly property bool badgeOn: review !== null && review.rect !== null

    readonly property bool active: (busy && pointerOn) || (pointerShown && pointerOn) || drawings.count > 0 || badgeOn || subtitles.visible || targetRing.shown
    onActiveChanged: { if (!active) lastHits = ""; ov.setActive(active) }

    ListModel { id: drawings }   // {did, json} for drawings whose anchor is on this monitor
    function removeDrawing(id) {
        for (let i = 0; i < drawings.count; i++) if (drawings.get(i).did === id) { drawings.remove(i); return }
    }
    property var stepIcons: ({})          // step id -> icon, so a target knows whether its step clicks or types
    // A click on a drawing dismisses it (a small hit window per drawing, windows/overlay_hits.py), and the last
    // one clicked away tells the daemon, like the Linux bar.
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
    Timer {
        interval: 200; repeat: true; running: drawings.count > 0; triggeredOnStart: true
        onTriggered: root.pushHits()
        onRunningChanged: if (!running) { root.lastHits = ""; ov.setHits([]) }
    }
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
                stepIcons[d.id] = d.icon || ""
                targetRing.settle()
                root.ringCaption = false
                const pts = d.points || []
                if (pts.length > 0) {
                    const p = loc(pts[0])
                    root.pointerOn = p.on
                    root.stepLabel = d.label
                    root.pointerShown = true
                    pointerHide.stop()
                    root.px = p.x; root.py = p.y
                    if (d.icon === "ads_click") rippleTimer.restart()
                }
            } else if (o.ev === "target") {
                // rect: [x, y, w, h] in Nimbus's physical desktop pixels; only the monitor it is on shows the ring
                if (d.clear || !d.rect || d.rect.length < 4) { targetRing.show({ clear: true }); return }
                const a = loc([d.rect[0], d.rect[1]])
                if (!a.on) { targetRing.show({ clear: true }); return }
                const t = Object.assign({}, d)
                t.rect = [a.x, a.y, sz(d.rect[2]), sz(d.rect[3])]
                const ic = stepIcons[d.step] || ""      // same mapping as shell.qml: the step's icon says click, type or other
                t.action = ic === "ads_click" ? "click" : ic === "keyboard" || ic === "keyboard_command_key" ? "type" : "other"
                targetRing.show(t)
                root.ringCaption = targetRing.shown && targetRing.label !== ""
            } else if (o.ev === "fail") {
                targetRing.show({ clear: true })
            } else if (o.ev === "result") {
                targetRing.settle()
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
            } else if (o.ev === "review") {
                root.startReview(d)
            } else if (o.ev === "review_end") {
                if (root.review && (!d.id || d.id === root.review.id)) { root.review = null; reviewGuard.stop() }
            } else if (o.ev === "subtitle") {
                subtitles.show(d)
            } else if (o.ev === "exit") {
                root.busy = false
                root.review = null
                root.stepIcons = ({})
                targetRing.show({ clear: true })
                pointerHide.restart()
            }
        }
    }

    function startReview(d) {
        if (!d || !d.id) return
        const now = Date.now()
        const secs = Math.max(0, Math.min(10, Number(d.seconds) || 0))
        const t0 = d.t0_ms && Math.abs(d.t0_ms - now) < 2000 ? d.t0_ms : now
        let rect = null
        if (d.rect && d.rect.length === 4) {
            // Only the monitor that holds the button draws the badge (like drawings); the box is converted once.
            const a = loc([d.rect[0], d.rect[1]])
            if (a.on) rect = [a.x, a.y, sz(d.rect[2]), sz(d.rect[3])]
        }
        root.review = { id: d.id, category: d.category || "", label: d.label || "", short: d.short || "Send now",
                        seconds: secs, t0: t0, kind: d.kind || "keyboard", rect: rect,
                        pointer: null, screenWidth: root.width, screenHeight: root.height }
        reviewGuard.interval = Math.round(secs * 1000) + 4000
        reviewGuard.restart()
    }
    Timer { id: reviewGuard; interval: 9000; onTriggered: root.review = null }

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

    Nimbus.ReviewBadge {
        ui: root
    }
    Nimbus.Subtitles { id: subtitles; family: "Segoe UI" }

    // What Nimbus is about to act on: the same TargetRing as the Linux pointer layer (shell/TargetRing.qml).
    // Coordinates are converted to this window above, so the layer's origin is its own corner.
    Nimbus.TargetRing {
        id: targetRing
        objectName: "targetRing"
        family: "Segoe UI"
        level: root.feedbackLevel
        origin: Qt.point(0, 0)
    }

    Nimbus.CursorGuide {
        ui: root
        family: "Segoe UI"
        shown: root.pointerShown && root.pointerOn
        x: root.px
        y: root.py
    }
}
