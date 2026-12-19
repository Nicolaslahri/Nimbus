"""Tests for the new arc scene "countdown" (shell/arc/scenes/more/countdown.js + countdownMark.qml).

Two layers, both offscreen (QT_QPA_PLATFORM is forced, no window is ever opened):
  1. a node simulation of the engine driven with real inputs (inp.cdLeft / inp.cdTotal): lit count, radius,
     head position, heartbeat timing, amber crossfade, zero flash, reduced motion, whole-second sources, cost;
  2. a QML render through tools/render_arc.py on a temp COPY of shell/ and tools/ whose registry has the
     scene appended (the shared ArcScenes.js in the repo is not touched).
Run: python3 -m pytest tests/test_arc_more_countdown.py -s   (or python3 tests/test_arc_more_countdown.py)
"""
import os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[2], "tests", "arc", "loader.js"))
const root = path.join(process.argv[2], "shell", "arc")
const Engine = load(path.join(root, "ArcEngine.js")), Reg = load(path.join(root, "ArcScenes.js"))
const M = load(path.join(root, "scenes", "more", "countdown.js"))
const entry = Reg.entry(26, M)
const TAU = Math.PI * 2, dt = 1 / 60, FULL = { sc: 1 }

for (const k of ["id", "title", "subtitle", "enter", "prepare", "node", "params", "mark"]) assert(M[k] !== undefined, "missing " + k)
for (const k of ["spin", "curve", "brightnessRate", "spring", "width", "stretch"]) assert(M.params[k] !== undefined, "param " + k)
for (const s of ["a", "b", "hot", "deep"]) assert(entry.paletteRGB[s].length === 3)

function mk(left, total, glide) {
    const e = Engine.create({})
    if (left !== undefined) { e.inp.cdLeft = left; e.inp.cdTotal = total; e.inp.cdPaused = !glide }
    e.select(entry, false)
    return e
}
let t = 0
function tick(e, n) { for (let k = 0; k < n; k++) { e.step(dt, null); e.build(FULL) } }
const lit = e => { const B = e.beads(); let n = 0; for (let i = 0; i < 120; i++) if (B.br[i] > 0.5) n++; return n }
const rad = e => { const B = e.beads(); let s = 0; for (let i = 0; i < 120; i++) s += Math.hypot(B.px[i] - 180, B.py[i] - 180); return s / 120 }

// 1. lit beads follow f, radius 0.62
{
    const e = mk(30, 60); tick(e, 150)
    const n = lit(e); assert(Math.abs(n - 60) <= 2, "lit count " + n)
    const r = rad(e); assert(Math.abs(r - 111.6) < 2.5, "ring radius " + r)
    // head glint sits at angle TAU*(1-f) clockwise from 12 o'clock
    const g = e.instruments().A.glint[0]; let ang = Math.atan2(g.x, -g.y); if (ang < 0) ang += TAU
    assert(Math.abs(ang - TAU * 0.5) < 0.1, "head angle " + ang)
    for (const f of [0.25, 0.8]) {
        e.inp.cdLeft = 60 * f; tick(e, 120)
        const gg = e.instruments().A.glint[0]; let a2 = Math.atan2(gg.x, -gg.y); if (a2 < 0) a2 += TAU
        assert(Math.abs(a2 - TAU * (1 - f)) < 0.1, "head angle f=" + f + " got " + a2)
        assert(Math.abs(lit(e) - 120 * f) <= 2, "lit f=" + f)
    }
}
// 2. last 10 s: radius 0.62 -> 0.54 linear
{
    const e = mk(30, 60); tick(e, 90)
    const want = left => 180 * (left >= 10 ? 0.62 : 0.54 + 0.08 * left / 10)
    let left = 30
    for (let k = 0; k < 60 * 29.9; k++) {
        left -= dt; e.inp.cdLeft = left; tick(e, 1)
        if (k % 120 === 119 && left > 0.2) assert(Math.abs(rad(e) - want(left)) < 2.2, `radius at ${left.toFixed(1)}: ${rad(e)} vs ${want(left)}`)
    }
}
// 3. heartbeat: once a second in the last 10 s, +25% in ~160 ms, back by ~420 ms; none before
{
    const e = mk(30, 60); tick(e, 90)
    let left = 30, base = null, peaks = []
    const trace = []
    for (let k = 0; k < 60 * 27; k++) {
        left -= dt; e.inp.cdLeft = left; tick(e, 1)
        trace.push([left, e.instruments().A.core.r])
    }
    const before = trace.filter(([l]) => l > 11 && l < 29).map(x => x[1])
    assert(Math.max(...before) - Math.min(...before) < 0.4, "core must be steady before the last 10 s")
    base = Math.min(...before)
    const sec = trace.filter(([l]) => l > 4 && l <= 5)          // one second, d = ceil(left) - left
    let pk = sec.reduce((a, b) => b[1] > a[1] ? b : a)
    const peakT = 5 - pk[0]
    assert(Math.abs(pk[1] / base - 1.25) < 0.04, "beat gain " + pk[1] / base)
    assert(peakT > 0.12 && peakT < 0.21, "beat peak time " + peakT)
    const after = sec.filter(([l]) => 5 - l > 0.5).map(x => x[1])
    assert(Math.max(...after) / base < 1.03, "beat must have decayed by 500 ms " + Math.max(...after) / base)
    const quiet = sec.filter(([l]) => 5 - l > 0.45 && 5 - l < 0.99)
    assert(quiet.length > 20)
}
// 4. amber crossfade under 60 s over ~420 ms (10-90 % of the live palette)
{
    const e = mk(70, 120); tick(e, 120)
    assert(e.instruments().pal.a[0] < 140, "cyan above 60 s")
    let left = 70, lo = 131, hi = 255, t10 = null, t90 = null, k = 0
    while (left > 50) {
        left -= dt; e.inp.cdLeft = left; tick(e, 1); k++
        const q = (e.instruments().pal.a[0] - lo) / (hi - lo)
        if (t10 === null && q > 0.1) { t10 = k * dt; assert(left <= 60 && left > 59.7, "starts at 60 s: " + left) }
        if (t90 === null && q > 0.9) t90 = k * dt
    }
    assert(t90 - t10 > 0.32 && t90 - t10 < 0.55, "crossfade 10-90% " + (t90 - t10))
    const pal = e.instruments().pal
    assert(Math.abs(pal.a[0] - 255) < 3 && Math.abs(pal.a[2] - 137) < 3, "ends amber")
    // colours stay inside the design language: cyan and amber only
    const e2 = mk(90, 120); tick(e2, 120)
    const c = e2.instruments().pal.a; assert(Math.abs(c[0] - 131) < 2 && Math.abs(c[1] - 228) < 2 && Math.abs(c[2] - 250) < 2, "cyan #83e4fa")
}
// 5. zero: 260 ms flash, ring completes, label 0:00
{
    const e = mk(1, 60); tick(e, 30)
    let left = 1, peak = 0, tAtPeak = 0, k = 0, zeroK = -1
    for (; k < 60 * 2; k++) {
        left = Math.max(0, left - dt); e.inp.cdLeft = left; tick(e, 1)
        if (left === 0 && zeroK < 0) zeroK = k
        const i = e.instruments().A.core.i
        if (zeroK >= 0 && i > peak) { peak = i; tAtPeak = (k - zeroK) * dt }
        if (zeroK >= 0 && (k - zeroK) * dt > 0.5) break
    }
    assert(peak > 1.2, "flash peak " + peak)
    assert(tAtPeak < 0.1, "flash starts at zero " + tAtPeak)
    assert(e.instruments().A.core.i < 0.9, "flash over after 500 ms")
    tick(e, 30); assert(lit(e) >= 118, "ring completed " + lit(e))
    assert.strictEqual(e.inp.cdLabel, "0:00")
}
// 6. f smoothing ~160 ms: no overshoot, 90 % within ~0.45 s
{
    const e = mk(60, 60); tick(e, 120)
    e.inp.cdLeft = 30; let n = 0, prev = 120, t90 = null
    for (let k = 0; k < 90; k++) { tick(e, 1); const l = lit(e); assert(l <= prev + 1 && l >= 59, "monotone " + l); prev = l; if (t90 === null && l <= 66) t90 = k * dt }
    assert(t90 > 0.15 && t90 < 0.5, "90% at " + t90)
}
// 7. whole-second sources still beat and glide
{
    const e = mk(12, 60, true); tick(e, 60)
    let rs = [], sec = 12
    for (let s = 0; s < 8; s++) {
        sec -= 1; e.inp.cdLeft = sec
        for (let k = 0; k < 60; k++) { tick(e, 1); rs.push(e.instruments().A.core.r) }
    }
    const mx = Math.max(...rs), mn = Math.min(...rs)
    assert(mx / mn > 1.2, "beat with whole seconds " + mx / mn)
    assert.strictEqual(e.inp.cdLabel, "0:04")
}
// 8. reduced motion: static ring at f, no beat, nothing moves between frames
{
    const e = Engine.create({}); e.inp.cdLeft = 6; e.inp.cdTotal = 12; e.setReduced(true); e.select(entry, false)
    tick(e, 3); const a = Array.from(e.beads().px); tick(e, 30); const b = Array.from(e.beads().px)
    assert.deepStrictEqual(a, b, "reduced frames identical")
    assert(Math.abs(lit(e) - 60) <= 2, "reduced lit " + lit(e))
    assert(Math.abs(e.instruments().A.core.r - e.instruments().T.core.r) < 0.01, "reduced core settled")
}
// 9. demo mode (no inputs): runs the whole story and loops, finite numbers
{
    const e = mk(); let seenAmber = false, seenZero = false
    for (let k = 0; k < 60 * 20; k++) {
        tick(e, 1)
        if (e.inp.cdAmber > 0.9) seenAmber = true
        if (e.inp.cdLabel === "0:00") seenZero = true
        const B = e.beads(); for (let i = 0; i < 120; i++) assert(Number.isFinite(B.px[i]) && Number.isFinite(B.py[i]))
    }
    assert(seenAmber && seenZero, "demo reaches amber and zero")
}
// 10. cost: step + build per frame
{
    const e = mk(20, 60, true); let tot = 0, n = 600
    for (let k = 0; k < n; k++) { e.inp.cdLeft = 20 - k * dt; const t0 = process.hrtime.bigint(); e.step(dt, null); e.build(FULL); tot += Number(process.hrtime.bigint() - t0) / 1e6 }
    console.log("node step+build avg %s ms/frame", (tot / n).toFixed(3))
    assert(tot / n < 2.0, "too slow " + tot / n)
}
console.log("countdown sim ok")
"""


def test_countdown_simulation():
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(NODE)
    try:
        r = subprocess.run(["node", f.name, ROOT], capture_output=True, text=True, timeout=180)
    finally:
        os.unlink(f.name)
    print(r.stdout)
    assert r.returncode == 0 and "countdown sim ok" in r.stdout, r.stdout + r.stderr


def _patched_copy():
    tmp = tempfile.mkdtemp(prefix="arc_countdown_")
    for d in ("shell", "tools"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(tmp, d), ignore=shutil.ignore_patterns("__pycache__"))
    p = os.path.join(tmp, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    if "scenes/more/countdown.js" not in s:
        s = s.replace("var scenes = []", '.import "scenes/more/countdown.js" as M01\n\nvar scenes = []', 1)
        s = s.replace("function get(id)", "    entry(26, M01)\n\nfunction get(id)", 1)
        open(p, "w").write(s)
    return tmp


def _render(tmp, size, seconds, extra=()):
    out = tempfile.mkdtemp(prefix="arc_countdown_out_")
    r = subprocess.run([sys.executable, os.path.join(tmp, "tools", "render_arc.py"), "--scene", "countdown", "--size", str(size),
                        "--seconds", str(seconds), "--fps", "30", "--out", out, *extra], capture_output=True, text=True, timeout=240)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Error" not in r.stdout + r.stderr, r.stdout + r.stderr
    ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
    frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    return out, ms, frames


def _lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path)
    bg = img.pixelColor(1, 1)
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


def test_renders_at_orb_card_full():
    tmp = _patched_copy()
    try:
        for size in (44, 160, 360):
            out, ms, frames = _render(tmp, size, 6)
            px = _lit(os.path.join(out, frames[-1]))
            print("size %3d: %.2f ms/frame JS, %d lit px" % (size, ms, px))
            assert px > 15, "nothing painted at %d" % size
            assert ms < 6, "frame cost too high at %d: %s" % (size, ms)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_reduced_motion_is_static():
    from PySide6.QtGui import QImage
    tmp = _patched_copy()
    try:
        out, ms, frames = _render(tmp, 160, 1.0, ("--reduced",))
        a, b = QImage(os.path.join(out, frames[2])), QImage(os.path.join(out, frames[-1]))
        assert a == b, "reduced motion frames differ"
        assert _lit(os.path.join(out, frames[-1])) > 15
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_label_only_at_full_size():
    tmp = _patched_copy()
    try:
        _, _, f360 = _render(tmp, 360, 2)
        out, _, frames = _render(tmp, 360, 2)
        from PySide6.QtGui import QImage
        img = QImage(os.path.join(out, frames[-1]))
        # label sits just under the centre: some bright pixels in that band at 360
        n = sum(1 for y in range(215, 250) for x in range(150, 230)
                if img.pixelColor(x + 12, y + 12).lightness() > 150)
        assert n > 40, "m:ss label missing at 360 (%d)" % n
        out44, _, fr44 = _render(tmp, 44, 2)
        assert _lit(os.path.join(out44, fr44[-1])) < 400
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
