// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (arc_filament.cpp Fault: the snap). Overlay for the fault scene: a danger-coloured flash ring and jagged crack
// lines that shoot out of the heart at each snap (cycle 2.2 s, snap at 80%), then fade. Nimbus addition, the
// firmware only has the bead tear. Time comes from the engine (arc._eng.S.tl), so it stays in sync with the beads.
import QtQuick

Item {
    id: root
    property var arc: null          // set by ArcView's Loader
    property real tl: 0

    readonly property real cycle: 2.2
    readonly property real snapAt: 1.76          // 0.8 * cycle
    readonly property real life: 0.55
    property real _lastAge: 99

    function ageOf(t) {
        var p = t % cycle, cyc = Math.floor(t / cycle)
        if (p >= snapAt) return p - snapAt
        return cyc > 0 ? p + (cycle - snapAt) : -1
    }
    function seedOf(t) {
        var p = t % cycle, cyc = Math.floor(t / cycle)
        return p >= snapAt ? cyc : cyc - 1
    }
    function sync() {
        if (!arc || !arc._eng || arc.reducedMotion) { tl = 0; return }
        tl = arc._eng.S.tl
        var a = ageOf(tl)
        if ((a >= 0 && a < life) || (_lastAge >= 0 && _lastAge < life)) cv.requestPaint()
        _lastAge = a
    }

    Connections { target: root.arc; ignoreUnknownSignals: true; function onFrameMsChanged() { root.sync() } }
    FrameAnimation { running: root.visible && root.arc && root.arc.animate && !root.arc.reducedMotion; onTriggered: root.sync() }

    function rnd(seed, k) { var x = Math.sin(seed * 127.1 + k * 311.7) * 43758.5453; return x - Math.floor(x) }

    Canvas {
        id: cv
        anchors.fill: parent
        renderTarget: root.arc && root.arc.forceImage ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: root.arc && root.arc.forceImage ? Canvas.Cooperative : Canvas.Threaded
        onPaint: {
            var g = getContext("2d")
            g.clearRect(0, 0, width, height)
            var age = root.ageOf(root.tl)
            if (age < 0 || age >= root.life) return
            var s = width / 360, c = width / 2
            var seed = root.seedOf(root.tl)
            var fade = Math.pow(1 - age / root.life, 1.5)
            g.globalCompositeOperation = "lighter"
            g.lineCap = "round"; g.lineJoin = "round"

            // flash ring from the heart (danger, brief)
            if (age < 0.3) {
                var q = age / 0.3, e = 1 - Math.pow(1 - q, 3)
                g.strokeStyle = "rgba(255,137,156," + (0.55 * (1 - q)) + ")"
                g.lineWidth = 2.2 * s
                g.beginPath(); g.arc(c, c, (24 + 120 * e) * s, 0, Math.PI * 2); g.stroke()
            }
            // cracks: jagged polylines racing outwards in the first 0.14 s
            var grow = Math.min(1, age / 0.14); grow = 1 - Math.pow(1 - grow, 2)
            var n = 5
            for (var k = 0; k < n; k++) {
                var ang = (k + root.rnd(seed, k) * 0.6) / n * Math.PI * 2
                var len = 90 + 40 * root.rnd(seed, k + 20)
                var segs = 9, shown = Math.max(1, Math.round(segs * grow))
                var pts = []
                for (var j = 0; j <= segs; j++) {
                    var r = 16 + (len - 16) * j / segs
                    var off = (j === 0 ? 0 : (root.rnd(seed, k * 31 + j) - 0.5) * 14)
                    var x = Math.cos(ang) * r - Math.sin(ang) * off
                    var y = Math.sin(ang) * r + Math.cos(ang) * off
                    pts.push([c + x * s, c + y * s])
                }
                for (var pass = 0; pass < 2; pass++) {
                    g.strokeStyle = pass === 0 ? "rgba(255,137,156," + (0.28 * fade) + ")" : "rgba(245,245,255," + (0.6 * fade) + ")"
                    g.lineWidth = (pass === 0 ? 4.2 : 1.1) * s
                    g.beginPath(); g.moveTo(pts[0][0], pts[0][1])
                    for (var m = 1; m <= shown; m++) g.lineTo(pts[m][0], pts[m][1])
                    g.stroke()
                }
                // one short fork per crack
                var fi = 3 + Math.floor(root.rnd(seed, k + 40) * 3)
                if (shown > fi) {
                    var fa = ang + (root.rnd(seed, k + 50) > 0.5 ? 0.55 : -0.55)
                    g.strokeStyle = "rgba(255,137,156," + (0.7 * fade) + ")"
                    g.lineWidth = 0.9 * s
                    g.beginPath(); g.moveTo(pts[fi][0], pts[fi][1])
                    g.lineTo(pts[fi][0] + Math.cos(fa) * 26 * s * grow, pts[fi][1] + Math.sin(fa) * 26 * s * grow)
                    g.stroke()
                }
            }
        }
    }
}
