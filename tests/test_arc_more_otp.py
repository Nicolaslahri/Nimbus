"""OTP scene: node sim invariants + offscreen renders at 44 / 360 px with frame cost.

The shared registry (ArcScenes.js) is not edited by the per-scene work, so this test builds a temp
copy of shell/arc + tools with the otp scene registered, then renders from that copy.
Run: python3 tests/test_arc_more_otp.py   (always offscreen)
"""
import os, re, shutil, subprocess, sys, tempfile, textwrap

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

NODE_SIM = r"""
const path = require("path"), assert = require("assert")
const { load } = require(path.join(process.argv[1], "tests/arc/loader.js"))
const root = path.join(process.argv[1], "shell/arc")
const Engine = load(path.join(root, "ArcEngine.js"))
const P = load(path.join(root, "ArcPalette.js"))
const m = load(path.join(root, "scenes/more/otp.js"))
const entry = { index: 99, id: m.id, title: m.title, subtitle: m.subtitle, params: m.params, enter: m.enter,
  prepare: m.prepare, node: m.node, mark: null, hold: 0, paletteRGB: P.resolve(m.params.palette), accent: P.resolve(m.params.palette).accent }
for (const k of ["spin","curve","brightnessRate","spring","width","stretch"]) assert(m.params[k] !== undefined, k)
for (const k of ["a","b","hot","deep","accent"]) assert(entry.paletteRGB[k].length === 3, k)
for (const filled of [0, 3, 6]) {
  for (const reduced of [false, true]) {
    const e = Engine.create({}); e.select(entry, false); e.inp.filled = filled
    if (reduced && e.setReduced) e.setReduced(true)
    let maxBuild = 0
    for (let f = 0; f < 480; f++) {
      e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 })
      const t0 = process.hrtime.bigint(); const D = e.build({}); maxBuild = Math.max(maxBuild, Number(process.hrtime.bigint() - t0) / 1e6)
      const B = e.beads()
      for (let i = 0; i < 120; i++) { assert(Number.isFinite(B.x[i]) && Number.isFinite(B.br[i])); assert(Math.hypot(B.x[i], B.y[i]) <= 165) }
    }
    assert(maxBuild < 8, "build cost " + maxBuild)
  }
}
// filled count only from inp.filled: key events / digits can not change it
const e = Engine.create({}); e.select(entry, false); e.inp.keys = 5; e.inp.dir = 1
for (let f = 0; f < 60; f++) e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 })
assert.strictEqual(e.ctx.st.filled, 0)
e.inp.filled = 2; e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 }); assert.strictEqual(e.ctx.st.filled, 2)
e.inp.filled = 99; e.step(1 / 60, { rms: 0, bass: 0, mid: 0, high: 0 }); assert.strictEqual(e.ctx.st.filled, 6)
console.log("node ok")
"""


def staged():
    tmp = tempfile.mkdtemp(prefix="otp_stage_")
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(tmp, "shell", "arc"))
    shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(tmp, "tools"))
    shutil.copytree(os.path.join(ROOT, "tests", "arc"), os.path.join(tmp, "tests", "arc"))
    reg = os.path.join(tmp, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/otp.js" as S90')
    s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    entry(90, S90)")
    open(reg, "w").write(s)
    return tmp


def test_node_sim():
    tmp = staged()
    r = subprocess.run(["node", "-e", NODE_SIM, tmp], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "node ok" in r.stdout, r.stdout + r.stderr


def test_renders():
    tmp = staged()
    for size in (44, 360):
        out = tempfile.mkdtemp(prefix="otp_out_")
        r = subprocess.run([sys.executable, os.path.join(tmp, "tools", "render_arc.py"), "--scene", "otp", "--size", str(size),
                            "--seconds", "3", "--fps", "30", "--no-title", "--out", out], capture_output=True, text=True, timeout=180)
        assert r.returncode == 0, r.stdout + r.stderr
        ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
        print("size", size, "ms/frame", ms, out)
        assert ms < 8


if __name__ == "__main__":
    test_node_sim(); test_renders(); print("ok")
