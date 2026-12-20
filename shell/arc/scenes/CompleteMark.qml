// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp Complete: the lock). Overlay for the complete scene: when the seal locks (1.05 s after the scene
// starts) a thin cyan ring sweeps round and a check mark draws itself in, then both settle as a faint seal.
// Nimbus addition, the firmware only lights the petals. Time comes from the engine (arc._eng.S.tl).
import QtQuick

Item {
    id: root
    property var arc: null          // set by ArcView's Loader
    property real tl: 0

    readonly property real lockAt: 1.05
    readonly property real drawDur: 0.42
    property real _lastAge: -1

    function sync() {
        if (!arc || !arc._eng) { tl = 0; return }
        tl = arc._eng.S.tl
        var age = tl - lockAt
        // repaint while animating, once more when it settles or resets
        if ((age >= 0 && age < drawDur + 0.9) || (_lastAge >= 0 && age < _lastAge) || (_lastAge < drawDur + 0.9 && age >= drawDur + 0.9) || (age < 0 && _lastAge >= 0)) cv.requestPaint()
        _lastAge = age
    }

    Connections { target: root.arc; ignoreUnknownSignals: true; function onFrameMsChanged() { root.sync() } }
    FrameAnimation { running: root.visible && root.arc && root.arc.animate && !root.arc.reducedMotion; onTriggered: root.sync() }

    Canvas {
        id: cv
        anchors.fill: parent
        renderTarget: root.arc && root.arc.forceImage ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: root.arc && root.arc.forceImage ? Canvas.Cooperative : Canvas.Threaded
        onPaint: {
            var g = getContext("2d")
            g.clearRect(0, 0, width, height)
            var age = root.tl - root.lockAt
            if (age < 0) return
            var s = width / 360, c = width / 2
            var q = Math.min(1, age / root.drawDur), e = 1 - Math.pow(1 - q, 3)
            var settle = Math.max(0, Math.min(1, (age - root.drawDur) / 0.9))
            var gain = 1 - 0.5 * settle                     // bright while drawing, faint seal afterwards
            g.globalCompositeOperation = "lighter"
            g.lineCap = "round"; g.lineJoin = "round"

            // seal ring between ring B (r57) and the petals (r88)
            g.strokeStyle = "rgba(131,228,250," + (0.5 * gain) + ")"
            g.lineWidth = 1.3 * s
            g.beginPath(); g.arc(c, c, 73 * s, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * e); g.stroke()

            // check mark, two strokes: short down-stroke then long up-stroke (total path length 1)
            var p0 = [-32, 2], p1 = [-10, 26], p2 = [35, -25]
            var l1 = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]), l2 = Math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            var prog = e * (l1 + l2)
            function pt(d) {
                if (d <= l1) { var u = d / l1; return [p0[0] + (p1[0] - p0[0]) * u, p0[1] + (p1[1] - p0[1]) * u] }
                var v = Math.min(1, (d - l1) / l2); return [p1[0] + (p2[0] - p1[0]) * v, p1[1] + (p2[1] - p1[1]) * v]
            }
            var head = pt(prog)
            for (var pass = 0; pass < 2; pass++) {
                g.strokeStyle = pass === 0 ? "rgba(131,228,250," + (0.3 * gain) + ")" : "rgba(245,245,255," + (0.9 * gain) + ")"
                g.lineWidth = (pass === 0 ? 7 : 2.2) * s
                g.beginPath(); g.moveTo(c + p0[0] * s, c + p0[1] * s)
                if (prog > l1) g.lineTo(c + p1[0] * s, c + p1[1] * s)
                g.lineTo(c + head[0] * s, c + head[1] * s)
                g.stroke()
            }
        }
    }
}
