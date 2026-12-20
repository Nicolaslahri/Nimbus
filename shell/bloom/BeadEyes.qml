// Idle: the orb's beads gather into two small robot eyes that look about, blink, smile, get curious and doze.
// Same beads and glow as every other figure; no face, no outline, nothing behind them.
import QtQuick

Item {
    id: eyes
    property bool active: false
    property bool gpu: true             // draw on the GPU (DotField); false, or no usable GPU: the 2D canvas
    property color tint: "#83e4fa"
    property real orbD: 184
    property real clock: 0              // seconds, from the host
    property real t: 0                  // seconds since the eyes opened
    property bool following: false      // the pointer is near: look at it
    property real lookX: 0              // -1..1, where the pointer is
    property real lookY: 0
    property bool asleep: false         // eyes shut, breathing slowly

    // what is drawn now; each value drifts toward its target so every change is a soft move
    property real open: 0               // 0: one bead cluster in the middle, 1: two eyes apart
    property real gx: 0
    property real gy: 0
    property real lid: 0                // 0 open, 1 shut (both)
    property real wink: 0               // right eye only
    property real smile: 0              // 0 round, 1 an upward arch
    property real sleepy: 0             // top lids half down
    property real curious: 0            // one eye larger, the other smaller
    property real _last: 0
    readonly property bool useGpu: gpu && field.ready
    property color tint2: tint

    width: Math.round(orbD * 1.9); height: Math.round(orbD * 1.3)
    opacity: active ? 1 : 0
    visible: opacity > 0.01
    Behavior on opacity { NumberAnimation { duration: 420; easing.type: Easing.InOutSine } }
    onActiveChanged: if (active) { t = 0; open = 0 }

    function pulse(x, a, b) { return x > a && x < b ? 1 : 0 }
    onClockChanged: {
        const dt = Math.max(0, Math.min(0.05, clock - _last)); _last = clock
        if (!active) return
        t += dt
        const c = t % 16
        // the little routine: look left, right, up; smile; get curious; wink; doze off; wake with a start
        let tx = 0, ty = 0
        if (c > 1.4 && c < 2.5) tx = -1
        else if (c > 2.8 && c < 3.9) tx = 1
        else if (c > 5.0 && c < 6.0) { tx = 0.35; ty = -1 }
        else if (c > 8.6 && c < 9.9) { tx = -0.6; ty = 0.25 }
        if (following) { tx = lookX; ty = lookY }
        const blink = pulse(c, 4.25, 4.4) + pulse(c, 7.9, 8.05) + pulse(c, 10.6, 10.74) + pulse(c, 10.95, 11.1) + pulse(c, 15.2, 15.35)
        const k = 1 - Math.exp(-dt * 11), kf = 1 - Math.exp(-dt * 26)
        open += ((t > 0.15 ? 1 : 0) - open) * (1 - Math.exp(-dt * 6))
        gx += ((asleep ? 0 : tx) - gx) * k; gy += ((asleep ? 0.6 : ty) - gy) * k
        lid += ((asleep ? 1 : Math.min(1, blink)) - lid) * (asleep ? 1 - Math.exp(-dt * 3) : kf)
        if (asleep) { tx = 0; ty = 0.5 }
        wink += (pulse(c, 9.3, 9.6) - wink) * kf
        smile += ((following ? 0 : pulse(c, 6.4, 7.7)) - smile) * k
        curious += (pulse(c, 8.6, 9.9) - curious) * k
        sleepy += ((following ? 0 : pulse(c, 11.8, 14.6)) - sleepy) * (1 - Math.exp(-dt * 2.2))
        draw()
    }
    onOnGpuChanged: draw()
    onVisibleChanged: draw()


    function draw() {
        if (!visible) return
        if (useGpu) { field.begin(); render(field.put); field.commit() }
        else cv.requestPaint()
    }

    DotField { id: field; anchors.fill: parent; c1: eyes.tint; visible: eyes.useGpu }

    // the 2D canvas: what the GPU path replaces, and the fallback where there is no GPU (the software renderer, stills)
    Canvas {
        id: cv
        anchors.fill: parent
        visible: !eyes.useGpu
        onPaint: {
            const g = getContext("2d"); g.reset()
            const kinds = ["#ffffff", String(eyes.tint), String(eyes.tint2), "#aab4c8"]
            eyes.render(function (x, y, r, a, k) {
                if (k === 4) {
                    const gl = g.createRadialGradient(x, y, 0, x, y, r)
                    gl.addColorStop(0, Qt.alpha(eyes.tint, a)); gl.addColorStop(1, "rgba(0,0,0,0)")
                    g.globalAlpha = 1; g.fillStyle = gl; g.fillRect(x - r, y - r, 2 * r, 2 * r)
                    return
                }
                g.globalAlpha = a; g.fillStyle = kinds[k]
                g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.fill()
            })
        }
    }

    // one frame as dots: put(x, y, radius, alpha, kind) in drawing order (kinds: see DotField)
    function render(put) {
        const u = orbD / 184, cx = width / 2, cy = height / 2
        const step = 5.6 * u, rad = 1.65 * u
        const gap = 56 * u * open
        const bob = asleep ? Math.sin(t * 0.9) * 4 * u + 6 * u : Math.sin(t * 1.7) * 2.2 * u * (1 - sleepy) + sleepy * 5 * u       // a slow breath; a droop when dozing
        for (const sgn of [-1, 1]) {
            const big = 1 + curious * 0.16 * sgn * -1                                 // the left one grows, the right one narrows
            const w = (64 + 8 * smile) * u * big * (0.35 + 0.65 * open), h = 88 * u * big * (0.35 + 0.65 * open)
            const ex = cx + sgn * gap + gx * 24 * u, ey = cy + gy * 15 * u + bob
            const shut = Math.max(lid, sgn > 0 ? wink : 0)
            const top = ey - h / 2 + h * (0.5 * sleepy + 0.5 * shut) * (1 - 0.0)       // lids close toward the middle
            const bot = ey + h / 2 - h * 0.5 * shut
            const r = Math.min(w, h) * 0.46
            put(ex, ey, h * 0.62, 0.05 * (1 - shut), 4)                               // soft light under the eye: only a faint trace, eyes not lamps
            const nx = Math.ceil(w / 2 / step), ny = Math.ceil(h / 2 / step)
            for (let j = -ny; j <= ny; j++) for (let i = -nx; i <= nx; i++) {
                const dx = i * step, dy = j * step, x = ex + dx, y = ey + dy
                // inside the rounded shape?
                const qx = Math.abs(dx) - (w / 2 - r), qy = Math.abs(dy) - (h / 2 - r)
                const d = Math.min(Math.max(qx, qy), 0) + Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) - r
                if (d > 0) continue
                if (y < top - 0.5 || y > bot + 0.5) {
                    if (shut < 0.6) continue
                    if (Math.abs(dy) > step * 0.6) continue                           // shut: one line of beads is left
                }
                // a smile cuts the underside into an arch
                if (smile > 0.02) {
                    const nxr = dx / (w / 2)
                    const cut = ey + h / 2 - smile * h * 0.62 * (1 - nxr * nxr * 0.85)
                    if (y > cut) continue
                    if (y < ey - h / 2 + smile * h * 0.16 * nxr * nxr * 3) continue
                }
                const edge = Math.min(1, -d / (step * 1.6))                           // brighter toward the middle
                const tw = 0.82 + 0.18 * Math.sin(clock * 2.4 + i * 1.3 + j * 0.9)
                put(x, y, rad * (0.8 + 0.35 * edge), (0.42 + 0.58 * edge) * tw, 1)
            }
            // a small catch-light, so they read as eyes and not as lamps
            if (shut < 0.4 && smile < 0.5)
                put(ex + w * 0.17 + gx * 7 * u, ey - h * 0.2 + gy * 5 * u + h * 0.2 * sleepy, 3.4 * u, 0.9 * (1 - shut * 2.5) * (1 - smile * 2), 0)
        }
    }
}
