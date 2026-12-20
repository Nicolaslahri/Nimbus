// The orb turns into the thing itself: its beads leave the globe and become numerals (a timer) or a picture (the
// sky). There is no orb behind them and nothing else drawn, so the desktop shows through. The figure may be wider
// than the orb was. Each bead is a little spring: when the figure changes (a second ticks
// by) the beads slide to their new places instead of being redrawn.
import QtQuick
import QtQuick.Window

Item {
    id: form
    property real orbD: 184
    property string text: ""            // numerals or a short word, set as filled bead type
    property string glyph: ""           // "sun" | "partly" | "cloud" | "rain" | "moon": drawn as a bead outline
    property color tint: "#8fe5ff"
    property color tint2: "#b9a8ff"
    property real clock: 0
    property real level: -1             // glyph "glass": how full, 0..1 (glasses had today / the daily goal); < 0 leaves it empty
    property real lv: Math.max(0, level)
    Behavior on lv { NumberAnimation { duration: 1100; easing.type: Easing.InOutCubic } }
    property real fraction: -1          // 0..1 lights a bead track under the numerals (time left); < 0 hides it
    property bool active: text !== "" || glyph !== ""
    property real m: active ? 1 : 0     // 0 scattered in the orb, 1 gathered
    Behavior on m { NumberAnimation { duration: form.active ? 900 : 500; easing.type: Easing.InOutCubic } }
    width: orbD; height: orbD
    visible: m > 0.004
    property bool gpu: true             // draw the beads with a shader (DotField); false, or no usable GPU: the 2D canvas
    readonly property bool useGpu: gpu && field.ready
    function step(dt) {
        if (!visible) return
        ink.dt = dt
        if (!useGpu) { ink.requestPaint(); return }
        if (active && ink.key !== ink.rasterKey()) ink.requestPaint()       // a new figure: the canvas only rasterises it, the beads are drawn by the GPU
        field.begin(); form.frame(dt, field.put); field.commit()
    }
    onVisibleChanged: if (!visible) field.clear()
    onUseGpuChanged: if (!useGpu) field.clear()

    DotField { id: field; anchors.centerIn: parent; width: ink.width; height: ink.height; c1: form.tint; c2: form.tint2; visible: form.useGpu }

    Canvas {
        id: ink
        visible: !form.useGpu
        anchors.centerIn: parent
        width: Math.round(form.orbD * 1.7); height: width
        property real dt: 0.016
        property string key: ""
        property var beads: []          // [x, y, tx, ty, seed, live]
        // How the pixels read back relate to logical ones differs between platforms and display scales, so it is
        // measured: a square of known place and size is drawn, read back and cleared.
        property real calW: 0
        property real calK: 1
        property real calX: 0
        property real calY: 0
        function calibrate(g, w, c) {
            g.clearRect(0, 0, w, w)
            g.fillStyle = "#ffffff"; g.fillRect(c - 20, c - 20, 40, 40)
            const map = g.getImageData(0, 0, w * 3, w * 3), px = map.data, mw = map.width, mh = map.height
            let x0 = 1e9, x1 = -1, y0 = 1e9, y1 = -1
            for (let y = 0; y < mh; y += 1) for (let x = 0; x < mw; x += 1) {
                if (px[(y * mw + x) * 4 + 3] < 128) continue
                if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y
            }
            g.clearRect(0, 0, w, w)
            if (x1 < 0) { calK = 1; calX = c; calY = c } else { calK = (x1 - x0 + 1) / 40; calX = (x0 + x1 + 1) / 2; calY = (y0 + y1 + 1) / 2 }
            calW = w
        }
        function figure(g, u, c) {
            const pi = Math.PI
            g.fillStyle = "#ffffff"; g.strokeStyle = "#ffffff"; g.lineCap = "round"
            if (form.text !== "") {
                const px = Math.round((form.text.length > 5 ? 56 : form.text.length > 4 ? 68 : 80) * u)
                g.font = "300 " + px + "px sans-serif"       // light numerals: a bead or two wide, like the orb's strands
                g.textAlign = "center"; g.textBaseline = "middle"
                g.fillText(form.text, c, c - 4 * u)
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
            g.translate(c, c); g.scale(2.05, 2.05); g.translate(-c, -c)
            if (k === "bell") {
                g.beginPath()
                g.moveTo(c - 22 * u, c + 14 * u)
                g.bezierCurveTo(c - 13 * u, c + 6 * u, c - 16 * u, c - 24 * u, c, c - 24 * u)
                g.bezierCurveTo(c + 16 * u, c - 24 * u, c + 13 * u, c + 6 * u, c + 22 * u, c + 14 * u)
                g.closePath(); g.fill()
                g.beginPath(); g.arc(c, c + 21 * u, 4.2 * u, 0, 2 * pi); g.fill()
                g.beginPath(); g.arc(c, c - 26 * u, 2.6 * u, 0, 2 * pi); g.fill()
                g.lineWidth = 2.2 * u                       // the ringing: two arcs each side
                for (const sgn of [-1, 1]) for (const rr of [30, 37]) {
                    g.beginPath(); g.arc(c, c - 2 * u, rr * u, sgn > 0 ? -0.5 : pi - 0.5 + 0.0, sgn > 0 ? 0.35 : pi + 0.35 - 0.0); g.stroke()
                }
            }
            else if (k === "glass") {               // a tumbler, open at the top; the water is drawn live, see onPaint
                g.lineWidth = 2.6 * u; g.lineJoin = "round"
                g.beginPath(); g.moveTo(c - 17 * u, c - 24 * u); g.lineTo(c - 12 * u, c + 24 * u); g.lineTo(c + 12 * u, c + 24 * u); g.lineTo(c + 17 * u, c - 24 * u); g.stroke()
            }
            else if (k === "eye") {                 // look away: an eye, wide open
                g.lineWidth = 2.6 * u
                g.beginPath(); g.moveTo(c - 30 * u, c); g.quadraticCurveTo(c, c - 26 * u, c + 30 * u, c); g.quadraticCurveTo(c, c + 26 * u, c - 30 * u, c); g.stroke()
                g.beginPath(); g.arc(c, c, 8.5 * u, 0, 2 * pi); g.stroke()
                g.beginPath(); g.arc(c, c, 2.6 * u, 0, 2 * pi); g.fill()
            }
            else if (k === "stretch") {             // someone standing, arms up
                g.lineWidth = 2.6 * u; g.lineJoin = "round"
                g.beginPath(); g.arc(c, c - 19 * u, 5.5 * u, 0, 2 * pi); g.stroke()
                g.beginPath(); g.moveTo(c, c - 11 * u); g.lineTo(c, c + 8 * u); g.stroke()
                g.beginPath(); g.moveTo(c - 15 * u, c - 27 * u); g.lineTo(c - 9 * u, c - 9 * u); g.lineTo(c + 9 * u, c - 9 * u); g.lineTo(c + 15 * u, c - 27 * u); g.stroke()
                g.beginPath(); g.moveTo(c - 10 * u, c + 28 * u); g.lineTo(c, c + 8 * u); g.lineTo(c + 10 * u, c + 28 * u); g.stroke()
            }
            else if (k === "cup") {                 // a break: a cup, steam rising
                g.lineWidth = 2.6 * u; g.lineJoin = "round"
                g.beginPath(); g.moveTo(c - 19 * u, c - 4 * u); g.lineTo(c - 15 * u, c + 20 * u); g.lineTo(c + 9 * u, c + 20 * u); g.lineTo(c + 13 * u, c - 4 * u); g.closePath(); g.stroke()
                g.beginPath(); g.arc(c + 13 * u, c + 7 * u, 7 * u, -1.2, 1.4); g.stroke()
                g.beginPath(); g.moveTo(c - 24 * u, c + 27 * u); g.lineTo(c + 18 * u, c + 27 * u); g.stroke()
                for (const dx of [-10, -3, 4]) {
                    g.beginPath(); g.moveTo(c + dx * u, c - 11 * u); g.bezierCurveTo(c + (dx - 5) * u, c - 17 * u, c + (dx + 5) * u, c - 21 * u, c + dx * u, c - 28 * u); g.stroke()
                }
            }
            else if (k === "sun") sun(c, c, 19 * u)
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
                const up = k === "rain" ? -8 : 0
                cloud(c - (k === "partly" ? 5 : 0) * u, c + ((k === "partly" ? 9 : 0) + up) * u, (k === "partly" ? 1.25 : 1.5) * u, 0)
                if (k === "rain") {
                    g.lineWidth = 2.4 * u
                    for (let i = 0; i < 4; i++) {
                        const x = c + (-20 + i * 13) * u
                        g.beginPath(); g.moveTo(x + 3 * u, c + 22 * u); g.lineTo(x - 2 * u, c + 33 * u); g.stroke()
                    }
                }
            }
            return true
        }
        function rasterKey() { return form.text + "|" + form.glyph + "|" + Math.round(form.orbD) }
        onPaint: {
            const g = getContext("2d"); g.reset()
            const w = width, c = w / 2, u = form.orbD / 184
            const id = rasterKey()
            if (key !== id && form.active) {
                key = id
                if (calW !== w) calibrate(g, w, c)
                g.save()
                const outline = figure(g, u, c)
                g.restore()
                const need = Math.ceil(w * calK) + 2
                const map = g.getImageData(0, 0, need, need), px = map.data, mw = map.width, mh = map.height
                const k = calK, stepPx = Math.max(2, Math.round((outline ? 3.3 : 2.9) * u * k))
                const on = (x, y) => x >= 0 && y >= 0 && x < mw && y < mh && px[(y * mw + x) * 4 + 3] > 90
                const pts = []
                for (let y = 0; y < mh; y += stepPx) for (let x = 0; x < mw; x += stepPx) {
                    if (!on(x, y)) continue
                    if (outline && on(x - stepPx, y) && on(x + stepPx, y) && on(x, y - stepPx) && on(x, y + stepPx)) continue
                    pts.push([c + (x - calX) / k, c + (y - calY) / k])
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
                        next.push([c, c, pts[i][0], pts[i][1], Math.random(), 0])
                    }
                }
                beads = next
            }
            if (form.useGpu) return                 // the GPU path only needed the beads' targets
            const c1 = String(form.tint), c2 = String(form.tint2), kinds = ["#ffffff", c1, c2, "#aab4c8"]
            form.frame(dt, function (x, y, r, a, k) {
                g.globalAlpha = a; g.fillStyle = kinds[k]
                g.beginPath(); g.arc(x, y, r, 0, 2 * Math.PI); g.fill()
            })
        }
    }

    // One frame of the beads as dots, put(x, y, radius, alpha, kind) in drawing order (kinds: see DotField): the light under
    // every bead first, then the core. The beads are little springs; this moves them and says where they are now.
    function frame(dt, put) {
        const w = ink.width, c = w / 2, u = form.orbD / 184, T = form.clock, pi = Math.PI, beads = ink.beads
        const m = form.m
        if (form.fraction >= 0 && m > 0.3) {
            const n = 44, x0 = c - 62 * u, x1 = c + 62 * u, y = c + 40 * u, lit = Math.round(n * Math.min(1, form.fraction))
            for (let i = 0; i <= n; i++) {
                const on = i <= lit, head = i === lit
                put(x0 + (x1 - x0) * i / n, y + Math.sin(T * 2 + i * 0.5) * (on ? 0.6 : 0), (head ? 2.3 : on ? 1.2 : 0.9) * Math.max(0.8, u),
                    (on ? 0.9 : 0.22) * Math.min(1, (m - 0.3) * 2.5), head ? 0 : on ? 1 : 3)
            }
        }
        if (form.glyph === "glass" && m > 0.3) {
            // the water: rows of beads up to today's level, the top row rocking a little. Figure units are doubled (2.05).
            const z = 2.05 * u, bot = c + 24 * z - 4.5 * u, top = c - 24 * z, sp = 5.2 * u, rows = Math.floor((bot - top) / sp)
            const full = form.lv * rows, vis = Math.min(1, (m - 0.3) * 2.5)
            for (let r = 0; r < Math.ceil(full); r++) {
                const y = bot - r * sp, f = (c + 24 * z - y) / (48 * z), half = (12 + 5 * f) * z - 5.5 * u
                const n = Math.max(1, Math.round(2 * half / sp)), last = r >= Math.ceil(full) - 1, part = last ? full - Math.floor(full) || 1 : 1
                for (let i = 0; i <= n; i++) {
                    const x = c - half + 2 * half * i / n, wob = last ? Math.sin(T * 2.4 + i * 0.9) * 1.3 * u - Math.max(0, Math.sin(((T % 2.2) - 0.9) * 5)) * ((T % 2.2) > 0.9 && (T % 2.2) < 1.53 ? 1 : 0) * Math.cos((i / n - 0.5) * 9) * 3 * u : Math.sin(T * 1.3 + i * 0.7 + r) * 0.35 * u
                    put(x, y + wob, (last ? 1.9 : 1.55) * Math.max(0.8, u), (last ? 1 : 0.62 + 0.3 * r / rows) * vis * part, last ? 0 : (i + r) % 5 === 0 ? 2 : 1)
                }
            }
        }
        const gl = form.glyph, live = m > 0.9 && gl !== "", z = 2.05 * u
        // slow routines, all from the clock: a glance, a blink, a sway, a reach, a bell that rings in bursts
        const look = Math.sin(T * 0.8) * Math.min(1, Math.abs(Math.sin(T * 0.8)) * 3), lookY = Math.sin(T * 0.53)
        const bt = T % 3.6, blink = bt < 0.22 ? Math.sin(bt / 0.22 * pi) : 0
        const sway = Math.sin(T * 1.25), reach = 0.5 + 0.5 * Math.sin(T * 2.5 - 1.2)
        const rt = T % 2.4, ring = rt < 1.6 ? Math.sin(rt * 17) * 0.34 * (1 - rt / 1.6) : 0
        const dt2 = T % 2.2, drop = dt2 > 0.9 && dt2 < 1.15 ? Math.sin((dt2 - 0.9) / 0.25 * pi) : 0
        if (gl === "glass" && m > 0.9 && form.level >= 0 && dt2 < 0.9) {      // a drop falling into the glass
            const y0 = c - 24 * z - 16 * u, rows = Math.floor((48 * z - 4.5 * u) / (5.2 * u)), ys = c + 24 * z - 4.5 * u - form.lv * rows * 5.2 * u
            const f = dt2 / 0.9
            put(c, y0 + (ys - y0) * f * f, 2.2 * u, 1, 0)
        }
        const pull = Math.min(1, dt * (live ? 16 : 9))
        for (let i = 0; i < beads.length; i++) {
            const b = beads[i], sd = b[4]
            // scattered: a place on the turning globe the orb was. gathered: the figure, breathing a little.
            const lat = Math.asin(2 * ((i * 0.618034) % 1) - 1), lon = i * 2.39996 + T * 0.5
            const hx = c + Math.cos(lat) * Math.sin(lon) * form.orbD * 0.43, hy = c + Math.sin(lat) * form.orbD * 0.43
            if (!b[5]) { b[0] = hx; b[1] = hy; b[5] = 1 }
            const e = Math.max(0, Math.min(1, m * 1.35 - 0.35 * sd)), s = e * e * (3 - 2 * e)
            let tx = b[2], ty = b[3]
            if (live) {                                 // the figure moves: where this bead belongs right now
                const dx = tx - c, dy = ty - c
                if (gl === "eye") {
                    if (dx * dx + dy * dy < 21 * 21 * u * u) { tx += look * 10 * u; ty += lookY * 3 * u }     // the iris looks about
                    ty = c + (ty - c) * (1 - 0.92 * blink)                                                    // and it blinks
                } else if (gl === "stretch") {
                    const up = (28 * z - dy) / (56 * z)                     // 0 at the feet, 1 at the fingertips
                    tx += sway * 9 * u * up * up + (dy < -9 * z ? sway * 5 * u * Math.sign(dx) * 0 : 0)
                    if (dy < -9 * z) { ty -= reach * 5 * u; tx += dx * reach * 0.12 }       // arms push up and open
                    else ty -= reach * 2 * u * up
                } else if (gl === "cup") {
                    if (dy < -9 * z) {                                       // steam curls and climbs
                        const h = (-9 * z - dy) / (20 * z)
                        tx += Math.sin(T * 2.2 + dy * 0.09) * 4.5 * u * (0.3 + h); ty -= ((T * 9 + sd * 30) % 8) * u * h
                    }
                } else if (gl === "glass") { tx += Math.sin(T * 1.1) * 0.6 * u; ty += drop * 1.6 * u }      // a small jolt when a drop lands
                else if (gl === "bell") {
                    const a = ring, px = dx, py = dy + 26 * z
                    tx = c + px * Math.cos(a) - py * Math.sin(a); ty = c - 26 * z + px * Math.sin(a) + py * Math.cos(a)
                }
            }
            const gx = hx + (tx - hx) * s + Math.sin(T * 1.6 + sd * 40) * 0.45
            const gy = hy + (ty - hy) * s + Math.cos(T * 1.3 + sd * 31) * 0.45
            b[0] += (gx - b[0]) * pull; b[1] += (gy - b[1]) * pull
            const tw = Math.pow(0.5 + 0.5 * Math.sin(T * 2.2 + sd * 60), 6)
            const vis = Math.min(1, m * 1.6)
            const k0 = i % 4 === 0 ? 2 : 1
            put(b[0], b[1], 3.6 * u, 0.13 * vis, k0)                                                          // soft light under every bead
            put(b[0], b[1], (1.3 + 0.6 * tw) * Math.max(0.8, u), Math.min(1, (0.82 + 0.18 * tw) * vis), tw > 0.55 || i % 3 === 0 ? 0 : k0)
        }
    }
}
