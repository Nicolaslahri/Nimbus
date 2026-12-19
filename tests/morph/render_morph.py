#!/usr/bin/env python3
"""Render the orb-only look of the real shell offscreen and look at it.

  python3 tests/morph/render_morph.py --sheet --out /tmp/morph          states x dark/bright backdrops (contact sheets)
  python3 tests/morph/render_morph.py --morph --bg dark --out /tmp/morph  filmstrip of the orb -> bar -> orb flight
  python3 tests/morph/render_morph.py --cards --out /tmp/morph          cards anchored to the orb (below and above)

Always offscreen (shell_harness forces QT_QPA_PLATFORM); the shell is the real shell.qml with Quickshell stubbed.
"""
import argparse, json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import shell_harness as H
from PIL import Image, ImageDraw


def crop_orb(h, path, w=420, ht=300):
    """Crop around the orb: 'ht' tall, the orb 100 px above the bottom, caption room under it."""
    cx, cy = h.orb_centre()
    rect = (cx - w / 2, cy - ht + 130, w, ht)
    return h.snap(path, rect)


def to_pil(img):
    from PySide6.QtCore import QBuffer, QIODevice
    buf = QBuffer(); buf.open(QIODevice.WriteOnly); img.save(buf, "PNG")
    import io
    return Image.open(io.BytesIO(bytes(buf.data()))).convert("RGB")


STATES = [
    ("idle", ""),
    ("listening", "root.listening = true; root.level = 0.45; root.partial = 'what is the weather in Lisbon tom'"),
    ("thinking", "root.listening = false; root.level = 0; root.partial = ''; root.busy = true; root.status = 'Thinking…'"),
    ("screenshot", "root.arcCtl.noteScreenshot()"),
    ("click", "root.onClient(JSON.stringify({ev:'step', data:{id:'s1', label:'Click Send', icon:'ads_click', points:[]}}))"),
    ("type", "root.onClient(JSON.stringify({ev:'step', data:{id:'s2', label:'Type hello', icon:'keyboard', points:[]}}))"),
    ("speaking", "root.busy = false; root.sayText = 'It will be sunny, around twenty two degrees, with a light breeze from the west.'"),
    ("done", "root.sayText = ''; root.busy = true; root.finishRun('Done · 4.2 s')"),
    ("error", "root.busy = true; root.errorText = 'The page did not load'; root.finishRun('')"),
]


def sheet(out, backs):
    os.makedirs(out, exist_ok=True)
    for bg in backs:
        h = H.Harness(bg=bg)
        frames = []
        try:
            h.set("orbShade", {"dark": 0.30, "mid": 0.40, "bright": 0.50}[bg])
            h.set("orbAdaptiveShade", False)
            h.pump(500)
            for name, code in STATES:
                if code:
                    h.exec(code)
                h.pump(1100 if name != "screenshot" else 500)
                p = os.path.join(out, "%s_%s.png" % (bg, name))
                frames.append((name, to_pil(crop_orb(h, p))))
                if name in ("speaking", "done", "error"):
                    h.exec("root.errorText = ''; root.sayText = ''")
            w, ht = frames[0][1].size
            cols = 3
            rows = (len(frames) + cols - 1) // cols
            sh = Image.new("RGB", (cols * w, rows * ht), "#000000")
            for i, (n, im) in enumerate(frames):
                sh.paste(im, ((i % cols) * w, (i // cols) * ht))
                ImageDraw.Draw(sh).text(((i % cols) * w + 8, (i // cols) * ht + 6), n, fill="#8a90b0")
            sh.save(os.path.join(out, "sheet_%s.png" % bg))
        finally:
            h.close()


def morph(out, bg):
    os.makedirs(out, exist_ok=True)
    h = H.Harness(bg=bg)
    try:
        h.pump(400)
        frames = []
        box = (580, 364 + 150, 760, 550)

        def grab(label, t0):
            im = to_pil(h.snap(os.path.join(out, "morph_%s_%s.png" % (bg, label)), box))
            frames.append(("%s  %d ms" % (label, (time.time() - t0) * 1000), im))

        t0 = time.time()
        h.run("root.toggle()")
        for i in range(7):
            grab("open%d" % i, t0)
            h.pump(30)
        h.pump(500)
        t1 = time.time(); grab("open_done", t1)
        t0 = time.time()
        h.set("expanded", False)
        for i in range(8):
            grab("close%d" % i, t0)
            h.pump(30)
        h.pump(500)
        grab("closed", time.time())
        cols = 4
        rows = (len(frames) + cols - 1) // cols
        w, ht = frames[0][1].size
        sh = Image.new("RGB", (cols * w, rows * ht))
        for i, (n, im) in enumerate(frames):
            sh.paste(im, ((i % cols) * w, (i // cols) * ht))
            ImageDraw.Draw(sh).text(((i % cols) * w + 8, (i // cols) * ht + 6), n, fill="#8a90b0")
        sh.save(os.path.join(out, "morph_%s.png" % bg))
    finally:
        h.close()


def cards(out, bg):
    os.makedirs(out, exist_ok=True)
    for name, cy in (("low", None), ("high", 150.0)):
        h = H.Harness(bg=bg)
        try:
            if cy:
                h.set("orbCY", cy)
            h.pump(300)
            h.event("card", {"type": "answer", "title": "Weather", "text": "Sunny, 22 degrees"})
            h.exec("root.onClient(JSON.stringify({ev:'review', data:{id:'r1', category:'send', label:'Send the email', short:'Send', seconds:5, kind:'keyboard'}}))")
            h.pump(900)
            wy = h.q("barWin", "o.y")
            h.snap(os.path.join(out, "cards_%s_%s.png" % (bg, name)), (580, wy, 760, 700))
        finally:
            h.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="morph_out")
    ap.add_argument("--bg", default="dark")
    ap.add_argument("--sheet", action="store_true")
    ap.add_argument("--morph", action="store_true")
    ap.add_argument("--cards", action="store_true")
    a = ap.parse_args()
    if a.sheet:
        sheet(a.out, ["dark", "bright"] if a.bg == "dark" else [a.bg])
    if a.morph:
        morph(a.out, a.bg)
    if a.cards:
        cards(a.out, a.bg)
