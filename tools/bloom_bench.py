#!/usr/bin/env python3
"""CPU and frame cost of the bloom stage on a real (hardware) scene graph, per state.

  QT_QPA_PLATFORM=offscreen python3 tools/bloom_bench.py [--states idle,eyes,...] [--secs 4] [--json OUT]

Loads tests/morph/BloomRig.qml with the stage animating on the wall clock (offscreen=false), the way the shell runs it,
shows it on whatever QPA platform is set (offscreen keeps it off the desktop but still uses OpenGL/Vulkan through RHI),
and for each state reports: process CPU % (all threads, one core = 100), the GUI thread's share, frames swapped per
second, and the mean GUI-thread time per swapped frame. QSG_RHI_BACKEND / QT_QUICK_BACKEND=software pick the renderer.
"""
import os, sys, time, json, argparse
os.environ.setdefault("QML_DISABLE_DISK_CACHE", "1")
from pathlib import Path
import psutil
from PySide6.QtCore import QUrl, QTimer, QEventLoop, QMetaObject, Q_ARG, Qt
from PySide6.QtGui import QGuiApplication, QColor
from PySide6.QtQuick import QQuickView

HERE = Path(__file__).resolve().parent
RIG = HERE.parent / "tests" / "morph" / "BloomRig.qml"
# state -> prototype beat index (tests/morph/bloom_proto_beats.js)
STATES = {"idle": 1, "eyes": 2, "listening": 6, "hearing": 7, "thinking": 9, "speaking": 10, "typing": 11,
          "timer-figure": 31, "weather-figure": 34, "reminder-figure": 33, "sum-figure": 37, "playing": 36}


def pump(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--states", default="idle,eyes,listening,speaking,timer-figure,weather-figure")
    ap.add_argument("--secs", type=float, default=4.0)
    ap.add_argument("--json", default="")
    ap.add_argument("--cpu", action="store_true", help="draw the beads and eyes with the 2D canvas (the fallback)")
    ap.add_argument("--w", type=int, default=1280)
    ap.add_argument("--h", type=int, default=760)
    a = ap.parse_args()
    app = QGuiApplication(sys.argv[:1])
    view = QQuickView(); view.setColor(QColor("#06070b")); view.setResizeMode(QQuickView.SizeRootObjectToView)
    view.setSource(QUrl.fromLocalFile(str(RIG)))
    if view.errors(): raise SystemExit("\n".join(e.toString() for e in view.errors()))
    root = view.rootObject(); root.setProperty("offscreen", False); root.setProperty("gpu", not a.cpu)
    view.resize(a.w, a.h); view.show()
    swaps = [0]
    view.frameSwapped.connect(lambda: swaps.__setitem__(0, swaps[0] + 1))
    pump(800)
    proc = psutil.Process()
    main_tid = proc.pid        # the GUI thread is the thread whose id is the pid
    out = {}
    from PySide6.QtQuick import QSGRendererInterface
    api = view.rendererInterface().graphicsApi()
    print("graphics api:", api, "platform:", app.platformName(), flush=True)
    for name in a.states.split(","):
        hidden = name.endswith("-hidden")
        root.setProperty("hostVisible", True)
        QMetaObject.invokeMethod(root, "go", Q_ARG("QVariant", STATES[name.replace("-hidden", "")]))
        pump(2500 if name != "eyes" else 1500)
        if name == "eyes": pump(1200)
        if hidden: root.setProperty("hostVisible", False); pump(800)
        t_before = {t.id: t.user_time + t.system_time for t in proc.threads()}
        s0, w0 = swaps[0], time.perf_counter()
        pump(int(a.secs * 1000))
        wall = time.perf_counter() - w0
        t_after = {t.id: t.user_time + t.system_time for t in proc.threads()}
        total = sum(t_after.get(i, 0) - t_before.get(i, 0) for i in t_after)
        gui = t_after.get(main_tid, 0) - t_before.get(main_tid, 0)
        fr = swaps[0] - s0
        names = {}
        for i in t_after:
            try: names[i] = open(f"/proc/{proc.pid}/task/{i}/comm").read().strip()
            except OSError: names[i] = str(i)
        per = {}
        for i in t_after:
            d = t_after[i] - t_before.get(i, 0)
            if d > 0.02 * wall: per[names[i]] = round(100 * d / wall, 1)
        out[name] = {"threads": per, "cpu_pct": round(100 * total / wall, 1), "gui_cpu_pct": round(100 * gui / wall, 1), "frames_per_s": round(fr / wall, 1),
                     "gui_ms_per_frame": round(1000 * gui / fr, 2) if fr else None}
        print(f"{name:16s} cpu {out[name]['cpu_pct']:6.1f}%  gui {out[name]['gui_cpu_pct']:6.1f}%  {out[name]['frames_per_s']:6.1f} fps  gui {out[name]['gui_ms_per_frame']} ms/frame", flush=True)
        if os.environ.get("BENCH_THREADS"): print("   threads:", out[name]["threads"], flush=True)
    if a.json: Path(a.json).write_text(json.dumps(out, indent=1))
    view.close()


if __name__ == "__main__":
    main()
