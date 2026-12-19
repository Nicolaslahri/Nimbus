"""Tests for the new "alarm" arc scene (shell/arc/scenes/more/alarm.js). Offscreen only.

The scene is registered in a temporary copy of shell/arc (ArcScenes.js is shared, not edited here).
Run: python3 tests/test_arc_more_alarm.py
"""
import os, re, shutil, subprocess, sys, tempfile, json

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tree():
    d = tempfile.mkdtemp(prefix="arc_alarm_")
    shutil.copytree(os.path.join(ROOT, "shell"), os.path.join(d, "shell"))
    os.makedirs(os.path.join(d, "tools"))
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(d, "tools"))
    p = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/alarm.js" as SmAlarm')
    s = s.replace("    entry(25, S25)", "    entry(25, S25)\n    entry(26, SmAlarm)")
    open(p, "w").write(s)
    return d


def render(d, size, extra=()):
    out = tempfile.mkdtemp(prefix="arc_alarm_out_")
    r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "alarm", "--size", str(size),
                        "--seconds", "3.2", "--fps", "30", "--no-title", "--out", out, *extra], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    return out, float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))


def lit(path):
    from PySide6.QtGui import QImage
    img = QImage(path); bg = img.pixelColor(1, 1); n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if abs(c.red() - bg.red()) + abs(c.green() - bg.green()) + abs(c.blue() - bg.blue()) > 40:
                n += 1
    return n


NODE = r"""
const {load}=require(%s)
const W=%s
const E=load(W+"ArcEngine.js"), A=load(W+"scenes/more/alarm.js"), P=load(W+"ArcPalette.js")
for (const k of ["spin","curve","brightnessRate","spring","width","stretch","palette"]) if (A.params[k]===undefined) throw k
const rgb=P.resolve(A.params.palette); for (const s of ["a","b","hot","deep","accent"]) if (rgb[s].length!==3) throw s
if (A.params.palette.a!=="amber"||A.params.palette.hot!=="ink") throw "palette"
const sc={id:A.id,title:A.title,subtitle:A.subtitle,params:A.params,enter:A.enter,prepare:A.prepare,node:A.node,mark:null,paletteRGB:rgb}
const e=E.create({}); e.select(sc,true)
let maxR=0
for(let k=0;k<300;k++){ e.step(1/60,{rms:0,bass:0,mid:0,high:0}); const b=e.beads()
  for(let i=0;i<120;i++){ const x=b.x[i],y=b.y[i]; if(!isFinite(x+y+b.z[i])) throw "nan"; if(k>60) maxR=Math.max(maxR,Math.hypot(x,y)) } }
if (maxR>163) throw "radius "+maxR
// dismiss + snooze must stay finite
for (const dir of [0,-1]) { const f=E.create({}); f.select(sc,true); for(let k=0;k<90;k++) f.step(1/60,{rms:0,bass:0,mid:0,high:0})
  f.inp.ackAt=f.S.t; f.inp.dir=dir; for(let k=0;k<60;k++) f.step(1/60,{rms:0,bass:0,mid:0,high:0}); const b=f.beads(); for(let i=0;i<120;i++) if(!isFinite(b.x[i])) throw "ack nan" }
// reduced: settled and static
const r=E.create({}); r.setReduced(true); r.select(sc,true); r.step(1/60,null); if(!r.settled()) throw "reduced not settled"
const b0=Array.from(r.beads().x); r.step(1/60,null); const b1=r.beads().x; for(let i=0;i<120;i++) if(Math.abs(b0[i]-b1[i])>1e-9) throw "reduced moves"
console.log("ok",maxR.toFixed(1))
"""


def test_sim():
    arc = os.path.join(ROOT, "shell", "arc") + "/"
    loader = os.path.join(ROOT, "tests", "arc", "loader.js")
    r = subprocess.run(["node", "-e", NODE % (json.dumps(loader), json.dumps(arc))], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "ok" in r.stdout, r.stdout + r.stderr


def test_render():
    d = tree()
    try:
        for size in (44, 360):
            out, ms = render(d, size)
            assert ms < 8, "frame cost %s ms at %d" % (ms, size)
            assert lit(os.path.join(out, "frame_00020.png")) > 20
        out, ms = render(d, 360, ("--reduced",))
        assert lit(os.path.join(out, "frame_00005.png")) > 100
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    test_sim(); test_render(); print("alarm: ok")
