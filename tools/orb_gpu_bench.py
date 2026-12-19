#!/usr/bin/env python3
"""Frame-pacing benchmark of the hero orb on a REAL GPU compositor, without touching the desktop.

  python3 tools/orb_gpu_bench.py --scenes ready,thinking,speaking --seconds 4            current shell/arc
  python3 tools/orb_gpu_bench.py --arc DIR --refresh 240                                 another copy of shell/arc
  python3 tools/orb_gpu_bench.py --compare OLD_ARC_DIR NEW_ARC_DIR                       side by side table

It starts its own headless Hyprland (HYPRLAND_HEADLESS_ONLY=1, own wayland socket, virtual monitor at --refresh Hz), opens one
small window on it, plays each scene and reports, per scene:
  paints/s       canvas paints (onPaint calls), their gap median / p95 / max in ms
  swaps/s        frames the window actually rendered and presented (what the GPU/compositor pays for)
  cpu %          CPU of the whole process (all threads, user+sys) over the run, in percent of one core
Nothing appears on the real desktop: the child process is forced onto the headless socket (QT_QPA_PLATFORM=wayland is set
explicitly, never setdefault) and exits with an error if no headless socket was found. GPU time per frame is NOT measured
here (no portable counter); swaps/s times the render cost seen with QSG_RENDER_TIMING is the honest proxy.
"""
import argparse, glob, json, os, resource, shutil, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
ARC = os.path.join(os.path.dirname(HERE), "shell", "arc")
SCENE_PROPS = {"listening": {"micLevel": 0.6}, "speaking": {"speakLevel": 0.6}}

WRAP = """
import QtQuick
import "file://%(arc)s" as Arc
Item {
    id: top
    width: 312; height: 312
    property var stamps: []
    Rectangle { anchors.fill: parent; color: "#0e1018" }
    Arc.ArcView {
        id: arc
        objectName: "arc"
        anchors.centerIn: parent
        width: 149; height: 149
        hero: true; orbD: 149; glow: 1; shade: 0.3
        showFace: false; showTitle: false
        onBenchPaintsChanged: top.stamps.push(Date.now())
    }
}
"""


def patched_arc(src, tmp):
    """Copy of an arc dir whose ArcView counts its paints (benchPaints), so old and new renderers are measured the same way."""
    d = os.path.join(tmp, os.path.basename(src.rstrip("/")) + "_bench")
    shutil.copytree(src, d)
    p = os.path.join(d, "ArcView.qml")
    s = open(p, encoding="utf-8").read()
    assert "var t0 = Date.now()" in s
    s = s.replace("    property real _lastMs: 0", "    property int benchPaints: 0\n    property real _lastMs: 0", 1)
    s = s.replace("var t0 = Date.now()", "var t0 = Date.now(); root.benchPaints++", 1)
    open(p, "w", encoding="utf-8").write(s)
    return d


def child(a):
    assert os.environ.get("QT_QPA_PLATFORM") == "wayland" and os.environ.get("WAYLAND_DISPLAY"), "refusing to open a window outside the headless compositor"
    from PySide6.QtCore import QUrl, QObject, QEventLoop, QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQuick import QQuickView
    app = QGuiApplication(sys.argv)
    tmp = tempfile.mkdtemp(prefix="orbbench_")
    arc = patched_arc(a.arc, tmp)
    q = os.path.join(tmp, "W.qml"); open(q, "w", encoding="utf-8").write(WRAP % dict(arc=arc))
    v = QQuickView(); v.setSource(QUrl.fromLocalFile(q))
    if v.errors(): print(json.dumps({"error": str(v.errors())})); return 2
    swaps = []
    v.frameSwapped.connect(lambda: swaps.append(time.perf_counter()))
    v.resize(312, 312); v.show()

    def pump(ms):
        l = QEventLoop(); QTimer.singleShot(ms, l.quit); l.exec()
    pump(800)
    root = v.rootObject(); arcobj = root.findChild(QObject, "arc")
    out = {"_screen_hz": v.screen().refreshRate(), "_load": os.getloadavg()[0]}
    for sc in a.scenes.split(","):
        for n in ("micLevel", "speakLevel"): arcobj.setProperty(n, 0.0)
        for n, val in SCENE_PROPS.get(sc, {}).items(): arcobj.setProperty(n, val)
        arcobj.setProperty("scene", sc)
        pump(700)                                   # settle
        root.setProperty("stamps", [])
        swaps.clear()
        r0, t0 = resource.getrusage(resource.RUSAGE_SELF), time.perf_counter()
        pump(int(a.seconds * 1000))
        r1, t1 = resource.getrusage(resource.RUSAGE_SELF), time.perf_counter()
        st = sorted(root.property("stamps").toVariant() if hasattr(root.property("stamps"), "toVariant") else root.property("stamps"))
        gaps = sorted(b - a_ for a_, b in zip(st, st[1:]))
        sg = sorted((b - a_) * 1000 for a_, b in zip(swaps, swaps[1:]))
        pct = lambda l, f: l[min(len(l) - 1, int(len(l) * f))] if l else 0
        dur = t1 - t0
        out[sc] = dict(paints_s=round(len(st) / dur, 1), gap_med=pct(gaps, .5), gap_p95=pct(gaps, .95), gap_max=gaps[-1] if gaps else 0,
                       swaps_s=round(len(swaps) / dur, 1), swap_gap_p95=round(pct(sg, .95), 1), swap_gap_max=round(sg[-1], 1) if sg else 0,
                       cpu_pct=round(100 * ((r1.ru_utime + r1.ru_stime) - (r0.ru_utime + r0.ru_stime)) / dur, 1))
    print("BENCH " + json.dumps(out))
    v.close(); shutil.rmtree(tmp, ignore_errors=True)
    return 0


def headless(refresh, tmp):
    conf = os.path.join(tmp, "hl.conf")
    open(conf, "w", encoding="utf-8").write("monitor=,1280x800@%d,0x0,1\nmisc {\n disable_hyprland_logo = true\n}\n" % refresh)
    rt = os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    before = set(glob.glob(os.path.join(rt, "wayland-*")))
    env = dict(os.environ, HYPRLAND_HEADLESS_ONLY="1")
    env.pop("HYPRLAND_INSTANCE_SIGNATURE", None)   # keep WAYLAND_DISPLAY: Hyprland 0.57 fails to create its headless backend without it
    p = subprocess.Popen(["Hyprland", "-c", conf], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=os.setsid)
    for _ in range(100):
        time.sleep(0.1)
        new = [s for s in set(glob.glob(os.path.join(rt, "wayland-*"))) - before if not s.endswith(".lock")]
        if new: time.sleep(0.5); return p, os.path.basename(new[0])
    os.killpg(p.pid, signal.SIGTERM); sys.exit("headless Hyprland did not start")


def run_one(arc, a):
    tmp = tempfile.mkdtemp(prefix="orbhl_")
    p, sock = headless(a.refresh, tmp)
    try:
        env = dict(os.environ, QT_QPA_PLATFORM="wayland", WAYLAND_DISPLAY=sock, QSG_RHI_BACKEND="opengl", QML_DISABLE_DISK_CACHE="1")
        env.pop("QSG_RENDER_TIMING", None)
        r = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", "--arc", arc, "--scenes", a.scenes, "--seconds", str(a.seconds)],
                           env=env, capture_output=True, text=True, encoding="utf-8", timeout=300)
        line = [l for l in r.stdout.splitlines() if l.startswith("BENCH ")]
        if not line: sys.exit("bench failed:\n" + r.stdout[-800:] + r.stderr[-800:])
        return json.loads(line[0][6:])
    finally:
        try: os.killpg(p.pid, signal.SIGTERM); p.wait(timeout=10)
        except (ProcessLookupError, subprocess.TimeoutExpired): pass
        for suffix in ("", ".lock"):                 # leave no stale socket behind, the next run finds its own by diffing
            try: os.remove(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()), sock + suffix))
            except OSError: pass
        shutil.rmtree(tmp, ignore_errors=True)


def table(res, a):
    print("monitor %d Hz virtual, %.0f s per scene, hero orb 149 px" % (a.refresh, a.seconds))
    print("%-14s %8s %7s %7s %7s | %8s %9s %9s | %5s" % ("scene", "paints/s", "gap med", "p95", "max", "swaps/s", "swap p95", "swap max", "cpu%"))
    print("compositor reports %.0f Hz, load average %.1f (other work on the box inflates every number)" % (res.pop("_screen_hz"), res.pop("_load")))
    for sc, r in res.items():
        print("%-14s %8.1f %7.1f %7.1f %7.1f | %8.1f %9.1f %9.1f | %5.1f" % (sc, r["paints_s"], r["gap_med"], r["gap_p95"], r["gap_max"], r["swaps_s"], r["swap_gap_p95"], r["swap_gap_max"], r["cpu_pct"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--arc", default=ARC)
    ap.add_argument("--scenes", default="ready,thinking,speaking")
    ap.add_argument("--seconds", type=float, default=4)
    ap.add_argument("--refresh", type=int, default=60)
    ap.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"))
    ap.add_argument("--child", action="store_true")
    a = ap.parse_args()
    if a.child: sys.exit(child(a))
    if a.compare:
        for label, d in zip(("OLD", "NEW"), a.compare):
            print("==", label, d); table(run_one(os.path.abspath(d), a), a)
    else:
        table(run_one(os.path.abspath(a.arc), a), a)


if __name__ == "__main__":
    main()
