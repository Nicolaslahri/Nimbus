"""Offscreen checks for the "eq" scene (shell/arc/scenes/more/eq.js).

The shared registry is not edited: this builds a scratch copy of shell/arc whose ArcScenes.js
has eq appended and whose ArcView sets S.orb on the orb preset, then runs tools/render_arc.py there.
Run: python3 tests/test_arc_more_eq.py [outdir]   (pytest works too). Always offscreen.
"""
import os, re, shutil, subprocess, sys, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sandbox():
    d = tempfile.mkdtemp(prefix="arc_eq_")
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(d, "shell", "arc"))
    os.makedirs(os.path.join(d, "tools"))
    shutil.copy(os.path.join(ROOT, "tools", "render_arc.py"), os.path.join(d, "tools"))
    reg = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(reg).read()
    s = s.replace('.import "scenes/switching.js" as S25', '.import "scenes/switching.js" as S25\n.import "scenes/more/eq.js" as SEQ')
    s = s.replace("function get(id)", "    entry(26, SEQ)\n\nfunction get(id)")
    open(reg, "w").write(s)
    vw = os.path.join(d, "shell", "arc", "ArcView.qml")
    v = open(vw).read()
    v = v.replace("eng.step(dt, audio)", "eng.S.orb = (p === \"orb\"); eng.step(dt, audio)")
    open(vw, "w").write(v)
    return d


def render(d, size, seconds, out, extra=()):
    r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "eq", "--size", str(size),
                        "--seconds", str(seconds), "--fps", "30", "--no-title", "--out", out, *extra],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    ms = float(re.search(r"smoothed\): ([\d.]+) ms", r.stdout).group(1))
    return ms, r.stdout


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
const path=require('path'),assert=require('assert');const {load}=require(process.argv[1]+'/tests/arc/loader');
const root=process.argv[1]+'/shell/arc';const E=load(root+'/ArcEngine.js'),M=load(root+'/scenes/more/eq.js');
const P=load(root+'/ArcPalette.js');
const sc={index:26,id:M.id,title:M.title,subtitle:M.subtitle,params:M.params,enter:M.enter,prepare:M.prepare,node:M.node,mark:null,hold:0,paletteRGB:P.resolve(M.params.palette)};
for(const k of ['spin','curve','brightnessRate','spring','width','stretch','palette'])assert(M.params[k]!==undefined,k);
function run(au,frames,orb,setup){const e=E.create({});e.select(sc,false);e.S.orb=!!orb;let rs=[];
 for(let f=0;f<frames;f++){const a=au(f/60,f);e.step(1/60,a);e.build({sc:1,ink:1,halo:1});const B=e.beads();
  for(let i=0;i<120;i++){assert(Number.isFinite(B.px[i])&&Number.isFinite(B.py[i]));assert(Math.hypot(B.x[i],B.y[i])<=162.5)}
  let r=0;for(let i=0;i<120;i++)r+=Math.hypot(B.x[i],B.y[i]);rs.push(r/120)}return rs}
const music=(t,f)=>({rms:.6,bass:.5+.4*Math.sin(t*14),mid:.5,high:.4,kick:f%30==0});
const a=run(music,300),b=run(music,300);assert.deepStrictEqual(a,b,'deterministic');
assert(Math.max(...a)>0.7*150,'ring should swell');
const rest=run((t)=>({rms:0,bass:0,mid:0,high:0,paused:true}),90);
assert(Math.abs(rest[89]-0.55*150)<2,'pause relaxes to 0.55 got '+rest[89]/150);
const syn=run(()=>({rms:0,bass:0,mid:0,high:0}),300);assert(Math.max(...syn)<(0.55+0.28*0.25)*150,'synthetic stays gentle');
run(music,120,true);
console.log('node ok')
"""


def test_node():
    r = subprocess.run(["node", "-e", NODE, ROOT], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0 and "node ok" in r.stdout, r.stdout + r.stderr


def test_eq():
    d = sandbox(); out = tempfile.mkdtemp(prefix="arc_eq_out_")
    for size in (44, 360):
        ms, txt = render(d, size, 2.0, out, ("--level", "0.7"))
        fr = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        assert lit(os.path.join(out, fr[-1])) > 20, "nothing painted at %d" % size
        assert ms < 8, "frame cost %.2f at %d" % (ms, size)
        print("size %d: %.2f ms/frame" % (size, ms))
    ms, _ = render(d, 160, 1.0, out, ("--reduced",))
    fr = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    assert open(os.path.join(out, fr[2]), "rb").read() == open(os.path.join(out, fr[-1]), "rb").read(), "reduced must be static"
    # no-audio synthetic wave still paints
    ms, _ = render(d, 160, 1.0, out)
    assert lit(os.path.join(out, sorted(f for f in os.listdir(out) if f.endswith(".png"))[-1])) > 20
    shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        d = sandbox(); print("sandbox", d)
    else:
        test_node(); test_eq(); print("ok")
