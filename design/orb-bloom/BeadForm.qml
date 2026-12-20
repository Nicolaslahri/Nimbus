// The orb's own beads gather into a figure: numerals (a timer) or a small picture (the sky). Nothing is drawn behind
// them, so the desktop still shows through. Each bead is a little spring: when the figure changes (a second ticks
// by) the beads slide to their new places instead of being redrawn.
import QtQuick

Item {
    id: form
    property real orbD: 184
    property string text: ""            // numerals or a short word, set as filled bead type
    property string glyph: ""           // "sun" | "partly" | "cloud" | "rain" | "moon": drawn as a bead outline
    property color tint: "#8fe5ff"
    property color tint2: "#b9a8ff"
    property real clock: 0
    property bool active: text !== "" || glyph !== ""
    property real m: active ? 1 : 0     // 0 scattered in the orb, 1 gathered
    Behavior on m { NumberAnimation { duration: form.active ? 900 : 500; easing.type: Easing.InOutCubic } }
    width: orbD; height: orbD
    visible: m > 0.004
    function step(dt) { if (visible) { ink.dt = dt; ink.requestPaint() } }

    Canvas {
        id: ink
        anchors.centerIn: parent
        width: Math.round(form.orbD * 1.3); height: width
        property real dt: 0.016
        property string key: ""
        property var beads: []          // [x, y, tx, ty, seed, live]
        function figure(g, u, c) {
            const pi = Math.PI
            g.fillStyle = "#ffffff"; g.strokeStyle = "#ffffff"; g.lineCap = "round"
            if (form.text !== "") {
                const px = Math.round((form.text.length > 5 ? 40 : form.text.length > 4 ? 50 : 60) * u)
                g.font = "700 " + px + "px sans-serif"
                g.textAlign = "center"; g.textBaseline = "middle"
                g.fillText(form.text, c, c + 1)
                return false
            }
            function sun(x, y, r) {
                g.beginPath(); g.arc(x, y, r, 0, 2 * pi); g.fill()
                g.lineWidth = 2.6 * u
                for (let i = 0; i < 8; i++) {
                    const a = i * pi / 4 + 0.2
                    g.beginPath(); g.moveTo(x + Math.cos(a) * r * 1.5, y + Math.sin(a) * r * 1.5)
                    g.lineTo(x + Math.cos(a) * r * 2.05, y + Math.sin(a) * r * 2.05); g.stroke()
                }
            }
            function cloud(x, y, k, grow) {
                // each lobe filled on its own: one path with overlapping arcs would punch holes where they cross
                const lobes = [[-16, 4, 12], [1, -7, 17], [19, 3, 13]]
                for (const l of lobes) { g.beginPath(); g.arc(x + l[0] * k, y + l[1] * k, l[2] * k + grow, 0, 2 * pi); g.fill() }
                g.fillRect(x - 16 * k, y + 2 * k - grow, 35 * k, 14 * k + 2 * grow)
            }
            const k = form.glyph
            g.translate(c, c); g.scale(1.45, 1.45); g.translate(-c, -c)
            if (k === "sun") sun(c, c, 19 * u)
            else if (k === "moon") {
                g.beginPath(); g.arc(c, c, 26 * u, 0, 2 * pi); g.fill()
                g.globalCompositeOperation = "destination-out"
                g.beginPath(); g.arc(c + 13 * u, c - 9 * u, 23 * u, 0, 2 * pi); g.fill()
                g.globalCompositeOperation = "source-over"
            } else {
                if (k === "partly") {
                    sun(c + 17 * u, c - 17 * u, 13 * u)
                    g.globalCompositeOperation = "destination-out"; cloud(c - 5 * u, c + 9 * u, 1.25 * u, 5 * u)
                    g.globalCompositeOperation = "source-over"
                }
                cloud(c - (k === "partly" ? 5 : 0) * u, c + (k === "partly" ? 9 : 0) * u, (k === "partly" ? 1.25 : 1.5) * u, 0)
            }
            return true
        }
        onPaint: {
            const g = getContext("2d"); g.reset()
            const w = width, c = w / 2, u = form.orbD / 184, T = form.clock, pi = Math.PI
            const id = form.text + "|" + form.glyph + "|" + Math.round(form.orbD)
            if (key !== id && form.active) {
                key = id
                const outline = figure(g, u, c)
                const map = g.getImageData(0, 0, w, w), px = map.data, mw = map.width
                const k = mw / w, stepPx = Math.max(2, Math.round((outline ? 3.0 : 3.1) * u * k))
                const on = (x, y) => x >= 0 && y >= 0 && x < mw && y < mw && px[(y * mw + x) * 4 + 3] > 90
                const pts = []
                for (let y = 0; y < mw; y += stepPx) for (let x = 0; x < mw; x += stepPx) {
                    if (!on(x, y)) continue
                    if (outline && on(x - stepPx, y) && on(x + stepPx, y) && on(x, y - stepPx) && on(x, y + stepPx)) continue
                    pts.push([x / k, y / k])
                }
                g.clearRect(0, 0, w, w)
                // keep the beads that exist and give each the nearest free target, so a ticking second barely moves them
                const old = beads, next = [], used = new Array(old.length).fill(false)
                for (let i = 0; i < pts.length; i++) {
                    let best = -1, bd = 1e9
                    for (let j = 0; j < old.length; j++) {
                        if (used[j]) continue
                        const d = (old[j][2] - pts[i][0]) * (old[j][2] - pts[i][0]) + (old[j][3] - pts[i][1]) * (old[j][3] - pts[i][1])
                        if (d < bd) { bd = d; best = j }
                    }
                    if (best >= 0) { used[best] = true; const b = old[best]; next.push([b[0], b[1], pts[i][0], pts[i][1], b[4], 1]) }
                    else {
                        const a = Math.random() * 2 * pi, rr = form.orbD * (0.18 + 0.3 * Math.random())
                        next.push([c + Math.cos(a) * rr, c + Math.sin(a) * rr, pts[i][0], pts[i][1], Math.random(), 1])
                    }
                }
                beads = next
            }
            const m = form.m, c1 = String(form.tint), c2 = String(form.tint2)
            const pull = Math.min(1, dt * 9)
            for (let i = 0; i < beads.length; i++) {
                const b = beads[i], sd = b[4]
                // scattered: a slow swirl inside the orb. gathered: the figure, breathing a little.
                const a = sd * 2 * pi + T * (0.5 + sd), rr = form.orbD * (0.16 + 0.26 * sd)
                const hx = c + Math.cos(a) * rr, hy = c + Math.sin(a) * rr
                const e = Math.max(0, Math.min(1, m * 1.35 - 0.35 * sd)), s = e * e * (3 - 2 * e)
                const gx = hx + (b[2] - hx) * s + Math.sin(T * 1.6 + sd * 40) * 0.45
                const gy = hy + (b[3] - hy) * s + Math.cos(T * 1.3 + sd * 31) * 0.45
                b[0] += (gx - b[0]) * pull; b[1] += (gy - b[1]) * pull
                const tw = Math.pow(0.5 + 0.5 * Math.sin(T * 2.2 + sd * 60), 6)
                const vis = Math.min(1, m * 1.6)
                g.fillStyle = i % 4 === 0 ? c2 : c1
                g.globalAlpha = 0.13 * vis; g.beginPath(); g.arc(b[0], b[1], 3.6 * u, 0, 2 * pi); g.fill()      // soft light under every bead
                g.globalAlpha = Math.min(1, (0.82 + 0.18 * tw) * vis)
                if (tw > 0.55 || i % 3 === 0) g.fillStyle = "#ffffff"
                g.beginPath(); g.arc(b[0], b[1], (1.3 + 0.6 * tw) * Math.max(0.8, u), 0, 2 * pi); g.fill()
            }
        }
    }
}
