.pragma library
// Ported from jarvis-arc (MIT) by Tomasz Kasperczyk, see LICENSE-jarvis-arc.md
// (firmware/main/arc_filament.cpp, arc_gfx.cpp). Pure JavaScript, no Qt types, so it also
// runs under node for tests (tests/arc/sim.test.js).
//
// create(opts) -> engine. One engine per ArcView (this library is shared, state is per engine).
//   e.select(scene, retrigger)   scene = registry entry (see ArcScenes.js)
//   e.step(dt, audio)            simulation, audio = {rms,bass,mid,high} 0..1
//   e.build(view)                fills the draw lists, returns e.D
//   e.S / e.inp                  public sim state and live inputs
// Scene modules see only S, ctx (the helper bag below) and out. See scenes/thinking.js.

var N = 120, NARC = 4, NGL = 4, NRAY = 24, NBEAM = 2
var CAM = 560, C = 180
var SCR_HW = 104, SCR_HH = 58.5
var RSAFE = 162
var PI = Math.PI, TAU = Math.PI * 2
var MAX_EDGES = 192, MAX_SPARKS = 10
var DK = [30, 36, 24, 40]      // dashed arc density per arc
var WK = [3, 5, 9, 7]          // audio ripple lobes per arc

// ---------------------------------------------------------------- helpers
function clamp(x, lo, hi) {
    if (lo === undefined) lo = 0
    if (hi === undefined) hi = 1
    return x < lo ? lo : (x > hi ? hi : x)
}
function lerp(a, b, t) { return a + (b - a) * t }
function sstep(a, b, x) { var t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t) }
function easeOut(x) { var q = 1 - clamp(x); return 1 - q * q * q }
function easeIO(x) { x = clamp(x); return x < 0.5 ? 2 * x * x : 1 - 2 * (1 - x) * (1 - x) }
function bez(t, a, b, c, d) {
    var u = 1 - t
    return u * u * u * a + 3 * u * u * t * b + 3 * u * t * t * c + t * t * t * d
}
function deg(a) { return a * PI / 180 }
function hash(v) {
    var n = v >>> 0
    n = Math.imul(n ^ (n >>> 15), 0x2c1b3c6d) >>> 0
    n = Math.imul(n ^ (n >>> 12), 0x297a2d39) >>> 0
    return ((n ^ (n >>> 15)) >>> 0) / 4294967296
}
function h2(a, b) { return hash((Math.imul(a | 0, 7919) + Math.imul(b | 0, 104729) + 13) | 0) }
function vnoise(x) {
    var i = Math.floor(x), f = x - i
    return lerp(hash(i), hash(i + 1), f * f * (3 - 2 * f))
}
function wrapd(a, b) {
    var d = Math.abs(a - b)
    d = d <= 1 ? d : (d <= 2 ? d - 1 : d % 1)
    return d > 0.5 ? 1 - d : d
}
function pulse(u, phase, width) {
    var d = wrapd(u, phase), e = d * d / width
    return e < 18 ? Math.exp(-e) : 0
}
function follow(dt, k) { return 1 - Math.exp(-dt * k) }
function wrapPi(a) {
    a = a % TAU
    if (a > PI) a -= TAU
    if (a < -PI) a += TAU
    return a
}
function mix3(a, b, t) {
    return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
}
function ease3(cur, tgt, k) {
    cur[0] += (tgt[0] - cur[0]) * k
    cur[1] += (tgt[1] - cur[1]) * k
    cur[2] += (tgt[2] - cur[2]) * k
}

var helpers = {
    clamp: clamp, lerp: lerp, sstep: sstep, easeOut: easeOut, easeIO: easeIO, bez: bez, deg: deg,
    hash: hash, h2: h2, vnoise: vnoise, wrapd: wrapd, pulse: pulse, follow: follow, wrapPi: wrapPi,
    PI: PI, TAU: TAU, N: N, CAM: CAM, SCR_HW: SCR_HW, SCR_HH: SCR_HH
}

// ---------------------------------------------------------------- instruments
function newCore() { return { x: 0, y: 0, z: 0, r: 20, i: 0, streak: 0 } }
function newArc() {
    return { cx: 0, cy: 0, cz: 0, r: 160, tx: 0, tz: 0, ph: 0, v: 0, spd: 0, pha: NaN, span: TAU,
             a: 0, amp: 0, wph: 0, wspd: 0, dash: 0, head: 0, mix: 0, rate: 7, w: 1.7, rim: false }
}
function newBeam() { return { x0: 0, y0: 0, z0: 0, x1: 0, y1: 0, z1: 0, a: 0 } }
function newGlint() { return { x: 0, y: 0, z: 0, r: 10, i: 0 } }
function newFrame() { return { hw: 118, hh: 69, a: 0, rx: 0, ry: 0 } }
function newRay() { return { r0: 0, r1: 0, a: 0 } }
function newSet() {
    var s = { core: newCore(), arc: [], beam: [], glint: [], frame: newFrame(), ray: [] }
    var i
    for (i = 0; i < NARC; i++) s.arc.push(newArc())
    for (i = 0; i < NBEAM; i++) s.beam.push(newBeam())
    for (i = 0; i < NGL; i++) s.glint.push(newGlint())
    for (i = 0; i < NRAY; i++) s.ray.push(newRay())
    return s
}

// ---------------------------------------------------------------- engine
function create(opts) {
    opts = opts || {}
    var E = {}
    var DANGER = opts.danger || [255, 137, 156]

    var S = {
        t: 0, tl: 0, dt: 0.016, yaw: 0, spinV: 0.2, px: 0, py: 0,
        curve: 1, kmul: 1, tw: 1.9, stretch: 64,
        shx: 0, shy: 0, shvx: 0, shvy: 0, rayRot: 0,
        trans: 0, sw: 1, scene: null, sceneId: "",
        au: { rms: 0, bass: 0, mid: 0, high: 0 },
        reduced: false, speaking: false
    }
    var inp = { x: 0.5, y: 0.5, mic: 0, keys: 2, dir: 0, ota: 0, errorAt: -99, ackAt: -99, muted: false, ble: false }
    S.inp = inp

    var T = newSet(), A = newSet()
    var pal = { a: [32, 200, 255], b: [130, 120, 255], hot: [220, 250, 255], deep: [16, 40, 90] }
    var ca = pal.a.slice(), cb = pal.b.slice()
    var F = { spin: 0.2, curve: 1, brightnessRate: 12, spring: 1, width: 1.9, stretch: 64,
              palette: { a: pal.a, b: pal.b, hot: pal.hot, deep: pal.deep } }
    var scene = null
    var st = {}                                    // per-scene scratch (zeroed on select)
    var randomState = 0x4f1bbcdc
    var haloGov = 1
    var firstSelect = true
    var clockDt = 0.016

    // bead arrays
    var nx = new Float64Array(N), ny = new Float64Array(N), nz = new Float64Array(N)
    var ux = new Float64Array(N), uy = new Float64Array(N), uz = new Float64Array(N)
    var br = new Float64Array(N), sz = new Float64Array(N), ht = new Float64Array(N)
    var seg = new Float64Array(N), spk = new Float64Array(N)
    var stiff = new Float64Array(N), delay = new Float64Array(N)
    var bcR = new Float64Array(N), bcG = new Float64Array(N), bcB = new Float64Array(N)
    var pX = new Float64Array(N), pY = new Float64Array(N)
    var t1x = new Float64Array(N), t1y = new Float64Array(N), t2x = new Float64Array(N), t2y = new Float64Array(N)
    var depthA = new Float64Array(N), scaleA = new Float64Array(N)
    var dcR = new Float64Array(N), dcG = new Float64Array(N), dcB = new Float64Array(N)
    var tele = new Uint8Array(N)
    var i
    for (i = 0; i < N; i++) {
        var ang = hash(3 * i + 1) * TAU, r = 30 + 110 * hash(7 * i + 2)
        nx[i] = r * Math.cos(ang); ny[i] = r * Math.sin(ang); nz[i] = (hash(5 * i + 3) - 0.5) * 160
        stiff[i] = 1 + 0.18 * Math.sin(i * TAU * 2.5 / N + 1)
        sz[i] = 1; bcR[i] = 0; bcG[i] = 200; bcB[i] = 160; tele[i] = 1
    }

    // edges: two slots per bead
    var eTo = new Int16Array(N * 2), eA = new Float64Array(N * 2), eT = new Float64Array(N * 2)
    var eCur = new Int8Array(N)
    for (i = 0; i < N * 2; i++) eTo[i] = -1
    var edgeCap = MAX_EDGES
    var edgeCount = 0

    // sparks
    var sparks = []

    var reducedFrozen = false

    // ------------------------------------------------------------ ctx for scene modules
    var ctx = {
        S: S, inp: inp, st: st, h: helpers, T: T, A: A,
        beadX: function (i) { return nx[i] }, beadY: function (i) { return ny[i] }, beadZ: function (i) { return nz[i] },
        dist2: function (a, b) { var dx = pX[a] - pX[b], dy = pY[a] - pY[b]; return Math.sqrt(dx * dx + dy * dy) },
        rnd: function (n) { randomState = (randomState + 1) | 0; return Math.min(n - 1, Math.floor(hash(randomState) * n)) },
        rand: function () { randomState = (randomState + 1) | 0; return hash(randomState) },
        phaseAt: function (at, dur) { return clamp((S.t - at) / dur) },
        // rotation / projection on the node output (out.x,out.y,out.z)
        rX: function (o, a) { var c = Math.cos(a), s = Math.sin(a), y = o.y * c - o.z * s; o.z = o.y * s + o.z * c; o.y = y },
        rY: function (o, a) { var c = Math.cos(a), s = Math.sin(a), x = o.x * c + o.z * s; o.z = -o.x * s + o.z * c; o.x = x },
        rZ: function (o, a) { var c = Math.cos(a), s = Math.sin(a), x = o.x * c - o.y * s; o.y = o.x * s + o.y * c; o.x = x },
        sph: function (o, r, az, lat) { var e = r * Math.cos(lat); o.x = e * Math.cos(az); o.y = -r * Math.sin(lat); o.z = e * Math.sin(az) },
        // instruments (targets)
        core: function (cfg) { var c = T.core; for (var k in cfg) c[k] = cfg[k]; return c },
        arc: function (k, rim, cfg) {
            var a = T.arc[k], d = newArc(), f
            for (f in d) a[f] = d[f]
            a.rim = !!rim
            for (f in cfg) a[f] = cfg[f]
            return a
        },
        beam: function (k, cfg) { var b = T.beam[k]; for (var f in cfg) b[f] = cfg[f]; return b },
        glint: function (k, cfg) { var g = T.glint[k]; for (var f in cfg) g[f] = cfg[f]; return g },
        frame: function (cfg) { var fr = T.frame; for (var f in cfg) fr[f] = cfg[f]; return fr },
        ray: function (j, r0, r1, a) { var r = T.ray[j]; r.r0 = r0; r.r1 = r1; r.a = a },
        // impulses
        flash: function (intensity, streak) { if (S.reduced) return; A.core.i += intensity; A.core.streak += (streak || 0) },
        kick: function (cx, cy, mag) {
            if (S.reduced) return
            for (var b = 0; b < N; b++) {
                var dx = nx[b] - cx, dy = ny[b] - cy, dist = Math.sqrt(dx * dx + dy * dy) + 0.001
                var f = mag / (1 + dist / 70)
                ux[b] += dx / dist * f; uy[b] += dy / dist * f
                uz[b] += (hash(13 * b + S.trans) - 0.5) * f * 0.6
            }
        },
        shake: function (m) {
            if (S.reduced) return
            var a = ctx.rand() * TAU
            S.shvx += Math.cos(a) * m * 40; S.shvy += Math.sin(a) * m * 40
        },
        spark: function (from, to, life) {
            if (S.reduced || sparks.length >= MAX_SPARKS) return
            sparks.push({ from: from, to: to, life: life, duration: life, seed: ctx.rnd(1000000) })
        },
        sparkNear: function (pick, tries, life) {
            var best = -1, bj = -1, bd = 1e30
            for (var k = 0; k < tries; k++) {
                var a = ctx.rnd(N), b = ctx.rnd(N)
                if (a === b) continue
                var dx = nx[a] - nx[b], dy = ny[a] - ny[b], dz = nz[a] - nz[b], d = dx * dx + dy * dy + dz * dz
                if (d < bd) { bd = d; best = a; bj = b }
            }
            if (best >= 0) ctx.spark(best, bj, life)
        }
    }

    function resetScratch() {
        for (var k in st) delete st[k]
    }

    // ------------------------------------------------------------ scene selection
    function select(sc, retrigger) {
        if (!sc) return
        var morph = (S.scene !== sc.id) || S.trans === 0
        if (!morph && !retrigger) return
        const quietVoice = ["speaking", "listening", "userspeaking"]
        const voiceChange = quietVoice.includes(sc.id) || quietVoice.includes(S.scene)
        const inputChange = voiceChange && (sc.id === "listening" || sc.id === "userspeaking") &&
                            (S.scene === "listening" || S.scene === "userspeaking")
        scene = sc
        S.scene = sc.id; S.sceneId = sc.id
        S.tl = 0
        if (!inputChange) resetScratch()
        var p = sc.params || {}
        F.spin = p.spin !== undefined ? p.spin : 0.2
        F.curve = p.curve !== undefined ? p.curve : 1
        F.brightnessRate = p.brightnessRate !== undefined ? p.brightnessRate : 12
        F.spring = p.spring !== undefined ? p.spring : 1
        F.width = p.width !== undefined ? p.width : 1.9
        F.stretch = p.stretch !== undefined ? p.stretch : 64
        if (sc.paletteRGB) F.palette = sc.paletteRGB
        S.speaking = sc.id === "speaking"
        if (morph && !inputChange) {
            S.trans++; S.sw = -S.sw
            var mode = S.trans % 3, p1 = hash(17 * S.trans) * TAU, p2 = hash(29 * S.trans) * TAU
            for (var b = 0; b < N; b++) {
                var u = b / N
                delay[b] = mode === 0 ? u * 0.24 : (mode === 1 ? (1 - u) * 0.24 : Math.abs(u - 0.5) * 0.46)
                ux[b] += -ny[b] * 2.4 * S.sw + Math.sin(u * TAU * 2 + p1) * 26
                uy[b] += nx[b] * 2.4 * S.sw + Math.cos(u * TAU * 2 + p1) * 26
                uz[b] += Math.sin(u * TAU * 3 + p2) * 70
            }
            if (S.trans > 1 && !voiceChange) { ctx.flash(0.45, 0.25); haloGov = Math.min(haloGov, 0.3) }
        }
        if (sc.enter) sc.enter(S, ctx)
        if (firstSelect) {
            firstSelect = false
            pal.a = F.palette.a.slice(); pal.b = F.palette.b.slice()
            pal.hot = F.palette.hot.slice(); pal.deep = F.palette.deep.slice()
            for (var q = 0; q < N; q++) { bcR[q] = pal.a[0]; bcG[q] = pal.a[1]; bcB[q] = pal.a[2] }
        }
        if (S.reduced) settleStatic()
    }

    // Reduced motion: clocks frozen at a fixed point, springs converge in one go.
    function settleStatic() {
        S.t = 1.0; S.tl = 3.0; S.yaw = 0.6; S.spinV = 0
        sparks.length = 0
        reducedFrozen = true
        for (var k = 0; k < 90; k++) simulate(1 / 60, null, true)
    }

    // ------------------------------------------------------------ simulation
    var out = { x: 0, y: 0, z: 0, b: 1, s: 1, heat: 0, mix: 0, seg: 0, xl: -1, xa: 0, spoke: 0, tp: false }

    function updateEdge(from, to, target) {
        var s0 = from * 2, s1 = s0 + 1
        if (eTo[s0] === to) { eT[s0] = target; eCur[from] = 0; return }
        if (eTo[s1] === to) { eT[s1] = target; eCur[from] = 1; return }
        if (edgeCount >= edgeCap && eTo[s0] < 0 && eTo[s1] < 0) return
        var slot = eTo[s0] < 0 ? 0 : (eTo[s1] < 0 ? 1 : (eA[s0] <= eA[s1] ? 0 : 1))
        var o = s0 + slot
        if (eTo[o] < 0) edgeCount++
        eTo[o] = to; eA[o] = 0; eT[o] = target; eCur[from] = slot
    }

    function easeInstruments(dt, frozen) {
        var e9 = follow(dt, 9), e16 = follow(dt, 16), e4 = follow(dt, 4), e7 = follow(dt, 7), e14 = follow(dt, 14)
        var c = A.core, tc = T.core
        c.x += (tc.x - c.x) * e9; c.y += (tc.y - c.y) * e9; c.z += (tc.z - c.z) * e9
        c.r += (tc.r - c.r) * e7; c.i += (tc.i - c.i) * e7; c.streak += (tc.streak - c.streak) * e7
        var k, a, t, q
        for (k = 0; k < NARC; k++) {
            a = A.arc[k]; t = T.arc[k]
            var hidden = a.a < 0.03
            q = hidden ? 1 : follow(dt, t.rate)
            a.cx += (t.cx - a.cx) * q; a.cy += (t.cy - a.cy) * q; a.cz += (t.cz - a.cz) * q
            a.r += (t.r - a.r) * q; a.tx += (t.tx - a.tx) * q; a.tz += (t.tz - a.tz) * q
            a.span += (t.span - a.span) * q; a.amp += (t.amp - a.amp) * q; a.dash += (t.dash - a.dash) * q
            a.head += (t.head - a.head) * q; a.mix += (t.mix - a.mix) * q; a.w += (t.w - a.w) * q
            a.a += (t.a - a.a) * follow(dt, Math.max(8, t.rate))
            a.rim = t.rim
            if (!isNaN(t.pha)) {
                var d = wrapPi(t.pha - a.ph)
                a.ph += d * (hidden ? 1 : e14); a.v = 0
            } else {
                a.v += (t.spd - a.v) * e4
                if (!frozen) a.ph = (a.ph + a.v * clockDt) % TAU
            }
            if (!frozen) a.wph = (a.wph + t.wspd * clockDt) % TAU
        }
        for (k = 0; k < NBEAM; k++) {
            a = A.beam[k]; t = T.beam[k]
            q = a.a < 0.03 ? 1 : e9
            a.x0 += (t.x0 - a.x0) * q; a.y0 += (t.y0 - a.y0) * q; a.z0 += (t.z0 - a.z0) * q
            a.x1 += (t.x1 - a.x1) * q; a.y1 += (t.y1 - a.y1) * q; a.z1 += (t.z1 - a.z1) * q
            a.a += (t.a - a.a) * e9
        }
        for (k = 0; k < NGL; k++) {
            a = A.glint[k]; t = T.glint[k]
            q = a.i < 0.03 ? 1 : e14
            if (t.i > 0) {
                a.x += (t.x - a.x) * q; a.y += (t.y - a.y) * q; a.z += (t.z - a.z) * q; a.r += (t.r - a.r) * q
            }
            a.i += (t.i - a.i) * e9
        }
        var f = A.frame, tf = T.frame
        q = f.a < 0.03 ? 1 : e7
        f.hw += (tf.hw - f.hw) * q; f.hh += (tf.hh - f.hh) * q; f.rx += (tf.rx - f.rx) * q; f.ry += (tf.ry - f.ry) * q
        f.a += (tf.a - f.a) * e7
        for (k = 0; k < NRAY; k++) {
            a = A.ray[k]; t = T.ray[k]
            q = a.a < 0.03 ? 1 : e16
            a.r0 += (t.r0 - a.r0) * q; a.r1 += (t.r1 - a.r1) * q
            a.a += (t.a - a.a) * e16
        }
    }

    function resetTargets() {
        var c = T.core
        c.x = 0; c.y = 0; c.z = 0; c.r = 20; c.i = 0.2; c.streak = 0
        var k
        for (k = 0; k < NARC; k++) { var a = T.arc[k]; a.a = 0; a.head = 0; a.amp = 0; a.rate = 7 }
        for (k = 0; k < NGL; k++) T.glint[k].i = 0
        for (k = 0; k < NBEAM; k++) T.beam[k].a = 0
        T.frame.a = 0
        for (k = 0; k < NRAY; k++) T.ray[k].a = 0
    }

    function simulate(dt, audio, frozen) {
        var dtc = frozen ? 0 : dt            // clock dt (animation clocks)
        clockDt = dtc
        S.dt = dt
        S.t += dtc; S.tl += dtc
        var e5 = follow(dt, 5), e7 = follow(dt, 7), e14 = follow(dt, 14)
        var k
        S.px += ((inp.x - 0.5) * 2 * SCR_HW - S.px) * follow(dt, 6.5)
        S.py += ((inp.y - 0.5) * 2 * SCR_HH - S.py) * follow(dt, 6.5)
        S.spinV += ((S.reduced ? 0 : F.spin) - S.spinV) * follow(dt, 2.5)
        S.yaw += S.spinV * dtc
        S.curve += (F.curve - S.curve) * e5
        S.kmul += (F.spring - S.kmul) * e5
        S.tw += (F.width - S.tw) * e5
        S.stretch += (F.stretch - S.stretch) * e5
        S.rayRot += 0.12 * dtc

        // audio
        var au = S.au, speaking = S.speaking
        var rmsT = speaking && audio ? audio.rms : 0
        if (rmsT !== au.rms) au.rms += (rmsT - au.rms) * follow(dt, rmsT > au.rms ? 30 : 9)
        if (speaking || au.bass !== 0) au.bass += ((speaking && audio ? audio.bass : 0) - au.bass) * e14
        if (speaking || au.mid !== 0) au.mid += ((speaking && audio ? audio.mid : 0) - au.mid) * follow(dt, 20)
        if (speaking || au.high !== 0) au.high += ((speaking && audio ? audio.high : 0) - au.high) * follow(dt, 28)
        if (au.rms < 1e-4) au.rms = 0
        if (au.bass < 1e-4) au.bass = 0
        if (au.mid < 1e-4) au.mid = 0
        if (au.high < 1e-4) au.high = 0

        // palette
        var error = S.scene === "desktop" ? 1 - clamp((S.t - inp.errorAt) / 0.88) : 0
        var fp = F.palette
        ca = mix3(fp.a, DANGER, error * 0.97); cb = mix3(fp.b, DANGER, error * 0.97)
        ease3(pal.a, ca, e5); ease3(pal.b, cb, e5); ease3(pal.hot, fp.hot, e5); ease3(pal.deep, fp.deep, e5)

        // targets
        resetTargets()
        if (scene && scene.prepare) scene.prepare(S, ctx, dt, audio || S.au)
        easeInstruments(dt, frozen)

        // shake
        var h = Math.min(dt, 0.045)
        S.shvx += (-S.shx * 520 - S.shvx * 24) * h; S.shvy += (-S.shy * 520 - S.shvy * 24) * h
        S.shx += S.shvx * h; S.shy += S.shvy * h
        if (S.reduced) { S.shx = S.shy = S.shvx = S.shvy = 0 }

        // beads
        var spring = 118 * S.kmul * h, damping = 13.4 * Math.sqrt(S.kmul) * h
        var eb = follow(dt, F.brightnessRate), ec = follow(dt, 6)
        var limit = Math.max(120, RSAFE - Math.abs(S.shx) - Math.abs(S.shy))
        for (k = 0; k < N * 2; k++) eT[k] = 0
        var snap = S.reduced && frozen
        for (i = 0; i < N; i++) {
            out.x = 0; out.y = 0; out.z = 0; out.b = 1; out.s = 1; out.heat = 0; out.mix = 0
            out.seg = 0; out.xl = -1; out.xa = 0; out.spoke = 0; out.tp = false
            if (scene && scene.node) scene.node(i, S, ctx, out)
            var dx = out.x - nx[i], dy = out.y - ny[i], dz = out.z - nz[i]
            if (out.tp || snap || (out.b < 0.03 && br[i] < 0.06 && dx * dx + dy * dy + dz * dz > 900)) {
                nx[i] = out.x; ny[i] = out.y; nz[i] = out.z; ux[i] = uy[i] = uz[i] = 0; tele[i] = 1
                if (out.tp) br[i] = 0
            } else {
                var kk = spring * stiff[i] * (0.12 + 0.88 * sstep(0, 0.22, S.tl - delay[i]))
                ux[i] += dx * kk - ux[i] * damping; uy[i] += dy * kk - uy[i] * damping; uz[i] += dz * kk - uz[i] * damping
                nx[i] += ux[i] * h; ny[i] += uy[i] * h; nz[i] += uz[i] * h
            }
            if (nz[i] > 260) nz[i] = 260
            var allowed = limit * (CAM - nz[i]) / CAM, r2 = nx[i] * nx[i] + ny[i] * ny[i]
            if (r2 > allowed * allowed) { var sc = allowed / Math.sqrt(r2); nx[i] *= sc; ny[i] *= sc }
            var k1 = snap ? 1 : eb
            br[i] += (out.b - br[i]) * k1; sz[i] += (out.s - sz[i]) * k1
            ht[i] += (clamp(out.heat) - ht[i]) * (snap ? 1 : e14)
            var mx = clamp(out.mix), k2 = snap ? 1 : ec
            bcR[i] += (ca[0] + (cb[0] - ca[0]) * mx - bcR[i]) * k2
            bcG[i] += (ca[1] + (cb[1] - ca[1]) * mx - bcG[i]) * k2
            bcB[i] += (ca[2] + (cb[2] - ca[2]) * mx - bcB[i]) * k2
            seg[i] += (out.seg - seg[i]) * (snap ? 1 : e7); spk[i] += (out.spoke - spk[i]) * (snap ? 1 : e7)
            if (out.xl >= 0 && out.xa > 0.004) updateEdge(i, out.xl | 0, out.xa)
        }
        if (snap) { ease3(pal.a, ca, 1); ease3(pal.b, cb, 1); ease3(pal.hot, fp.hot, 1); ease3(pal.deep, fp.deep, 1) }

        // edges fade
        var e7e = e7
        for (k = 0; k < N * 2; k++) {
            if (eTo[k] < 0) continue
            eA[k] += (eT[k] - eA[k]) * (snap ? 1 : e7e)
            if (eT[k] === 0 && eA[k] < 0.012) { eTo[k] = -1; edgeCount-- }
        }
        // sparks
        for (k = sparks.length - 1; k >= 0; k--) {
            sparks[k].life -= dtc
            if (sparks[k].life <= 0) sparks.splice(k, 1)
        }
        haloGov = Math.min(1, haloGov + dt * 2.5)
    }

    function step(dt, audio) {
        if (S.reduced) {
            if (!reducedFrozen) settleStatic()
            return
        }
        reducedFrozen = false
        dt = clamp(dt, 0.01, 0.10)
        simulate(dt, audio, false)
    }

    // ------------------------------------------------------------ draw list
    // Lines are batched in buckets of identical (width, premultiplied-colour) strokes; discs are
    // a flat list drawn from cached gradient sprites by ArcView.
    var MAXD = 700
    var D = {
        nb: 0, buckets: [], nd: 0,
        dx: new Float32Array(MAXD), dy: new Float32Array(MAXD), dr: new Float32Array(MAXD),
        da: new Float32Array(MAXD), dkind: new Uint8Array(MAXD), dhue: new Int32Array(MAXD),
        lines: 0, discs: 0, stats: { lines: 0, discs: 0, buckets: 0 }
    }
    var bmap = new Map(), frameId = 0
    var HUE_LV = 7, ALPHA_LV = 15

    function bucketOf(wpx, hueKey, aq) {
        var wq = Math.min(127, Math.round(wpx * 4))
        var key = wq * 8192 + aq * 512 + hueKey
        var b = bmap.get(key)
        if (b === undefined) {
            if (bmap.size > 4000) bmap.clear()
            var hr = ((hueKey >> 6) & 7) / HUE_LV * 255, hg = ((hueKey >> 3) & 7) / HUE_LV * 255, hb = (hueKey & 7) / HUE_LV * 255
            var al = (aq / ALPHA_LV); al = al * al
            b = { css: "rgba(" + Math.round(hr) + "," + Math.round(hg) + "," + Math.round(hb) + "," + al.toFixed(3) + ")",
                  w: wq / 4, pts: new Float32Array(256), n: 0, frame: -1 }
            bmap.set(key, b)
        }
        if (b.frame !== frameId) { b.frame = frameId; b.n = 0; D.buckets[D.nb++] = b }
        return b
    }

    var view = { sc: 1, ink: 1, ps: 1, bias: 0, halo: 1, minW: 1, lineBoost: 1, dotBoost: 1, drawEvery: 1,
                 edges: true, spokes: true, trails: true, sparks: true, extraArc: true, haloOn: true,
                 maxEdges: 192, curves: true, rays: true, streak: true, fullDetail: true }
    var PXo = 0, PYo = 0

    function project(x, y, z, rim) {
        var s = CAM / (CAM - z) * (rim ? 1 : view.ps)
        PXo = C + x * s + (rim ? 0 : S.shx)
        PYo = C + y * s + (rim ? 0 : S.shy + view.bias)
    }
    function hold(x, y, lim) {
        var dx = x - C, dy = y - C, d = Math.sqrt(dx * dx + dy * dy)
        if (d > lim) { var f = lim / d; PXo = C + dx * f; PYo = C + dy * f } else { PXo = x; PYo = y }
    }

    function addLine(x0, y0, x1, y1, r0, g0, b0, r1, g1, b1, w, hg, hR) {
        // 360-space coords and widths in, scaled to px here
        var sc = view.sc
        var dxp = (x1 - x0) * sc, dyp = (y1 - y0) * sc
        var len = Math.sqrt(dxp * dxp + dyp * dyp)
        if (len < 0.01) return
        var e0 = r0 + g0 + b0, e1 = r1 + g1 + b1
        if (e0 + e1 < 4) return
        // subdivide when the colour changes a lot over a long line
        var parts = 1
        if (len > 18 * (sc < 0.5 ? 0.5 : 1)) {
            var de = Math.abs(e0 - e1) / Math.max(e0, e1, 1)
            if (de > 0.55) parts = len > 70 ? 3 : 2
        }
        var wp = Math.max(view.minW, w * sc * view.lineBoost)
        var wcomp = (w * sc * view.lineBoost) < view.minW ? Math.sqrt(w * sc * view.lineBoost / view.minW) : 1
        var p
        for (p = 0; p < parts; p++) {
            var f0 = p / parts, f1 = (p + 1) / parts, fm = (f0 + f1) / 2
            var cr = (r0 + (r1 - r0) * fm) * view.ink * wcomp, cg = (g0 + (g1 - g0) * fm) * view.ink * wcomp, cbb = (b0 + (b1 - b0) * fm) * view.ink * wcomp
            strokeSeg(x0 + (x1 - x0) * f0, y0 + (y1 - y0) * f0, x0 + (x1 - x0) * f1, y0 + (y1 - y0) * f1, cr, cg, cbb, wp)
            if (hg > 0 && view.haloOn) {
                var hgain = hg * view.halo * haloGov
                if (hgain > 0.01 && (e0 + e1) * hgain >= 18) {
                    var k = hgain * 0.42
                    strokeSeg(x0 + (x1 - x0) * f0, y0 + (y1 - y0) * f0, x0 + (x1 - x0) * f1, y0 + (y1 - y0) * f1,
                              cr * k, cg * k, cbb * k, wp + hR * sc * view.lineBoost * 1.6)
                }
            }
        }
    }

    function strokeSeg(x0, y0, x1, y1, r, g, b, wp) {
        var m = Math.max(r, g, b)
        if (m < 3) return
        var hk = (Math.round(r / m * HUE_LV) << 6) | (Math.round(g / m * HUE_LV) << 3) | Math.round(b / m * HUE_LV)
        var al = Math.min(1, m / 255)
        var aq = Math.round(Math.sqrt(al) * ALPHA_LV)
        if (aq < 1) return
        var bk = bucketOf(wp, hk, aq), n = bk.n
        if (n + 4 > bk.pts.length) { var np = new Float32Array(bk.pts.length * 2); np.set(bk.pts); bk.pts = np }
        var sc = view.sc, pts = bk.pts
        var ox = view.ox || 0; pts[n] = x0 * sc + ox; pts[n + 1] = y0 * sc + ox; pts[n + 2] = x1 * sc + ox; pts[n + 3] = y1 * sc + ox
        bk.n = n + 4
        D.lines++
    }

    // kind 0 stamp (core + soft halo), 1 flare, 2 dot
    function addDisc(kind, x, y, Rpx, r, g, b) {
        if (D.nd >= MAXD) return
        var m = Math.max(r, g, b) * view.ink
        if (m < 3) return
        var hk = (Math.round(r / Math.max(r, g, b) * 15) << 8) | (Math.round(g / Math.max(r, g, b) * 15) << 4) | Math.round(b / Math.max(r, g, b) * 15)
        var k = D.nd++
        D.dx[k] = x * view.sc + (view.ox || 0); D.dy[k] = y * view.sc + (view.ox || 0); D.dr[k] = Rpx; D.da[k] = m / 255
        D.dkind[k] = kind; D.dhue[k] = hk
        D.discs++
    }

    function stamp(x, y, coreR, haloR, r, g, b, gain) {
        var sc = view.sc, db = view.dotBoost
        var rc = Math.max(0.9, (coreR + 0.5) * sc * db)
        var hg = gain * view.halo * haloGov
        var e = Math.max(r, g, b) * view.ink
        if (view.haloOn && haloR > 0 && hg >= 0.03 && e * hg >= 9) {
            var R = Math.max(haloR * sc * db * (0.72 + 0.28 * view.halo), rc / 0.34)
            addDisc(0, x, y, R, r, g, b)
        } else {
            addDisc(2, x, y, rc, r, g, b)
        }
    }
    function flare(x, y, Rr, r, g, b) {
        addDisc(1, x, y, Math.max(1.5, Rr * view.sc * view.dotBoost), r, g, b)
    }

    function depthAt(z) { return clamp((z + 115) / 230) }

    function drawArc(a, k) {
        if (a.a < 0.02) return
        var dashed = a.dash > 0.02, sweep = Math.abs(a.span) / TAU
        var steps = dashed ? Math.max(4, Math.round(DK[k] * 2 * sweep)) : Math.max(6, Math.ceil(sweep * 28))
        if (view.sc < 0.5) steps = Math.max(4, Math.round(steps * 0.6))
        var col = mix3(pal.a, pal.b, clamp(a.mix))
        var hg = (dashed || a.amp > 0.05) ? 0 : 0.15
        var cT = Math.cos(a.tx), sT = Math.sin(a.tx), cZ = Math.cos(a.tz), sZ = Math.sin(a.tz)
        var head = Math.min(1, a.head), prevX = 0, prevY = 0, prevA = 0, lastX = 0, lastY = 0, lastA = 0, i2
        for (i2 = 0; i2 <= steps; i2++) {
            var u = i2 / steps, ang = a.ph + i2 * a.span / steps
            var radius = a.r + (a.amp > 0.05 ? a.amp * Math.sin(WK[k] * ang + a.wph) : 0)
            var x = radius * Math.cos(ang), y = radius * Math.sin(ang) * cT, z = radius * Math.sin(ang) * sT + a.cz
            project(x * cZ - y * sZ + a.cx, x * sZ + y * cZ + a.cy, z, a.rim)
            hold(PXo, PYo, 168.5)
            var al = a.a * (1 - head + head * (0.06 + 0.94 * u * u)) * (0.3 + 0.7 * depthAt(z))
            if (i2 > 0) {
                var m = (dashed && (i2 % 2 === 0)) ? 1 - a.dash : 1
                var c0 = prevA * m, c1 = al * m
                addLine(prevX, prevY, PXo, PYo, col[0] * c0, col[1] * c0, col[2] * c0, col[0] * c1, col[1] * c1, col[2] * c1, a.w, hg, 3)
            }
            prevX = PXo; prevY = PYo; prevA = al
            lastX = PXo; lastY = PYo; lastA = al
        }
        if (head > 0.05) {
            var q = Math.min(1.4, a.a * head) * (lastA / Math.max(0.02, a.a) + 0.3)
            hold(lastX, lastY, 164.5)
            stamp(PXo, PYo, 2.2, 7, pal.hot[0] * q, pal.hot[1] * q, pal.hot[2] * q, 0.34)
        }
    }

    function build(v) {
        var k, j
        if (v) for (k in v) view[k] = v[k]
        frameId++
        D.nb = 0; D.nd = 0; D.lines = 0; D.discs = 0
        var hot = pal.hot, ink = view.ink
        var tn = S.t
        // 1 bead state
        for (i = 0; i < N; i++) {
            project(nx[i], ny[i], nz[i], false)
            var px = PXo, py = PYo
            t2x[i] = tele[i] ? px : t1x[i]; t2y[i] = tele[i] ? py : t1y[i]
            t1x[i] = tele[i] ? px : pX[i]; t1y[i] = tele[i] ? py : pY[i]
            pX[i] = px; pY[i] = py; tele[i] = 0
            scaleA[i] = CAM / (CAM - nz[i]) * view.ps
            var df = depthAt(nz[i]); depthA[i] = df
            var gain = br[i] * (0.36 + 0.64 * df * df)
            var base = 0.3 + 0.7 * df, hh = ht[i] * 0.85
            var mr = pal.deep[0] + (bcR[i] - pal.deep[0]) * base, mg = pal.deep[1] + (bcG[i] - pal.deep[1]) * base, mb = pal.deep[2] + (bcB[i] - pal.deep[2]) * base
            dcR[i] = (mr + (hot[0] - mr) * hh) * gain; dcG[i] = (mg + (hot[1] - mg) * hh) * gain; dcB[i] = (mb + (hot[2] - mb) * hh) * gain
        }
        // 2 heart
        var core = A.core
        project(core.x, core.y, core.z, false)
        var hx = PXo, hy = PYo
        var cs = CAM / (CAM - core.z) * view.ps
        var R = Math.max(3, Math.min(44, Math.min(core.r * cs, 171 - Math.sqrt((hx - C) * (hx - C) + (hy - C) * (hy - C)))))
        if (core.i > 0.02) {
            var ci = Math.min(1.45, core.i)
            stamp(hx, hy, 1.6 + Math.min(2, core.r * cs * 0.043), R * 0.36, hot[0] * ci, hot[1] * ci, hot[2] * ci, 0.35)
            var fm = Math.min(1.6, core.i) * 0.62
            flare(hx, hy, R, (pal.a[0] + (hot[0] - pal.a[0]) * 0.55) * fm, (pal.a[1] + (hot[1] - pal.a[1]) * 0.55) * fm, (pal.a[2] + (hot[2] - pal.a[2]) * 0.55) * fm)
        }
        // 3 beads
        var step = view.drawEvery
        for (i = 0; i < N; i += step) {
            if (br[i] < 0.02) continue
            var df2 = depthA[i], rr = sz[i] * (0.9 + 1.5 * df2) * scaleA[i], soften = clamp(1 - df2 / 0.3)
            stamp(pX[i], pY[i], rr * (1 - 0.6 * soften), rr * 1.5 + 2.6 + 1.6 * soften, dcR[i], dcG[i], dcB[i], 0.31 + 0.18 * soften)
        }
        // 4 arcs
        for (k = 0; k < NARC; k++) {
            if (k >= 2 && !view.extraArc) continue
            drawArc(A.arc[k], k)
        }
        if (view.fullDetail) {
            // 5 frame
            var fr = A.frame
            if (fr.a >= 0.02) {
                var cx3 = [-1, 1, 1, -1], cy3 = [-1, -1, 1, 1], P = []
                var crx = Math.cos(fr.rx), srx = Math.sin(fr.rx), cry = Math.cos(fr.ry), sry = Math.sin(fr.ry)
                for (j = 0; j < 4; j++) {
                    var X = cx3[j] * fr.hw, Y = cy3[j] * fr.hh, Z = 0
                    var y2 = Y * crx - Z * srx, z2 = Y * srx + Z * crx
                    var x3 = X * cry + z2 * sry, z3 = -X * sry + z2 * cry
                    project(x3, y2, z3, false); hold(PXo, PYo, 167)
                    P.push([PXo, PYo])
                }
                var fcol = pal.a, fa = fr.a
                for (j = 0; j < 4; j++) {
                    var p0 = P[j], pn = P[(j + 1) % 4], pp = P[(j + 3) % 4]
                    var l1 = Math.sqrt((pn[0] - p0[0]) * (pn[0] - p0[0]) + (pn[1] - p0[1]) * (pn[1] - p0[1])) || 1
                    var l2 = Math.sqrt((pp[0] - p0[0]) * (pp[0] - p0[0]) + (pp[1] - p0[1]) * (pp[1] - p0[1])) || 1
                    var bx = p0[0] + (pn[0] - p0[0]) / l1 * 20, by = p0[1] + (pn[1] - p0[1]) / l1 * 20
                    addLine(p0[0], p0[1], bx, by, fcol[0] * fa, fcol[1] * fa, fcol[2] * fa, fcol[0] * fa * 0.15, fcol[1] * fa * 0.15, fcol[2] * fa * 0.15, 2, 0.14, 3)
                    bx = p0[0] + (pp[0] - p0[0]) / l2 * 20; by = p0[1] + (pp[1] - p0[1]) / l2 * 20
                    addLine(p0[0], p0[1], bx, by, fcol[0] * fa, fcol[1] * fa, fcol[2] * fa, fcol[0] * fa * 0.15, fcol[1] * fa * 0.15, fcol[2] * fa * 0.15, 2, 0.14, 3)
                    addLine(p0[0], p0[1], pn[0], pn[1], fcol[0] * fa * 0.2, fcol[1] * fa * 0.2, fcol[2] * fa * 0.2, fcol[0] * fa * 0.2, fcol[1] * fa * 0.2, fcol[2] * fa * 0.2, 1.1, 0, 0)
                }
            }
            // 6 beams
            for (k = 0; k < NBEAM; k++) {
                var bm = A.beam[k]
                if (bm.a < 0.02) continue
                var bc = [pal.a[0] + (hot[0] - pal.a[0]) * 0.45, pal.a[1] + (hot[1] - pal.a[1]) * 0.45, pal.a[2] + (hot[2] - pal.a[2]) * 0.45]
                project(bm.x0, bm.y0, bm.z0, false); hold(PXo, PYo, 166); var bx0 = PXo, by0 = PYo
                project(bm.x1, bm.y1, bm.z1, false); hold(PXo, PYo, 166)
                addLine(bx0, by0, PXo, PYo, bc[0] * bm.a, bc[1] * bm.a, bc[2] * bm.a, bc[0] * bm.a, bc[1] * bm.a, bc[2] * bm.a, 1.7, 0.2, 3.6)
            }
        }
        // 7 segments
        for (i = 0; i < N; i++) {
            var jn = (i + 1) % N
            if (view.drawEvery > 1) break
            var sa = seg[i]
            if (sa < 0.02) continue
            var ddx = pX[jn] - pX[i], ddy = pY[jn] - pY[i], len = Math.sqrt(ddx * ddx + ddy * ddy)
            var stretch = clamp(1.7 - len / S.stretch)
            var alpha = sa * stretch
            if (alpha < 0.02) continue
            var w = S.tw * (0.5 + 0.5 * stretch), halo = stretch > 0.6 ? 0.17 * stretch : 0
            if (S.curve <= 0.06 || len <= 26 || !view.curves) {
                addLine(pX[i], pY[i], pX[jn], pY[jn], dcR[i] * alpha, dcG[i] * alpha, dcB[i] * alpha, dcR[jn] * alpha, dcG[jn] * alpha, dcB[jn] * alpha, w, halo, 3.3)
            } else {
                var pv = (i + N - 1) % N, nxx = (jn + 1) % N
                var wa = clamp(seg[pv] * 2.5) * S.curve * 0.5, wb = clamp(seg[jn] * 2.5) * S.curve * 0.5
                var max_ = (pX[jn] - pX[pv]) * wa, may = (pY[jn] - pY[pv]) * wa
                var mbx = (pX[nxx] - pX[i]) * wb, mby = (pY[nxx] - pY[i]) * wb
                var lim = 0.8 * len, la = Math.sqrt(max_ * max_ + may * may), lb = Math.sqrt(mbx * mbx + mby * mby)
                if (la > lim) { max_ *= lim / la; may *= lim / la }
                if (lb > lim) { mbx *= lim / lb; mby *= lim / lb }
                var mdx = 0.5 * (pX[i] + pX[jn]) + 0.125 * (max_ - mbx), mdy = 0.5 * (pY[i] + pY[jn]) + 0.125 * (may - mby)
                var mr2 = (dcR[i] + dcR[jn]) * 0.5 * alpha, mg2 = (dcG[i] + dcG[jn]) * 0.5 * alpha, mb2 = (dcB[i] + dcB[jn]) * 0.5 * alpha
                addLine(pX[i], pY[i], mdx, mdy, dcR[i] * alpha, dcG[i] * alpha, dcB[i] * alpha, mr2, mg2, mb2, w, halo, 3.3)
                addLine(mdx, mdy, pX[jn], pY[jn], mr2, mg2, mb2, dcR[jn] * alpha, dcG[jn] * alpha, dcB[jn] * alpha, w, halo, 3.3)
            }
        }
        // 8 cross-links
        if (view.edges && view.drawEvery === 1) {
            var drawn = 0
            for (k = 0; k < N * 2 && drawn < view.maxEdges; k++) {
                var to = eTo[k]
                if (to < 0) continue
                var fromB = k >> 1
                var ea = eA[k]
                var edx = pX[to] - pX[fromB], edy = pY[to] - pY[fromB], elen = Math.sqrt(edx * edx + edy * edy)
                var es = clamp(1.7 - elen / S.stretch), eal = es * ea
                if (eal < 0.02) continue
                drawn++
                addLine(pX[fromB], pY[fromB], pX[to], pY[to], dcR[fromB] * eal, dcG[fromB] * eal, dcB[fromB] * eal, dcR[to] * eal, dcG[to] * eal, dcB[to] * eal, 0.7 + 0.5 * es, 0, 0)
            }
        }
        // 9 rays
        if (view.rays) {
            for (j = 0; j < NRAY; j++) {
                var ry = A.ray[j]
                if (ry.a < 0.03) continue
                var rang = S.rayRot + TAU * j / NRAY, rcx = Math.cos(rang), rsy = Math.sin(rang)
                hold(hx + rcx * ry.r0, hy + rsy * ry.r0, 168); var rx0 = PXo, ry0 = PYo
                hold(hx + rcx * ry.r1, hy + rsy * ry.r1, 168)
                addLine(rx0, ry0, PXo, PYo, hot[0] * ry.a, hot[1] * ry.a, hot[2] * ry.a, pal.a[0] * ry.a * 0.1, pal.a[1] * ry.a * 0.1, pal.a[2] * ry.a * 0.1, 1.6, 0, 0)
            }
        }
        // 10 spokes + trails
        if (view.spokes || view.trails) {
            for (i = 0; i < N; i++) {
                if (view.spokes) {
                    var spoke = spk[i]
                    if (spoke >= 0.03) {
                        var sm = spoke * Math.min(1, br[i]) * 0.75
                        addLine(hx, hy, pX[i], pY[i], hot[0] * sm, hot[1] * sm, hot[2] * sm, dcR[i] * spoke * 0.4, dcG[i] * spoke * 0.4, dcB[i] * spoke * 0.4, 1.1, 0, 0)
                    }
                }
                if (view.trails) {
                    var sdx = pX[i] - t1x[i], sdy = pY[i] - t1y[i], speed = Math.sqrt(sdx * sdx + sdy * sdy)
                    if (speed >= 1.3) {
                        var tk = clamp((speed - 1.3) / 9) * 0.7
                        var tr = dcR[i] * tk, tg = dcG[i] * tk, tb = dcB[i] * tk
                        addLine(t2x[i], t2y[i], t1x[i], t1y[i], 0, 0, 0, tr * 0.42, tg * 0.42, tb * 0.42, 1.15, 0, 0)
                        addLine(t1x[i], t1y[i], pX[i], pY[i], tr * 0.42, tg * 0.42, tb * 0.42, tr, tg, tb, 1.15, 0, 0)
                    }
                }
            }
        }
        // 11 glints
        for (k = 0; k < NGL; k++) {
            var g = A.glint[k]
            if (g.i < 0.03) continue
            project(g.x, g.y, g.z, false)
            var gq = Math.min(1.5, g.i), gr = g.r * CAM / (CAM - g.z) * view.ps
            flare(PXo, PYo, gr, (pal.a[0] + (hot[0] - pal.a[0]) * 0.3) * gq * 0.5, (pal.a[1] + (hot[1] - pal.a[1]) * 0.3) * gq * 0.5, (pal.a[2] + (hot[2] - pal.a[2]) * 0.3) * gq * 0.5)
            stamp(PXo, PYo, 1 + gr * 0.05, gr * 0.4, hot[0] * gq * 0.7, hot[1] * gq * 0.7, hot[2] * gq * 0.7, 0.5)
        }
        // 12 streak
        var ss = Math.min(1.3, core.streak)
        if (view.streak && core.i > 0.02 && ss > 0.04) {
            var extent = R * 1.2 + 70 * ss
            var sc2 = Math.min(1, core.i) * ss
            var cr2 = hot[0] * sc2, cg2 = hot[1] * sc2, cb2 = hot[2] * sc2
            var dxl = hx - extent, dxr = hx + extent
            var chord = Math.sqrt(Math.max(0, 168 * 168 - (hy - C) * (hy - C)))
            dxl = Math.max(dxl, C - chord); dxr = Math.min(dxr, C + chord)
            addLine(hx, hy, dxl, hy, cr2, cg2, cb2, 0, 0, 0, 1.6, 0.18, 3.4)
            addLine(hx, hy, dxr, hy, cr2, cg2, cb2, 0, 0, 0, 1.6, 0.18, 3.4)
        }
        // 13 sparks
        if (view.sparks && sparks.length) {
            var fr30 = Math.floor(S.t * 30)
            for (k = 0; k < sparks.length; k++) {
                var sp = sparks[k]
                var sx0 = pX[sp.from], sy0 = pY[sp.from], sx1 = pX[sp.to], sy1 = pY[sp.to]
                var sdx2 = sx1 - sx0, sdy2 = sy1 - sy0
                var d1 = (h2(sp.seed, fr30) - 0.5) * 0.36, d2 = (h2(sp.seed + 9, fr30) - 0.5) * 0.36
                var ax = sx0 + 0.33 * sdx2 - sdy2 * d1, ay = sy0 + 0.33 * sdy2 + sdx2 * d1
                var bx2 = sx0 + 0.66 * sdx2 - sdy2 * d2, by2 = sy0 + 0.66 * sdy2 + sdx2 * d2
                hold(ax, ay, 168); ax = PXo; ay = PYo
                hold(bx2, by2, 168); bx2 = PXo; by2 = PYo
                var sl = Math.pow(sp.life / sp.duration, 0.7) * 0.85
                var scr = hot[0] * sl, scg = hot[1] * sl, scb = hot[2] * sl
                addLine(sx0, sy0, ax, ay, scr, scg, scb, scr, scg, scb, 1.25, 0, 0)
                addLine(ax, ay, bx2, by2, scr, scg, scb, scr, scg, scb, 1.25, 0, 0)
                addLine(bx2, by2, sx1, sy1, scr, scg, scb, scr, scg, scb, 1.25, 0, 0)
            }
        }
        // 14 dynamic instruments
        if (S.speaking && inp.mic > 0.08 && !inp.muted && view.fullDetail) {
            for (j = 0; j < 3; j++) {
                var qq = (S.t * 1.09 + j / 3) % 1, rad = 123 + 43 * qq, a0 = deg(22 + 115 * j), sw2 = deg(308)
                var al2 = Math.sin(PI * qq) * inp.mic * 0.58, steps2 = 36, px0 = 0, py0 = 0
                for (k = 0; k <= steps2; k++) {
                    var an = a0 + sw2 * k / steps2
                    var qx = C + rad * Math.cos(an), qy = C + rad * Math.sin(an)
                    if (k > 0) addLine(px0, py0, qx, qy, pal.a[0] * al2, pal.a[1] * al2, pal.a[2] * al2, pal.a[0] * al2, pal.a[1] * al2, pal.a[2] * al2, 1.38, 0, 0)
                    px0 = qx; py0 = qy
                }
            }
        }
        if (S.scene === "desktop" && view.fullDetail) {
            var eq = clamp((S.t - inp.errorAt) / 0.88)
            if (eq < 1) {
                for (j = 0; j < 12; j++) {
                    var ta = deg(30 * j + 17 * eq + 7 * h2(j, 1)), tr0 = 92 + 60 * eq
                    var ta2 = (1 - eq) * 0.86, ta3 = (1 - eq) * 0.25
                    addLine(C + tr0 * Math.cos(ta), C + tr0 * Math.sin(ta), C + (tr0 + 8) * Math.cos(ta), C + (tr0 + 8) * Math.sin(ta),
                            DANGER[0] * ta2, DANGER[1] * ta2, DANGER[2] * ta2, DANGER[0] * ta3, DANGER[1] * ta3, DANGER[2] * ta3, 1.55, 0, 0)
                }
                var ra = deg(193 + 28 * eq), rb = deg(310 + 28 * eq), ral = (1 - eq) * 0.56, ox = 0, oy = 0
                for (k = 0; k <= 32; k++) {
                    var an2 = ra + (rb - ra) * k / 32, xx = C + 166 * Math.cos(an2), yy = C + 166 * Math.sin(an2)
                    if (k > 0) addLine(ox, oy, xx, yy, DANGER[0] * ral, DANGER[1] * ral, DANGER[2] * ral, DANGER[0] * ral, DANGER[1] * ral, DANGER[2] * ral, 1.4, 0, 0)
                    ox = xx; oy = yy
                }
            }
        }
        D.stats.lines = D.lines; D.stats.discs = D.discs; D.stats.buckets = D.nb
        return D
    }

    // ------------------------------------------------------------ public API
    E.S = S; E.inp = inp; E.ctx = ctx; E.D = D
    E.select = select
    E.step = step
    E.build = build
    E.setReduced = function (on) {
        if (S.reduced === on) return
        S.reduced = on
        reducedFrozen = false
        if (on) settleStatic()
        else { for (var q = 0; q < N; q++) tele[q] = 1; S.spinV = 0.0 }
    }
    E.setEdgeCap = function (n) { edgeCap = n }
    E.sparkCount = function () { return sparks.length }
    E.beads = function () {
        return { x: nx, y: ny, z: nz, br: br, sz: sz, ht: ht, seg: seg, px: pX, py: pY }
    }
    E.instruments = function () { return { A: A, T: T, pal: pal } }
    E.edgeCount = function () { return edgeCount }
    E.settled = function () { return reducedFrozen }
    return E
}
