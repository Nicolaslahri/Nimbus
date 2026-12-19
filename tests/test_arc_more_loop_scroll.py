"""Tests for the loop-scroll arc scene (shell/arc/scenes/more/loop-scroll.js).

Run: python3 tests/test_arc_more_loop_scroll.py     (or pytest)
Simulation checks run under node with tests/arc/loader.js. Render checks copy shell/ and tools/ to a temp dir,
register the scene there (the shared registry is not edited) and render offscreen at 44 and 360 px.
Never opens a real window: QT_QPA_PLATFORM is forced to offscreen.
"""
import json, os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE_TEST = r"""
const { load } = require(process.argv[2] + "/tests/arc/loader.js")
const arc = process.argv[2] + "/shell/arc/"
const E = load(arc + "ArcEngine.js"), P = load(arc + "ArcPalette.js"), M = load(arc + "scenes/more/loop-scroll.js")
const res = {}
const entry = { index: 26, id: M.id, title: M.title, subtitle: M.subtitle, params: M.params, enter: M.enter,
                prepare: M.prepare, node: M.node, mark: M.mark || null, hold: M.params.hold, paletteRGB: P.resolve(M.params.palette) }
res.meta = { id: M.id, keys: ["spin","curve","brightnessRate","spring","width","stretch"].every(k => k in M.params),
             pal: ["a","b","hot","deep","accent"].every(k => entry.paletteRGB[k].length === 3 && entry.paletteRGB[k].every(Number.isFinite)),
             mark: M.mark }
function mk(reduced) { const e = E.create({}); if (reduced) e.setReduced(true); e.select(entry, true); return e }
function run(e, sec, dt) { for (let k = 0; k < Math.round(sec / dt); k++) e.step(dt, { rms: 0, bass: 0, mid: 0, high: 0 }) }

// geometry: settled stadium
let e = mk(false); run(e, 2.5, 1 / 60)
let b = e.beads(), minX = 1e9, maxX = -1e9, maxR = 0, left = 0, right = 0, railX = []
for (let i = 0; i < 120; i++) {
  minX = Math.min(minX, b.x[i]); maxX = Math.max(maxX, b.x[i]); maxR = Math.max(maxR, Math.hypot(b.x[i], b.y[i]))
  if (b.x[i] < 0) left++; else right++
}
res.geo = { minX, maxX, maxR, left, right }
// rungs: cross links appear (every 4th node on the left rail only)
res.edges = e.edgeCount()

// phase speed: 0.25 laps/s at speed 1, 0.5 laps/s at speed 2
function lapsPerSec(speed, dir) {
  const q = mk(false); q.inp.loopSpeed = speed; if (dir) q.inp.dir = dir
  run(q, 1.0, 1 / 60)
  const a = q.ctx.st.ph; run(q, 1.0, 1 / 60); let d = q.ctx.st.ph - a
  d -= Math.round(d); return d
}
res.speed1 = lapsPerSec(1), res.speed2 = lapsPerSec(2), res.speedMin = lapsPerSec(0.5), res.dirUp = lapsPerSec(1, -1)

// reverse: decelerate to 0 within 160 ms, then accelerate to the new direction over 260 ms
e = mk(false); run(e, 1.5, 0.01)   // engine clamps dt to >= 10 ms
const v0 = e.ctx.st.v; e.inp.dir = -1
const tr = []; for (let k = 0; k < 120; k++) { e.step(0.01, null); tr.push([ (k + 1) * 0.01, e.ctx.st.v ]) }
let tZero = tr.find(p => Math.abs(p[1]) < 1e-9)
let tFull = tr.find(p => p[0] > (tZero ? tZero[0] : 9) && Math.abs(p[1] - 0.25) < 0.0125)
res.rev = { v0, tZero: tZero ? tZero[0] : null, tFull: tFull ? tFull[0] : null, vEnd: tr[tr.length - 1][1],
            monotoneDecel: tr.filter(p => p[0] <= (tZero ? tZero[0] : 0.16)).every((p, i, a) => i === 0 || Math.abs(p[1]) <= Math.abs(a[i - 1][1]) + 1e-12) }

// 1 Hz beat: exactly one rung flashes, for about 160 ms
e = mk(false); run(e, 1.3, 1 / 60)
let flashes = 0, prev = 0, dur = 0, maxdur = 0
for (let k = 0; k < 180; k++) { e.step(1 / 60, null); const f = e.ctx.st.fl
  if (f > 0.8 && prev <= 0.8) flashes++
  if (f > 0) dur++; else { if (dur > maxdur) maxdur = dur; dur = 0 }
  prev = f }
res.beat = { flashes, maxMs: maxdur * 1000 / 60 }

// reduced: static, three bright nodes on the left rail, identical frames
const r = mk(true); r.step(1 / 60, null); const s1 = Array.from(r.beads().br); r.step(1 / 60, null); r.step(1 / 60, null)
const s2 = Array.from(r.beads().br), bx = r.beads()
res.reduced = { still: s1.every((v, i) => v === s2[i]), bright: s2.filter(v => v > 1.0).length,
                leftOnly: s2.every((v, i) => v <= 1.0 || bx.x[i] < -45) }

// cost: build + step, 360 view
e = mk(false); run(e, 1, 1 / 60)
const t0 = process.hrtime.bigint(); const view = { sc: 1 }
for (let k = 0; k < 600; k++) { e.step(1 / 60, null); e.build(view) }
res.costMs = Number(process.hrtime.bigint() - t0) / 1e6 / 600
console.log(JSON.stringify(res))
"""


def node_results():
    d = tempfile.mkdtemp(prefix="arc_ls_")
    p = os.path.join(d, "t.cjs"); open(p, "w").write(NODE_TEST)
    r = subprocess.run(["node", p, ROOT], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_contract_and_geometry():
    r = node_results()
    assert r["meta"]["id"] == "loop-scroll" and r["meta"]["keys"] and r["meta"]["pal"] and r["meta"]["mark"] is None
    g = r["geo"]
    assert g["maxR"] <= 162, g                       # inside the round view
    assert -60 < g["minX"] < -45 and 45 < g["maxX"] < 60, g   # rails at +/- 0.3 of the scene
    assert g["left"] == 60 and g["right"] == 60, g  # 60 nodes per rail side
    assert r["edges"] >= 6                           # rungs exist (every 4th node)


def test_speed_and_direction():
    r = node_results()
    assert abs(abs(r["speed1"]) - 0.25) < 0.01, r
    assert abs(abs(r["speed2"]) - 0.50) < 0.01, r
    assert abs(abs(r["speedMin"]) - 0.125) < 0.01, r
    assert r["speed1"] * r["dirUp"] < 0, "dir -1 must run the other way"


def test_reverse_timing():
    v = node_results()["rev"]
    assert v["monotoneDecel"]
    assert v["tZero"] is not None and 0.14 <= v["tZero"] <= 0.18, v      # 160 ms decel
    assert v["tFull"] is not None and 0.30 <= v["tFull"] <= 0.45, v      # + 260 ms accel (OutCubic reaches 95% early)
    assert v["vEnd"] * v["v0"] < 0, v


def test_beat_and_reduced():
    r = node_results()
    assert r["beat"]["flashes"] in (2, 3) and 130 <= r["beat"]["maxMs"] <= 190, r["beat"]
    assert r["reduced"]["still"] and r["reduced"]["bright"] == 3 and r["reduced"]["leftOnly"], r["reduced"]
    assert r["costMs"] < 3, r["costMs"]


def _patched_tree():
    d = tempfile.mkdtemp(prefix="arc_ls_tree_")
    for sub in ("shell", "tools"):
        shutil.copytree(os.path.join(ROOT, sub), os.path.join(d, sub))
    p = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    if "loop-scroll" not in s:
        s = s.replace("var scenes = []", '.import "scenes/more/loop-scroll.js" as M01\nvar scenes = []', 1)
        s = s.replace("function get(id)", "    entry(26, M01)\n\nfunction get(id)", 1)
        open(p, "w").write(s)
    return d


def _render(tree, size, extra=()):
    out = tempfile.mkdtemp(prefix="arc_ls_out_")
    r = subprocess.run([sys.executable, os.path.join(tree, "tools", "render_arc.py"), "--scene", "loop-scroll",
                        "--size", str(size), "--seconds", "1.5", "--fps", "30", "--no-title", "--out", out, *extra],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
    frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    return out, frames, ms


def _lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path); bg = img.pixelColor(1, 1); n = 0
    for y in range(img.height()):
        for x in range(img.width()):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


def test_renders_at_44_and_360_and_reduced():
    tree = _patched_tree()
    try:
        for size, minpx in ((44, 15), (360, 400)):
            out, frames, ms = _render(tree, size)
            px = _lit(os.path.join(out, frames[-1]))
            print("loop-scroll %d px: %.2f ms/frame JS, %d lit px" % (size, ms, px))
            assert px > minpx, (size, px)
            assert ms < 4, (size, ms)
        out, frames, ms = _render(tree, 160, ("--reduced",))
        a = open(os.path.join(out, frames[-1]), "rb").read(); b = open(os.path.join(out, frames[-5]), "rb").read()
        assert a == b, "reduced motion must be a still frame"
    finally:
        shutil.rmtree(tree, ignore_errors=True)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn(); print("ok", name)
