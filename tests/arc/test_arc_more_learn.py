"""Tests for the "learn" arc scene (scenes/more/learn.js). Offscreen only.

The shared registry does not list this scene yet, so the test works on a scratch copy of shell/arc and
tools with the scene registered there (same lines the registry will get). Run:
  python3 -m pytest tests/arc/test_arc_more_learn.py -s   (or python3 tests/arc/test_arc_more_learn.py)
"""
import os, re, shutil, subprocess, sys, tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IMPORT = '.import "scenes/more/learn.js" as M_learn\n'
ENTRY = "    entry(26, M_learn)\n"


def scratch():
    d = tempfile.mkdtemp(prefix="arc_learn_")
    shutil.copytree(os.path.join(ROOT, "shell", "arc"), os.path.join(d, "shell", "arc"))
    shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(d, "tools"))
    p = os.path.join(d, "shell", "arc", "ArcScenes.js")
    s = open(p).read()
    if "M_learn" not in s:
        s = s.replace("\nvar scenes = []", "\n" + IMPORT + "\nvar scenes = []", 1)
        s = s.replace("\nfunction get(id)", ENTRY + "\nfunction get(id)", 1)
        open(p, "w").write(s)
    return d


def render(d, size, seconds, extra=()):
    out = os.path.join(d, "out%d" % size)
    r = subprocess.run([sys.executable, os.path.join(d, "tools", "render_arc.py"), "--scene", "learn", "--size", str(size),
                        "--seconds", str(seconds), "--fps", "60", "--no-title", "--out", out, *extra],
                       capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
    m = re.search(r"smoothed\): ([\d.]+) ms", r.stdout)
    return out, float(m.group(1)), r.stdout


def lit(path):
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


def test_node_contract_and_sim():
    d = scratch()
    r = subprocess.run(["node", "-e", """
const {load}=require(%r); const path=require('path');
const root=path.join(%r,'shell','arc');
const E=load(path.join(root,'ArcEngine.js')), R=load(path.join(root,'ArcScenes.js'));
const s=R.get('learn'); if(s.id!=='learn') throw new Error('not registered');
if(!(s.hold===1600)) throw new Error('hold');
for(const k of ['spin','curve','brightnessRate','spring','width','stretch']) if(s.params[k]===undefined) throw new Error(k);
function run(reduced){const e=E.create({}); if(reduced) e.setReduced(true); e.select(s,false); let sig=0,mx=0;
 for(let f=0;f<150;f++){e.step(1/60,{rms:0,bass:0,mid:0,high:0}); const t0=process.hrtime.bigint(); e.build({sc:1,ink:1,halo:1}); mx=Math.max(mx,Number(process.hrtime.bigint()-t0)/1e6);
  const B=e.beads(); for(let i=0;i<120;i++){ if(!isFinite(B.px[i])||!isFinite(B.py[i])) throw new Error('NaN'); if(Math.hypot(B.px[i]-180,B.py[i]-180)>400) throw new Error('bounds'); sig+=B.px[i]+B.py[i]}}
 return [sig,mx]}
const a=run(false),b=run(false); if(a[0]!==b[0]) throw new Error('nondeterministic');
const c=run(true), d2=run(true); if(c[0]!==d2[0]) throw new Error('reduced nondet');
console.log('build ms max', a[1].toFixed(3));
""" % (os.path.join(ROOT, "tests", "arc", "loader.js"), d)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    print(r.stdout.strip())


def test_renders_all_sizes_and_cost():
    d = scratch()
    for size in (44, 360):
        out, ms, so = render(d, size, 2.0)
        frames = sorted(f for f in os.listdir(out) if f.endswith(".png"))
        assert lit(os.path.join(out, frames[len(frames) // 4])) > 5, "nothing painted at %d" % size
        assert ms < 8, "frame cost %.2f ms at %d" % (ms, size)
        print(size, "%.2f ms" % ms)


def test_reduced_is_static():
    d = scratch()
    out, ms, so = render(d, 160, 1.0, ("--reduced",))
    fr = sorted(f for f in os.listdir(out) if f.endswith(".png"))
    assert open(os.path.join(out, fr[2]), "rb").read() == open(os.path.join(out, fr[-1]), "rb").read()


if __name__ == "__main__":
    test_node_contract_and_sim(); test_renders_all_sizes_and_cost(); test_reduced_is_static(); print("ok")
