// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
//
// ArcView: one animated arc (Filament formation) drawn on a single additive Canvas.
// Sizes: orb (about 44 px), card (about 160 px), full (about 360 px round, with title text).
// Drive it with `scene` (an ArcScene id, see ArcScenes.js) and the level inputs below.
import QtQuick
import "ArcEngine.js" as Engine
import "ArcScenes.js" as Scenes
import "ArcPalette.js" as Pal
import "ArcHero.js" as Hero

Item {
    id: root

    // ---- inputs
    property string scene: "ready"
    property int seq: 0                    // bump to restart the same scene (new tool call, new completion)
    property string preset: "auto"         // auto | orb | card | full
    property real micLevel: 0              // 0..1 microphone level (hearing you, barge-in ripple)
    property real speakLevel: 0            // 0..1 assistant voice level (speaking scene)
    property real bassLevel: -1            // optional bands; < 0 derives them from speakLevel
    property real midLevel: -1
    property real highLevel: -1
    property real aimX: 0.5                // 0..1 target point on the virtual screen (click, type)
    property real aimY: 0.5
    property int scrollDir: 0              // -1 up, 0, +1 down
    property int keyCount: 2               // 2 or 3 key clusters (shortcut)
    property real progress: 0              // 0..1 (updating)
    property bool muted: false
    property var extra: ({})               // NIMBUS-MORE: per-scene engine inputs, e.g. {cdLeft: 42, cdTotal: 300, filled: 3, fraction: 0.5, stage: 1}
    property bool reducedMotion: false
    property bool lit: true                // false dims the whole picture
    property bool animate: true            // false pauses the clock entirely
    property bool showTitle: effectivePreset === "full"
    property bool showFace: false          // dark round face behind the canvas (orb in the command bar)
    property color faceColor: "#0b1020"
    property bool forceImage: false        // software/offscreen rendering (render tool, tests)
    property real fixedDt: 0               // > 0: step by this dt instead of wall-clock (offline rendering)
    property color textInk: "#f5f5ff"
    property color textDim: "#b0b4ce"
    property string titleFont: ""

    // ---- hero mode (the borderless home orb): no clip, no disc, bloom + vignette, scene signatures
    property bool hero: false              // true: orb is orbD px, canvas is 1.75x so light bleeds past the beads
    property real orbD: 112                // hero diameter in logical px
    property real glow: 1                  // 0..1 bloom intensity
    property real glowRadius: 1            // bloom radius multiplier (ease to ~0.6 while the bar is open)
    property real shade: 0.4               // 0..1 faint dark vignette strength (see Hero.shadeForLuma), 0 = none
    property real hover: 0                 // 0..1 pointer hover boost
    property int idleFps: 30               // paint rate of the resting scenes (ready, dormant, paired, muted, offline)
    property int maxFps: 60                // ceiling for every scene (a host whose frames are costly, such as a Windows layered window, lowers it)
    property bool adaptive: false          // true: drop detail when the JS frame cost stays high (never in hero mode: the look must not change)

    // ---- outputs
    readonly property string effectivePreset: hero ? "hero" : (preset !== "auto" ? preset
                                              : (Math.min(width, height) <= 64 ? "orb" : (Math.min(width, height) <= 200 ? "card" : "full")))
    readonly property real canvasSize: hero ? Math.round(orbD * Hero.CANVAS_K) : Math.min(width, height)
    readonly property int targetFps: Math.min(maxFps, Hero.fpsFor(scene, hover > 0.01, idleFps, reducedMotion))
    readonly property var entry: Scenes.get(scene)
    readonly property string title: entry.title
    readonly property string subtitle: entry.subtitle
    readonly property color accent: Qt.rgba(entry.accent[0] / 255, entry.accent[1] / 255, entry.accent[2] / 255, 1)
    readonly property real frameMs: _frameMs          // smoothed JS time per painted frame
    readonly property int quality: _quality           // 0 full .. 4 minimal (adaptive)
    readonly property int lineCount: _lines
    readonly property int discCount: _discs
    readonly property bool idle: !frameTick.running
    readonly property int paintCount: _paints         // painted frames since creation (bench, tests)
    property int _paints: 0
    property real _frameMs: 0
    property int _quality: 0
    property int _lines: 0
    property int _discs: 0

    implicitWidth: hero ? orbD : (effectivePreset === "orb" ? 44 : (effectivePreset === "card" ? 160 : 360))
    implicitHeight: implicitWidth

    function signalAck() { if (_eng) _eng.inp.ackAt = _eng.S.t }
    function signalError() { if (_eng) _eng.inp.errorAt = _eng.S.t }
    function renderOnce() { cv.requestPaint() }

    property var _eng: null
    property int _slow: 0
    property int _good: 0
    property int _frameNo: 0
    property real _lastMs: 0
    property real _lastPaintMs: 0
    property real _trigDt: 0               // dt (s) between the pacing timer ticks that requested this paint (steadier than paint-thread time)
    readonly property bool _active: visible && animate && !reducedMotion && opacity > 0 && width > 0
    property real _simT: 0                 // offline clock (fixedDt > 0 only)
    property real _t: 0                    // hero clock (seconds, advances with the painted dt)
    property var _grads: ({})
    property int _gradCount: 0

    Component.onCompleted: {
        _eng = Engine.create({ danger: Pal.rgb("danger") })
        _eng.setReduced(reducedMotion)
        _eng.select(Scenes.get(scene), false)
        cv.requestPaint()
    }
    onSceneChanged: { if (_eng) { _eng.select(Scenes.get(scene), false); cv.requestPaint() } }
    onSeqChanged: { if (_eng) { _eng.select(Scenes.get(scene), true); cv.requestPaint() } }
    onReducedMotionChanged: { if (_eng) { _eng.setReduced(reducedMotion); cv.requestPaint() } }
    onLitChanged: cv.requestPaint()
    onWidthChanged: cv.requestPaint()
    onHeightChanged: cv.requestPaint()

    Rectangle {
        anchors.centerIn: parent
        width: Math.min(root.width, root.height); height: width; radius: width / 2
        visible: root.showFace && !root.hero
        color: root.faceColor
    }

    Canvas {
        id: cv
        anchors.centerIn: parent
        width: root.canvasSize; height: width
        renderTarget: root.forceImage ? Canvas.Image : Canvas.FramebufferObject
        renderStrategy: root.forceImage ? Canvas.Cooperative : Canvas.Threaded
        antialiasing: true
        onAvailableChanged: if (available) requestPaint()

        function gradientFor(g, kind, hue) {
            var key = kind * 4096 + hue
            var grad = root._grads[key]
            if (grad !== undefined) return grad
            if (root._gradCount > 700) { root._grads = ({}); root._gradCount = 0 }
            var r = Math.round(((hue >> 8) & 15) / 15 * 255), gg = Math.round(((hue >> 4) & 15) / 15 * 255), b = Math.round((hue & 15) / 15 * 255)
            var c = "rgba(" + r + "," + gg + "," + b + ","
            grad = g.createRadialGradient(0, 0, 0, 0, 0, 1)
            var stops = kind === 0 ? [[0, 1], [0.24, 1], [0.34, 0.5], [0.46, 0.2], [0.7, 0.055], [1, 0]]
                      : (kind === 1 ? [[0, 1], [0.2, 0.51], [0.4, 0.22], [0.6, 0.064], [0.8, 0.008], [1, 0]]
                                    : [[0, 1], [0.72, 1], [1, 0]])
            for (var i = 0; i < stops.length; i++) grad.addColorStop(stops[i][0], c + stops[i][1] + ")")
            root._grads[key] = grad
            root._gradCount++
            return grad
        }

        onPaint: {
            var eng = root._eng
            if (!eng) return
            var t0 = Date.now()
            var g = getContext("2d")
            var size = width
            var now = root.fixedDt > 0 ? (root._simT += root.fixedDt) : t0 / 1000   // offline renders: simulated clock, so frames reproduce
            var dt
            if (root.fixedDt > 0) dt = root.fixedDt
            else if (root._trigDt > 0) dt = root._trigDt            // frame-clock dt: vsync aligned, so steady even when the paint thread is late
            else { dt = root._lastMs > 0 ? Math.min(root.hero ? 0.16 : 0.1, now - root._lastMs) : 0.016; root._lastPaintMs = t0 }
            root._trigDt = 0
            root._lastMs = now
            root._paints++
            var p = root.effectivePreset, q = root._quality
            var inp = eng.inp
            inp.mic = root.micLevel; inp.x = root.aimX; inp.y = root.aimY; inp.dir = root.scrollDir
            inp.keys = root.keyCount; inp.ota = root.progress; inp.muted = root.muted
            for (var xk in root.extra) inp[xk] = root.extra[xk]   // NIMBUS-MORE
            var sl = root.speakLevel
            var audio = { rms: sl,
                          bass: root.bassLevel >= 0 ? root.bassLevel : sl * 0.9,
                          mid: root.midLevel >= 0 ? root.midLevel : sl * (0.75 + 0.25 * Math.sin(now * 7.3)),
                          high: root.highLevel >= 0 ? root.highLevel : sl * (0.55 + 0.35 * Math.sin(now * 11.1 + 1)) }
            eng.step(dt, audio)
            var hero = p === "hero"
            var view = { sc: hero ? root.orbD * Hero.FILL / 360 : size / 360, ox: hero ? (size - root.orbD * Hero.FILL) / 2 : 0, ink: root.lit ? 1 : 0.42, ps: 1, bias: 0,
                         halo: 1, drawEvery: 1, edges: true, spokes: true, trails: true, sparks: true,
                         extraArc: true, rays: true, streak: true, fullDetail: true, curves: true, maxEdges: 192,
                         lineBoost: 1, dotBoost: 1, minW: 0.6, haloOn: true }
            if (hero) { view.halo = 1.5; view.dotBoost = 1.6 * 0.7; view.lineBoost = 1.7; view.minW = 1.0; view.maxEdges = 120; view.ps = 1.15 }
            if (p === "orb") {
                view.halo = 0.3; view.drawEvery = 5; view.edges = false; view.spokes = false; view.trails = false
                view.sparks = false; view.rays = false; view.streak = false; view.fullDetail = false; view.curves = false
                view.lineBoost = 2.0; view.dotBoost = 2.8; view.minW = 1; view.ps = 1.3
            } else if (p === "card") {
                view.halo = 0.6; view.maxEdges = 48; view.dotBoost = 1.25; view.lineBoost = 1.15; view.minW = 0.8
                view.rays = false
            }
            if (q >= 1) view.edges = false
            if (q >= 2) { view.spokes = false; view.trails = false }
            if (q >= 3) { view.sparks = false; view.extraArc = false }
            if (q >= 4) view.haloOn = false
            var D = eng.build(view)

            g.clearRect(0, 0, size, size)
            g.save()
            var ho = null
            if (hero) {
                root._t += root.reducedMotion ? 0 : dt
                var acc = root.entry.accent
                var tl = eng.S.tl
                ho = { id: root.scene, t: root._t, tl: tl, mic: root.micLevel, speak: root.speakLevel, aimX: root.aimX, aimY: root.aimY,
                       dir: root.scrollDir, extra: root.extra, accent: acc, glow: root.glow, hover: root.hover, radius: root.glowRadius,
                       reduced: root.reducedMotion, cycle: function (period) { return tl % period } }
                var c0 = size / 2, R0 = root.orbD / 2
                Hero.paintVignette(g, c0, R0, root.shade)
                g.globalCompositeOperation = "lighter"
                Hero.paintGlow(g, c0, R0, ho, Hero.bloomFor(ho))
            }
            if (p === "full") { g.beginPath(); g.arc(size / 2, size / 2, 174 * view.sc, 0, Math.PI * 2); g.clip() }
            g.globalCompositeOperation = "lighter"
            g.lineCap = "round"
            var b, k, bk, pts, n
            for (b = 0; b < D.nb; b++) {
                bk = D.buckets[b]; n = bk.n
                if (n === 0) continue
                pts = bk.pts
                g.strokeStyle = bk.css
                g.lineWidth = bk.w
                g.beginPath()
                for (k = 0; k < n; k += 4) { g.moveTo(pts[k], pts[k + 1]); g.lineTo(pts[k + 2], pts[k + 3]) }
                g.stroke()
            }
            for (k = 0; k < D.nd; k++) {
                var R = D.dr[k]
                var a = D.da[k] * (view.ink)
                g.setTransform(R, 0, 0, R, D.dx[k], D.dy[k])
                g.fillStyle = gradientFor(g, D.dkind[k], D.dhue[k])
                while (a > 0.004) {
                    g.globalAlpha = a > 1 ? 1 : a
                    g.fillRect(-1, -1, 2, 2)
                    a -= 1
                }
            }
            g.setTransform(1, 0, 0, 1, 0, 0)
            g.globalAlpha = 1
            if (hero) { g.globalCompositeOperation = "lighter"; Hero.paintSignature(g, size / 2, root.orbD / 2, ho) }
            g.restore()

            // adaptive quality from the JS cost of the frame
            var ms = Date.now() - t0
            root._frameMs = root._frameMs * 0.9 + ms * 0.1
            if (!root.adaptive && hero) { root._slow = 0; root._good = 0 }
            else if (ms > 8) { root._slow++; root._good = 0 } else { root._good++; root._slow = 0 }
            if (root._slow >= 20 && root._quality < 4) { root._quality++; root._slow = 0 }
            if (root._good >= 120 && root._quality > 0) { root._quality--; root._good = 0 }
            root._lines = D.stats.lines; root._discs = D.stats.discs
        }
    }

    // vsync driven for the small previews (orb 30 fps, dormant 15); the hero orb is paced by `pace` below. Reduced motion renders only on change.
    FrameAnimation {
        id: frameTick
        running: root._active && !root.hero
        onTriggered: {
            root._frameNo++
            var stride = root.scene === "dormant" ? 4 : (root.effectivePreset === "orb" ? 2 : 1)
            if (root._frameNo % stride === 0) cv.requestPaint()
        }
    }

    // Hero pacing: one precise timer at the scene's paint rate. The window renders only when a paint finished (one
    // texture update per paint), instead of the display rate (240 Hz here) a running FrameAnimation forces.
    Timer {
        id: pace
        running: root.hero && root._active
        repeat: true
        interval: Math.max(4, Math.round(1000 / Math.max(1, root.targetFps)))
        triggeredOnStart: true
        onTriggered: {
            var nowMs = Date.now(), el = nowMs - root._lastPaintMs
            root._trigDt = (root._lastPaintMs > 0 && el < 160) ? el / 1000 : 1 / 60
            root._lastPaintMs = nowMs
            cv.requestPaint()
        }
    }

    // ---- text (full view only)
    Column {
        visible: root.showTitle
        anchors.horizontalCenter: parent.horizontalCenter
        y: parent.height * 0.5 + parent.height * 0.3
        spacing: 3
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: root.title
            color: Qt.tint(root.textInk, Qt.alpha(root.accent, 0.35))
            font.pixelSize: Math.round(root.height * 0.045)
            font.weight: Font.DemiBold
            font.letterSpacing: 2.2
            font.family: root.titleFont !== "" ? root.titleFont : Qt.application.font.family
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: root.subtitle
            color: root.textDim
            font.pixelSize: Math.round(root.height * 0.034)
            font.family: root.titleFont !== "" ? root.titleFont : Qt.application.font.family
        }
    }

    // ---- optional per-scene overlay (see scenes/*.js `mark`)
    Loader {
        anchors.fill: parent
        active: root.entry.mark !== null && root.entry.mark !== undefined && root.effectivePreset !== "orb"
        source: active ? Qt.resolvedUrl("scenes/" + root.entry.mark) : ""
        onLoaded: { if (item && item.hasOwnProperty("arc")) item.arc = root }
    }
}
