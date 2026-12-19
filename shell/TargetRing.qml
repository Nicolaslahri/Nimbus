import QtQuick

// What Nimbus is about to act on: a 1 px cyan ring around the element or window, with a caption pill
// in the CursorGuide style. Feed it the daemon's `target` event; it is purely a hint (click-through,
// no input handlers) and never claims the action worked. Host it once, filling the overlay layer:
//
//   TargetRing { id: targetRing; family: root.sans; level: root.feedbackLevel
//                origin: Qt.point(screen.x, screen.y) }      // screen coordinates of this overlay window
//   ... on "target":  targetRing.show(d)        (d.clear === true removes it)
//   ... on "result":  targetRing.settle()       (fades the ring out over 200 ms)
//   ... optional:     targetRing.fire()         (ripple now; otherwise it ripples lead_ms after show)
//
// Timing: fade in 200 ms on arrival, hold for d.lead_ms (350), ripple once, fade out 200 ms on settle.
// Quiet: never shown. Normal: only for click and type actions (d.action, default "click"). Detailed: every target.
Item {
    id: tr
    required property string family
    property string level: "normal"            // quiet | normal | detailed (setting `Feedback`)
    property point origin: Qt.point(0, 0)      // screen position of this layer, subtracted from d.rect
    property bool autoFire: true               // ripple lead_ms after show() when no explicit fire()
    property int maxHoldMs: 12000              // safety: fade out if no result ever arrives
    readonly property bool shown: _shown
    readonly property string label: _label
    anchors.fill: parent

    readonly property color cyan: "#83e4fa"
    readonly property color keyline: "#8c13192e"   // pointer-arrow outline colour at ~55%, keeps the ring visible on white

    property bool _shown: false
    property bool _fired: false
    property string _label: ""
    property real rx: 0
    property real ry: 0
    property real rw: 0
    property real rh: 0
    property real lockOut: 0    // extra outset while the ring "locks on" at arrival
    property real rippleOut: 0
    property real rippleOpacity: 0

    readonly property real ringRadius: Math.max(10, Math.min(14, Math.min(rw, rh) / 3))

    function allowed(d) {
        if (level === "quiet") return false
        if (level === "detailed") return true
        const a = d.action || "click"
        return a === "click" || a === "type"
    }

    // Parent-local box of the ring, kept inside the layer. Element: 3 px outside the rect so the
    // element's own edge stays visible. Window: 2 px inside the frame.
    function place(d) {
        const r = d.rect, pad = d.kind === "window" ? -2 : 3, m = 2
        let x0 = r[0] - origin.x - pad, y0 = r[1] - origin.y - pad
        let x1 = x0 + r[2] + 2 * pad, y1 = y0 + r[3] + 2 * pad
        x0 = Math.max(m, x0); y0 = Math.max(m, y0)
        x1 = Math.min(width - m, x1); y1 = Math.min(height - m, y1)
        if (x1 - x0 < 8 || y1 - y0 < 8) return false
        rx = x0; ry = y0; rw = x1 - x0; rh = y1 - y0
        return true
    }

    function show(d) {
        if (!d) return
        if (d.clear) { clear(); return }
        if (!allowed(d) || !d.rect || d.rect.length < 4 || !place(d)) { clear(); return }   // never leave the last target up for one that cannot be shown
        _label = d.label || d.app || ""
        _fired = false
        leadTimer.interval = Math.max(0, d.lead_ms === undefined ? 350 : d.lead_ms)
        leadTimer.restart(); holdTimer.restart()
        if (!_shown) { lockOut = 6; lock.restart() }
        _shown = true
    }
    // The action fires: one ripple. Safe to call twice, the second call is ignored.
    function fire() {
        if (!_shown || _fired) return
        _fired = true; leadTimer.stop()
        ripple.restart()
    }
    // The step has a result (ok or not): finish the ripple if it has not run, then fade out.
    function settle() {
        if (!_shown) return
        if (!_fired) fire()
        holdTimer.stop(); _shown = false
    }
    function clear() { leadTimer.stop(); holdTimer.stop(); _shown = false }

    Timer { id: leadTimer; onTriggered: if (tr.autoFire) tr.fire() }
    Timer { id: holdTimer; interval: tr.maxHoldMs; onTriggered: tr.settle() }
    NumberAnimation { id: lock; target: tr; property: "lockOut"; to: 0; duration: 220; easing.type: Easing.OutCubic }
    ParallelAnimation {
        id: ripple
        NumberAnimation { target: tr; property: "rippleOut"; from: 0; to: 16; duration: 560; easing.type: Easing.OutCubic }
        NumberAnimation { target: tr; property: "rippleOpacity"; from: 1; to: 0; duration: 560 }
    }

    // One ring that moves to the next target instead of blinking out and in.
    Item {
        id: ring
        x: tr.rx - tr.lockOut; y: tr.ry - tr.lockOut
        width: tr.rw + 2 * tr.lockOut; height: tr.rh + 2 * tr.lockOut
        opacity: tr._shown ? 1 : 0
        visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 200 } }
        Behavior on x { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Behavior on y { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Behavior on width { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Behavior on height { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Rectangle {   // dark keyline just outside the ring
            x: -1; y: -1; width: parent.width + 2; height: parent.height + 2
            radius: tr.ringRadius + 1; color: "transparent"; border.color: tr.keyline
        }
        Rectangle {
            anchors.fill: parent
            radius: tr.ringRadius
            color: Qt.alpha(tr.cyan, 0.10); border.color: tr.cyan; border.width: 1
        }
    }
    // Ripple on the action; independent of the ring's fade so it finishes even when the step ends at once.
    Rectangle {
        x: tr.rx - tr.rippleOut; y: tr.ry - tr.rippleOut
        width: tr.rw + 2 * tr.rippleOut; height: tr.rh + 2 * tr.rippleOut
        radius: tr.ringRadius + tr.rippleOut
        color: "transparent"; border.color: tr.cyan; border.width: 2
        opacity: tr.rippleOpacity; visible: opacity > 0
    }
    // Caption pill, same recipe as CursorGuide.qml:53-68. Below the ring, above if there is no room,
    // inside its top-left corner for a window that fills the screen.
    Rectangle {
        id: pill
        opacity: ring.opacity
        visible: opacity > 0 && tr._label !== ""
        width: Math.min(caption.implicitWidth + 43, 380, tr.width - 12)
        height: 34; radius: 13; color: "#f515182a"; border.color: "#897ecefa"
        x: Math.max(6, Math.min(tr.width - width - 6, ring.x))
        y: {
            const below = ring.y + ring.height + 8
            if (below + height <= tr.height - 6) return below
            const above = ring.y - height - 8
            return above >= 6 ? above : ring.y + 8
        }
        Behavior on width { NumberAnimation { duration: 170; easing.type: Easing.OutCubic } }
        Behavior on x { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Behavior on y { enabled: tr._shown; NumberAnimation { duration: 320; easing.type: Easing.OutCubic } }
        Rectangle { x: 12; y: 14; width: 6; height: 6; radius: 3; color: tr.cyan }
        Text {
            id: caption
            x: 26; width: Math.max(0, parent.width - 38); anchors.verticalCenter: parent.verticalCenter
            text: tr._label; textFormat: Text.PlainText; elide: Text.ElideRight
            font.family: tr.family; font.pixelSize: 13; font.weight: Font.Medium; color: "#f5f5ff"
            onTextChanged: reveal.restart()
            NumberAnimation { id: reveal; target: caption; property: "opacity"; from: 0.2; to: 1; duration: 220 }
        }
    }
}
